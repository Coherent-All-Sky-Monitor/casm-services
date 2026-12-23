"""Delivery evidence from three saved integrations; GET never contacts a SNAP.

Recent nonzero power alone can be a repeated receiver buffer. Require changing
autos in every subband on both consecutive transitions before showing green.
"""
from __future__ import annotations

import json
import math
import threading
import time

import numpy as np

from ..collectors import rowmap
from ..collectors.vis import DT_S, NCHAN, auto_indices
from ..store import ShardReader
from ..store.shards import ensure_contained
from .local_array import local_rows

MAX_AGE_S = 900
# Largest vis_full shard accepted: 128 inputs x 3072 channels complex64 is 203 MB.
# Only the auto rows are read from it.
MAX_SHARD_BYTES = 256 * 1024**2


class RecentAutos:
    """Load at most three bounded shards once per latest integration."""
    def __init__(self, settings, reader):
        self.settings, self.reader = settings, reader
        self.shards = ShardReader(reader)
        self.lock = threading.Lock()
        self.key, self.result, self.retry_at = None, {}, 0.0

    def read(self, vis):
        if not vis:
            return {}
        key = (vis.get('obs'), vis['ts'], tuple(vis['inputs']))
        with self.lock:
            if key == self.key and (not self.result.get('error') or time.monotonic() < self.retry_at):
                return self.result
            try:
                result = self._load(vis)
            except Exception:
                # An unreadable/expired shard must never retain earlier green.
                result = dict(error='Saved visibility comparison unavailable')
            self.key, self.result = key, result
            self.retry_at = time.monotonic() + 10
            return result

    def _load(self, vis):
        clause, args = rowmap.epoch_sql(self.settings)
        rows = self.reader.query("SELECT id,t0,path,shape,dtype,meta FROM shards "
            "WHERE stream='vis_full' AND t0<=? AND t0>=?" + clause + " ORDER BY t0 DESC LIMIT 3",
            (vis['ts'] + .001, vis['ts'] - 3 * DT_S, *args))
        if len(rows) != 3:
            return dict(error='Need three consecutive visibility integrations')
        rows = list(reversed(rows))
        times = [r['t0'] for r in rows]
        if abs(times[-1] - vis['ts']) > .001 or not np.allclose(np.diff(times), DT_S, rtol=0, atol=.01):
            return dict(error='Visibility integrations have a gap')
        inputs = vis['inputs']
        n = len(inputs)
        if not 1 <= n <= 128 or len(set(inputs)) != n:
            raise ValueError('Invalid visibility inputs')
        values = []
        for row in rows:
            meta = json.loads(row['meta'])
            if meta.get('obs') != vis.get('obs') or meta.get('inputs') != inputs:
                return dict(error='Observation or input selection changed; waiting for three integrations')
            shape, dtype = json.loads(row['shape']), np.dtype(row['dtype'])
            if (shape != [n*(n+1)//2, NCHAN] or dtype.kind != 'c'
                    or math.prod(shape)*dtype.itemsize > MAX_SHARD_BYTES):
                raise ValueError('Invalid visibility shard')
            ensure_contained(row['path'], self.settings.store_root)
            autos = auto_indices(n)
            # Read only the n auto rows of n(n+1)/2; the general reader decodes all.
            arr = local_rows(dict(row), autos)
            if arr is None:
                arr, _ = self.shards.load(row['id'])
                if list(arr.shape) != shape or arr.dtype != dtype:
                    raise ValueError('Visibility shard does not match manifest')
                arr = arr[autos]
            elif arr.dtype != dtype:
                raise ValueError('Visibility shard does not match manifest')
            values.append(np.abs(arr))
        return dict(inputs=inputs, times=times, power=np.stack(values))


def delivery(board, vis, progress, now):
    wired = [i['packet_idx'] for i in board['inputs'] if i['functional'] and i['packet_idx'] is not None]
    ts = vis.get('ts') if vis else None
    recent = ts is not None and -60 <= now-ts <= MAX_AGE_S
    evidence = dict(ts=ts, recent=recent, wired_inputs=len(wired), cached_inputs=0,
                    nonzero_inputs=0, changing_subbands=0, total_subbands=6)

    def result(state, label, detail, reason):
        return dict(state=state, label=label, ts=ts, detail=detail, reason=reason), evidence

    if not vis or not wired:
        return result('unknown', 'Unknown', 'No saved correlator evidence', 'missing')
    indices = [vis['inputs'].index(p) for p in wired if p in vis['inputs']]
    evidence['cached_inputs'] = len(indices)
    if len(indices) != len(wired):
        ts = None
        evidence.update(ts=None, recent=False)
        return result('unknown', 'Unverified', 'Receiver data for this board is not in the visibility cache', 'unmonitored')
    if not recent:
        return result('attention', 'No recent data', 'Latest correlator integration is stale or has an invalid timestamp', 'stale')
    latest = np.abs(vis['vis'][auto_indices(len(vis['inputs']))])[indices]
    evidence['nonzero_inputs'] = int(np.any(np.isfinite(latest) & (latest > 0), axis=1).sum())
    if not evidence['nonzero_inputs']:
        return result('attention', 'No data', 'No nonzero autocorrelation data for this board', 'zero')
    if not progress or progress.get('error'):
        return result('unknown', 'Checking', progress.get('error', 'Need three consecutive integrations'), 'insufficient')
    a = progress['power'][:, indices].reshape(3, len(indices), 6, 512)
    evidence['compared_times'] = progress['times']
    # Every band needs actual finite, positive power and a change. NaN/zero
    # transitions and a changing timestamp are not evidence of delivery.
    valid = np.isfinite(a) & (a > 0)
    changed = np.any((a[1:] != a[:-1]) & valid[1:] & valid[:-1], axis=(1, 3))
    good = np.all(changed, axis=0)
    evidence['changing_subbands'] = int(good.sum())
    evidence['unchanged_subbands'] = np.where(~np.any(changed, axis=0))[0].tolist()
    if not np.any(changed):
        return result('attention', 'No new data', 'Autos are unchanged across three consecutive integrations; nonzero values do not establish streaming', 'frozen')
    if not np.all(good):
        return result('attention', 'Partial / intermittent', f'{int(good.sum())}/6 subbands changed on both integration updates', 'partial')
    return result('ok', 'Receiving', 'Autos changed in all six subbands on two consecutive updates', 'changing')


def transmission(summary, now, interval):
    eth = summary.get('ethernet') or {}
    ts = eth.get('ts')
    result = dict(state='unknown', label='Unknown', ts=ts, detail='No fresh saved TX check', reason='unavailable')
    if not isinstance(ts, (float, int)) or not -60 <= now-ts <= interval*1.5:
        return result
    ctrl, delta = eth.get('ctrl'), eth.get('packet_delta')
    elapsed = eth.get('elapsed_s')
    if (type(ctrl) is not int or not 0 <= ctrl < 1 << 32
            or type(delta) is not int or not 0 <= delta < 1 << 32
            or not isinstance(elapsed, (float, int)) or not math.isfinite(elapsed) or elapsed <= 0):
        return result
    if not ctrl & 2:
        result.update(state='attention', label='TX disabled', detail='Transmission was disabled at the last board check', reason='disabled')
    elif delta == 0:
        result.update(state='attention', label='TX stopped', detail='TX enabled but packet counter did not advance at the last check', reason='stopped')
    else:
        result.update(state='ok', label='Sending', detail='TX packet counter advanced; this alone does not prove receiver acceptance', reason='advancing')
    return result
