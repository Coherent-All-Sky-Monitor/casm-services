"""Bounded, immutable numeric companions to visibility preview images.

Fetched only on hover. Values precede colour clipping and match the displayed
preview reduction/units, including its exact raster-column mapping and gaps.
"""
import gzip
import hashlib
import json
import threading
from collections import OrderedDict

import numpy as np
from fastapi import HTTPException, Response


class HoverStore:
    def __init__(self, max_bytes=256*1024**2):
        self.max_bytes = max_bytes
        self.entries = OrderedDict()
        self.bytes = 0
        self.lock = threading.Lock()

    def put(self, values, stamps, columns):
        values = np.array(values, dtype='<f4', copy=True)
        # Conjugation can flip NaN/zero sign bits without changing a pixel.
        values[~np.isfinite(values)] = np.nan
        values[values == 0] = 0
        meta = json.dumps(dict(version=1, shape=list(values.shape),
                               times=np.asarray(stamps).tolist(), columns=columns.tolist()),
                          allow_nan=False, separators=(',', ':')).encode()
        meta += b' ' * (-len(meta) % 4)
        # One copy of the values (a native-day tile is ~7.7 MB).
        raw = b''.join((len(meta).to_bytes(4, 'little'), meta, memoryview(values).cast('B')))
        key = hashlib.sha256(raw).hexdigest()
        with self.lock:
            if key not in self.entries:
                # Do not compress every antenna's full-day native arrays before
                # displaying the plots. Only hovered arrays need a wire payload.
                self.entries[key] = (raw, False)
                self.bytes += len(raw)
            self.entries.move_to_end(key)
            while self.bytes > self.max_bytes:
                self.bytes -= len(self.entries.popitem(last=False)[1][0])
        return '/api/science/array/hover?id=' + key

    def response(self, key):
        with self.lock:
            item = self.entries.get(key)
            if item is None:
                raise HTTPException(410, 'Hover data expired; refresh this snapshot')
            body, compressed = item
            if not compressed:
                packed = gzip.compress(body, compresslevel=1)
                self.bytes += len(packed)-len(body)
                body = packed
                self.entries[key] = (body, True)
            self.entries.move_to_end(key)
        return Response(body, media_type='application/octet-stream', headers={
            'Content-Encoding': 'gzip', 'Cache-Control': 'private, max-age=86400'})


hover_store = HoverStore()
