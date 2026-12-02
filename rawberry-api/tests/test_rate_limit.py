
import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from app.rate_limit import ConcurrentRequestLimitMiddleware


def test_chat_stream_and_health_work():
    app = FastAPI()

    @app.get('/health')
    def health():
        return {'status': 'healthy'}

    @app.post('/chat')
    def chat():
        async def chunks():
            yield 'data: first\n\n'
            yield 'data: second\n\n'

        return StreamingResponse(
            chunks(),
            media_type='text/event-stream',
        )

    app.add_middleware(
        ConcurrentRequestLimitMiddleware,
        max_concurrent_requests=7,
    )

    with TestClient(app) as client:
        assert client.get('/health').json() == {
            'status': 'healthy'
        }

        response = client.post('/chat')

        assert response.status_code == 200
        assert response.text == 'data: first\n\ndata: second\n\n'
        assert response.headers['content-type'].startswith(
            'text/event-stream'
        )


def test_seven_requests_and_eighth_rejected():
    async def run():
        release = asyncio.Event()
        seven_started = asyncio.Event()
        requests_started = 0

        async def app(scope, receive, send):
            nonlocal requests_started

            requests_started += 1
            if requests_started == 7:
                seven_started.set()

            await release.wait()

            await send({
                'type': 'http.response.start',
                'status': 200,
                'headers': [],
            })
            await send({
                'type': 'http.response.body',
                'body': b'ok',
            })

        limiter = ConcurrentRequestLimitMiddleware(app)

        async def request(path='/chat'):
            sent = []

            async def send(message):
                sent.append(message)

            await limiter(
                {'type': 'http', 'method': 'POST', 'path': path},
                None,
                send,
            )
            return sent

        paths = [
            '/chat',
            '/upload',
            '/uploadedu',
            '/uploadmedical',
        ]

        pending = [
            asyncio.create_task(request(paths[i % 4]))
            for i in range(7)
        ]

        await asyncio.wait_for(
            seven_started.wait(),
            timeout=2,
        )

        assert limiter.active_requests == 7

        rejected = await request('/chat')

        assert rejected[0]['status'] == 429
        assert json.loads(
            rejected[1]['body']
        )['error_code'] == 'RATE_LIMITED'

        assert dict(rejected[0]['headers'])[
            b'retry-after'
        ] == b'1'

        release.set()
        accepted = await asyncio.gather(*pending)

        assert all(
            result[0]['status'] == 200
            for result in accepted
        )
        assert limiter.active_requests == 0

        # A completed request frees a slot.
        assert (await request())[0]['status'] == 200

    asyncio.run(run())


def test_streaming_slot_held_until_finished():
    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()

        async def app(scope, receive, send):
            await send({
                'type': 'http.response.start',
                'status': 200,
                'headers': [],
            })
            await send({
                'type': 'http.response.body',
                'body': b'first',
                'more_body': True,
            })

            started.set()
            await finish.wait()

            await send({
                'type': 'http.response.body',
                'body': b'second',
                'more_body': False,
            })

        limiter = ConcurrentRequestLimitMiddleware(
            app,
            max_concurrent_requests=1,
        )

        async def request():
            sent = []

            async def send(message):
                sent.append(message)

            await limiter(
                {'type': 'http', 'method': 'POST', 'path': '/chat'},
                None,
                send,
            )
            return sent

        pending = asyncio.create_task(request())
        await asyncio.wait_for(started.wait(), timeout=2)

        assert limiter.active_requests == 1
        assert (await request())[0]['status'] == 429

        finish.set()
        completed = await pending

        assert completed[0]['status'] == 200
        assert limiter.active_requests == 0

    asyncio.run(run())


def test_health_and_get_routes_are_not_limited():
    async def run():
        active = asyncio.Event()
        release = asyncio.Event()

        async def app(scope, receive, send):
            if scope['path'] == '/chat':
                active.set()
                await release.wait()

            await send({
                'type': 'http.response.start',
                'status': 200,
                'headers': [],
            })
            await send({
                'type': 'http.response.body',
                'body': b'ok',
            })

        limiter = ConcurrentRequestLimitMiddleware(
            app,
            max_concurrent_requests=1,
        )

        async def request(path, method):
            sent = []

            async def send(message):
                sent.append(message)

            await limiter(
                {'type': 'http', 'method': method, 'path': path},
                None,
                send,
            )
            return sent

        pending = asyncio.create_task(
            request('/chat', 'POST')
        )

        await asyncio.wait_for(active.wait(), timeout=2)

        for path in ['/health', '/health/db', '/docs', '/upload']:
            response = await request(path, 'GET')
            assert response[0]['status'] == 200

        assert limiter.active_requests == 1

        release.set()
        await pending

    asyncio.run(run())


def test_failure_and_cancellation_release_capacity():
    async def run():
        async def failing_app(scope, receive, send):
            raise RuntimeError('Request failed')

        limiter = ConcurrentRequestLimitMiddleware(
            failing_app,
            max_concurrent_requests=1,
        )

        with pytest.raises(RuntimeError):
            await limiter(
                {'type': 'http', 'method': 'POST', 'path': '/chat'},
                None,
                None,
            )

        assert limiter.active_requests == 0

        started = asyncio.Event()

        async def stalled_app(scope, receive, send):
            started.set()
            await asyncio.Event().wait()

        limiter = ConcurrentRequestLimitMiddleware(
            stalled_app,
            max_concurrent_requests=1,
        )

        task = asyncio.create_task(
            limiter(
                {'type': 'http', 'method': 'POST', 'path': '/chat'},
                None,
                None,
            )
        )

        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert limiter.active_requests == 0

    asyncio.run(run())


def test_invalid_limit_rejected():
    with pytest.raises(ValueError):
        ConcurrentRequestLimitMiddleware(
            None,
            max_concurrent_requests=0,
        )
