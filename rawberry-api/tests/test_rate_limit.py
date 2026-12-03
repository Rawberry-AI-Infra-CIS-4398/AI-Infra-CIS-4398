
from typing import Annotated

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from app.rate_limit import UserRateLimitMiddleware


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setenv('DEVELOPER_UPLOAD_API_KEY', 'test-upload-key')
    clock = FakeClock()
    app = FastAPI()

    UserHeader = Annotated[
        str,
        Header(alias='X-User-ID', min_length=1, max_length=128,
               pattern=r'^[!-~]+$')
    ]

    @app.post('/chat')
    def chat(user: UserHeader):
        return {'user': user}

    @app.post('/upload')
    def upload(user: UserHeader):
        return {'user': user}

    @app.post('/uploadedu')
    def upload_edu(key: Annotated[str | None, Header(alias='X-Developer-Key')] = None):
        if key != 'test-upload-key':
            raise HTTPException(403, 'Developer credentials required.')
        return {'status': 'ok'}

    @app.post('/uploadmedical')
    def upload_med(key: Annotated[str | None, Header(alias='X-Developer-Key')] = None):
        if key != 'test-upload-key':
            raise HTTPException(403, 'Developer credentials required.')
        return {'status': 'ok'}

    @app.get('/health')
    def health():
        return {'status': 'healthy'}

    app.add_middleware(
        UserRateLimitMiddleware,
        chat_limit=2,
        upload_limit=1,
        window_seconds=10,
        clock=clock,
    )
    with TestClient(app) as client:
        yield client, clock


def test_per_user_and_endpoint_limits(setup):
    client, _ = setup
    alice = {'X-User-ID': 'alice'}
    bob = {'X-User-ID': 'bob'}

    assert client.post('/chat', headers=alice).status_code == 200
    assert client.post('/chat', headers=alice).status_code == 200

    blocked = client.post('/chat', headers=alice)
    assert blocked.status_code == 429
    assert blocked.json()['error_code'] == 'RATE_LIMITED'
    assert blocked.headers['retry-after'] == '10'

    # Bob has an independent chat quota.
    assert client.post('/chat', headers=bob).status_code == 200

    # Upload has a separate quota from chat.
    assert client.post('/upload', headers=alice).status_code == 200
    assert client.post('/upload', headers=alice).status_code == 429
    assert client.post('/upload', headers=bob).status_code == 200


def test_window_expires(setup):
    client, clock = setup
    headers = {'X-User-ID': 'alice'}

    for _ in range(2):
        assert client.post('/chat', headers=headers).status_code == 200

    clock.advance(3)
    blocked = client.post('/chat', headers=headers)
    assert blocked.status_code == 429
    assert blocked.headers['retry-after'] == '7'

    clock.advance(7)
    assert client.post('/chat', headers=headers).status_code == 200


def test_developer_uploads_are_not_rate_limited(setup):
    client, _ = setup
    headers = {'X-Developer-Key': 'test-upload-key', 'X-User-ID': 'alice'}

    # Exhaust both personal quotas first; shared uploads must remain independent.
    for _ in range(3):
        client.post('/chat', headers=headers)
        client.post('/upload', headers=headers)
    for path in ('/uploadedu', '/uploadmedical'):
        for _ in range(4):
            assert client.post(path, headers=headers).status_code == 200

    assert client.post(
        '/uploadedu',
        headers={'X-Developer-Key': 'wrong'}
    ).status_code == 403


def test_invalid_identity_follows_existing_validation(setup):
    client, _ = setup

    assert client.post('/chat').status_code == 422
    assert client.post('/chat', headers={'X-User-ID': ''}).status_code == 422
    assert client.post('/chat', headers={'X-User-ID': 'bob'}).status_code == 200


def test_health_stays_available(setup):
    client, _ = setup
    headers = {'X-User-ID': 'alice'}

    for _ in range(3):
        client.post('/chat', headers=headers)

    assert client.get('/health').json() == {'status': 'healthy'}


def test_streaming_chat_works():
    app = FastAPI()

    @app.post('/chat')
    def chat():
        async def events():
            yield 'data: chunk\n\n'
            yield 'data: done\n\n'

        return StreamingResponse(events(), media_type='text/event-stream')

    app.add_middleware(
        UserRateLimitMiddleware,
        chat_limit=1,
        upload_limit=2,
        window_seconds=5,
    )

    with TestClient(app) as client:
        headers = {'X-User-ID': 'alice'}
        response = client.post('/chat', headers=headers)

        assert response.status_code == 200
        assert response.text == 'data: chunk\n\ndata: done\n\n'
        assert client.post('/chat', headers=headers).status_code == 429


def test_rejects_invalid_config():
    with pytest.raises(ValueError):
        UserRateLimitMiddleware(None, chat_limit=0)

    with pytest.raises(ValueError):
        UserRateLimitMiddleware(None, window_seconds=-1)


def test_defaults_read_environment(monkeypatch):
    monkeypatch.setenv('CHAT_RATE_LIMIT', '4')
    monkeypatch.setenv('UPLOAD_RATE_LIMIT', '2')
    monkeypatch.setenv('RATE_LIMIT_WINDOW_SECONDS', '45')

    limiter = UserRateLimitMiddleware(lambda *args: None)

    assert limiter.chat_limit == 4
    assert limiter.upload_limit == 2
    assert limiter.window_seconds == 45
