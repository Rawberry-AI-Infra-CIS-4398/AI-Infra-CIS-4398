
import json
import math
import os
import secrets
import time
from collections import deque
from threading import Lock


USER_PATHS = frozenset(('/chat', '/upload'))
DEVELOPER_PATHS = frozenset(('/uploadedu', '/uploadmedical'))


class UserRateLimitMiddleware:
    def __init__(self, app, chat_limit=None, upload_limit=None,
                 window_seconds=None, clock=None):
        self.app = app
        self.chat_limit = int(chat_limit if chat_limit is not None
                              else os.getenv('CHAT_RATE_LIMIT', '20'))
        self.upload_limit = int(upload_limit if upload_limit is not None
                                else os.getenv('UPLOAD_RATE_LIMIT', '10'))
        self.window_seconds = int(window_seconds if window_seconds is not None
                                  else os.getenv('RATE_LIMIT_WINDOW_SECONDS', '60'))

        if min(self.chat_limit, self.upload_limit, self.window_seconds) < 1:
            raise ValueError('Rate limits and window must be positive integers.')

        self.clock = clock or time.monotonic
        self.requests = {}
        self.lock = Lock()
        self.last_cleanup = self.clock()

    def _bucket(self, scope):
        path = scope.get('path')
        if path not in USER_PATHS | DEVELOPER_PATHS:
            return None

        header_name = b'x-user-id' if path in USER_PATHS else b'x-developer-key'
        values = [value for name, value in scope.get('headers', ())
                  if name.lower() == header_name]

        if path in DEVELOPER_PATHS:
            expected = os.getenv('DEVELOPER_UPLOAD_API_KEY', '')
            if not expected or not any(
                secrets.compare_digest(value, expected.encode())
                for value in values
            ):
                return None
            return ('developer', path)

        if len(values) != 1:
            return None

        try:
            user_id = values[0].decode('ascii')
        except UnicodeDecodeError:
            return None

        if (not 1 <= len(user_id) <= 128
                or any(not 33 <= ord(ch) <= 126 for ch in user_id)
                or user_id.startswith('corpus:')):
            return None

        return (user_id, path)

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope.get('method') != 'POST':
            await self.app(scope, receive, send)
            return

        bucket = self._bucket(scope)
        if bucket is None:
            # Existing authentication and validation still apply.
            await self.app(scope, receive, send)
            return

        limit = self.chat_limit if scope['path'] == '/chat' else self.upload_limit
        now = self.clock()
        cutoff = now - self.window_seconds

        with self.lock:
            # Remove expired entries periodically.
            if now - self.last_cleanup >= self.window_seconds:
                for key, timestamps in list(self.requests.items()):
                    while timestamps and timestamps[0] <= cutoff:
                        timestamps.popleft()
                    if not timestamps:
                        del self.requests[key]
                self.last_cleanup = now

            timestamps = self.requests.setdefault(bucket, deque())

            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= limit:
                retry_after = max(
                    1,
                    math.ceil(timestamps[0] + self.window_seconds - now)
                )
            else:
                timestamps.append(now)
                retry_after = None

        if retry_after is not None:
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
                    (b'retry-after', str(retry_after).encode()),
                ],
            })
            await send({
                'type': 'http.response.body',
                'body': body,
            })
            return

        await self.app(scope, receive, send)
