"""Cross-origin strip reads through extra loopback tunnels.

A page opened at ``http://127.0.0.1:<port>`` or ``http://localhost:<port>``
(an SSH forward) may download waterfall strips under the other of the two names,
for more connections in the same tunnel, and through further local ports that
forward to the same server over separate SSH connections. Only the routes
in ``PATHS`` take part: a GET with exactly one ``Origin`` header, a loopback
origin, gets ``Access-Control-Allow-Origin`` set to that origin, and every
reply of those routes gets ``Vary: Origin`` (added to any existing ``Vary``).
Hover strips (``encoding=hover``) are read from the page's own origin only and
get no CORS header. No credentials are allowed and no preflight is answered:
the page sends simple GETs only. A reply Starlette builds for an unhandled
exception bypasses this middleware, so the page cannot read its status.
"""
from __future__ import annotations

import re
import secrets
from urllib.parse import parse_qs

from starlette.datastructures import Headers, MutableHeaders

# Random per process: a page uses an extra port only when that port reports
# the same id as the page's own origin.
INSTANCE_ID = secrets.token_hex(16)
IDENTITY_PATH = '/api/instance'
PATHS = frozenset({IDENTITY_PATH, '/api/science/array/strip', '/api/science/array/strip-group'})
LOOPBACK_ORIGIN = re.compile(r'http://(?:127\.0\.0\.1|localhost):[0-9]{1,5}')


class LoopbackCors:
    """ASGI middleware: the CORS rule above, for ``PATHS`` only."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope.get('path') not in PATHS:
            return await self.app(scope, receive, send)
        origins = Headers(scope=scope).getlist('origin')
        allow = (scope.get('method') == 'GET' and len(origins) == 1 and LOOPBACK_ORIGIN.fullmatch(origins[0]) is not None
                 and 'hover' not in parse_qs(scope.get('query_string', b'').decode('latin-1')).get('encoding', []))
        origin = origins[0] if allow else ''

        async def headers(message):
            if message['type'] == 'http.response.start':
                h = MutableHeaders(scope=message)
                h.add_vary_header('Origin')
                if allow:
                    h['Access-Control-Allow-Origin'] = origin
            await send(message)
        await self.app(scope, receive, headers)
