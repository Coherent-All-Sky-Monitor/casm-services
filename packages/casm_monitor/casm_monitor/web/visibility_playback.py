"""Read-only, pinned visibility movies. Numeric chunks, never per-frame PNGs.

Reuse VisStore/casm_io baseline mapping and the existing Sun transform. Only
published native/averaged cache shards are read; there is no acquisition, native-file fallback or disk cache.

Chunks are content addressed. A chunk holds the saved integrations of one
bucket on an absolute grid of 32 integrations. Its URL carries every parameter
needed to rebuild it plus a validator of the source shards, so any server
process, including one restarted after the manifest was made, serves it
without session state, and an unchanged chunk keeps its URL across reopening,
a later end time and a longer or shorter period.
"""
from __future__ import annotations

import asyncio
import gzip
import logging
import hashlib
import json
import math
import os
import re
import threading
import time
import warnings
import zlib
from bisect import bisect_right
from pathlib import Path
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, replace
from functools import partial
from urllib.parse import urlencode

import numpy as np
from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from .movie_transport import IMMUTABLE, accepts_gzip, etag_matches, movie_response, not_modified, pack
from .visibility_cache import ReadThrough, RowCache, manifest_identity

from .. import vis_ops
from ..collectors.vis import DT_S, STREAM_AVG8, STREAM_FULL
from ..store.shards import ensure_contained
from . import delay_model as delay_models, night_mean
from .science_array import beamforming_membership, preview_values
from .vis import VisStore, freq_axis, _shard_meta_times

# Manifest, chunk header and validator version. Bump it whenever the values or
# bytes behind an unchanged URL would change: the Sun ephemeris or fringe-stop
# sign, pair conjugation, the preview reduction, the grid, the validator
# inputs, or the wire layout and header fields. Clients sending another
# version are told to reload.
FORMAT = 2
CHUNK_SIZE = 32
GRID_S = CHUNK_SIZE * DT_S  # absolute bucket width, seconds
CHUNK_PATH = '/api/science/array/playback-chunk'
CACHE_BYTES = 256 * 1024**2
MANIFEST_BYTES = 128 * 1024**2  # cap on retained manifest descriptions
MAX_TIMES = 5500  # seven playback days plus one day of preceding context
MAX_CHUNK_TIMES = 48  # a bucket holds 32 or 33 on the grid; re-syncs can add one
MAX_CHUNK_ROWS = 64  # shards overlapping one bucket: 33 native or 6 averaged
MAX_PAIR_CHANNELS = 78 * 3072  # per integration: every native pair of a 12-input board, a 32-input matrix averaged
MAX_INPUTS = 32  # inputs per manifest and chunk
EDGE_MARGIN_S = 1800.  # skip data that retention deletes within this time
HOLD_ROWS_S = 60.  # boards of one History window share the shard list and axes read within this time
AXES_MEMO = 256  # chunk positions whose validated shard axes are held, keyed by the shards' identities
READY_HEARTBEAT_S = 5.  # whitespace interval while fixed scales are prepared
ENCODE_SLOTS = 2  # concurrent pack+gzip runs; each holds 3-4 times its cube outside the budget
EXPIRED = 'Playback session expired; reopen history'
OUTDATED = 'This page is out of date. Reload the browser page to open history.'
CHANGED = 'Saved integrations for this chunk changed; reopen history'
GONE = 'Saved integrations for this chunk are no longer retained; reopen history'
NIGHT_GONE = 'Saved integrations of the night template window are no longer retained; reload'
MAX_NIGHT_ROWS = 128  # shards of one template window: 3 h is 79 native shards
STREAMS = {'full': STREAM_FULL, 'avg8': STREAM_AVG8}


def manifest_cost(public):
    """Conservative retained bytes of one manifest entry.

    Measured deep sizes: about 100 B per time (stamp plus LST label), 32 B per
    frequency value, about 2.5 KiB of fixed scales per pair, 1.1 KiB per chunk
    (address row plus spec) and 0.3 MiB of fixed overhead including palettes.
    """
    return (64*1024 + 128*len(public['times']) + 64*(len(public['freq_mhz']) + len(public['preview_freq_mhz']))
            + 3072*len(public['pairs']) + 1536*len(public['chunks']))


def bucket_of(t):
    return math.floor(t / GRID_S)


def chunk_pairs(inputs, mode, reference_input):
    """Pair order of a movie: upper triangle in input order, autos, or (input, reference)."""
    if mode == 'matrix':
        return [(i, j) for k, i in enumerate(inputs) for j in inputs[k:]]
    return [(i, i if mode == 'auto' else reference_input) for i in inputs]


@dataclass(frozen=True)
class ChunkSpec:
    """Everything that determines one chunk's values, plus its validator ``v``."""
    resolution: str
    bucket: int
    t0: float  # first and last included integration stamps, inclusive
    t1: float
    inputs: tuple
    mode: str
    reference_input: int | None  # cross only
    reference: str
    fmin: float
    fmax: float
    v: str = ''
    night: tuple | None = None  # (start, end) of a night template window, Unix s; crosses only
    estimator: str | None = None  # night template statistic (night_mean.ESTIMATORS), with ``night`` only
    delay: str | None = None  # delay model subtracted (delay_model.MODELS); fringe-stopped crosses only
    fit: tuple | None = None  # (start, end) of the delay model fit window, Unix s, with ``delay`` only
    fit_digest: str | None = None  # identity of the fit window's shards, with ``delay`` only
    step: int = 1  # every step-th saved integration from t0 on; t1 is the last one taken

    @property
    def stream(self):
        return STREAMS[self.resolution]

    @property
    def pairs(self):
        return chunk_pairs(self.inputs, self.mode, self.reference_input)

    @property
    def params(self):
        # The night window, delay model, their identities and the step are appended only when set, so other chunks keep their validators.
        base = (self.resolution, self.bucket, self.t0, self.t1, list(self.inputs), self.mode,
                self.reference_input, self.reference, self.fmin, self.fmax)
        return (base + ((list(self.night), self.estimator) if self.night else ())
                + (('delay', self.delay, list(self.fit), self.fit_digest) if self.delay else ())
                + (('step', self.step) if self.step > 1 else ()))

    @property
    def key(self):
        return (self.resolution, self.bucket, self.t0, self.t1, self.inputs, self.mode,
                self.reference_input, self.reference, self.fmin, self.fmax, self.v, self.night, self.estimator,
                self.delay, self.fit, self.fit_digest, self.step)

    def query(self):
        """Canonical order and shortest round-trip floats: equal content, equal URL."""
        items = [('bucket', self.bucket), ('t0', repr(self.t0)), ('t1', repr(self.t1)),
                 ('resolution', self.resolution), ('inputs', ','.join(map(str, self.inputs))), ('mode', self.mode)]
        if self.reference_input is not None:
            items.append(('reference_input', self.reference_input))
        items += [('reference', self.reference), ('fmin', repr(self.fmin)), ('fmax', repr(self.fmax))]
        if self.night:
            items += [('night', night_mean.window_query(self.night)), ('night_estimator', self.estimator)]
        if self.delay:
            items += [('delay_model', self.delay), ('delay_window', night_mean.window_query(self.fit)),
                      ('delay_digest', self.fit_digest)]
        if self.step > 1:
            items.append(('step', self.step))
        items.append(('v', self.v))
        return urlencode(items, safe=',')


def parse_chunk(*, bucket, t0, t1, inputs, mode, reference_input, reference, resolution, fmin, fmax, v, night=None,
                night_estimator=None, delay_model=None, delay_window=None, delay_digest=None, step=1):
    """Validate a user-supplied chunk address with the manifest's bounds.
    ``night`` (``start,end``) with ``night_estimator`` (``mean`` or ``median``)
    asks for the night template subtracted (native crosses only). ``delay_model``
    (``linear`` or ``phasor``) with its fit window and the window's shard digest
    asks for the delay model subtracted (fringe-stopped native crosses only).
    ``step`` takes every step-th saved integration (native only)."""
    try:
        ids = tuple(int(s) for s in inputs.split(',')) if 0 < len(inputs) <= 160 else ()
    except ValueError:
        ids = ()
    if (resolution not in STREAMS or mode not in ('auto', 'cross', 'matrix') or reference not in vis_ops.FRINGE_REFERENCES
            or not 1 <= len(ids) <= 32 or len(set(ids)) != len(ids) or any(not 0 <= i < 256 for i in ids)
            or mode == 'cross' and (reference_input is None or not 0 <= reference_input < 256)
            or not np.isfinite([t0, t1, fmin, fmax]).all() or not 0 < fmin < fmax < 1000
            or not t0 <= t1 or bucket_of(t0) != bucket or bucket_of(t1) != bucket
            or not 1 <= step <= CHUNK_SIZE or step > 1 and resolution != 'full'
            or not re.fullmatch(r'[0-9a-f]{24}', v or '')):
        raise HTTPException(400, 'Invalid playback chunk address')
    window = estimator = None
    if night is not None or night_estimator is not None:
        if mode != 'cross' or resolution != 'full':
            raise HTTPException(400, 'The night template applies to native cross-correlations only')
        if night is None or night_estimator is None:
            raise HTTPException(400, 'Invalid playback chunk address')
        window, estimator = night_mean.parse_window(night), night_mean.parse_estimator(night_estimator)
    model = fit = digest = None
    if delay_model == 'off':
        delay_model = None  # as absent
    if delay_model is not None or delay_window is not None or delay_digest is not None:
        if mode != 'cross' or resolution != 'full':
            raise HTTPException(400, 'The delay model applies to native cross-correlations only')
        if reference == 'raw':
            raise HTTPException(400, delay_models.NEEDS_SOURCE)
        if delay_model is None or delay_window is None or delay_digest is None:
            raise HTTPException(400, 'Invalid playback chunk address')
        model, fit = delay_models.parse_model(delay_model), delay_models.parse_window(delay_window)
        digest = delay_models.parse_digest(delay_digest)
    return ChunkSpec(resolution, int(bucket), float(t0), float(t1), ids, mode,
                     int(reference_input) if mode == 'cross' else None, reference, float(fmin), float(fmax), v, window,
                     estimator, model, fit, digest, step)


def overlapping(rows, t0, t1):
    """The rows a shard query for [t0, t1] returns, in the same order."""
    return [r for r in rows if r['t1'] >= t0 and r['t0'] <= t1]


def chunk_validator(spec, rows, positions, identities=None, night_ids=None, fit_ids=None):
    """Hash of parameters, Sun geometry and every source shard's identity
    (``identities``: the rows' manifest_identity, if already known). With a
    night window, also the identities of its shards (``night_ids``) and the
    template statistic, so a changed template changes the address; with a delay
    model, the identities of its fit window's shards (``fit_ids``)."""
    ids = identities if identities is not None else [manifest_identity(r) for r in rows]
    parts = [FORMAT, spec.params, positions, ids]
    if spec.night:
        parts += [night_ids, spec.estimator]
    if spec.delay:
        parts += [fit_ids]
    return hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()[:24]


def retained_boundary(settings, stream):
    """First grid boundary after data that retention deletes within EDGE_MARGIN_S (PlaybackStore.retained_start)."""
    ttl = settings.shard_ttl_s(stream)
    if not ttl:
        return -math.inf
    return (math.floor((time.time() - ttl + EDGE_MARGIN_S) / GRID_S) + 1) * GRID_S


def fringe_positions(spec, positions):
    """Positions that change fringe-stopped values; raw values use none."""
    if spec.reference == 'raw':
        return None
    used = sorted({i for pair in spec.pairs for i in pair})
    return [[i, *map(float, positions[i])] for i in used]


def row_axes(rows, resolution, store_root, t0, t1):
    """Validate shard axes; return (nchan, top, bandwidth, sorted stamps in [t0, t1])."""
    axes, times = set(), []
    for row in rows:
        meta, shape = row.get('meta') or {}, row['shape']
        ts = np.asarray(_shard_meta_times(row), dtype=float)
        shape = [1, *shape] if len(shape)==2 else shape
        ids = meta.get('inputs', [])
        if (len(shape) != 3 or len(ts) != shape[0] or not len(ts) or not np.isfinite(ts).all()
                or np.any(np.diff(ts) <= 0) or not ids or len(set(ids)) != len(ids)
                or shape[1] != len(ids)*(len(ids)+1)//2 or not 2 <= shape[2] <= (3072 if resolution == "full" else 384)
                or meta.get('nchan') != shape[2] or ts[0] != row['t0'] or ts[-1] != row['t1']):
            raise HTTPException(409, 'Invalid saved visibility axes; no timestamps will be synthesized')
        ensure_contained(row['path'], store_root)
        axes.add((shape[2], meta.get('freq_top_mhz'), meta.get('chan_bw_mhz')))
        times.extend(float(t) for t in ts if t0 <= t <= t1)
    if len(axes) != 1:
        raise HTTPException(409, 'Frequency axes changed; choose a shorter interval')
    nchan, top, bw = next(iter(axes))
    if top is None or bw is None or not np.isfinite([top, bw]).all() or bw <= 0:
        raise HTTPException(409, 'Saved frequency axis is unavailable')
    times = np.sort(times)
    if np.any(np.diff(times) <= 0):
        raise HTTPException(409, 'Duplicate saved integration timestamps')
    return nchan, top, bw, times


class PreparationCancelled(Exception):
    """A disconnected reader no longer needs fixed plot scales."""


def check_cancelled(event):
    if event is not None and event.is_set():
        raise PreparationCancelled()


def sidereal_times(stamps):
    from astropy import units as u
    from astropy.time import Time
    from astropy.utils import iers
    from casm_io.constants import OVRO_LON_DEG
    try:
        with warnings.catch_warnings(), iers.conf.set_temp('auto_download', False), iers.conf.set_temp('auto_max_age', None):
            warnings.simplefilter('ignore', iers.IERSWarning)
            return Time(stamps, format='unix').sidereal_time('mean', longitude=OVRO_LON_DEG*u.deg).to_string(unit=u.hour, sep=':', precision=0, pad=True).tolist()
    except Exception:
        return [None] * len(stamps)


def movie_gzip(body):
    return gzip.compress(body, compresslevel=1, mtime=0)


def encode_chunk(meta, values, shuffle=False):
    return pack(meta, values, shuffle)


class PlaybackStore:
    def __init__(self, settings, reader):
        self.settings, self.reader = settings, reader
        self.manifests = OrderedDict()
        self.views = OrderedDict()
        self.chunks = OrderedDict()
        self.cube_flights = {}
        self.wire_flights = {}
        self.view_flights = {}
        self.encode_slots = threading.BoundedSemaphore(ENCODE_SLOTS)
        self.cache_bytes = 0
        # This is a combined retention budget, not additive allowances:
        # chunks 1/2, rows 1/4 (max 2 GiB), manifests 1/16 (max 128 MiB) and
        # compressed replies the rest of a quarter (max 512 MiB). At 4 GiB:
        # 2048 + 1024 + 128 + 512 = 3712 MiB.
        self.budget_bytes = max(4, min(8*1024**3, int(os.environ.get('CASM_MONITOR_PLAYBACK_CACHE_BYTES', CACHE_BYTES))))
        self.cache_limit = self.budget_bytes // 2
        # Two workers were fastest in the 1/2/4/8/16 comparison; more add RSS.
        default_workers = str(min(2, os.cpu_count() or 1))
        self.workers = max(1, min(8, int(os.environ.get('CASM_MONITOR_PLAYBACK_WORKERS', default_workers))))
        self.cache_lock = threading.Lock()
        self.meta_lock = threading.Lock()
        self.manifest_limit = min(self.budget_bytes//16, MANIFEST_BYTES)
        self.manifest_bytes = 0
        # Shared immutable rows survive different periods, inputs and manifest IDs.
        self.rows = RowCache(min(self.budget_bytes//4, 2*1024**3), idle_seconds=7200)
        self.encoded = OrderedDict()
        self.encoded_bytes = 0
        self.encoded_limit = min(self.budget_bytes//4 - self.manifest_limit, 512*1024**2)
        self.geometries = OrderedDict()
        self.axes = OrderedDict()  # (stream, t0, t1, shard identities): row_axes of one chunk position
        self.listed = OrderedDict()  # (stream, t0, t1): (monotonic time, shard_state, shards, row_axes) of a movie's span
        self.wired = OrderedDict()  # dated layout file version: wired positions by packet ID
        self.available = {}
        self.chunk_path = CHUNK_PATH
        self.stop_event = threading.Event()
        self.warmer = None
        self.prepare_snaps = None
        # Serialize cold manifests; each uses a bounded pool of chunk readers.
        self.lock = threading.RLock()

    def start(self):
        if self.warmer is not None:
            return
        self.stop_event.clear()
        self.warmer = threading.Thread(target=self._warm_loop, name='history-cache', daemon=True)
        self.warmer.start()

    def stop(self):
        self.stop_event.set()
        if self.warmer is not None:
            self.warmer.join(timeout=15)
            self.warmer = None

    def _warm_loop(self):
        from .science import geometry, select_layout
        log = logging.getLogger('uvicorn.error')
        previous = None
        previous_snap = None
        while not self.stop_event.is_set():
            try:
                try:
                    if self.prepare_snaps is not None:
                        from datetime import datetime, timezone
                        snap_end = self.reader.query("SELECT MAX(t1) AS end FROM shards WHERE stream='snap_read'")[0]['end']
                        snap_key = (snap_end, datetime.now(timezone.utc).date())
                        if snap_key != previous_snap:
                            self.prepare_snaps()
                            previous_snap = snap_key
                            log.info('Prepared recent SNAP history cache through %s', snap_end)
                except Exception as exc:
                    log.info('SNAP history preparation unavailable: %s', exc)
                available = self.availability(STREAM_FULL)
                end = available['end']
                from .science import rolling_start
                start = rolling_start(end - 2*86400, end)
                layout = select_layout(start, end)
                antennas, _ = geometry(layout['path'])
                from .science import placed
                wired = placed(antennas)
                members = beamforming_membership(self.settings, self.reader, antennas)['inputs']
                # Above the manifest's input limit the page asks one manifest
                # per board, the first board on screen first: warm that one.
                sets = [wired if len(wired) <= MAX_INPUTS else first_board(antennas, wired)]
                selected = [i for i in wired if i in members]
                if selected and selected != wired:
                    sets.append(selected)
                signature = (end, tuple(tuple(ids) for ids in sets), str(layout))
                if signature != previous:
                    # Fill the common recent auto movies before a browser asks.
                    for ids in sets:
                        for days in (2, 1):
                            if self.stop_event.is_set():
                                return
                            m = self.manifest(inputs=ids, mode='auto', resolution='full',
                                              include_context=False, span_days=days, end=end)
                            specs = self.manifests[m['id']]['specs'] if m['id'] in self.manifests else []
                            with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix='history-wire') as pool:
                                list(pool.map(lambda spec: None if self.stop_event.is_set() else self.wire(spec, 'power', True), specs))
                    previous = signature
                    log.info('Prepared recent history cache through %.3f', end)
            except Exception as exc:
                log.info('History preparation unavailable: %s', exc)
            self.stop_event.wait(2)

    def availability(self, stream=STREAM_AVG8):
        from ..collectors import rowmap
        clause, args = rowmap.epoch_sql(self.settings)
        row = self.reader.query('SELECT MIN(t0) AS start, MAX(t1) AS end FROM shards WHERE stream=?' + clause,
                                (stream, *args))[0]
        if row['end'] is None:
            raise HTTPException(404, 'No saved visibility history available')
        value = dict(start=float(row['start']), end=float(row['end']), integration_s=DT_S)
        self.available[stream] = (time.monotonic(), value)
        return value

    def row_window(self, stream):
        """Row-cache retention boundary, shared by all chunks for ten seconds.

        A boundary that changed per chunk would prune the row cache per read.
        """
        cached = self.available.get(stream)
        value = cached[1] if cached and time.monotonic() - cached[0] < 10 else self.availability(stream)
        return max(0, value['end'] - 3*86400 - 3600)

    def retained_start(self, stream):
        """First grid boundary after data that retention deletes within EDGE_MARGIN_S.

        A pinned movie then keeps its oldest shards for at least that long.
        Grid alignment keeps the boundary, and so the movie, stable for 73 min.
        """
        return retained_boundary(self.settings, stream)

    def choose_night(self, inputs, end, explicit=None, estimator=night_mean.DEFAULT_ESTIMATOR):
        """Night template window for ``inputs`` ending by ``end`` (night_mean.choose)."""
        from .science_array import refuse_before_index, template_start
        available = self.availability(STREAM_FULL)
        start = template_start(self.settings, available['start'], self.retained_start(STREAM_FULL), end)
        refuse_before_index(self.settings, explicit, end)
        return night_mean.choose(VisStore(self.settings, self.reader).shards, STREAM_FULL, inputs,
                                 min(end, available['end']), start, explicit, estimator)

    def choose_fit(self, source, end, model, inputs=()):
        """Delay model fit window around a ``source`` transit, ending by ``end`` (delay_model.choose)."""
        from .science_array import template_start
        available = self.availability(STREAM_FULL)
        start = template_start(self.settings, available['start'], self.retained_start(STREAM_FULL), end)
        return delay_models.choose(VisStore(self.settings, self.reader).shards, STREAM_FULL, source,
                                   min(end, available['end']), start, model, inputs)

    def dated_geometry(self, t0, t1):
        """Dated layout and its inputs, parsed once per layout file version."""
        from .science import geometry, select_layout
        layout = select_layout(t0, t1)
        try:
            stat = os.stat(layout['path'])
            key = (layout['path'], stat.st_mtime_ns, stat.st_size)
        except (OSError, TypeError, KeyError):
            key = None
        with self.meta_lock:
            antennas = self.geometries.get(key) if key else None
        if antennas is None:
            antennas, _ = geometry(layout['path'])
            if key:
                with self.meta_lock:
                    self.geometries[key] = antennas
                    while len(self.geometries) > 8:
                        self.geometries.popitem(last=False)
        return layout, [dict(a) for a in antennas]

    def remember(self, identity, entry):
        """Insert under meta_lock; evict least recently used past the byte bound."""
        old = self.manifests.pop(identity, None)
        self.manifest_bytes -= old['cost'] if old is not None else 0
        self.manifests[identity] = entry
        self.manifest_bytes += entry['cost']
        while self.manifest_bytes > self.manifest_limit and len(self.manifests) > 1:
            evicted, item = self.manifests.popitem(last=False)
            self.manifest_bytes -= item['cost']
            for key in [k for k in self.views if k[0] == evicted]:
                self.views.pop(key)

    def forget(self, identity):
        """Drop a manifest whose chunk table no longer matches its source, with its views."""
        with self.meta_lock:
            old = self.manifests.pop(identity, None)
            self.manifest_bytes -= old['cost'] if old is not None else 0
            for key in [k for k in self.views if k[0] == identity]:
                self.views.pop(key)

    def manifest(self, *, inputs, mode='auto', reference_input=8, reference='raw',
                 span_days=1, window_hours=24., end=None, fmin=390.625, fmax=484.375, resolution="avg8", include_context=True, reuse_id=None,
                 defer_limits=False, buffer_bytes=None, encoding='complex', hold=False):
        """``hold``: the shard list and axes may be those read for another board just before (span_rows)."""
        if (resolution not in ('avg8','full') or mode not in ('auto', 'cross', 'matrix') or reference not in vis_ops.FRINGE_REFERENCES
                or span_days not in (1, 2, 3, 4, 7) or not np.isfinite([window_hours, fmin, fmax]).all()
                or not .1 <= window_hours <= 24 or not 0 < fmin < fmax < 1000
                or not 1 <= len(inputs) <= 32 or len(set(inputs)) != len(inputs)
                or any(not isinstance(i, int) or not 0 <= i < 256 for i in inputs)
                or end is not None and not math.isfinite(end)):
            raise HTTPException(400, 'Choose 1–32 distinct wired inputs, 1/2/3/4/7 days, a 0.1–24 h window and increasing MHz bounds')
        if buffer_bytes is not None and (not 1 <= buffer_bytes <= 2*1024**3 or encoding not in ('power', 'complex')):
            raise HTTPException(400, 'Invalid browser buffer budget or encoding')
        from ..collectors import rowmap
        if end is not None and rowmap.ARRAY.get('index') is not None and end <= rowmap.ARRAY['index']:
            raise HTTPException(409, rowmap.ARRAY['refusal'])  # an explicit end at or before the origin
        if reuse_id and end is not None:
            try:
                view = self.subset_view(reuse_id, inputs=inputs, mode=mode, reference_input=reference_input,
                                        reference=reference, span_days=span_days, window_hours=window_hours,
                                        end=end, fmin=fmin, fmax=fmax, resolution=resolution,
                                        include_context=include_context)
            except HTTPException as exc:
                if exc.status_code not in (409, 410):
                    raise
                # The hinted parent's chunk table is stale: describe the data afresh.
                self.forget(reuse_id)
                view = None
            if view is not None:
                return view
        stream = STREAMS[resolution]
        available = self.availability(stream)
        end = min(available['end'], end) if end is not None else available['end']
        start = end-span_days*86400
        context = start-window_hours*3600 if include_context else start
        # History stops at the newest layout change before ``end``: earlier
        # integrations of the same packet ids are other inputs.
        from .science import rebuilt_fields, rolling_note, rolling_start
        asked = context
        boundary = rolling_start(context, end)
        clipped = boundary > context
        # Longer spans than retention show the retained part only; the oldest
        # shards being deleted soon are left out so later reads cannot expire.
        retained = max(self.retained_start(stream), available['start'])
        context = max(context, retained, boundary)
        if context > end:
            raise HTTPException(404, 'No saved integrations in the playback period')
        layout, antennas = self.dated_geometry(context, end)
        antennas.sort(key=lambda a: (-a['position_enu_m'][1], a['position_enu_m'][0]) if a['position_enu_m'] else (math.inf, math.inf))
        from .science import UNKNOWN_POSITIONS, placed
        wired = set(placed(antennas))
        if not set(inputs) <= wired or mode == 'cross' and reference_input not in wired:
            raise HTTPException(400, 'Selected inputs and reference must be wired in the dated layout')
        if reference != 'raw' and any(a['position_enu_m'] is None for a in antennas if a['packet_idx'] in wired):
            raise HTTPException(409, UNKNOWN_POSITIONS)
        membership = beamforming_membership(self.settings, self.reader, antennas)
        antennas = [dict(a, beamforming=a['packet_idx'] in membership['inputs'] if membership['status']=='complete' else None) for a in antennas]
        selected = [a['packet_idx'] for a in antennas if a['packet_idx'] in inputs]
        pairs = chunk_pairs(selected, mode, reference_input)
        # Whole buckets: the first chunk starts on the grid, not at the context
        # start, so its URL is shared with longer periods and later end times.
        # It never crosses the layout epoch or the retention boundary.
        epoch = datetime_epoch(layout)
        lo = max(bucket_of(context)*GRID_S, retained, epoch)
        rows, (nchan, top, bw, times) = self.span_rows(stream, lo, end, resolution, hold)
        if len(times) > MAX_TIMES or len(rows) > MAX_TIMES:
            raise HTTPException(400, 'Saved sequence exceeds the playback read budget')
        if not len(times) or times[-1] < start:
            raise HTTPException(404, 'No saved integrations in the playback period')
        freq = freq_axis(rows[0]['meta'], nchan)
        freq = freq[(freq >= fmin) & (freq <= fmax)]
        if len(freq) < 2:
            raise HTTPException(400, 'Select at least two cached frequency channels')
        first_frame = int(np.searchsorted(times, start))
        data_first = int(np.searchsorted(times, context))
        note = rolling_note(asked, boundary, end, first=float(times[min(data_first, len(times) - 1)]))
        positions = {a['packet_idx']: a['position_enu_m'] for a in antennas if a['position_enu_m'] is not None}
        chunks, specs = [], []
        buckets = np.floor(times / GRID_S).astype(np.int64)
        firsts = np.flatnonzero(np.r_[True, buckets[1:] != buckets[:-1]])
        for first, count in zip(firsts.tolist(), np.diff(np.r_[firsts, len(times)]).tolist()):
            if count > MAX_CHUNK_TIMES:
                raise HTTPException(409, 'Saved integrations are denser than the playback grid allows')
            spec = ChunkSpec(resolution, int(buckets[first]), float(times[first]), float(times[first+count-1]),
                             tuple(selected), mode, reference_input if mode == 'cross' else None, reference,
                             float(fmin), float(fmax))
            source = overlapping(rows, spec.t0, spec.t1)
            if len(source) > MAX_CHUNK_ROWS:
                raise HTTPException(409, 'Too many saved shards in one playback chunk')
            spec = replace(spec, v=chunk_validator(spec, source, fringe_positions(spec, positions)))
            specs.append(spec)
            chunks.append(dict(first=first, count=count, url=f'{self.chunk_path}?{spec.query()}', v=spec.v))
        # Reject oversized selections before reading any native arrays or scales.
        begin = chunks[bisect_right(firsts.tolist(), data_first if include_context else first_frame) - 1]['first']
        if buffer_bytes is not None:
            channels = len(freq) * (1 if encoding == 'power' and mode == 'auto' else 2)
            required = (len(times) - begin)*len(pairs)*channels*4
            if required > buffer_bytes:
                raise HTTPException(413, 'This selection is too large to buffer completely. Choose fewer antennas, a shorter period or a shorter panel window.')
        if len(pairs) * nchan > MAX_PAIR_CHANNELS:
            raise HTTPException(413, 'Too many baselines for one playback chunk. Choose fewer antennas.')
        selection = dict(inputs=selected, mode=mode, reference_input=reference_input, reference=reference,
                         span_days=span_days, window_hours=window_hours, end=end, fmin=fmin, fmax=fmax, resolution=resolution,
                         include_context=include_context)
        identity = hashlib.sha256(json.dumps([FORMAT, selection, antennas, layout, first_frame, data_first,
                                              [c['v'] for c in chunks]], sort_keys=True, default=str).encode()).hexdigest()[:32]
        # A prepared movie must not wait behind another selection's cold preparation.
        with self.meta_lock:
            if identity in self.manifests and self.manifests[identity]['public'].get('prepared', True):
                self.manifests.move_to_end(identity)
                return self.manifests[identity]['public']
        with self.meta_lock:
            entry = self.manifests.get(identity)
            if entry is not None:
                self.manifests.move_to_end(identity)
                if defer_limits:
                    return entry['public']
            else:
                public = dict(id=identity, version=FORMAT, selection=selection, inputs=antennas, selected_inputs=selected,
                              pairs=pairs, times=times.tolist(), first_frame=first_frame, data_first_frame=data_first,
                              chunks=chunks, freq_mhz=freq.tolist(),
                              preview_freq_mhz=vis_ops.block_mean(freq, None if resolution == "full" else 128).tolist(),
                              start=start, end=float(times[-1]), window_s=window_hours*3600, integration_s=DT_S,
                              native_resolution=resolution=="full", channel_width_mhz=float(bw),
                              requested_start=start, native_available_start=available["start"],
                              retained_start=retained, layout=layout, membership=membership,
                              source_shards=[r['id'] for r in rows], availability=available,
                              **rebuilt_fields(self.settings, layout),
                              **({'layout_start': boundary, 'window_note': note} if clipped else {}))
                public.update(prepared=False, limits=[], lst=[], palettes={})
                entry = dict(public=public, specs=specs, cost=manifest_cost(public))
                self.remember(identity, entry)
        return entry['public'] if defer_limits else self.prepare(identity)

    def prepare(self, identity, cancelled=None):
        # A prepared or expired movie never waits behind another selection's
        # cold preparation; only scale reductions are serialized.
        with self.meta_lock:
            entry = self.manifests.get(identity)
            if entry is None:
                raise HTTPException(410, EXPIRED)
            self.manifests.move_to_end(identity)
            if entry['public'].get('prepared', True):
                return entry['public']
        # Waiters can leave promptly, rather than doing obsolete work after a
        # browser changes selection. Only one full scale reduction runs at once.
        while not self.lock.acquire(timeout=.05):
            check_cancelled(cancelled)
        try:
            check_cancelled(cancelled)
            with self.meta_lock:
                entry = self.manifests.get(identity)
                if entry is None:
                    raise HTTPException(410, EXPIRED)
                self.manifests.move_to_end(identity)
            public = entry['public']
            if public.get('prepared', True):
                return public
            limits = self.limits(entry, public['data_first_frame'], cancelled=cancelled)
            check_cancelled(cancelled)
            from matplotlib import colormaps
            prepared = dict(public, prepared=True, limits=limits, lst=sidereal_times(public['times']),
                            palettes={name: colormaps[cmap](np.linspace(0, 1, 256), bytes=True)[:, :3].tolist()
                                      for name, cmap in [('amp', 'magma'), ('signed', 'RdBu_r'), ('phase', 'twilight_shifted')]})
            # Replace atomically: a metadata response may already be serializing.
            with self.meta_lock:
                entry['public'] = prepared
            return prepared
        finally:
            self.lock.release()

    def subset_view(self, identity, **selection):
        """Narrow a pinned movie without changing its chunk table or frame indices.

        The browser offers an existing manifest as a reuse hint. Incompatible or
        expired hints fall back to the normal request. No current data are mixed
        into that saved snapshot. Axes are recomputed over the requested context.
        """
        with self.meta_lock:
            entry = self.manifests.get(identity)
            if entry is None or not entry['public'].get('prepared', True):
                return None
            parent = entry['public']; original = parent['selection']
            if (set(selection['inputs']) != set(original['inputs'])
                    or any(selection[k] != original[k] for k in selection if k not in ('span_days', 'inputs'))
                    or selection['span_days'] > original['span_days']):
                return None
            self.manifests.move_to_end(identity)
            if selection['span_days'] == original['span_days']:
                return parent
            key = (identity, selection['span_days'])
            if key in self.views:
                self.views.move_to_end(key)
                return self.views[key]
        # One reduction per view: retried or repeated requests wait for it.
        with self.cache_lock:
            flight = self.view_flights.get(key)
            owner = flight is None
            if owner:
                flight = self.view_flights[key] = Future()
        if not owner:
            return flight.result()
        try:
            view = self._subset_view(identity, key, entry, selection)
            flight.set_result(view)
            return view
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self.cache_lock:
                self.view_flights.pop(key, None)

    def _subset_view(self, identity, key, entry, selection):
        parent = entry['public']; original = parent['selection']
        start = selection['end'] - selection['span_days']*86400
        context = start-selection['window_hours']*3600 if selection['include_context'] else start
        first = max(int(np.searchsorted(parent['times'], context)), parent['data_first_frame'])
        first_frame = int(np.searchsorted(parent['times'], start))
        if first_frame >= len(parent['times']):
            raise HTTPException(404, 'No saved integrations in the playback period')
        # Keep the parent's timestamp axis and chunk table; the view can begin
        # inside a chunk.
        view = dict(parent, selection=dict(original, span_days=selection['span_days']),
                    start=start, requested_start=start, first_frame=first_frame,
                    data_first_frame=first, limits=self.limits(entry, first))
        with self.meta_lock:
            if identity not in self.manifests:
                return None
            self.views[key] = view
            while len(self.views) > 16:
                self.views.popitem(last=False)
        return view

    def wired_positions(self, t0, t1):
        """ENU positions of the wired inputs of the dated layout, built once per layout file version."""
        from .science import select_layout
        layout = select_layout(t0, t1)
        try:
            stat = os.stat(layout['path'])
            key = (layout['path'], stat.st_mtime_ns, stat.st_size)
        except (OSError, TypeError, KeyError):
            key = None
        with self.meta_lock:
            positions = self.wired.get(key) if key else None
        if positions is None:
            _, antennas = self.dated_geometry(t0, t1)
            # A layout without positions keeps its inputs, position None.
            positions = ({a['packet_idx']: a['position_enu_m'] for a in antennas if a['position_enu_m'] is not None}
                         or {a['packet_idx']: None for a in antennas})
            if key:
                with self.meta_lock:
                    self.wired[key] = positions
                    while len(self.wired) > 8:
                        self.wired.popitem(last=False)
        return positions

    def chunk_rows(self, spec):
        """Current source shards of a chunk; 409 unless they still match ``v``.

        The shard list and the dated layout are read for every call. The axes
        check of one position is shared by every antenna set and reference
        (All pairs reads each position once per column): held per position and
        the identities of its shards, so any change to a shard reads them again.
        """
        return self.chunk_source(spec)[:3]

    def held_axes(self, stream, t0, t1, rows, identities, resolution):
        """row_axes of shards in [t0, t1], held by their identities (AXES_MEMO)."""
        key = (stream, t0, t1, *identities)
        with self.meta_lock:
            axes = self.axes.get(key)
            if axes is not None:
                self.axes.move_to_end(key)
        if axes is None:
            axes = row_axes(rows, resolution, self.settings.store_root, t0, t1)
            with self.meta_lock:
                self.axes[key] = axes
                while len(self.axes) > AXES_MEMO:
                    self.axes.popitem(last=False)
        return axes

    def span_rows(self, stream, t0, t1, resolution, hold=False):
        """Shards of a movie's span and their row_axes. ``hold``: as read up to
        HOLD_ROWS_S ago for another board, unless a saved shard changed since
        (or renew_rows dropped them)."""
        key = (stream, t0, t1)
        state = self.reader.shard_state(stream, t0, t1) if hold else None
        with self.meta_lock:
            read, seen, rows, axes = self.listed.get(key, (-math.inf, None, None, None))
        if hold and time.monotonic() - read < HOLD_ROWS_S and seen == state:
            return rows, axes
        rows = VisStore(self.settings, self.reader).shards.list(stream, t0=t0, t1=t1)
        if not rows:
            raise HTTPException(404, 'No saved visibility integrations in this interval')
        axes = row_axes(rows, resolution, self.settings.store_root, t0, t1)
        if hold:
            with self.meta_lock:
                self.listed[key] = (time.monotonic(), state, rows, axes)
                while len(self.listed) > 4:
                    self.listed.popitem(last=False)
        return rows, axes

    def renew_rows(self):
        """Saved data changed: read the shard lists again."""
        with self.meta_lock:
            self.listed.clear()

    def chunk_source(self, spec):
        """chunk_rows plus the night template window's shards and identities
        (None, None without one) and the delay model fit window's (None, None
        without one); their identities are part of ``v`` too."""
        store = VisStore(self.settings, self.reader)
        rows = store.shards.list(spec.stream, t0=spec.t0, t1=spec.t1)
        if not rows:
            raise HTTPException(410, GONE)
        if len(rows) > MAX_CHUNK_ROWS:
            raise HTTPException(409, CHANGED)
        positions = self.wired_positions(spec.t0, spec.t1)
        used = {i for pair in spec.pairs for i in pair}
        if not used <= set(positions):
            raise HTTPException(400, 'Selected inputs and reference must be wired in the dated layout')
        if spec.reference != 'raw':
            from .science import require_positions
            require_positions(positions, used)
        identities = [manifest_identity(r) for r in rows]
        night_rows = night_ids = None
        if spec.night:
            night_rows = store.shards.list(spec.stream, t0=spec.night[0], t1=spec.night[1])
            if not night_rows:
                raise HTTPException(410, NIGHT_GONE)
            if len(night_rows) > MAX_NIGHT_ROWS:
                raise HTTPException(409, CHANGED)
            night_ids = [manifest_identity(r) for r in night_rows]
        fit_rows = fit_ids = None
        if spec.delay:
            fit_rows = store.shards.list(spec.stream, t0=spec.fit[0], t1=spec.fit[1])
            if not fit_rows:
                raise HTTPException(410, delay_models.GONE)
            if len(fit_rows) > MAX_NIGHT_ROWS:
                raise HTTPException(409, CHANGED)
            fit_ids = [manifest_identity(r) for r in fit_rows]
            if night_mean.digest(fit_ids) != spec.fit_digest:
                raise HTTPException(409, CHANGED)
        if chunk_validator(spec, rows, fringe_positions(spec, positions), identities, night_ids, fit_ids) != spec.v:
            raise HTTPException(409, CHANGED)
        if spec.night:
            night_mean.check_layout(spec.night, spec.t0, spec.t1)
        if spec.delay:
            delay_models.check_layout(spec.fit, spec.t0, spec.t1)
        axes = self.held_axes(spec.stream, spec.t0, spec.t1, rows, identities, spec.resolution)
        nchan, _, _, times = axes
        if not len(times) or len(times) > MAX_CHUNK_TIMES or times[0] != spec.t0 or times[-1] != spec.t1:
            raise HTTPException(409, CHANGED)
        if len(spec.pairs) * nchan > MAX_PAIR_CHANNELS:
            raise HTTPException(413, 'Too many baselines for one playback chunk. Choose fewer antennas.')
        if spec.night and self.held_axes(spec.stream, *spec.night, night_rows, night_ids, spec.resolution)[:3] != axes[:3]:
            raise HTTPException(422, f'{night_mean.UNAVAILABLE}: {night_mean.OTHER_CHANNELS}')
        if spec.delay and self.held_axes(spec.stream, *spec.fit, fit_rows, fit_ids, spec.resolution)[:3] != axes[:3]:
            raise HTTPException(422, f'{delay_models.UNAVAILABLE}: {delay_models.OTHER_CHANNELS}')
        if spec.step > 1:
            if (len(times) - 1) % spec.step:
                raise HTTPException(409, CHANGED)
            times = times[::spec.step]
            rows = [r for r in rows if np.any((times >= r['t0']) & (times <= r['t1']))]
        return rows, positions, times, night_rows, night_ids, fit_rows, fit_ids

    def night_templates(self, spec, pairs, night_rows, night_ids):
        """{stored cross pair: template over every stored channel} for the
        night window of ``spec`` (night_mean.TEMPLATES). Its rows are read
        through the row cache without admitting them: each is read once per template."""
        window = spec.night
        base = (str(Path(self.settings.db_path).resolve()), spec.stream, window, night_mean.digest(night_ids),
                spec.estimator)
        need = night_mean.minimum(window)
        store = VisStore(self.settings, self.reader)

        def read(batch):
            try:
                z, t, _, _ = store.series(spec.stream, window[0], window[1], batch, allow_full_fallback=False,
                                          rows=night_rows, row_cache=ReadThrough(self.rows),
                                          cache_start=self.row_window(spec.stream))
            except Exception as exc:
                raise HTTPException(410, NIGHT_GONE) from exc
            if not len(t):
                raise HTTPException(410, NIGHT_GONE)
            values = night_mean.estimate(z, need, spec.estimator)
            return {p: values[k] for k, p in enumerate(batch)}
        return night_mean.TEMPLATES.get(base, list(pairs), read)

    def delay_corrections(self, spec, pairs, fit_rows, fit_ids, night_rows, night_ids):
        """{stored cross pair: delay_model.Fit (correction over every stored
        channel and quality)} over the fit window of ``spec`` (delay_model.FITS):
        its rows read through the row cache without admitting them, the night
        template of ``spec`` subtracted first when set, fringe-stopped with the
        fit window's positions."""
        positions = self.wired_positions(*spec.fit)
        night = (spec.night, night_mean.digest(night_ids), spec.estimator) if spec.night else None
        base = (str(Path(self.settings.db_path).resolve()), spec.stream, spec.delay, spec.fit, night_mean.digest(fit_ids),
                spec.reference, delay_models.positions_digest(positions), night)
        store = VisStore(self.settings, self.reader)

        def read(batch):
            try:
                z, t, f, _ = store.series(spec.stream, spec.fit[0], spec.fit[1], batch, allow_full_fallback=False,
                                          rows=fit_rows, row_cache=ReadThrough(self.rows),
                                          cache_start=self.row_window(spec.stream))
            except Exception as exc:
                raise HTTPException(410, delay_models.GONE) from exc
            if not len(t):
                raise HTTPException(410, delay_models.GONE)
            templates = self.night_templates(spec, batch, night_rows, night_ids) if spec.night else None
            return delay_models.fit(z, t, f, batch, spec.delay, spec.reference, positions, templates,
                                    night_mean.minimum(spec.fit))
        return delay_models.FITS.get(base, list(pairs), read)

    def cube(self, spec, slots=None):
        """(complex64 [time, pair, channel], stamps) for one chunk, cached by content.

        ``slots`` (a semaphore) bounds the reads this call starts; a call that
        waits for a read already in flight holds none.
        """
        key = spec.key
        with self.cache_lock:
            if key in self.chunks:
                self.chunks.move_to_end(key)
                return self.chunks[key]
            flight = self.cube_flights.get(key)
            owner = flight is None
            if owner:
                flight = Future()
                self.cube_flights[key] = flight
        if not owner:
            return flight.result()
        try:
            with slots or nullcontext():
                value = self._read_cube(spec)
            flight.set_result(value)
            return value
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self.cache_lock:
                self.cube_flights.pop(key, None)

    def _read_cube(self, spec):
        rows, positions, stamps, night_rows, night_ids, fit_rows, fit_ids = self.chunk_source(spec)
        store = VisStore(self.settings, self.reader)
        pairs = [tuple(sorted(pair)) for pair in spec.pairs]
        # The full strips read the same integrations again: sampled reads leave the row cache to them.
        row_cache = self.rows if spec.step == 1 else ReadThrough(self.rows)
        try:
            z, t, f, _ = store.series(spec.stream, spec.t0, spec.t1, pairs, allow_full_fallback=False, rows=rows,
                                      row_cache=row_cache, cache_start=self.row_window(spec.stream))
        except Exception as exc:
            raise HTTPException(410, 'Saved visibility shard unavailable; reopen history') from exc
        if spec.step > 1:  # a shard can hold integrations between the sampled ones
            taken = np.isin(t, stamps)
            z, t = z[taken], t[taken]
        if len(t) != len(stamps) or not np.array_equal(t, stamps):
            raise HTTPException(409, 'Saved timestamps changed; reopen history')
        mask = (f >= spec.fmin) & (f <= spec.fmax)
        if mask.sum() < 2:
            raise HTTPException(400, 'Select at least two cached frequency channels')
        z = z[:, :, mask]
        if spec.night:
            # Subtracted on the stored pair in complex128, before fringe-stopping (the calibration order).
            crosses = [p for p in pairs if p[0] != p[1]]
            z = night_mean.subtract(z, pairs, self.night_templates(spec, crosses, night_rows, night_ids), mask)
        if spec.reference != 'raw':
            used = sorted({i for pair in pairs for i in pair}); rank = {i:k for k,i in enumerate(used)}
            z = vis_ops.fringe_stop_source(spec.reference, z, f[mask], np.asarray([positions[i] for i in used]),
                                      [(rank[i], rank[j]) for i,j in pairs], t)
        if spec.delay:
            # After fringe-stopping, on the stored pair, before display conjugation.
            crosses = [p for p in pairs if p[0] != p[1]]
            z = delay_models.apply(z, pairs, self.delay_corrections(spec, crosses, fit_rows, fit_ids, night_rows, night_ids), mask)
        z = np.asarray(z, dtype=np.complex64)
        for k, (i, j) in enumerate(spec.pairs):
            if i > j:
                z[:, k] = z[:, k].conj()
        z[~np.isfinite(z)] = complex(np.nan, np.nan)
        value = (z, t.tolist())
        with self.cache_lock:
            old = self.chunks.pop(spec.key, None)
            if old is not None:
                self.cache_bytes -= old[0].nbytes
            self.chunks[spec.key] = value; self.cache_bytes += z.nbytes
            while self.cache_bytes > self.cache_limit:
                self.cache_bytes -= self.chunks.popitem(last=False)[1][0].nbytes
        return value

    def chunk_limits(self, entry, k, first=0):
        base = entry['public']['chunks'][k]['first']
        start = max(base, first)
        z = self.cube(entry['specs'][k])[0][start-base:]
        a = np.abs(z)
        finite, finite_amp = np.isfinite(z), np.isfinite(a)
        low = np.min(np.where(finite_amp, a, np.inf), axis=(0, 2))
        high = np.max(np.where(finite_amp, a, -np.inf), axis=(0, 2))
        positive = np.min(np.where(a > 0, a, np.inf), axis=(0, 2))
        power_low = np.min(np.where(finite, z.real, np.inf), axis=(0, 2))
        power_high = np.max(np.where(finite, z.real, -np.inf), axis=(0, 2))
        power_positive = np.min(np.where(finite & (z.real > 0), z.real, np.inf), axis=(0, 2))
        real = np.max(np.where(finite, np.abs(z.real), 0), axis=(0, 2))
        imag = np.max(np.where(finite, np.abs(z.imag), 0), axis=(0, 2))
        # Keep the same deterministic samples, independent of worker order.
        stride = max(1, math.ceil((len(entry['public']['times'])-first)/128))
        sample = z[np.arange(len(z))[(np.arange(len(z))+start-first) % stride == 0]]
        values = None
        if len(sample):
            v = preview_values(sample)
            values = np.stack([v['real'], v['imag'], v['amp']], axis=-1)
        return low, high, positive, power_low, power_high, power_positive, real, imag, values

    def prepared_limits(self, entry, first=0, cancelled=None):
        """Read and reduce chunks on the same bounded pool; merge in time order."""
        firsts = [c['first'] for c in entry['public']['chunks']]
        chunks = iter(range(max(0, bisect_right(firsts, first) - 1), len(firsts)))
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix='vis-history') as pool:
            pending = deque()
            for _ in range(self.workers):
                check_cancelled(cancelled)
                k = next(chunks, None)
                if k is not None:
                    pending.append(pool.submit(self.chunk_limits, entry, k, first))
            while pending:
                check_cancelled(cancelled)
                value = pending.popleft().result()
                check_cancelled(cancelled)
                following = next(chunks, None)
                if following is not None:
                    pending.append(pool.submit(self.chunk_limits, entry, following, first))
                yield value

    def limits(self, entry, first=0, cancelled=None):
        p = entry['public']; n = len(p['pairs'])
        low = np.full(n, np.inf); high = np.full(n, -np.inf); positive = np.full(n, np.inf)
        power_low = np.full(n, np.inf); power_high = np.full(n, -np.inf); power_positive = np.full(n, np.inf)
        real = np.zeros(n); imag = np.zeros(n); samples = []
        for lo, hi, pos, pl, ph, pp, re_, im, sample in self.prepared_limits(entry, first, cancelled):
            low = np.minimum(low, lo); high = np.maximum(high, hi); positive = np.minimum(positive, pos)
            power_low = np.minimum(power_low, pl); power_high = np.maximum(power_high, ph)
            power_positive = np.minimum(power_positive, pp)
            real = np.maximum(real, re_); imag = np.maximum(imag, im)
            if sample is not None:
                samples.append(sample)
        samples = np.concatenate(samples)
        out = []
        for k in range(n):
            valid = math.isfinite(high[k]); lo = float(low[k]) if valid else 0.; hi = float(high[k]) if valid else 1.
            pad = max((hi-lo)*.05, abs(hi)*.01, 1e-12)
            spectrum = dict(amp=[max(0., lo-pad), hi+pad], amp_log=[float(positive[k])*.95 if math.isfinite(positive[k]) else 1., max(hi*1.05, float(positive[k])*1.01) if math.isfinite(positive[k]) else 10.],
                            real=[-max(float(real[k])*1.05, 1e-12), max(float(real[k])*1.05, 1e-12)],
                            imag=[-max(float(imag[k])*1.05, 1e-12), max(float(imag[k])*1.05, 1e-12)], phase=[-math.pi, math.pi])
            pl, ph = (float(power_low[k]), float(power_high[k])) if math.isfinite(power_high[k]) else (0., 1.)
            pad = max((ph-pl)*.05, abs(ph)*.01, 1e-12)
            spectrum['power'] = [max(0., pl-pad) if pl >= 0 else pl-pad, ph+pad]
            pp = float(power_positive[k])
            spectrum['power_log'] = [pp*.95, max(ph*1.05, pp*1.01)] if math.isfinite(pp) else [1., 10.]
            dynamic = dict(phase=[-math.pi, math.pi])
            for c, name in enumerate(('real', 'imag', 'amp')):
                values = samples[:, k, :, c]; values = values[np.isfinite(values)]
                if name == 'amp':
                    values = values[values > 0]
                    l, h = np.percentile(values, [2, 98]) if len(values) else (1., 10.)
                    dynamic[name] = [float(l), max(float(h), float(l)*1.01)]
                else:
                    h = max(float(np.percentile(np.abs(values), 98)) if len(values) else 1., 1e-12)
                    dynamic[name] = [-h, h]
            values = samples[:, k, :, 0]; values = values[np.isfinite(values)]
            for name, v in (('power', values), ('power_db', 10*np.log10(values[values > 0]))):
                l, h = np.percentile(v, [2, 98]) if len(v) else (0., 1.)
                dynamic[name] = [float(l), max(float(h), float(l)+max(abs(float(l))*.01, 1e-12))]
            out.append(dict(spectrum=spectrum, dynamic=dynamic))
        return out

    @staticmethod
    def check_encoding(spec, encoding):
        if encoding not in ('complex', 'preview', 'power'):
            raise HTTPException(400, 'Choose complex/preview/power encoding')
        if encoding == 'power' and spec.mode != 'auto':
            raise HTTPException(400, 'Power encoding requires autocorrelations')

    def batch(self, spec, encoding, shuffle=False, compress=False, packer=None, slots=None, zipper=movie_gzip):
        """Packed chunk bytes, gzipped by ``zipper`` when asked; packing waits for an encode slot.

        ``packer(spec, z, stamps)`` replaces the movie encodings (page strips);
        ``encoding`` then only names the cached reply. ``slots`` bounds the cube read.
        """
        if packer is None:
            self.check_encoding(spec, encoding)
        z, stamps = self.cube(spec, slots)  # read outside the encode slot so reads overlap
        with self.encode_slots:
            body = packer(spec, z, stamps) if packer else self._pack(spec, z, stamps, encoding, shuffle)
            return zipper(body) if compress else body

    def _pack(self, spec, z, stamps, encoding, shuffle):
        if encoding == 'preview':
            v = preview_values(z, None if spec.resolution == 'full' else 128)
            values = np.stack([v['real'], v['imag'], v['amp']], axis=-1)
        elif encoding == 'power':
            values = z.real[..., None]
        else:
            values = np.stack([z.real, z.imag], axis=-1)
        meta = dict(version=FORMAT, v=spec.v, bucket=spec.bucket, encoding=encoding, dtype='f32le',
                    shape=list(values.shape), times=stamps, pairs=[list(p) for p in spec.pairs])
        return encode_chunk(meta, values, shuffle)

    def wire(self, spec, encoding, shuffle, packer=None, slots=None, zipper=movie_gzip):
        """Gzip bytes of one chunk; concurrent requests for one URL share one encode."""
        key = (spec.key, encoding, shuffle)
        with self.cache_lock:
            cached = self.encoded.get(key)
            if cached is not None:
                self.encoded.move_to_end(key)
                return cached
            flight = self.wire_flights.get(key)
            owner = flight is None
            if owner:
                flight = self.wire_flights[key] = Future()
        if not owner:
            return flight.result()
        try:
            value = self.batch(spec, encoding, shuffle, compress=True, packer=packer, slots=slots, zipper=zipper)
            with self.cache_lock:
                old = self.encoded.pop(key, None)
                self.encoded_bytes -= len(old) if old is not None else 0
                self.encoded[key] = value
                self.encoded_bytes += len(value)
                while self.encoded_bytes > self.encoded_limit:
                    self.encoded_bytes -= len(self.encoded.popitem(last=False)[1])
            flight.set_result(value)
            return value
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self.cache_lock:
                self.wire_flights.pop(key, None)

    def cached(self, spec, encoding, shuffle):
        """True when this exact content is already held; no store access."""
        with self.cache_lock:
            return (spec.key, encoding, shuffle) in self.encoded or spec.key in self.chunks

    def wire_query(self, query, encoding='complex', shuffle=True):
        """Gzip bytes for a chunk URL's query parameters (scripts and tests)."""
        q = dict(query)
        return self.wire(parse_chunk(bucket=int(q['bucket']), t0=float(q['t0']), t1=float(q['t1']), inputs=q['inputs'],
                                     mode=q.get('mode', 'auto'), reference_input=int(q['reference_input']) if 'reference_input' in q else None,
                                     reference=q.get('reference', 'raw'), resolution=q.get('resolution', 'full'),
                                     fmin=float(q['fmin']), fmax=float(q['fmax']), v=q['v']), encoding, shuffle)


def first_board(antennas, wired):
    """Wired packet ids of the first board (slot) in packet order."""
    wired = set(wired)
    rows = sorted((a['packet_idx'], a.get('slot')) for a in antennas if a['packet_idx'] in wired)
    return [p for p, slot in rows if slot == rows[0][1]][:MAX_INPUTS] if rows else []


def datetime_epoch(layout):
    """Start of a dated layout's validity, Unix seconds; -inf when undated."""
    from .science import layout_start
    try:
        return layout_start(layout)
    except (KeyError, TypeError, ValueError):
        return -math.inf


def register_routes(router, settings, reader):
    playback = PlaybackStore(settings, reader)
    playback.chunk_path = f'{router.prefix}/array/playback-chunk'

    @router.get('/array/history')
    def history(resolution: str = "avg8"):
        stream = STREAM_FULL if resolution == 'full' else STREAM_AVG8
        available = playback.availability(stream)
        return dict(available, retained_start=max(available['start'], playback.retained_start(stream)))

    @router.get('/array/playback')
    def manifest(inputs: str, mode: str = 'auto', reference_input: int = 8, reference: str = 'raw',
                 span_days: int = 1, window_hours: float = 24, end: float | None = None,
                 fmin: float = 390.625, fmax: float = 484.375, resolution: str = "avg8", include_context: bool = True, reuse_id: str | None = None,
                 defer_limits: bool = False, buffer_bytes: int | None = None, encoding: str = 'complex',
                 version: int | None = None):
        # Browser bundles send buffer_bytes; one without this format's version
        # cannot read the reply and shows this reason text.
        if buffer_bytes is not None and version != FORMAT:
            raise HTTPException(400, OUTDATED)
        try:
            if len(inputs) > 160:
                raise ValueError()
            selected = [int(s) for s in inputs.split(',')]
        except ValueError:
            raise HTTPException(400, 'Use comma-separated packet input IDs')
        return playback.manifest(inputs=selected, mode=mode, reference_input=reference_input, reference=reference,
                                 span_days=span_days, window_hours=window_hours, end=end, fmin=fmin, fmax=fmax, resolution=resolution,
                                 include_context=include_context, reuse_id=reuse_id,
                                 defer_limits=defer_limits, buffer_bytes=buffer_bytes, encoding=encoding)

    @router.get('/array/playback-ready')
    async def ready(request: Request, id: str):
        with playback.meta_lock:
            entry = playback.manifests.get(id)
        if entry is None:
            raise HTTPException(410, EXPIRED)
        if entry['public'].get('prepared', True):
            return entry['public']
        cancelled = threading.Event()
        future = asyncio.get_running_loop().run_in_executor(None, partial(playback.prepare, id, cancelled))
        future.add_done_callback(lambda f: f.cancelled() or f.exception())

        async def wait(seconds):
            """Wait for preparation; a disconnected reader cancels it."""
            stop = time.monotonic() + seconds
            while not future.done() and time.monotonic() < stop:
                if await request.is_disconnected():
                    cancelled.set()
                    return False
                await asyncio.wait({future}, timeout=.1)
            return True

        try:
            if not await wait(READY_HEARTBEAT_S):
                raise HTTPException(499, 'History preparation cancelled')
        except BaseException:
            cancelled.set()
            raise
        if future.done():
            failure = future.exception()
            if isinstance(failure, PreparationCancelled):
                raise HTTPException(499, 'History preparation cancelled')
            if failure is not None:
                raise failure
            return future.result()
        # Still preparing: stream whitespace (valid leading JSON) so the browser
        # can tell a busy server from a stalled link. Errors then arrive in-band
        # as {"detail", "status"} because the 200 status is already sent.
        compress = accepts_gzip(request)

        async def body():
            gz = zlib.compressobj(1, zlib.DEFLATED, 31) if compress else None
            def emit(data, final=False):
                return gz.compress(data) + gz.flush(zlib.Z_FINISH if final else zlib.Z_SYNC_FLUSH) if gz else data
            try:
                # First byte now: the gzip middleware holds headers until a body arrives.
                yield emit(b' ')
                while not future.done():
                    if not await wait(READY_HEARTBEAT_S):
                        return
                    if not future.done():
                        yield emit(b' ')
                failure = future.exception()
                if isinstance(failure, PreparationCancelled):
                    return
                if isinstance(failure, HTTPException):
                    payload = dict(detail=failure.detail, status=failure.status_code)
                elif failure is not None:
                    logging.getLogger('uvicorn.error').error('History preparation failed', exc_info=failure)
                    payload = dict(detail='History preparation failed', status=500)
                else:
                    payload = future.result()
                yield emit(json.dumps(jsonable_encoder(payload), allow_nan=False).encode(), True)
            finally:
                if not future.done():
                    cancelled.set()

        headers = {'Cache-Control': 'no-store', 'Vary': 'Accept-Encoding'}
        if compress:
            headers['Content-Encoding'] = 'gzip'
        return StreamingResponse(body(), media_type='application/json', headers=headers)

    @router.get('/array/playback-chunk')
    def chunk(request: Request, bucket: int | None = None, t0: float | None = None, t1: float | None = None,
              inputs: str = '', mode: str = 'auto', reference_input: int | None = None, reference: str = 'raw',
              resolution: str = 'full', fmin: float = 390.625, fmax: float = 484.375, v: str = '',
              encoding: str = 'complex', shuffle: bool = False, id: str | None = None):
        if id is not None or bucket is None or t0 is None or t1 is None:
            raise HTTPException(400, 'This history chunk address is from an older page; reload the page')
        spec = parse_chunk(bucket=bucket, t0=t0, t1=t1, inputs=inputs, mode=mode, reference_input=reference_input,
                           reference=reference, resolution=resolution, fmin=fmin, fmax=fmax, v=v)
        playback.check_encoding(spec, encoding)
        etag = f'W/"{spec.v}-{encoding}-{int(shuffle)}"'
        if etag_matches(request, etag):
            # Same conditions as a full reply: content held, or source unchanged.
            if not playback.cached(spec, encoding, shuffle):
                playback.chunk_rows(spec)
            return not_modified(etag)
        if accepts_gzip(request):
            return movie_response(playback.wire(spec, encoding, shuffle), request, compressed=True, cache_control=IMMUTABLE, etag=etag)
        return movie_response(playback.batch(spec, encoding, shuffle), request, cache_control=IMMUTABLE, etag=etag)

    return playback
