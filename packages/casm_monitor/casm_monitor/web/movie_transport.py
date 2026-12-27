"""Lossless float32 transport, compressed in the synchronous route's worker."""
import gzip
import json

import numpy as np
from fastapi import Response

from .compression import accepts

PRIVATE_DAY = 'private, max-age=86400'
# A content-addressed response never changes for its URL.
IMMUTABLE = 'private, max-age=604800, immutable'


def pack(meta, values, shuffle=False):
    values = np.ascontiguousarray(values, dtype='<f4')
    if shuffle:
        meta = dict(meta, byte_shuffle=4)
    header = json.dumps(meta, allow_nan=False, separators=(',', ':')).encode()
    header += b' ' * (-len(header) % 4)
    data = values.view('u1').reshape(-1, 4).T.copy().tobytes() if shuffle else values.tobytes()
    return len(header).to_bytes(4, 'little') + header + data


def accepts_gzip(request):
    return 'range' not in request.headers and accepts(request.headers, 'gzip')


def etag_matches(request, etag):
    """True when If-None-Match names this weak validator or '*'."""
    tags = [t.strip() for t in request.headers.get('if-none-match', '').split(',')]
    return '*' in tags or etag in tags or etag.removeprefix('W/') in tags


def not_modified(etag, cache_control=IMMUTABLE):
    return Response(status_code=304, headers={'Cache-Control': cache_control, 'Vary': 'Accept-Encoding', 'ETag': etag})


def movie_response(body, request, compressed=False, cache_control=PRIVATE_DAY, etag=None):
    headers = {'Cache-Control': cache_control, 'Vary': 'Accept-Encoding'}
    if etag is not None:
        headers['ETag'] = etag
    if compressed or accepts_gzip(request) and len(body) >= 2048:
        if not compressed:
            body = gzip.compress(body, compresslevel=1, mtime=0)
        headers['Content-Encoding'] = 'gzip'
    return Response(body, media_type='application/octet-stream', headers=headers)
