"""Scrub generated build-path strings and audit distributable ZIPs without printing secrets."""
import argparse
from io import BytesIO
import json
import marshal
from pathlib import Path
import re
import tempfile
import zipfile


USER_PATH = re.compile(rb'(?i)[a-z]:[\\/]+users[\\/]+[^\\/\x00\r\n]+')
USER_PATH_UTF16 = re.compile(rb'(?i)[a-z]\x00:\x00(?:[\\/]\x00)+u\x00s\x00e\x00r\x00s\x00(?:[\\/]\x00)+')
PRIVATE_KEY = re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----\s+[A-Za-z0-9+/=]{32,}')
GOOGLE_KEY = re.compile(rb'AIza[0-9A-Za-z_-]{35}')
DATABASE_URL = re.compile(rb'postgres(?:ql)?://[^\s"\x00<>]+', re.I)
NATIVE_PATH_FILES = {'_rust.pyd', '_pydantic_core.cp313-win_amd64.pyd', '_uuid_utils.pyd'}


def scrub_path_prefixes(data: bytes) -> bytes:
    """Preserve native string sizes/offsets; change only embedded build-path prefixes."""
    def replace(match):
        original = match.group()
        prefix = b'X:/build/'
        return prefix + b'_' * (len(original) - len(prefix))
    return USER_PATH.sub(replace, data)


def scrub_bundle(bundle: Path) -> None:
    # Only generated copies of known unsigned native libraries and build metadata
    # are touched. A new unexpected match fails the audit instead of patching it.
    for file in bundle.rglob('*'):
        if file.is_file() and (file.name in NATIVE_PATH_FILES or file.name == 'DELVEWHEEL'):
            before = file.read_bytes()
            after = scrub_path_prefixes(before)
            if after != before:
                if len(after) != len(before):
                    raise ValueError('Native path scrub changed the binary length.')
                file.write_bytes(after)


def content_findings(data: bytes) -> list[str]:
    findings = []
    for label, pattern in [('user_profile_path', USER_PATH), ('user_profile_path_utf16', USER_PATH_UTF16),
                           ('private_key_material', PRIVATE_KEY), ('google_api_key', GOOGLE_KEY)]:
        if pattern.search(data):
            findings.append(label)
    try:
        parsed = json.loads(data)
    except (ValueError, UnicodeError):
        parsed = None
    if isinstance(parsed, dict):
        if parsed.get('type') == 'service_account' or parsed.get('type') == 'authorized_user':
            findings.append('google_credentials_json')
        if parsed.get('private_key'):
            findings.append('private_key_field')
    for match in DATABASE_URL.finditer(data):
        url = match.group().lower()
        # Allow clearly documented placeholders and public local-only examples.
        credentials = url.split(b'://', 1)[-1].split(b'@', 1)[0]
        public_demo = credentials in {b'rawberry_dev:local-dev-only', b'postgres:local-test-only',
                                      b'user:pass', b'postgres:pass', b'postgres:postgres'}
        loopback = b'@localhost:' in url or b'@127.0.0.1:' in url
        placeholder = credentials in {b'user:password', b'username:password', b'username:password_encoded'}
        if not (placeholder or (public_demo and loopback)):
            if b'@' in url and b':' in url.split(b'@', 1)[0].split(b'://', 1)[-1]:
                findings.append('non_demo_database_credentials')
                break
    return findings


def audit_archive(archive: Path) -> dict:
    findings = []
    members = 0
    embedded = 0

    def check(name, data):
        findings.extend({'file': name, 'kind': kind} for kind in content_findings(data))

    with zipfile.ZipFile(archive) as zipped:
        for member in zipped.infolist():
            if member.is_dir():
                continue
            members += 1
            name = member.filename
            base = Path(name).name.lower()
            if base.startswith('.env') or base in {'credentials.json', 'application_default_credentials.json'}:
                findings.append({'file': name, 'kind': 'forbidden_credential_file'})
            data = zipped.read(member)
            check(name, data)
            if name.endswith('.zip'):
                with zipfile.ZipFile(BytesIO(data)) as nested:
                    for child in nested.namelist():
                        check(name + '!' + child, nested.read(child))
                        embedded += 1
            if base == 'settings.json':
                settings = json.loads(data)
                if settings.get('DATABASE_URL') or settings.get('DEVELOPER_UPLOAD_API_KEY') != 'local-demo-key':
                    findings.append({'file': name, 'kind': 'non_demo_runtime_settings'})
            if base == 'rawberry.exe' or base == 'rawberry':
                from PyInstaller.archive.readers import CArchiveReader
                # Decode compressed Python modules as well as scanning raw files.
                with tempfile.TemporaryDirectory(prefix='rawberry-audit-') as temporary:
                    exe = Path(temporary) / base
                    exe.write_bytes(data)
                    executable = CArchiveReader(str(exe))
                    for entry in executable.toc:
                        if executable.toc[entry][-1] == 'z':
                            python_archive = executable.open_embedded_archive(entry)
                            for module in python_archive.toc:
                                code = python_archive.extract(module)
                                if code is not None:
                                    check(name + '!PYZ:' + module, marshal.dumps(code))
                                    embedded += 1
                        else:
                            payload = executable.extract(entry)
                            if payload:
                                check(name + '!' + entry, payload)
                                embedded += 1
    return {'status': 'passed' if not findings else 'failed', 'archive': archive.name,
            'files_scanned': members, 'embedded_entries_scanned': embedded, 'findings': findings,
            'scope': 'Credential patterns, config values, profile paths, nested ZIPs and embedded Python bytecode; not a formal security certification.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    report = audit_archive(args.archive)
    rendered = json.dumps(report, indent=2)
    if args.report:
        args.report.write_text(rendered + '\n', encoding='utf-8')
    print(rendered)
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
