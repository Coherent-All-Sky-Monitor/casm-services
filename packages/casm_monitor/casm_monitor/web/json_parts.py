"""JSON responses assembled from cached, already-compressed fragments.

The decoded body is byte-identical to FastAPI's ``JSONResponse`` for the same
content. Large immutable values (native spectra) are encoded and deflated
once; each request encodes only the small remainder around placeholders and
joins the parts into one standard gzip member.
"""
from __future__ import annotations

import gzip
import json
import secrets
import zlib
from concurrent.futures import ThreadPoolExecutor

from fastapi import Response
from fastapi.encoders import jsonable_encoder

from .movie_transport import accepts_gzip

_NONCE = secrets.token_hex(16)
GZIP_HEADER = b'\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff'  # deflate, no name, mtime 0
FRAGMENT_LEVEL = 6  # paid once per cached fragment; 14% smaller than level 3 on spectra
TEXT_LEVEL = 3      # per-request remainder, as the text middleware


def deflate(data, level, last=False):
    """Raw deflate segment, byte-aligned unless it is the final block."""
    compressor = zlib.compressobj(level, zlib.DEFLATED, -15)
    return compressor.compress(data) + compressor.flush(zlib.Z_FINISH if last else zlib.Z_SYNC_FLUSH)


# zlib releases the GIL: a fragment compresses while the request thread
# encodes the next one. Two threads keep up with JSON encoding.
_DEFLATERS = ThreadPoolExecutor(2, thread_name_prefix='casm-deflate')


class Fragment:
    """One JSON value: its UTF-8 text and a non-final deflate segment of it."""
    __slots__ = ('raw', '_deflated', 'extra')

    def __init__(self, raw, extra=None):
        self.raw = raw
        self._deflated = _DEFLATERS.submit(deflate, raw, FRAGMENT_LEVEL)
        self.extra = extra

    @property
    def deflated(self):
        return self._deflated.result()

    @property
    def nbytes(self):
        """Upper bound without waiting: a deflate segment never exceeds its text by 1%."""
        return 2 * len(self.raw) + 256


def dumps(value):
    """Exactly ``JSONResponse.render`` without the encode step."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=None, separators=(',', ':'))


def placeholder(index):
    return f'casm-fragment-{_NONCE}-{index:06d}'


def body_parts(content, fragments):
    """Ordered ``(raw, deflated or None)`` parts of ``content`` with fragments spliced in.

    ``content`` holds ``placeholder(k)`` strings where ``fragments[k]`` belongs.
    """
    text = dumps(jsonable_encoder(content))
    pieces = text.split(f'"casm-fragment-{_NONCE}-')
    order = [int(piece[:6]) for piece in pieces[1:]]
    if order != list(range(len(fragments))) or any(piece[6:7] != '"' for piece in pieces[1:]):
        raise ValueError('Fragment placeholders out of order')
    parts = [(pieces[0].encode(), None)]
    for fragment, piece in zip(fragments, pieces[1:]):
        parts += [(fragment.raw, fragment.deflated), (piece[7:].encode(), None)]
    return parts


def gzip_member(parts):
    """One gzip member: cached segments as stored, the rest deflated here."""
    crc = size = 0
    segments = [GZIP_HEADER]
    for n, (raw, deflated) in enumerate(parts):
        crc = zlib.crc32(raw, crc)
        size += len(raw)
        last = n == len(parts) - 1
        segments.append(deflated if deflated is not None and not last else deflate(raw, TEXT_LEVEL, last))
    segments += [crc.to_bytes(4, 'little'), (size & 0xffffffff).to_bytes(4, 'little')]
    return b''.join(segments)


def response(request, parts, headers=None):
    headers = dict(headers or {})
    if accepts_gzip(request):
        headers.update({'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'})
        return Response(gzip_member(parts), media_type='application/json', headers=headers)
    return Response(b''.join(raw for raw, _ in parts), media_type='application/json', headers=headers)


def gzip_reply(request, compressed, headers=None):
    """A JSON reply cached as one gzip member; decompressed for clients without gzip."""
    headers = dict(headers or {})
    if accepts_gzip(request):
        headers.update({'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'})
        return Response(compressed, media_type='application/json', headers=headers)
    return Response(gzip.decompress(compressed), media_type='application/json', headers=headers)
