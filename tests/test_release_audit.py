import json
from io import BytesIO
import zipfile

import pytest

from tools.release_audit import audit_archive, content_findings, scrub_path_prefixes


@pytest.mark.parametrize('data,kind', [
    (b'C:\\Users\\example\\source', 'user_profile_path'),
    ('C:\\Users\\example\\source'.encode('utf-16-le'), 'user_profile_path_utf16'),
    (b'AIza' + b'A' * 35, 'google_api_key'),
    (b'-----BEGIN PRIVATE KEY-----\n' + b'A' * 64, 'private_key_material'),
    (b'{"type":"service_account","private_key":"test-only"}', 'google_credentials_json'),
    (b'postgresql://user:example-secret@/live?host=/cloudsql/project:region:instance', 'non_demo_database_credentials'),
    (b'postgresql://user:example-secret@localhost:5432/live', 'non_demo_database_credentials'),
])
def test_detects_sensitive_material_without_echoing_values(data, kind):
    assert kind in content_findings(data)


def test_path_scrub_preserves_native_lengths_and_surrounding_bytes():
    original = b'prefix\0C:\\Users\\example\\.cargo\\crate\\file.rs\0suffix'
    scrubbed = scrub_path_prefixes(original)
    assert len(scrubbed) == len(original)
    assert scrubbed.startswith(b'prefix\0X:/build/')
    assert scrubbed.endswith(b'\\.cargo\\crate\\file.rs\0suffix')
    assert not content_findings(scrubbed)


def test_archive_gate_checks_forbidden_files_and_nested_content(tmp_path):
    nested = BytesIO()
    with zipfile.ZipFile(nested, 'w') as zipped:
        zipped.writestr('module.pyc', b'C:\\Users\\example\\source')
    archive = tmp_path / 'release.zip'
    with zipfile.ZipFile(archive, 'w') as zipped:
        zipped.writestr('RAWBerry/.env', b'placeholder')
        zipped.writestr('RAWBerry/library.zip', nested.getvalue())
    result = audit_archive(archive)
    assert result['status'] == 'failed'
    assert {f['kind'] for f in result['findings']} == {'forbidden_credential_file', 'user_profile_path'}
    assert str(tmp_path) not in json.dumps(result)
    assert 'example' not in json.dumps(result)


def test_public_demo_configuration_is_allowed_but_live_database_is_rejected(tmp_path):
    archive = tmp_path / 'release.zip'
    for database, status in [('', 'passed'), ('configured-but-not-for-release', 'failed')]:
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('RAWBerry/config/settings.json', json.dumps({
                'DATABASE_URL': database, 'DEVELOPER_UPLOAD_API_KEY': 'local-demo-key',
            }))
        assert audit_archive(archive)['status'] == status
