import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.postgres_repository import PostgresRepository
from app.repository import StorageError
from app.store import InMemoryStore


@pytest.fixture
def production(monkeypatch):
    monkeypatch.delenv('K_SERVICE', raising=False)
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://localhost/test')
    monkeypatch.setenv('USE_MOCK_CHAT', 'false')
    monkeypatch.setenv('GOOGLE_CLOUD_PROJECT', 'test-project')


@pytest.mark.parametrize('key,value,error', [
    ('DATABASE_URL', None, 'DATABASE_URL'),
    ('DATABASE_URL', '  ', 'DATABASE_URL'),
    ('USE_MOCK_CHAT', None, 'USE_MOCK_CHAT'),
    ('USE_MOCK_CHAT', 'true', 'USE_MOCK_CHAT'),
    ('USE_MOCK_CHAT', 'typo', 'USE_MOCK_CHAT'),
    ('GOOGLE_CLOUD_PROJECT', None, 'GOOGLE_CLOUD_PROJECT'),
])
def test_production_refuses_incomplete_configuration(production, monkeypatch, key, value, error):
    for alias in ('GCLOUD_PROJECT', 'GOOGLE_CLOUD_PROJECT_ID'):
        monkeypatch.delenv(alias, raising=False)
    if value is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match=error):
        with TestClient(create_app()):
            pytest.fail('Misconfigured production must not start')


def test_cloud_run_enforces_production_even_with_local_app_env(monkeypatch):
    monkeypatch.setenv('K_SERVICE', 'runberry')
    monkeypatch.setenv('APP_ENV', 'development')
    with pytest.raises(RuntimeError, match='DATABASE_URL'):
        with TestClient(create_app()):
            pytest.fail('Cloud Run must not use memory storage')


def test_production_rejects_injected_memory_store(production):
    with pytest.raises(RuntimeError, match='PostgreSQL storage'):
        with TestClient(create_app(store=InMemoryStore())):
            pytest.fail('Production must not use memory storage')


def test_configured_production_checks_database_before_serving(production, monkeypatch):
    checked = []
    monkeypatch.setattr(PostgresRepository, 'check_ready', lambda self: checked.append(True))
    with TestClient(create_app()) as client:
        assert client.get('/health').status_code == 200
    assert checked == [True]


def test_production_database_failure_prevents_startup(production, monkeypatch):
    def unavailable(self):
        raise StorageError('Database unavailable')
    monkeypatch.setattr(PostgresRepository, 'check_ready', unavailable)
    with pytest.raises(StorageError):
        with TestClient(create_app()):
            pytest.fail('Unavailable database must prevent startup')


def test_local_development_defaults_remain_available(monkeypatch):
    for key in ('K_SERVICE', 'APP_ENV', 'USE_MOCK_CHAT'):
        monkeypatch.delenv(key, raising=False)
    with TestClient(create_app()) as client:
        assert isinstance(client.app.state.store, InMemoryStore)
        assert client.get('/health').status_code == 200
