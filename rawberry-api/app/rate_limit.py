
import json
from threading import Lock


LIMITED_PATHS = frozenset((
    '/chat',
    '/upload',
    '/uploadedu',
    '/uploadmedical',
))


class ConcurrentRequestLimitMiddleware:
    def __init__(self, app, max_concurrent_requests: int = 7) -> None:
        if max_concurrent_requests < 1:
            raise ValueError('max_concurrent_requests must be positive')

        self.app = app
        self.max_concurrent_requests = max_concurrent_requests
        self.active_requests = 0
        self._lock = Lock()

    async def __call__(self, scope, receive, send) -> None:
        if (scope['type'] != 'http'
                or scope.get('method') != 'POST'
                or scope.get('path') not in LIMITED_PATHS):
            await self.app(scope, receive, send)
            return

        with self._lock:
            admitted = self.active_requests < self.max_concurrent_requests
            if admitted:
                self.active_requests += 1

        if not admitted:
            body = json.dumps({
                'success': False,
                'error_code': 'RATE_LIMITED',
                'message': 'Too many requests. Please try again shortly.',
            }).encode('utf-8')

            await send({
                'type': 'http.response.start',
                'status': 429,
                'headers': [
                    (b'content-type', b'application/json'),
                    (b'cache-control', b'no-store'),
                    (b'retry-after', b'1'),
                ],
            })
            await send({
                'type': 'http.response.body',
                'body': body,
            })
            return

        try:
            # Keep the slot until the full response finishes,
            # including streamed chat responses.
            await self.app(scope, receive, send)
        finally:
            with self._lock:
                self.active_requests -= 1
