"""Bounded process-local raw visibility rows from immutable published shards.

No background reads. An oversized request uses existing hits but does not admit
misses. This prevents full-window scans from cycling an undersized LRU. Entries
expire outside the requested window (same store/stream) or after ten idle minutes.
Stored arrays own their allocation and are read-only. Callers receive a copy.
The byte budget includes conservative entry overhead and in-flight reservations;
the existing request cell limit still bounds assembly/transform allocations.
"""
from collections import OrderedDict
from concurrent.futures import Future
import hashlib
import json
import os
from pathlib import Path
import threading
import time

import numpy as np

from .visibility_metrics import count, stage

ENTRY_OVERHEAD = 1024
VERSION = 1


def manifest_identity(shard):
    """Stable identity for all metadata that can affect a selected product."""
    return hashlib.sha256(json.dumps({name: shard.get(name) for name in
        ('id', 'stream', 'path', 't0', 't1', 'shape', 'dtype', 'meta')},
        sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def shard_identity(shard, namespace):
    """Publication identity, not a content checksum; chunks must stay immutable."""
    path = Path(shard['path']).resolve()
    meta_path = path / 'data' / 'zarr.json'
    if not meta_path.is_file():
        meta_path = path / 'data' / '.zarray'
    stat = meta_path.stat()  # Deleted shards cannot be served from a warm row cache.
    digest = hashlib.sha256(json.dumps(shard.get('meta') or {}, sort_keys=True,
                                      separators=(',', ':')).encode()).hexdigest()
    return (namespace, shard.get('stream'), shard.get('id'), str(path),
            shard['t0'], shard['t1'], digest, tuple(shard.get('shape') or ()),
            str(shard.get('dtype')), stat.st_ino, stat.st_mtime_ns, stat.st_size, VERSION)


def row_cost(shard):
    shape = shard.get('shape') or ()
    if len(shape) not in (2, 3):
        return None  # Unknown shape must not evade byte reservations.
    return (int(shape[0]) if len(shape) == 3 else 1) * int(shape[-1]) * 8 + ENTRY_OVERHEAD


class RowCache:
    def __init__(self, max_bytes, idle_seconds=600):
        self.max_bytes = max(0, int(max_bytes))
        self.idle_seconds = idle_seconds
        self._lock = threading.Lock()
        self._entries = OrderedDict()
        self._flights = {}
        self._bytes = 0
        self._reserved = 0
        self._pruned = {}

    def stats(self):
        with self._lock:
            return dict(bytes=self._bytes, reserved_bytes=self._reserved,
                        entries=len(self._entries), flights=len(self._flights),
                        max_bytes=self.max_bytes)

    def prepare(self, selections, namespace, stream, window_start):
        """Return admission permission for one whole window, before any reads."""
        if not self.max_bytes:
            return False
        now = time.monotonic()
        with self._lock:
            previous_start, previous_time = self._pruned.get((namespace, stream), (None, -float('inf')))
            # Playback chunks share a retention window. Scanning tens of
            # thousands of rows for every chunk serialized otherwise parallel
            # cache hits and repeatedly allocated a large temporary list.
            if previous_start != window_start or now-previous_time >= min(1., self.idle_seconds):
                for key, (_, cost, used) in list(self._entries.items()):
                    source = key[0]
                    if ((source[0] == namespace and source[1] == stream and source[5] < window_start)
                            or now - used > self.idle_seconds):
                        self._entries.pop(key)
                        self._bytes -= cost
                self._pruned[(namespace, stream)] = (window_start, now)
            required = 0
            missing = 0
            for shard, identity, flat in selections:
                cost = row_cost(shard)
                if cost is None:
                    return False
                for row in set(flat):
                    required += cost
                    if (identity, row) not in self._entries:
                        missing += cost
            admit = (required <= self.max_bytes and
                     self._bytes + self._reserved + missing <= self.max_bytes)
        if not admit:
            count('admission_bypass')
        return admit

    def read(self, shard, identity, flat, loader, *, admit):
        rows = list(dict.fromkeys(map(int, flat)))
        found = {}
        while True:
            with self._lock:
                for row in rows:
                    item = self._entries.get((identity, row))
                    if item is not None and row not in found:
                        found[row] = item[0]
                        self._entries[(identity, row)] = (item[0], item[1], time.monotonic())
                        self._entries.move_to_end((identity, row))
                        count('row_hits')
                missing = [row for row in rows if row not in found]
                if not missing:
                    break
                flight = self._flights.get(identity)
                owner = flight is None
                if owner:
                    flight = Future()
                    self._flights[identity] = flight
                    estimate = (row_cost(shard) or self.max_bytes + 1) * len(missing)
                    reservation = estimate if (admit and self._bytes + self._reserved + estimate <= self.max_bytes) else 0
                    self._reserved += reservation
                    reserved_active = True
            if not owner:
                count('coalesced_reads')
                with stage('row_wait'):
                    completed = flight.result()
                found.update({row: value for row, value in completed.items() if row in missing})
                continue
            try:
                count('row_misses', len(missing))
                cube = loader(shard, missing, allow_full_fallback=False)
                if shard_identity(shard, identity[0]) != identity:
                    raise RuntimeError('Visibility shard changed during read; retry the request')
                loaded = {}
                for index, row in enumerate(missing):
                    value = np.array(cube[:, index, :], dtype=np.complex64, copy=True)
                    value.flags.writeable = False
                    loaded[row] = value
                actual = sum(value.nbytes + ENTRY_OVERHEAD for value in loaded.values())
                with self._lock:
                    self._reserved -= reservation
                    reserved_active = False
                    if reservation and actual <= reservation:
                        for row, value in loaded.items():
                            cost = value.nbytes + ENTRY_OVERHEAD
                            self._entries[(identity, row)] = (value, cost, time.monotonic())
                            self._bytes += cost
                    self._flights.pop(identity)
                    flight.set_result(loaded)
                if not found and missing == list(flat):
                    # The cold batch already has the caller's shape/order. It
                    # shares no allocation with the retained per-row copies.
                    return cube
                found.update(loaded)
            except BaseException as exc:
                with self._lock:
                    if reserved_active:
                        self._reserved -= reservation
                    self._flights.pop(identity, None)
                    if not flight.done():
                        flight.set_exception(exc)
                raise
        # np.stack owns a new allocation, including when the requested flat list
        # repeats row zero as a placeholder for an input missing from this shard.
        return np.stack([found[int(row)] for row in flat], axis=1)


class ReadThrough:
    """A RowCache's hits and in-flight reads, never admitting misses: for reads
    whose result is held elsewhere (night templates), so they do not evict rows."""

    def __init__(self, cache):
        self.cache, self.max_bytes = cache, cache.max_bytes

    def prepare(self, selections, namespace, stream, window_start):
        return False

    def read(self, shard, identity, flat, loader, *, admit):
        return self.cache.read(shard, identity, flat, loader, admit=False)

    def stats(self):
        return self.cache.stats()


# One budget per process, not per request/store. Set to 0 before web startup for
# pure read-through rollback. Scientific worker paths with fallback stay uncached.
# 384 MiB admits one 24 h native cross or auto window for 24 wired inputs:
# 630 samples x 24 rows x 25,600 B (row_cost) = 369 MiB, plus the latest
# all-pairs matrix rows (~7 MiB). Both modes at once need ~720 MiB.
ROW_CACHE = RowCache(int(os.environ.get('CASM_MONITOR_VIS_ROW_CACHE_MIB', '384')) * 1024**2)
