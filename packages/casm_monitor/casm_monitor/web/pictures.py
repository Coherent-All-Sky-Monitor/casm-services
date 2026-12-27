"""Send plots to browsers as lossless WebP: the same pixels in about 40% of the bytes.

Plots are saved as PNG, and scripts, downloads and the review queue keep getting
that file. Only a request made by an ``<img>`` that lists WebP gets the smaller
form; ``Vary: Accept`` and a separate ETag keep the two apart in browser caches.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from starlette.datastructures import Headers, MutableHeaders

log = logging.getLogger(__name__)

CACHE_BYTES = 48 * 1024**2  # about 250 plots
MIN_BYTES = 4096
MAX_SIDE = 16383            # the format's limit
SUFFIX = '-webp'
# Pillow releases the interpreter lock while it encodes (about 0.2 s a plot).
_ENCODERS = ThreadPoolExecutor(4, thread_name_prefix='casm-webp')


def encode(png):
    """The picture as lossless WebP, or None if that is not possible or not smaller."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(png)) as image:
            if max(image.size) > MAX_SIDE or image.mode not in ('L', 'LA', 'P', 'RGB', 'RGBA') or 'icc_profile' in image.info:
                return None
            alpha = 'A' in image.getbands() or 'transparency' in image.info
            pixels = image.convert('RGBA' if alpha else 'RGB')
        if alpha and pixels.getextrema()[3] == (255, 255):
            pixels = pixels.convert('RGB')
        out = io.BytesIO()
        # exact: keep the colour under transparent pixels too.
        pixels.save(out, 'WEBP', lossless=True, quality=50, method=2, exact=True)
    except Exception:
        # An unreadable PNG or a Pillow without WebP: the visitor gets the PNG.
        log.debug('Could not encode a plot as WebP', exc_info=True)
        return None
    return out.getvalue() if out.tell() < len(png) else None


class Pictures:
    """Encoded plots by the SHA-256 of their PNG; simultaneous requests share one encode."""

    def __init__(self, limit=CACHE_BYTES):
        self.limit = limit
        self._jobs = OrderedDict()
        self._sizes = {}
        self._lock = threading.Lock()

    def submit(self, png):
        key = hashlib.sha256(png).digest()
        with self._lock:
            job = self._jobs.get(key)
            if job is not None:
                self._jobs.move_to_end(key)
                return job
            job = self._jobs[key] = _ENCODERS.submit(encode, png)
        job.add_done_callback(lambda done: self._count(key, len(done.result() or b'')))
        return job

    def _count(self, key, size):
        """Record a finished encode and drop the least recently used ones over the limit."""
        with self._lock:
            self._sizes[key] = size
            for old in list(self._jobs):
                if sum(self._sizes.values()) <= self.limit:
                    break
                if old != key and old in self._sizes:
                    del self._jobs[old], self._sizes[old]


PICTURES = Pictures()


def shows_webp(headers):
    """True for an ``<img>`` of a browser with WebP; a download asks for text/html too."""
    accept = headers.get('accept', '').lower()
    return 'image/webp' in accept and 'text/html' not in accept and 'range' not in headers


def tagged(etag):
    return etag[:-1] + SUFFIX + '"' if etag.endswith('"') else etag + SUFFIX


class PictureCompression:
    def __init__(self, app, pictures=PICTURES):
        self.app, self.pictures = app, pictures

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] != 'GET':
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        webp = shows_webp(headers)
        known = headers.get('if-none-match', '')
        if webp and SUFFIX in known:
            # The routes know the PNG's tag only.
            scope = dict(scope, headers=[(k, v.replace(SUFFIX.encode(), b'') if k == b'if-none-match' else v)
                                         for k, v in scope['headers']])
        start, body = None, []

        async def reply(message):
            nonlocal start
            if message['type'] == 'http.response.start':
                headers = MutableHeaders(raw=message['headers'])
                if message['status'] == 304 and webp and SUFFIX in known and 'etag' in headers:
                    headers['etag'] = tagged(headers['etag'])
                if message['status'] == 200 and headers.get('content-type') == 'image/png':
                    headers.add_vary_header('Accept')
                    if webp:
                        start = message
                        return
                return await send(message)
            if start is None:
                return await send(message)
            body.append(message.get('body', b''))
            if message.get('more_body'):
                return
            png = b''.join(body)
            smaller = None
            if len(png) >= MIN_BYTES:
                smaller = await asyncio.wrap_future(self.pictures.submit(png))
            if smaller is not None:
                headers = MutableHeaders(raw=start['headers'])
                headers['content-type'] = 'image/webp'
                headers['content-length'] = str(len(smaller))
                if 'etag' in headers:
                    headers['etag'] = tagged(headers['etag'])
            await send(start)
            await send({'type': 'http.response.body', 'body': smaller if smaller is not None else png})

        await self.app(scope, receive, reply)
