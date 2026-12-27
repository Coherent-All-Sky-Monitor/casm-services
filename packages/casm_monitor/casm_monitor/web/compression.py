"""Compress text and saved movie arrays without recompressing plots or archives."""
from mimetypes import guess_type
from pathlib import Path

from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipResponder
from starlette.responses import FileResponse


def accepts(headers, coding):
    """Honour explicit ``<coding>;q=0``. Browsers ordinarily send an unqualified name."""
    for token in headers.get('accept-encoding', '').lower().split(','):
        name, *params = token.strip().split(';')
        if name == coding:
            try:
                return all(float(p.strip()[2:]) > 0 for p in params if p.strip().startswith('q='))
            except ValueError:
                return False
    return False


def static_file(request, path, headers):
    """A built page file; the frontend build stores compressed copies beside it
    (``.br``, ``.gz``), smaller than a compression per request can afford."""
    if 'range' not in request.headers:
        for coding, suffix in (('br', '.br'), ('gzip', '.gz')):
            copy = Path(f'{path}{suffix}')
            if accepts(request.headers, coding) and copy.is_file():
                return FileResponse(copy, media_type=guess_type(path)[0],
                                    headers={**headers, 'Content-Encoding': coding, 'Vary': 'Accept-Encoding'})
    return FileResponse(path, headers=headers)


def textual(headers):
    kind = headers.get('content-type', '').split(';')[0]
    return kind in ('application/json', 'application/javascript', 'text/javascript',
                    'text/html', 'text/css', 'image/svg+xml')


class TextResponder(GZipResponder):
    playback = False
    passthrough = False

    async def send_with_compression(self, message):
        if message['type'] == 'http.response.start':
            headers = Headers(raw=message['headers'])
            compressible = textual(headers) or (
                self.playback and headers.get('content-type') == 'application/octet-stream'
            )
            self.passthrough = not compressible or message['status'] in (204, 304)
        if self.passthrough:
            await self.send(message)
        else:
            await super().send_with_compression(message)


class TextCompression:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or 'range' in Headers(scope=scope):
            return await self.app(scope, receive, send)
        playback = scope.get('path') in (
            '/api/science/array/playback-chunk',
            '/api/snap-workspace/spectra-playback-frames')
        if accepts(Headers(scope=scope), 'gzip'):
            responder = TextResponder(self.app, minimum_size=2048, compresslevel=3)
            responder.playback = playback
            return await responder(scope, receive, send)

        async def vary(message):
            if message['type'] == 'http.response.start' and (textual(Headers(raw=message['headers'])) or playback):
                headers = MutableHeaders(raw=message['headers'])
                # Routes that choose their own encoding already name it once.
                if 'accept-encoding' not in [v.strip().lower() for v in headers.get('vary', '').split(',')]:
                    headers.add_vary_header('Accept-Encoding')
            await send(message)
        await self.app(scope, receive, vary)
