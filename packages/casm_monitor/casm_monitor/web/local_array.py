"""Small synchronous reads of the monitor writer's local Zarr v3 arrays.

The fast path accepts only a regular 2-D grid, default slash chunk keys and
little-endian bytes followed by Zstd. Everything else uses the Zarr reader.
This never reads telescope recordings or writes/reformats stored shards.
"""
import json
import os
from pathlib import Path

import numpy as np
from numcodecs import Zstd


def read_file(path):
    """Whole file through raw descriptor reads; cheaper per call than Path.read_bytes."""
    fd = os.open(path, os.O_RDONLY)
    try:
        parts = []
        while block := os.read(fd, 1 << 20):
            parts.append(block)
    finally:
        os.close(fd)
    return parts[0] if len(parts) == 1 else b''.join(parts)


def local_rows(shard, rows=None):
    """Return selected rows, or None when the metadata needs the general reader.

    Missing chunks have their declared Zarr fill value. Corrupt chunks raise;
    they are never converted into invented zeros or silently ignored.
    """
    root = Path(shard['path']) / 'data'
    try:
        meta = json.loads((root / 'zarr.json').read_bytes())
    except FileNotFoundError:
        return None
    shape = meta.get('shape', [])
    codecs = meta.get('codecs', [])
    allowed = {'shape','data_type','chunk_grid','chunk_key_encoding','fill_value',
               'codecs','attributes','zarr_format','node_type','storage_transformers','dimension_names'}
    if (set(meta)-allowed or meta.get('zarr_format') != 3 or meta.get('node_type') != 'array'
            or meta.get('storage_transformers') or len(shape) != 2
            or any(type(n) is not int or n < 1 for n in shape)
            or meta.get('chunk_key_encoding') != {'name':'default','configuration':{'separator':'/'}}
            or len(codecs) != 2 or codecs[0] != {'name':'bytes','configuration':{'endian':'little'}}
            or codecs[1].get('name') != 'zstd'
            or set(codecs[1].get('configuration', {})) - {'level','checksum'}
            or meta.get('data_type') not in ('complex64','complex128','float32','float64','int32','int64','uint32','uint64')):
        return None
    dtype = np.dtype(meta['data_type']).newbyteorder('<')
    expected_shape = shard.get('shape')
    if isinstance(expected_shape, str):
        expected_shape = json.loads(expected_shape)
    if list(expected_shape or []) != shape or np.dtype(shard['dtype']) != dtype:
        raise ValueError('Published array shape/dtype differs from Zarr metadata')
    grid = meta.get('chunk_grid', {})
    chunks = grid.get('configuration', {}).get('chunk_shape')
    if grid.get('name') != 'regular' or chunks not in ([1, shape[1]], shape):
        return None
    selected = list(range(shape[0])) if rows is None else list(map(int, rows))
    if any(i < 0 or i >= shape[0] for i in selected):
        raise IndexError('Array row outside saved shape')
    value = meta.get('fill_value')
    if dtype.kind == 'c':
        value = complex(*map(float, value))
    else:
        value = float(value) if dtype.kind == 'f' else int(value)
    out = np.full((len(selected), shape[1]), value, dtype=dtype)
    codec = Zstd()
    prefix = os.path.join(root, 'c', '')

    def read(index):
        try:
            encoded = read_file(f'{prefix}{index}/0')
        except FileNotFoundError:
            return None
        decoded = codec.decode(encoded)
        if len(decoded) != chunks[0]*chunks[1]*dtype.itemsize:
            raise ValueError('Invalid decoded Zarr chunk length')
        return np.frombuffer(decoded, dtype=dtype).reshape(chunks)

    if chunks == shape:
        array = read(0)
        if array is not None:
            out[:] = array[selected]
    else:
        for k, index in enumerate(selected):
            array = read(index)
            if array is not None:
                out[k] = array[0]
    return out
