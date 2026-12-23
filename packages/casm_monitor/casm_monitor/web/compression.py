"""Compress text and saved movie arrays without recompressing plots or archives."""
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipResponder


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
        accepted = Headers(scope=scope).get('accept-encoding', '')
        # Honour explicit gzip;q=0. Browsers ordinarily send an unqualified gzip.
        gzip_ok = False
        for token in accepted.lower().split(','):
            name, *params = token.strip().split(';')
            if name == 'gzip':
                try:
                    gzip_ok = all(float(p.strip()[2:]) > 0 for p in params if p.strip().startswith('q='))
                except ValueError:
                    gzip_ok = False
        if gzip_ok:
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
