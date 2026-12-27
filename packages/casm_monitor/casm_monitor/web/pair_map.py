"""Every baseline of the array at sampled channels and integrations: the All pairs map.

The map draws a few thousand baselines at once in cells of a few pixels, then
fewer and larger cells as the reader zooms in. A block holds one quantity of
the wanted baselines at every n-th native channel and every m-th saved
integration. Each value is one saved channel of one saved integration:
nothing is averaged, so a cell shows samples until the page has asked for all
of them. Integrations are counted from the start of their
observation, so a block holds the same samples however the window moves.

Where the samples are read:

* the recorded visibility files, when they are there and many baselines are
  wanted. A file holds all baselines of one channel together, so one 66 kB read
  gives that channel of an integration for every baseline;
* the saved ``vis_full`` shards otherwise. A shard has one file per baseline
  with every channel, which suits a few baselines at many channels.

Both hold the same numbers. Only integrations with a published ``vis_full``
shard are listed, so a file is never read where it may still grow.

Values are sent in the codes of the display strips (:mod:`.visibility_strips`,
formats 2 to 4), as differences from the previous integration, since most
baselines change little from one integration to the next. No writes.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import threading
from collections import OrderedDict
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from typing import Annotated

import anyio
import numpy as np
from fastapi import HTTPException, Query, Request, Response

from .. import vis_ops
from ..collectors.vis import (DT_S, INTEGRATION_BYTES, INTEGRATIONS_PER_FILE, N_BASELINES_FULL, NCHAN, NSIG, STREAM_FULL,
                              header_bytes, obs_start_unix)
from . import night_mean
from .movie_transport import IMMUTABLE, accepts_gzip, etag_matches, movie_response, not_modified
from .science_array import colour_indices, colour_table, phase
from .vis import VisStore, freq_axis, load_baseline_rows
from .visibility_strips import CODE_ORIGIN_DB, LOG_CODES, PHASE_LEVELS, SKETCH_FORMAT, STRIP_FORMAT, frame, lanes, log_codes, strip_gzip

# Layout and meaning of the block bytes; the page refuses another version.
FORMAT = 1
QUANTITIES = ('amp', 'phase', 'real', 'imag')
STATISTICS = ('mean',)
# Steps of the values: fine for a spectrum in a large cell, the display strips'
# for a waterfall, coarse for cells of a few pixels.
FORMATS = (2, STRIP_FORMAT, SKETCH_FORMAT)
UNIT_DB = .025  # every step is a multiple of this one; the page decodes to it
MAX_HOURS = 7 * 24.
# Samples of one block (baselines x channels x integrations), about 100 MB of
# working memory. The page asks for much smaller ones.
MAX_CELLS = 6_000_000
# Channel reads (channels x integrations) of one block.
MAX_READS = 60_000
MAX_PAIRS = N_BASELINES_FULL
# Time of one channel read of a recorded file against one baseline read of a
# shard, measured without the page cache.
FILE_READ_COST = 1.5
# Finished replies held: a second viewer, or a page opened again, reads nothing.
REPLY_BYTES = 64 << 20
TEMPLATE_BYTES = 32 << 20
MEAN_ROWS = 8  # integrations in memory at once for a window mean
KNOWN_ROWS = 5000  # about a week of integrations, 1 kB each
MAP_THREADS = 2
GONE = 'These saved visibilities were removed or replaced; load All pairs again'


class Held:
    """Values by key within a byte bound, each computed once at a time."""

    def __init__(self, limit, size):
        self.limit, self.size = limit, size
        self.values, self.bytes, self.flights = OrderedDict(), 0, {}
        self.lock = threading.Lock()

    def get(self, key, compute):
        with self.lock:
            if key in self.values:
                self.values.move_to_end(key)
                return self.values[key]
            flight = self.flights.get(key)
            owner = flight is None
            if owner:
                flight = self.flights[key] = Future()
        if not owner:
            return flight.result()
        try:
            value = compute()
            with self.lock:
                self.values[key] = value
                self.bytes += self.size(value)
                while self.bytes > self.limit and len(self.values) > 1:
                    self.bytes -= self.size(self.values.popitem(last=False)[1])
            flight.set_result(value)
            return value
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.flights.pop(key, None)


def number_of(row):
    """Integration number of a shard within its observation, or None for one without it."""
    meta = row.get('meta') or {}
    if meta.get('obs') is None or meta.get('file_idx') is None or meta.get('int_idx') is None:
        return None
    return int(meta['file_idx']) * INTEGRATIONS_PER_FILE + int(meta['int_idx'])


def baseline_of(i, j, n):
    """Flat upper-triangle index of the pair (i <= j) of ``n`` inputs."""
    return i * n - i * (i - 1) // 2 + (j - i)


def recorded_offsets(vis_dir, row, headers):
    """``(path, byte offset, correlator inputs)`` of a shard's integration in its
    recorded file, or None when the file cannot be read in place."""
    meta = row['meta']
    corr = meta.get('corr_inputs')
    if not corr or len(corr) != len(meta['inputs']) or max(corr) >= NSIG or meta.get('freq_order') != 'descending':
        return None
    path = str(Path(vis_dir) / f"{meta['obs']}.dat.{int(meta['file_idx'])}")
    try:
        size = os.stat(path).st_size
        header = headers.get(path)
        if header is None:
            header = headers[path] = header_bytes(path)
    except (OSError, ValueError):
        return None
    offset = header + int(meta['int_idx']) * INTEGRATION_BYTES
    return (path, offset, corr) if offset + INTEGRATION_BYTES <= size else None


def read_recorded(source, channels, ranks):
    """complex64 [channel, pair] of one integration of a recorded file."""
    path, offset, corr = source
    c = np.asarray(corr)
    # The file holds the lower correlator input first; packet and correlator order agree.
    take = baseline_of(c[ranks[:, 0]], c[ranks[:, 1]], NSIG)
    size = N_BASELINES_FULL * 8
    out = np.empty((len(channels), len(ranks)), np.complex64)
    fd = os.open(path, os.O_RDONLY)
    try:
        # Single rows far apart: reading ahead would only load the disk.
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
        for k, channel in enumerate(channels):
            raw = os.pread(fd, size, offset + int(channel) * size)
            if len(raw) != size:
                raise OSError('short read')
            values = np.frombuffer(raw, '<i4').reshape(-1, 2)[take]
            out[k].real, out[k].imag = values[:, 0], values[:, 1]
    finally:
        os.close(fd)
    return out


class PairMap:
    def __init__(self, playback):
        self.playback = playback
        self.headers = {}  # header size by recorded file
        self.known = OrderedDict()  # (observation, integration number): shard as last listed, None for a gap
        self.shared = {}  # one tuple per distinct input list, whatever the number of shards
        self.lock = threading.Lock()
        self.replies = Held(REPLY_BYTES, len)
        self.templates = Held(TEMPLATE_BYTES, lambda t: t.nbytes)

    # -- what there is ----------------------------------------------------
    def table(self, hours, end=None, night=None, estimator=None):
        """The saved integrations of the window and the inputs every one of them has."""
        if not math.isfinite(hours) or not .1 <= hours <= MAX_HOURS or end is not None and not math.isfinite(end):
            raise HTTPException(400, f'Choose a window of 0.1 to {MAX_HOURS:g} hours')
        from .science import rolling_note, rolling_start
        available = self.playback.availability(STREAM_FULL)
        stop = min(available['end'], end) if end is not None else available['end']
        asked = stop - hours * 3600
        start = max(rolling_start(asked, stop), available['start'], self.playback.retained_start(STREAM_FULL))
        if start > stop:
            raise HTTPException(404, 'No saved integrations in this window')
        rows, (nchan, top, bandwidth, times) = self.playback.span_rows(STREAM_FULL, start, stop, 'full', hold=True)
        if nchan != NCHAN:
            raise HTTPException(409, 'All pairs needs visibilities with every native channel')
        segments, inputs, last, saved = [], None, None, []
        for row in rows:
            n = number_of(row)
            if n is None or not start <= float(row['t0']) <= stop:
                continue
            obs = row['meta']['obs']
            if not segments or segments[-1]['obs'] != obs:
                segments.append(dict(obs=obs, start=float(row['t0']) - n * DT_S, n=[]))
            segments[-1]['n'].append(n)
            saved.append(float(row['t0']))
            with self.lock:
                here = self.remember(obs, n, row)['meta']['inputs']
            if here is not last:
                last, inputs = here, set(here) if inputs is None else inputs & set(here)
        if not saved:
            raise HTTPException(404, 'No saved integrations in this window')
        with self.lock:
            for part in segments:
                for n in set(range(part['n'][0], part['n'][-1])).difference(part['n']):
                    self.known[part['obs'], n] = None
        if not inputs:
            raise HTTPException(409, 'The inputs changed within this window; choose a shorter one')
        extra = {}
        note = rolling_note(asked, start, stop, first=saved[0]) if start > asked else None
        if note:
            extra['window_note'] = note
        if night is not None:
            explicit = None if night == 'auto' else night_mean.parse_window(night)
            template = self.playback.choose_night(sorted(inputs), stop, explicit,
                                                  night_mean.parse_estimator(estimator or night_mean.DEFAULT_ESTIMATOR))
            night_mean.check_layout(template['window'], saved[0], stop)
            extra['night'] = template['public']
        return dict(version=FORMAT, inputs=sorted(inputs), segments=segments, end=stop, window_start=asked, hours=hours,
                    integration_s=DT_S, channels=NCHAN, freq_top_mhz=top, channel_width_mhz=bandwidth, **extra)

    def remember(self, obs, n, row):
        """Keep what a read of this shard needs; a block then lists nothing."""
        meta = row['meta']
        slim = {k: meta.get(k) for k in ('obs', 'file_idx', 'int_idx', 'freq_order', 'freq_top_mhz', 'chan_bw_mhz')}
        for name in ('inputs', 'corr_inputs'):
            values = tuple(map(int, meta.get(name) or ()))
            slim[name] = self.shared.setdefault(values, values)
        kept = dict(path=row['path'], shape=row['shape'], dtype=row['dtype'], t0=float(row['t0']), meta=slim)
        self.known[obs, n] = kept
        self.known.move_to_end((obs, n))
        while len(self.known) > KNOWN_ROWS:
            self.known.popitem(last=False)
        return kept

    # -- samples ----------------------------------------------------------
    def listed(self, t0, t1):
        """The shards of [t0, t1] as :meth:`remember` keeps them, in time order."""
        rows = VisStore(self.playback.settings, self.playback.reader).shards.list(STREAM_FULL, t0=t0, t1=t1)
        with self.lock:
            return [self.remember(r['meta']['obs'], number_of(r), r) for r in rows if number_of(r) is not None]

    def rows(self, obs, first, stop, step):
        """The shards of the integrations ``first, first + step, ...`` below ``stop`` that are saved."""
        numbers = range(first, stop, step)
        with self.lock:
            found = {n: self.known[obs, n] for n in numbers if (obs, n) in self.known}
        if len(found) < len(numbers):
            try:
                base = obs_start_unix(obs)
            except ValueError:
                raise HTTPException(400, 'Unknown observation')
            for row in self.listed(base + (first - .5) * DT_S, base + (stop - .5) * DT_S):
                n = number_of(row)
                if row['meta']['obs'] == obs and n in numbers:
                    found[n] = row
        return [found[n] for n in sorted(found) if found[n]]

    def samples(self, rows, channels, pairs):
        """complex64 [integration, pair, channel] and which source each integration came from."""
        z = np.empty((len(rows), len(pairs), len(channels)), np.complex64)
        ids = np.asarray(pairs)
        vis_dir, inputs = self.playback.settings.vis_dir, None
        for t, row in enumerate(rows):
            if row['meta']['inputs'] is not inputs:
                inputs = row['meta']['inputs']
                rank = np.full(256, -1)
                rank[list(inputs)] = np.arange(len(inputs))
                ranks = rank[ids]
                if (ranks < 0).any():
                    raise HTTPException(409, GONE)
                flat = baseline_of(ranks[:, 0], ranks[:, 1], len(inputs))
            source = None
            if len(channels) * FILE_READ_COST <= len(pairs):
                source = recorded_offsets(vis_dir, row, self.headers)
            if source is not None:
                try:
                    z[t] = read_recorded(source, channels, ranks).T
                    continue
                except OSError:
                    pass  # removed since: the shard has the same numbers
            try:
                z[t] = load_baseline_rows(row, flat, allow_full_fallback=False)[0][:, channels]
            except Exception as exc:
                raise HTTPException(410, GONE) from exc
        return z

    def template(self, window, estimator, channels, pairs, inputs):
        """Night template [pair, channel] of the cross pairs at these channels."""
        key = (window, estimator, tuple(channels.tolist()), hashlib.sha256(json.dumps(pairs).encode()).hexdigest())

        def compute():
            have = set(inputs)
            rows = [r for r in self.listed(*window) if have <= set(r['meta']['inputs'])]
            if not rows:
                raise HTTPException(410, GONE)
            return night_mean.estimate(self.samples(rows, channels, pairs), night_mean.minimum(window), estimator)
        return self.templates.get(key, compute)

    def block(self, *, quantity, fmt, at, channels, pairs, reference='raw', statistic=None, night=None, estimator=None):
        """Header and body of one block; ``at``: [(obs, first, stop, step)]."""
        rows = [row for part in at for row in self.rows(*part)]
        if not rows:
            raise HTTPException(410, GONE)
        cells = len(channels) * len(pairs)
        if (cells * (MEAN_ROWS if statistic else len(rows)) > MAX_CELLS
                or len(rows) * min(len(channels), len(pairs)) > MAX_READS):
            raise HTTPException(400, 'This block is too large; ask for fewer pairs, channels or integrations')
        cross = np.array([i != j for i, j in pairs])
        work = partial(self.processed, channels=channels, pairs=pairs, cross=cross, reference=reference, night=night,
                       estimator=estimator)
        numbers = {}
        for row in rows:
            numbers.setdefault(row['meta']['obs'], []).append(number_of(row))
        meta = dict(version=FORMAT, quantity=quantity, format=fmt, channels=channels.tolist(),
                    at=[[obs, n] for obs, n in numbers.items()], layout='pair,channel,time')
        if statistic == 'mean':
            z = window_mean((work(rows[k:k + MEAN_ROWS]) for k in range(0, len(rows), MEAN_ROWS)), quantity)
            meta['integrations'] = len(rows)
        else:
            z = work(rows)
        return frame(*coded(meta, z, cross, quantity, fmt))

    def processed(self, rows, *, channels, pairs, cross, reference, night, estimator):
        """Samples [integration, pair, channel] as displayed: the night template
        subtracted from the cross pairs, then fringe-stopped, the order of the strips."""
        z = self.samples(rows, channels, pairs)
        inputs = sorted({i for pair in pairs for i in pair})
        if night is not None and cross.any():
            z = z.astype(np.complex128)
            z[:, cross] -= self.template(night, estimator, channels, [p for p in pairs if p[0] != p[1]], inputs)[None]
        if reference != 'raw':
            times = [r['t0'] for r in rows]
            positions = self.playback.wired_positions(times[0], times[-1])
            rank = {p: k for k, p in enumerate(inputs)}
            ranks = np.array([[rank[i], rank[j]] for i, j in pairs])
            xyz = np.array([positions.get(i) or (0., 0., 0.) for i in inputs], dtype=float)
            z = vis_ops.fringe_stop_source(reference, z, freq_axis(rows[0]['meta'], NCHAN)[channels], xyz,
                                           list(map(tuple, ranks.tolist())), times)
            # An input without a position has no delay toward the source.
            placed = np.array([positions.get(i) is not None for i in inputs])
            z[:, ~placed[ranks].all(axis=1) & cross] = complex(np.nan, np.nan)
        return z


def window_mean(parts, quantity):
    """One spectrum [1, pair, channel] of the integrations in ``parts``, as the
    Spectrum view defines it: the mean of |V|, else the complex mean."""
    total = count = 0
    for z in parts:
        finite = np.isfinite(z)
        total = total + np.where(finite, np.abs(z) if quantity == 'amp' else z.astype(np.complex128), 0).sum(axis=0)
        count = count + finite.sum(axis=0)
    return np.where(count > 0, total / np.maximum(count, 1), np.nan)[None]


def residuals(codes, bits):
    """Differences [pair, channel, time] from the previous integration, and of the
    first integration from the previous channel, modulo 2**bits."""
    c = codes.astype(np.int32)
    d = np.diff(c, axis=2, prepend=0)
    d[:, :, 0] = np.diff(c[:, :, 0], axis=1, prepend=0)
    d &= (1 << bits) - 1
    if bits == 16:
        d = np.where(d > 0x7FFF, d - 0x10000, d)
        return ((d << 1) ^ (d >> 31)).astype(np.uint16)
    return d.astype(np.uint8)


def coded(meta, z, cross, quantity, fmt):
    """Header and body of samples [integration, pair, channel]."""
    shape = (z.shape[1], z.shape[2], z.shape[0])
    meta['shape'] = list(shape)
    if quantity == 'phase':
        n, _ = colour_table('twilight_shifted')
        levels = PHASE_LEVELS[fmt]
        bins = colour_indices(np.moveaxis(phase(z), 0, -1).astype(np.float32), -np.pi, np.pi, False, n)
        codes = np.where(bins == n, levels, bins.astype(np.int32) * levels // n)
        meta.update(code='bin8', levels=levels)
        return meta, residuals(codes, levels.bit_length()).tobytes()
    factor, signed, cross_step, auto_step = LOG_CODES[fmt][quantity]
    auto_step = max(auto_step, UNIT_DB)
    values = np.moveaxis({'amp': np.abs, 'real': np.real, 'imag': np.imag}[quantity](z), 0, -1)
    codes = np.empty(shape, np.uint16)
    for step, those in ((cross_step, cross), (auto_step, ~cross)):
        if those.any():
            codes[those] = log_codes(values[those], factor, signed, step)
    meta.update(code='log16', origin_db=CODE_ORIGIN_DB, db_factor=factor, signed=signed, steps=[cross_step, auto_step])
    return meta, lanes(residuals(codes, 16), 2)


def parse_at(texts):
    """``obs~first~stop~step`` parts: integrations of one or more observations."""
    parts = []
    for text in texts:
        fields = text.split('~')
        try:
            obs, (first, stop, step) = fields[0], map(int, fields[1:])
        except ValueError:
            raise HTTPException(400, 'Name the integrations as obs~first~stop~step')
        if not (0 <= first < stop <= first + 100_000 and 1 <= step <= 4096) or len(obs) > 40:
            raise HTTPException(400, 'Name the integrations as obs~first~stop~step')
        parts.append((obs, first, stop, step))
    if not 1 <= len(parts) <= 16:
        raise HTTPException(400, 'Name 1 to 16 ranges of integrations')
    return parts


def parse_pairs(text):
    """Stored pairs named row by row: ``0:0-3.7;2:5`` is (0, 0) to (0, 3), (0, 7) and (2, 5)."""
    pairs = []
    try:
        if len(text) > 12_000:
            raise ValueError()
        for part in text.split(';'):
            row, columns = part.split(':')
            i = int(row)
            for span in columns.split('.'):
                first, _, last = span.partition('-')
                pairs += [(i, j) for j in range(int(first), int(last or first) + 1)]
                if len(pairs) > MAX_PAIRS:
                    raise ValueError()
    except ValueError:
        raise HTTPException(400, 'Name the pairs as row:first-last.other;row:...')
    if len(set(pairs)) != len(pairs) or not all(0 <= i <= j < 256 for i, j in pairs):
        raise HTTPException(400, 'Name each pair once, lower packet input first')
    return pairs


def sampled_channels(first, stop, step, offset, skip):
    """Native channels in [first, stop) that are ``offset`` modulo ``step``, without
    those the page has: ``offset`` modulo ``skip``, a multiple of ``step``."""
    if not 0 <= first < stop <= NCHAN or not 1 <= step <= NCHAN or not 0 <= offset < NCHAN or skip and (skip % step or skip == step):
        raise HTTPException(400, 'Choose a range of native channels')
    channels = np.arange(first, stop)
    channels = channels[channels % step == offset % step]
    if skip:
        channels = channels[channels % skip != offset % skip]
    if not len(channels):
        raise HTTPException(400, 'No channel in this range')
    return channels


def register_routes(router, playback):
    maps = PairMap(playback)
    threads = anyio.CapacityLimiter(MAP_THREADS)

    async def in_thread(work):
        async with threads:
            return await anyio.to_thread.run_sync(work)

    @router.get('/array/pair-map')
    async def table(hours: float = 24., end: float | None = None, night: str | None = None, night_estimator: str | None = None):
        body = await in_thread(lambda: json.dumps(maps.table(hours, end, night, night_estimator), allow_nan=False, separators=(',', ':')))
        return Response(body, media_type='application/json', headers={'Cache-Control': 'no-cache'})

    @router.get('/array/pair-map/block')
    async def block(request: Request, quantity: str, pairs: str, at: Annotated[list[str], Query()],
                    first: int = 0, stop: int = NCHAN, step: int = 1, offset: int = 0, skip: int = 0,
                    format: int = STRIP_FORMAT, reference: str = 'raw',
                    statistic: str | None = None, night: str | None = None, night_estimator: str | None = None, v: int = FORMAT):
        if v != FORMAT:
            raise HTTPException(400, 'This page is from an older version; reload it')
        if (quantity not in QUANTITIES or format not in FORMATS or reference not in vis_ops.FRINGE_REFERENCES
                or statistic is not None and statistic not in STATISTICS):
            raise HTTPException(400, 'Choose a quantity and a reference')
        window = estimator = None
        if night is not None:
            window, estimator = night_mean.parse_window(night), night_mean.parse_estimator(night_estimator or night_mean.DEFAULT_ESTIMATOR)
        query = dict(quantity=quantity, fmt=format, at=parse_at(at),
                     channels=sampled_channels(first, stop, step, offset, skip), pairs=parse_pairs(pairs), reference=reference, statistic=statistic,
                     night=window, estimator=estimator)
        # The address names saved integrations, which never change.
        key = hashlib.sha256(request.url.query.encode()).hexdigest()[:24]
        etag = f'W/"{key}"'
        if etag_matches(request, etag):
            return not_modified(etag)
        packed = await in_thread(partial(maps.replies.get, key, lambda: strip_gzip(maps.block(**query))))
        if accepts_gzip(request):
            return movie_response(packed, request, compressed=True, cache_control=IMMUTABLE, etag=etag)
        return movie_response(gzip.decompress(packed), request, cache_control=IMMUTABLE, etag=etag)

    return maps
