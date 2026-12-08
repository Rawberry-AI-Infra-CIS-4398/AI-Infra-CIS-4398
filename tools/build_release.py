"""Build a platform-native PyInstaller folder and a ZIP containing its offline docs."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import zipfile
from importlib import metadata

from release_audit import audit_archive, scrub_bundle, scrub_path_prefixes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', default='1.0.0')
    args = parser.parse_args()
    if not args.version or any(c not in '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-' for c in args.version):
        parser.error('Use a simple version containing letters, numbers, dots, or hyphens.')
    root = Path(__file__).resolve().parents[1]
    label = {'Windows': 'Windows', 'Darwin': 'macOS', 'Linux': 'Linux'}[platform.system()]
    architecture = 'x64' if platform.machine().lower() in ('amd64', 'x86_64') else platform.machine()
    build = root / 'build' / 'release'
    bundle = root / 'dist' / 'RAWBerry'
    build.mkdir(parents=True, exist_ok=True)
    # The repository's root app package is a development path shim. Stage a real
    # package so the frozen application never depends on that external source tree.
    stage = build / 'source'
    shutil.copytree(root / 'rawberry-api/app', stage / 'app', dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    if not (stage / 'app/__init__.py').exists():
        (stage / 'app/__init__.py').touch()
    shutil.copy2(root / 'tools/release_launcher.py', stage / 'release_launcher.py')
    # Remove a generic user-profile example in Click's docstring before freezing.
    # This copies the installed dependency; the build environment stays untouched.
    import click
    shutil.copytree(Path(click.__file__).parent, stage / 'click', dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    click_utils = stage / 'click/utils.py'
    click_utils.write_bytes(scrub_path_prefixes(click_utils.read_bytes()))
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onedir', '--console',
               '--name', 'RAWBerry', '--distpath', str(root / 'dist'), '--workpath', str(build / 'work'),
               '--specpath', str(build), '--paths', str(stage),
               '--add-data', f'{root / "rawberry-api/app/static"}:app/static',
               '--collect-submodules', 'docx', '--collect-data', 'docx',
               '--collect-all', 'psycopg_binary', '--collect-data', 'certifi',
               '--copy-metadata', 'langchain-core', '--copy-metadata', 'langchain-text-splitters',
               '--hidden-import', 'uvicorn.logging', '--hidden-import', 'uvicorn.loops.asyncio',
               '--hidden-import', 'uvicorn.protocols.http.h11_impl',
               '--hidden-import', 'uvicorn.lifespan.on',
               str(stage / 'release_launcher.py')]
    subprocess.run(command, cwd=stage, check=True)
    shutil.copy2(root / 'README.txt', bundle / 'README.txt')
    shutil.copy2(root / 'README.md', bundle / 'README.md')
    (bundle / 'config').mkdir(exist_ok=True)
    shutil.copy2(root / 'tools/release-settings.json', bundle / 'config/settings.json')
    shutil.copy2(root / 'tools/BUNDLE-README.txt', bundle / 'START-HERE.txt')
    for relative in ('rawberry-db/init', 'rawberry-db/migrations', 'rawberry-api/examples'):
        shutil.copytree(root / relative, bundle / relative, dirs_exist_ok=True)
    for relative in ('rawberry-api/README.md', 'rawberry-api/run.md', 'rawberry-db/README.MD', 'docs/validation-and-testing.md'):
        target = bundle / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / relative, target)
    source = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    frozen = '\n'.join(sorted(f'{d.metadata["Name"]}=={d.version}' for d in metadata.distributions())) + '\n'
    (bundle / 'DEPENDENCIES.txt').write_text(frozen, encoding='utf-8')
    (bundle / 'BUILD-INFO.json').write_text(json.dumps({
        'version': args.version, 'platform': label, 'architecture': architecture,
        'python': platform.python_version(), 'source_commit': source,
        'includes_uncommitted_changes': bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=root)),
        'built_at_utc': datetime.now(timezone.utc).isoformat(),
    }, indent=2), encoding='utf-8')
    archive = root / 'dist' / f'RAWBerry-v{args.version}-{label}-{architecture}.zip'
    scrub_bundle(bundle)
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as zipped:
        for file in sorted(bundle.rglob('*')):
            if file.is_file():
                zipped.write(file, file.relative_to(bundle.parent))
    audit = audit_archive(archive)
    if audit['status'] != 'passed':
        raise RuntimeError('Release audit failed; inspect with tools/release_audit.py. Do not publish.')
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix('.zip.sha256').write_text(f'{digest}  {archive.name}\n', encoding='ascii')
    print(f'Created {archive}\nSHA256 {digest}')


if __name__ == '__main__':
    main()
