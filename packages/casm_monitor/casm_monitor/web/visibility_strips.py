"""Immutable display strips for the Visibilities page dynamic spectra.

The browser colours the live page waterfalls from these strips; the server no
longer draws them. A strip holds one displayed quantity for every selected
pair and native channel over at most ``STRIP_ROWS`` saved integrations: four
strips per 32-integration playback bucket. Its address is a playback chunk
address, so strips share the chunk validator, row and cube caches, encode
slots and the compressed-reply budget of :mod:`.visibility_playback`. A strip
never changes for its URL; a new integration changes only the newest strip.

Strip bytes are fixed, never data dependent (``format`` in the URL):

* Format 3 (default) and 2: ``amp``, ``power``, ``real`` and ``imag`` are
  uint16 logarithmic codes in fixed dB steps from a fixed origin
  (``LOG_CODES``; format 3 has the coarser steps); ``phase`` is the
  twilight_shifted colour bin halved to one byte, drawn as bin ``2*code + 1``
  so zero phase (bin 255) and +pi stay exact. Codes are sent as their
  difference from the previous channel.
* Format 4: a sketch, the picture the page draws first. One strip holds every
  ``SKETCH_STEP``-th saved integration of a whole bucket, every pair and native
  channel, in coarser steps than format 3: about a sixth of its bytes. The page
  draws the format 3 strips over it as they arrive.
* Format 1 (exact fallback, ``STRIP_FORMAT = 1``): the tile's float32 values,
  and phase bins as uint16.
* ``hover``: one pair's float32 values exactly as the tile's hover companion
  holds them, fetched only on hover. Sun-reference hover values are
  fringe-stopped again in complex128, as the tile; the cached cube is complex64.
  With the night template, hover values come from the stored pair minus its
  template in complex128 (then fringe-stopped for the Sun reference); with a
  delay model, the fringe-stopped values times its correction in complex128.

With ``night`` and ``night_estimator`` in the address (native crosses only)
every cross pair carries V - S, the night template subtracted
(:mod:`.night_mean`); autocorrelation pairs are unchanged. With
``delay_model``, ``delay_window`` and ``delay_digest`` (fringe-stopped native
crosses only) every cross pair also has the delay model fitted over the window
removed (:mod:`.delay_model`).

Pair values follow the cube: V(target, reference), as the server tiles.
No observing, acquisition or persistent writes.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import threading
import time
import zlib
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from typing import Annotated
from urllib.parse import parse_qsl, urlsplit

import anyio
import numpy as np
from fastapi import Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

from .. import vis_ops
from ..collectors.vis import DT_S, STREAM_FULL
from .movie_transport import IMMUTABLE, accepts_gzip, etag_matches, movie_response, not_modified
from .science_array import colour_indices, colour_table, phase, scale_image, MISSING_RGB
from .vis import VisStore
from . import delay_model as delay_models, night_mean
from .visibility_cache import manifest_identity
from .visibility_playback import (CHUNK_SIZE, FORMAT, GRID_S, MAX_INPUTS, ChunkSpec, chunk_validator, overlapping,
                                  parse_chunk, fringe_positions, row_axes, sidereal_times)

# Strip byte format written into every table URL: 3 compact codes, coarse steps;
# 2 compact codes, fine steps; 1 float32 (exact fallback).
# Rules the browser applies that the header does not state, so a change to any
# of them needs a new format number (URLs are immutable in browser caches):
# * phase in formats 2 to 4, with L levels (255, format 4: 63) of n colour bins:
#   code = bin*L // n, drawn as bin (2*code + 1)*n // (2*L); L missing; residuals
#   modulo L + 1 from the previous channel.
# * log codes in formats 2 to 4: value = sign * 10**((origin_db + (m - 2)*step)/db_factor),
#   m = code & 0x7FFF when signed (bit 15 negative), else the code; 0 missing,
#   1 zero; zigzag residuals modulo 2**16 from the previous channel, two byte
#   lanes, most significant first.
# * pair values are V(target, reference): reversed stored pairs conjugated, so
#   imaginary and phase change sign against the stored pair.
# * ``finite`` counts cells with a finite complex visibility, whatever the encoding.
# Hover arithmetic (hover_values) is versioned by HOVER_VERSION instead.
STRIP_FORMAT = 3
SKETCH_FORMAT = 4
SKETCH_STEP = 4  # integrations per one drawn in a sketch
FORMATS = (1, 2, 3, SKETCH_FORMAT)
# Version 4: tables leave out what the page has or can count: the colours
# (frontend stripColours.json) and the frequency of each channel (freq_axis).
# A page built for another version is told to reload.
TABLE_VERSION = 4
STRIP_ROWS = 8  # integrations per strip; divides the 32-integration bucket
PARTS = CHUNK_SIZE // STRIP_ROWS
PHASE_MISSING = 0xFFFF  # format 1 phase bins
PHASE_LEVELS = {2: 255, 3: 255, SKETCH_FORMAT: 63}  # one byte phase codes; the code after the last is missing
PHASE_MISSING8 = 0xFF  # format 2 and 3 phase bins
ENCODINGS = ('amp', 'power', 'real', 'imag', 'phase', 'hover')
HOVER_VIEWS = ('amp', 'real', 'imag', 'phase', 'db', 'linear')
PALETTES = ('magma', 'RdBu_r', 'twilight_shifted')
# Derived tables held. One table is at most about 0.3 MB of Python objects: 24 h
# of stamps (629 floats), 3072 frequencies, about 80 chunk URLs of at most 32
# inputs (0.28 MB measured for 15 and 24 inputs with palettes), plus its
# encoded reply (JSON and gzip, at most about 0.15 MB). All pairs reads one table
# per column and one per column with antennas added to a held matrix (24 h: at
# most 17 columns, twice while a refresh overlaps the old window): 128 hold at
# most about 58 MB.
MANIFEST_ENTRIES = 128
# Encoded History tables held (HISTORY_FIELDS): one board and period each, at most
# about 0.5 MB for seven days.
HISTORY_ENTRIES = 64
# What a History table takes from the movie description besides the strips.
HISTORY_FIELDS = ('first_frame', 'data_first_frame', 'start', 'window_s', 'native_resolution', 'requested_start',
                  'native_available_start', 'retained_start', 'layout', 'membership', 'availability', 'selection',
                  'provisional', 'positions_note', 'not_correlated', 'rewired', 'reindexed', 'frequency_note',
                  'layout_start', 'window_note')
# A table request with an explicit window end maps to its held table this long
# without asking the playback manifest again (about 55 ms per request). A strip
# refused as changed or gone (409, 410) drops every mapping, so the page's
# renewal reads a current table.
ALIAS_S = 60.
# Hover values: version in the header, the reply cache name and the ETag. Bump it
# when hover arithmetic changes; pages that expect another version reject the reply.
HOVER_VERSION = 2
# Strip and strip-table requests holding a worker thread at once: 4 of the 40
# threads of the shared pool (anyio's default limiter). Requests over the bound
# wait on the event loop, holding no thread. With 4 and 2, 1 and 3 browsers load
# no slower than with 16 and 4, and other routes wait less while strips load
# (measured in docs/resources-and-storage.md).
STRIP_THREADS = 4
# Cube reads started by strip requests at once. A request waiting for a read
# already in flight holds no slot; packing has its own two slots (ENCODE_SLOTS).
STRIP_READS = 2
# Strips one joined reply may hold (/array/strip-group).
GROUP_STRIPS = 16
# Seconds of one turn of ReadySketches: it shares a thread with the other prepared replies.
SKETCH_TURN_S = 2.

# Log codes (formats 2 and 3): 0 missing (non-finite), 1 exact zero, else 2 +
# round((dB - CODE_ORIGIN_DB) / step) with dB = factor*log10|x|; signed encodings
# set the top bit for negative values. Magnitudes beyond the code range saturate.
# Steps come from the measured tables in docs/visibility-playback.md. Format 3:
# cross |V| 0.5 dB (approved); cross real and imaginary 0.15 dB, the coarsest
# step that keeps every colour within two palette levels; autocorrelation steps
# at most one colour bin of the narrowest measured panel range. Format 4 is on
# screen for seconds: twice the cross steps, five times the power step.
CODE_ORIGIN_DB = -40.
CODE_MISSING, CODE_ZERO = 0, 1
LOG_CODES = {  # format: encoding: (dB factor, signed, dB step for cross pairs, dB step for autocorrelation pairs)
    2: {'amp': (20, False, 0.05, 0.01),
        'power': (10, True, 0.005, 0.005),
        'real': (20, True, 0.05, 0.05),
        'imag': (20, True, 0.05, 0.05)},
    3: {'amp': (20, False, 0.5, 0.025),
        'power': (10, True, 0.01, 0.01),
        'real': (20, True, 0.15, 0.05),
        'imag': (20, True, 0.15, 0.05)},
    SKETCH_FORMAT: {'amp': (20, False, 1., 0.1),
                    'power': (10, True, 0.05, 0.05),
                    'real': (20, True, 1., 0.5),
                    'imag': (20, True, 1., 0.5)},
}


def strip_part(t):
    """Strip index of stamp ``t`` within its playback bucket, 0..PARTS-1."""
    return min(PARTS - 1, math.floor((t / GRID_S - math.floor(t / GRID_S)) * PARTS))


def strip_gzip(body):
    """Gzip bytes of a strip. Channel differences are noise plus runs of equal
    bytes: matching runs only gives 7-9% fewer bytes than a search for longer
    matches (level 4) in about half the time."""
    z = zlib.compressobj(6, zlib.DEFLATED, 31, zlib.DEF_MEM_LEVEL, zlib.Z_RLE)
    return z.compress(body) + z.flush()


def lanes(codes, nbytes):
    """Most significant byte lane first, each lane over all cells."""
    c = np.ascontiguousarray(codes, dtype='<u4').ravel()
    return b''.join(((c >> (8 * k)) & 0xFF).astype(np.uint8).tobytes() for k in reversed(range(nbytes)))


def float_lanes(values):
    """Little-endian float32 byte lanes 0..3, as the playback byte shuffle."""
    raw = np.ascontiguousarray(values, dtype='<f4').view(np.uint8).reshape(-1, 4)
    return raw.T.copy().tobytes()


def frame(meta, body):
    header = json.dumps(meta, allow_nan=False, separators=(',', ':')).encode()
    header += b' ' * (-len(header) % 4)
    return len(header).to_bytes(4, 'little') + header + body


def log_codes(values, factor, signed, step, origin=CODE_ORIGIN_DB):
    """Fixed logarithmic codes of ``values`` (any shape), uint16."""
    a = np.asarray(values, dtype=float)
    finite = np.isfinite(a)
    magnitude = np.abs(np.where(finite, a, 0.))
    nonzero = magnitude > 0
    top = (0x7FFF if signed else 0xFFFF) - 2
    with np.errstate(divide='ignore'):
        m = np.rint((factor * np.log10(np.where(nonzero, magnitude, 1.)) - origin) / step)
    codes = (np.clip(m, 0, top) + 2).astype(np.uint16)
    if signed:
        codes[finite & (a < 0)] |= 0x8000
    codes[~nonzero] = CODE_ZERO
    codes[~finite] = CODE_MISSING
    return codes


def channel_residuals(codes, bits):
    """Difference from the previous channel (axis 1) modulo 2**bits (at most 8, or 16); zigzag order for 16 bits."""
    d = np.diff(codes.astype(np.int32), axis=1, prepend=0) & ((1 << bits) - 1)
    if bits == 16:
        d = np.where(d > 0x7FFF, d - 0x10000, d)
        d = (d << 1) ^ (d >> 31)
    return d.astype(np.uint16 if bits == 16 else np.uint8)


def hover_values(spec, z, pair, view):
    """One pair's values [time, channel] as the tile's hover companion holds
    them: the stored ascending pair through the tile's own arithmetic."""
    i, j = spec.pairs[pair]
    conjugate = spec.mode == 'cross' and i > j
    return stored_hover(np.conj(z[:, pair]) if conjugate else z[:, pair], view, conjugate)


def exact_hover_values(playback, spec, pair, view):
    """Hover values of one stored pair in complex128: fringe-stopped toward the
    reference source as the tile computes them, with a night window the
    template subtracted first and with a delay model its correction applied
    last (cross pairs). One pair is read, not a second cube."""
    i, j = spec.pairs[pair]
    stored = (min(i, j), max(i, j))
    rows, positions, stamps, night_rows, night_ids, fit_rows, fit_ids = playback.chunk_source(spec)
    store = VisStore(playback.settings, playback.reader)
    try:
        z, t, f, _ = store.series(spec.stream, spec.t0, spec.t1, [stored], allow_full_fallback=False, rows=rows,
                                  row_cache=playback.rows, cache_start=playback.row_window(spec.stream))
    except Exception as exc:
        raise HTTPException(410, 'Saved visibility shard unavailable; reopen history') from exc
    if len(t) != len(stamps) or not np.array_equal(t, stamps):
        raise HTTPException(409, 'Saved timestamps changed; reopen history')
    mask = (f >= spec.fmin) & (f <= spec.fmax)
    z = z[:, :, mask]
    if spec.night and i != j:
        z = night_mean.subtract(z, [stored], playback.night_templates(spec, [stored], night_rows, night_ids), mask)
    if spec.reference != 'raw':
        used = sorted(set(stored))
        rank = {u: k for k, u in enumerate(used)}
        z = vis_ops.fringe_stop_source(spec.reference, z, f[mask], np.asarray([positions[u] for u in used]),
                                    [(rank[stored[0]], rank[stored[1]])], t)
    if spec.delay and i != j:
        fits = playback.delay_corrections(spec, [stored], fit_rows, fit_ids, night_rows, night_ids)
        z = delay_models.apply(z, [stored], fits, mask)
    z = z[:, 0]
    z[~np.isfinite(z)] = complex(np.nan, np.nan)  # as the cube
    return stored_hover(z, view, spec.mode == 'cross' and i > j)


def stored_hover(stored, view, conjugate):
    """Hover values [time, channel] of one stored ascending pair; ``conjugate``
    for V(target, reference) of a reversed pair."""
    if view in ('db', 'linear'):
        a = stored.real
        if view == 'db':
            a = np.asarray(a, dtype=float)
            with np.errstate(invalid='ignore', divide='ignore'):
                a = np.where(a > 0, 10 * np.log10(a), np.nan)
    elif view == 'amp':
        a = np.abs(stored)
    elif view == 'phase':
        a = phase(stored)
        a = -a if conjugate else a
    else:
        a = getattr(stored, view)
        a = -a if conjugate and view == 'imag' else a
    # As HoverStore.put: float32, one NaN, no negative zero.
    values = np.array(a, dtype='<f4', copy=True)
    values[~np.isfinite(values)] = np.nan
    values[values == 0] = 0
    return values


def phase_bins(spec, z):
    """twilight_shifted bin per cell [pair, channel, time] (n = no data), as the tile."""
    n, _ = colour_table('twilight_shifted')
    angles = np.empty((z.shape[1], z.shape[2], z.shape[0]), np.float32)
    for k, (i, j) in enumerate(spec.pairs):
        # As the tile: angle of the stored pair, negated for V(target, reference).
        stored = z[:, k].conj() if i > j else z[:, k]
        values = phase(stored)
        angles[k] = (-values if i > j else values).T
    return colour_indices(angles, -np.pi, np.pi, False, n), n


def pack_strip(spec, z, stamps, *, encoding, fmt=STRIP_FORMAT, pair=None, view=None, hover=None):
    """Header plus body for one strip; ``z`` is the cube [time, pair, channel].
    ``hover(spec, pair, view)`` replaces the cube's hover values (Sun reference)."""
    # Hover bytes do not depend on the strip format; their header carries HOVER_VERSION.
    meta = dict(version=HOVER_VERSION if encoding == 'hover' else fmt, v=spec.v, bucket=spec.bucket, encoding=encoding,
                times=list(stamps), pairs=[list(p) for p in spec.pairs])
    if encoding == 'hover':
        values = hover(spec, pair, view) if hover else hover_values(spec, z, pair, view)
        meta.update(pair=pair, view=view, code='f32', layout='time,channel', shape=list(values.shape))
        return frame(meta, float_lanes(values))
    # Cells with a finite visibility per pair and row: the footer's count in every view.
    meta['finite'] = np.isfinite(z).sum(axis=2).T.tolist()
    # Pair, channel, time: one antenna's channel row is contiguous in time.
    if encoding == 'phase':
        bins, n = phase_bins(spec, z)
        if fmt == 1:
            bins[bins == n] = PHASE_MISSING
            meta.update(code='bin16', bins=n, layout='pair,channel,time', shape=list(bins.shape))
            return frame(meta, lanes(bins, 2))
        # 255 levels halve the palette's 510 bins, drawn as 2*code + 1; zero phase stays exact.
        levels = PHASE_LEVELS[fmt]
        codes = np.where(bins == n, levels, bins.astype(np.int32) * levels // n).astype(np.uint8)
        meta.update(code='bin8', bins=n, layout='pair,channel,time', shape=list(codes.shape), predictor='channel')
        if levels != PHASE_MISSING8:
            meta['levels'] = levels
        return frame(meta, channel_residuals(codes, levels.bit_length()).tobytes())
    # complex64 in, float32 out, as the tile's preview values.
    values = np.moveaxis({'amp': np.abs, 'power': np.real, 'real': np.real, 'imag': np.imag}[encoding](z), 0, -1)
    if fmt == 1:
        meta.update(code='f32', layout='pair,channel,time', shape=list(values.shape))
        return frame(meta, float_lanes(values))
    factor, signed, cross_step, auto_step = LOG_CODES[fmt][encoding]
    steps = [auto_step if i == j else cross_step for i, j in spec.pairs]
    codes = np.stack([log_codes(values[k], factor, signed, step) for k, step in enumerate(steps)])
    meta.update(code='log16', layout='pair,channel,time', shape=list(codes.shape), predictor='channel',
                origin_db=CODE_ORIGIN_DB, db_factor=factor, signed=signed, steps=steps)
    return frame(meta, lanes(channel_residuals(codes, 16), 2))


def check_strip(spec, encoding, fmt, pair, view):
    """Reply-cache name of a valid strip request; 400 before any read otherwise."""
    if spec.resolution != 'full':
        raise HTTPException(400, 'Page strips use native resolution')
    if (fmt == SKETCH_FORMAT) != (spec.step > 1) or spec.step not in (1, SKETCH_STEP) or spec.step > 1 and encoding == 'hover':
        raise HTTPException(400, 'Sampled strips are sketches only')
    if encoding not in ENCODINGS:
        raise HTTPException(400, 'Choose amp/power/real/imag/phase/hover strip encoding')
    if encoding == 'power' and spec.mode != 'auto':
        raise HTTPException(400, 'Power strips require autocorrelations')
    if encoding != 'hover':
        if pair is not None or view:
            raise HTTPException(400, 'Only hover strips take a pair and view')
        return f'strip{fmt}-{encoding}'
    if pair is None or not 0 <= pair < len(spec.pairs) or view not in HOVER_VIEWS:
        raise HTTPException(400, 'Hover strips need one pair index of the strip and a view')
    if view in ('db', 'linear') and spec.mode != 'auto' or view == 'amp' and spec.mode == 'auto':
        raise HTTPException(400, 'Power views are for autocorrelations, amplitude for crosses')
    return f'strip-hover{HOVER_VERSION}-{view}-{pair}'


def colours():
    """The palettes (RGB hex, bin after bin) and colour bars the page draws strips
    with, kept in its own code (frontend src/lib/stripColours.json)."""
    tables = {name: colour_table(name) for name in PALETTES}
    return dict(palettes={name: table[:n].astype(np.uint8).tobytes().hex() for name, (n, table) in tables.items()},
                scales={name: scale_image(name) for name in PALETTES})


def short_axis(table):
    """The table with evenly spaced channel frequencies as first, step and count;
    as it is when that would not give every frequency exactly."""
    freq = table['freq_mhz']
    step = freq[1] - freq[0] if len(freq) > 1 else 0.
    if any(freq[0] + k * step != f for k, f in enumerate(freq)):
        return table
    return {k: v for k, v in table.items() if k != 'freq_mhz'} | dict(freq_axis=[freq[0], step, len(freq)])


def table_body(table):
    """JSON and gzip bytes of a table, as FastAPI's JSONResponse renders the dict."""
    text = json.dumps(short_axis(table), ensure_ascii=False, allow_nan=False, indent=None, separators=(',', ':')).encode()
    return text, gzip.compress(text, compresslevel=6, mtime=0)


def full_axis(reply):
    """A table reply with every channel's frequency, as the page uses it."""
    if 'freq_axis' not in reply:
        return reply
    first, step, count = reply['freq_axis']
    return {k: v for k, v in reply.items() if k != 'freq_axis'} | dict(freq_mhz=[first + k * step for k in range(count)])


class StripManifests:
    """Strip tables derived from playback manifests, in a small LRU."""

    def __init__(self, playback, path):
        self.playback, self.path = playback, path
        self.entries = OrderedDict()
        self.encoded = {}  # key: (JSON bytes, gzip bytes) of a held table, encoded once
        self.histories = OrderedDict()  # movie id: (JSON bytes, gzip bytes) of its History table
        self.flights = {}  # key: Future of a derive in progress
        self.aliases = OrderedDict()  # request selection with an explicit end: (key, monotonic time)
        self.lock = threading.Lock()

    def manifest(self, *, inputs, mode, reference_input, reference, hours, end, fmin, fmax, night=None, night_inputs=None,
                 night_estimator=None, delay_model=None, delay_inputs=None):
        return self.held(inputs=inputs, mode=mode, reference_input=reference_input, reference=reference, hours=hours,
                         end=end, fmin=fmin, fmax=fmax, night=night, night_inputs=night_inputs,
                         night_estimator=night_estimator, delay_model=delay_model, delay_inputs=delay_inputs)[1]

    def reply(self, **selection):
        """JSON and gzip bytes of a table, encoded once while it is held."""
        key, public = self.held(**selection)
        with self.lock:
            body = self.encoded.get(key)
        if body is None:
            body = table_body(public)
            with self.lock:
                if key in self.entries:
                    self.encoded[key] = body
        return body

    def history(self, **selection):
        """JSON and gzip bytes of a History table: the strips and sketches of a whole
        movie (its days and the panel window before them) under ``movie`` with what
        the History window shows of it. The addresses are those of the live page's
        tables, so what the browser has of either serves both."""
        m = self.playback.manifest(resolution='full', defer_limits=True, hold=True, **selection)
        with self.lock:
            body = self.histories.get(m['id'])
            if body is not None:
                self.histories.move_to_end(m['id'])
                return body
        chosen = m['selection']
        table = self.derive(m, chosen['mode'], chosen['reference_input'], chosen['reference'], None, chosen['fmin'], chosen['fmax'])
        movie = {k: m[k] for k in HISTORY_FIELDS if k in m}
        table['movie'] = dict(movie, id=m['id'], inputs=m['inputs'], end=m['end'], lst=sidereal_times(m['times']))
        body = table_body(table)
        with self.lock:
            self.histories[m['id']] = body
            while len(self.histories) > HISTORY_ENTRIES:
                self.histories.popitem(last=False)
        return body

    def renew(self):
        """A strip was refused as changed or gone: tables are asked of the playback manifest again."""
        with self.lock:
            self.aliases.clear()
        self.playback.renew_rows()

    def held(self, *, inputs, mode, reference_input, reference, hours, end, fmin, fmax, night=None, night_inputs=None,
             night_estimator=None, delay_model=None, delay_inputs=None):
        """``night``: 'auto' (the default window rule) or 'start,end' for the
        night template subtracted, with ``night_estimator`` (mean, the default,
        or median); the window is chosen for ``night_inputs`` (default the
        table's antennas and reference), so every table of one view can name
        the same window. ``delay_model`` (linear or phasor): the delay model
        subtracted after fringe-stopping toward ``reference``, fitted around
        its transit (delay_model.choose; the same window for every table of a
        view), ``off`` as absent; its unrecorded antennas are counted over
        ``delay_inputs`` (default the table's antennas and reference)."""
        if mode not in ('auto', 'cross') or not math.isfinite(hours) or not .1 <= hours <= 24:
            raise HTTPException(400, 'Choose autocorrelations or crosses and a 0.1-24 hour window')
        explicit = None
        if night is None and (night_estimator is not None or night_inputs):
            raise HTTPException(400, 'night_estimator and night_inputs need night')
        if night is not None:
            if mode != 'cross':
                raise HTTPException(400, 'The night template applies to cross-correlations only')
            night_estimator = night_mean.parse_estimator(night_estimator or night_mean.DEFAULT_ESTIMATOR)
            if night != 'auto':
                explicit = night_mean.parse_window(night)
            used = set(inputs) | {reference_input}
            night_inputs = tuple(sorted(set(night_inputs) if night_inputs else used))
            if not used <= set(night_inputs) or len(night_inputs) > 48:
                raise HTTPException(400, 'Night template antennas must include the table antennas and reference')
        delay_model = delay_models.requested(delay_model)
        if delay_model is None and delay_inputs:
            raise HTTPException(400, 'delay_inputs needs delay_model')
        if delay_model is not None:
            if mode != 'cross':
                raise HTTPException(400, 'The delay model applies to cross-correlations only')
            if reference == 'raw':
                raise HTTPException(400, delay_models.NEEDS_SOURCE)
            used = set(inputs) | {reference_input}
            delay_inputs = tuple(sorted(set(delay_inputs) if delay_inputs else used))
            if not used <= set(delay_inputs) or len(delay_inputs) > 48:
                raise HTTPException(400, 'Delay model antennas must include the table antennas and reference')
        selection = ((tuple(inputs), mode, reference_input, reference, hours, end, fmin, fmax)
                     + ((night, night_inputs, night_estimator) if night is not None else ())
                     + (('delay', delay_model, delay_inputs) if delay_model is not None else ())) if end is not None else None
        with self.lock:
            alias = self.aliases.get(selection) if selection else None
            if alias and time.monotonic() - alias[1] < ALIAS_S and alias[0] in self.entries:
                self.entries.move_to_end(alias[0])
                return alias[0], self.entries[alias[0]]
        m = self.playback.manifest(inputs=inputs, mode=mode, reference_input=reference_input, reference=reference,
                                   span_days=1, window_hours=24., end=end, fmin=fmin, fmax=fmax,
                                   resolution='full', include_context=False, defer_limits=True, hold=True)
        template = fit = None
        if night is not None:
            template = self.playback.choose_night(night_inputs, float(m['selection']['end']), explicit, night_estimator)
        if delay_model is not None:
            fit = self.playback.choose_fit(reference, float(m['selection']['end']), delay_model, list(delay_inputs))
        # night_inputs and delay_inputs too: the reply's night and delay (unrecorded) are the view's.
        key = ((m['id'], hours) + ((template['window'], template['digest'], template['estimator'], night_inputs) if template else ())
               + (('delay', fit['model'], fit['window'], fit['digest'], fit['inputs']) if fit else ()))
        with self.lock:
            if selection:
                self.aliases[selection] = (key, time.monotonic())
                self.aliases.move_to_end(selection)
                while len(self.aliases) > 2 * MANIFEST_ENTRIES:
                    self.aliases.popitem(last=False)
            if key in self.entries:
                self.entries.move_to_end(key)
                return key, self.entries[key]
            flight = self.flights.get(key)
            owner = flight is None
            if owner:
                flight = self.flights[key] = Future()
        if not owner:
            return key, flight.result()  # one derive per table; concurrent requests wait for it
        try:
            public = self.derive(m, mode, reference_input, reference, hours, fmin, fmax, template, fit)
            with self.lock:
                self.entries[key] = public
                while len(self.entries) > MANIFEST_ENTRIES:
                    self.encoded.pop(self.entries.popitem(last=False)[0], None)
            flight.set_result(public)
            return key, public
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.flights.pop(key, None)

    def derive(self, m, mode, reference_input, reference, hours, fmin, fmax, template=None, fit=None):
        """``hours``: the window before the end, or None for every time of ``m``;
        ``template``: night_mean.choose's window, or None (no subtraction);
        ``fit``: delay_model.choose's fit window, or None (no delay model)."""
        times = np.asarray(m['times'])
        stop = float(m['selection']['end'])
        window_start = float(times[0]) if hours is None else stop - hours * 3600
        first = int(np.searchsorted(times, window_start))
        if first >= len(times):
            raise HTTPException(404, 'No saved integrations in this window')
        # The playback query's own range, so a strip before the window start still finds its rows.
        rows = self.playback.span_rows(STREAM_FULL, float(times[0]), stop, 'full', hold=True)[0]
        if fit:
            # The strips' refusals, before any fit: one dated layout and one channel axis (the
            # manifest holds one axis, so its newest shard gives it).
            delay_models.check_layout(fit['window'], float(times[0]), stop)
            settings = self.playback.settings
            fitted = self.playback.held_axes(STREAM_FULL, *fit['window'], fit['rows'], fit['ids'], 'full')[:3]
            if rows and fitted != row_axes(rows[-1:], 'full', settings.store_root, -math.inf, math.inf)[:3]:
                raise HTTPException(422, f'{delay_models.UNAVAILABLE}: {delay_models.OTHER_CHANNELS}')
        positions = {a['packet_idx']: a['position_enu_m'] for a in m['inputs'] if a['position_enu_m'] is not None}
        base = ChunkSpec('full', 0, 0., 0., tuple(m['selected_inputs']), mode,
                         reference_input if mode == 'cross' else None, reference, float(fmin), float(fmax),
                         night=template['window'] if template else None, estimator=template['estimator'] if template else None,
                         delay=fit['model'] if fit else None, fit=fit['window'] if fit else None,
                         fit_digest=fit['digest'] if fit else None)
        night_ids = template['ids'] if template else None
        fit_ids = fit['ids'] if fit else None
        # Source identity shared by every antenna set: a fringe-stopped reference depends on the whole dated layout.
        layout = sorted([i, *map(float, p)] for i, p in positions.items()) if reference != 'raw' else None
        identities = {}

        def chunk(start, count, step=1, fmt=STRIP_FORMAT):
            # Address of the saved integrations start, start + step, ... below start + count.
            stamps = times[start:start + count:step].tolist()
            t0, t1 = stamps[0], stamps[-1]
            spec = replace(base, bucket=math.floor(t0 / GRID_S), t0=t0, t1=t1, step=step)
            near = overlapping(rows, t0, t1)
            for r in near:
                if id(r) not in identities:
                    identities[id(r)] = manifest_identity(r)
            ids = [identities[id(r)] for r in near]
            spec = replace(spec, v=chunk_validator(spec, near, fringe_positions(spec, positions), ids, night_ids, fit_ids))
            params = [p for k, p in enumerate(spec.params) if k != 4]  # all but the input set
            identity = [FORMAT, params, stamps, layout, ids]
            if template:
                identity += [night_ids, spec.estimator]  # the window itself is in params
            if fit:
                identity += [fit_ids]  # model, window and digest are in params
            source = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()[:24]
            return stamps, dict(count=len(stamps), url=f'{self.path}?{spec.query()}&format={fmt}', v=spec.v, source=source)

        chunks, begin = [], None
        parts = np.asarray([math.floor(t / GRID_S) * PARTS + strip_part(t) for t in times.tolist()])
        edges = np.flatnonzero(np.r_[True, parts[1:] != parts[:-1]])
        for start, count in zip(edges.tolist(), np.diff(np.r_[edges, len(times)]).tolist()):
            if start + count <= first:
                continue  # wholly before the window
            begin = start if begin is None else begin
            chunks.append(dict(first=start - begin, **chunk(start, count)[1]))
        sketch = dict(step=SKETCH_STEP, times=[], chunks=[])
        buckets = np.floor(times / GRID_S)
        edges = np.flatnonzero(np.r_[True, buckets[1:] != buckets[:-1]])
        for start, count in zip(edges.tolist(), np.diff(np.r_[edges, len(times)]).tolist()):
            if start + count > begin:
                stamps, entry = chunk(start, count, SKETCH_STEP, SKETCH_FORMAT)
                sketch['chunks'].append(dict(first=len(sketch['times']), **entry))
                sketch['times'] += stamps
        identity = ([m['id'], hours, STRIP_FORMAT] + ([list(template['window']), template['digest'], template['estimator']]
                                                      if template else [])
                    + (['delay', fit['model'], list(fit['window']), fit['digest']] if fit else []))
        extra = dict(night=template['public']) if template else {}
        boundary = m.get('layout_start')
        if hours is not None and boundary is not None and window_start < boundary:
            from .science import rolling_note
            extra.update(layout_start=boundary,
                         window_note=rolling_note(window_start, boundary, stop, first=float(times[first])))
        if fit:
            # Each cross pair's fit and its quality, computed once here and held for the strips.
            crosses = sorted({tuple(sorted(p)) for p in m['pairs'] if p[0] != p[1]})
            fits = self.playback.delay_corrections(base, crosses, fit['rows'], fit['ids'],
                                                   template['rows'] if template else None, night_ids)
            extra['delay'] = dict(fit['public'], baselines=delay_models.baselines(fits))
        return dict(version=TABLE_VERSION, format=STRIP_FORMAT,
                    id=hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24],
                    inputs=m['selected_inputs'], pairs=m['pairs'], mode=mode,
                    reference_input=reference_input if mode == 'cross' else None, reference=reference,
                    times=times[begin:].tolist(), first=first - begin, end=stop, window_start=window_start,
                    hours=hours, integration_s=DT_S, freq_mhz=m['freq_mhz'],
                    channel_width_mhz=m['channel_width_mhz'], chunks=chunks, strip_rows=STRIP_ROWS,
                    missing_rgb=list(MISSING_RGB), sketch=sketch,
                    codes=dict(phase_missing=PHASE_MISSING, phase_missing8=PHASE_MISSING8), **extra)


@dataclass
class StripQuery:
    """Query parameters every strip of one table and quantity shares."""
    inputs: str = ''
    mode: str = 'cross'
    reference_input: int | None = None
    reference: str = 'raw'
    resolution: str = 'full'
    fmin: float = 390.625
    fmax: float = 484.375
    encoding: str = ''
    format: int = 0
    night: str | None = None
    night_estimator: str | None = None
    delay_model: str | None = None
    delay_window: str | None = None
    delay_digest: str | None = None
    step: int = 1

    def spec(self, bucket, t0, t1, v):
        if bucket is None or t0 is None or t1 is None or self.format not in FORMATS:
            raise HTTPException(400, 'This waterfall strip address is from an older page; reload the page')
        return parse_chunk(bucket=bucket, t0=t0, t1=t1, inputs=self.inputs, mode=self.mode, reference_input=self.reference_input,
                           reference=self.reference, resolution=self.resolution, fmin=self.fmin, fmax=self.fmax, v=v,
                           night=self.night, night_estimator=self.night_estimator, delay_model=self.delay_model,
                           delay_window=self.delay_window, delay_digest=self.delay_digest, step=self.step)


def strip_spec(url):
    """The chunk a table's strip URL names."""
    q = dict(parse_qsl(urlsplit(url).query))
    q.pop('format')
    q.update({k: int(q[k]) for k in ('bucket', 'step', 'reference_input') if k in q}, **{k: float(q[k]) for k in ('t0', 't1', 'fmin', 'fmax')})
    return parse_chunk(**{'reference_input': None, **q})


def group_specs(query, parts):
    """Strips of a joined request; each part is ``bucket,t0,t1,v``."""
    if not 1 <= len(parts) <= GROUP_STRIPS:
        raise HTTPException(400, f'Ask for 1 to {GROUP_STRIPS} strips at once')
    specs = []
    for part in parts:
        try:
            bucket, t0, t1, v = part.split(',')
            address = int(bucket), float(t0), float(t1), v
        except ValueError:
            raise HTTPException(400, 'Invalid strip in a joined request') from None
        specs.append(query.spec(*address))
    return specs


def page_sets(inputs, chosen, limit=MAX_INPUTS):
    """The input sets the page asks strips for: all of ``chosen`` up to
    ``limit``, else one per board (slot) by ADC, larger boards in parts
    (frontend provisionalInputs.ts, boardBlocks)."""
    if len(chosen) <= limit:
        return [sorted(chosen)] if chosen else []
    boards = {}
    for a in sorted(inputs, key=lambda a: (a.get('slot') or '?', a.get('adc') or 0, a['packet_idx'])):
        if a['packet_idx'] in chosen:
            boards.setdefault(a.get('slot') or '?', []).append(a['packet_idx'])
    return [sorted(b[k:k + limit]) for b in boards.values() for k in range(0, len(b), limit)]


class ReadySketches:
    """Makes the tables and sketches of the default waterfalls of every board as
    data arrives: cross amplitude, then cross phase, then autocorrelation power.
    ``opening()`` gives the gzipped snapshot the Visibilities page opens with.
    One call works for about ``SKETCH_TURN_S``; replies still held cost nothing,
    dropped ones are made again."""
    WANTED = (('cross', 'amp'), ('cross', 'phase'), ('auto', 'power'))

    def __init__(self, manifests, playback, opening):
        self.manifests, self.playback, self.opening = manifests, playback, opening
        self.body, self.specs = None, []

    def list_specs(self, view):
        sets = page_sets(view['inputs'], set(view['default_inputs']))
        tables = {}
        for mode in ('cross', 'auto'):
            for k, inputs in enumerate(sets):
                selection = dict(inputs=inputs, mode=mode, reference_input=view['reference_input'], reference='raw', hours=24.,
                                 end=view['t1'], fmin=390.625, fmax=484.375)
                self.manifests.reply(**selection)
                tables[mode, k] = self.manifests.manifest(**selection)
        # Newest first within a board, as the page asks for them.
        return [(strip_spec(c['url']), encoding) for mode, encoding in self.WANTED for k in range(len(sets))
                for c in reversed(tables[mode, k]['sketch']['chunks'])]

    def prepare(self):
        try:
            body = self.opening()
        except HTTPException as exc:
            if exc.status_code == 404:  # no visibilities saved yet
                return
            raise
        if body != self.body:
            self.specs = self.list_specs(json.loads(gzip.decompress(body)))
            self.body = body
        stop = time.monotonic() + SKETCH_TURN_S
        for spec, encoding in self.specs:
            if time.monotonic() > stop:
                break
            self.playback.wire(spec, check_strip(spec, encoding, SKETCH_FORMAT, None, ''), False,
                               packer=partial(pack_strip, encoding=encoding, fmt=SKETCH_FORMAT), zipper=strip_gzip)


def register_routes(router, playback, opening=None):
    path = f'{router.prefix}/array/strip'
    manifests = StripManifests(playback, path)
    if opening is not None:
        router.prepare_sketches = ReadySketches(manifests, playback, opening).prepare
    threads = anyio.CapacityLimiter(STRIP_THREADS)
    reads = threading.BoundedSemaphore(STRIP_READS)

    async def in_thread(work):
        # Wait for a strip thread on the event loop, then run in the shared pool.
        async with threads:
            return await anyio.to_thread.run_sync(work)

    def ids(text):
        try:
            if len(text) > 160:
                raise ValueError()
            return [int(s) for s in text.split(',')]
        except ValueError:
            raise HTTPException(400, 'Use comma-separated packet input IDs')

    def table_reply(request, body):
        text, packed = body
        if accepts_gzip(request):
            return Response(packed, media_type='application/json', headers={'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'})
        return Response(text, media_type='application/json', headers={'Vary': 'Accept-Encoding'})

    def table(request, inputs, mode, reference_input, reference, hours, end, fmin, fmax, night, night_inputs, night_estimator,
              delay_model=None, delay_inputs=None):
        selected = ids(inputs)
        night_set = ids(night_inputs) if night_inputs else None
        delay_set = ids(delay_inputs) if delay_inputs else None
        extra = {k: x for k, x in dict(night=night, night_inputs=night_set, night_estimator=night_estimator,
                                       delay_model=delay_model, delay_inputs=delay_set).items() if x is not None}
        # Encoded and compressed here, in the worker thread, not on the event loop.
        return table_reply(request, manifests.reply(inputs=selected, mode=mode, reference_input=reference_input, reference=reference,
                                                    hours=hours, end=end, fmin=fmin, fmax=fmax, **extra))

    @router.get('/array/strips')
    async def strips(request: Request, inputs: str, mode: str = 'cross', reference_input: int = 8, reference: str = 'raw',
                     hours: float = 24.0, end: float | None = None, fmin: float = 390.625, fmax: float = 484.375,
                     night: str | None = None, night_inputs: str | None = None, night_estimator: str | None = None,
                     delay_model: str | None = None, delay_inputs: str | None = None):
        return await in_thread(partial(table, request, inputs, mode, reference_input, reference, hours, end, fmin, fmax,
                                       night, night_inputs, night_estimator, delay_model, delay_inputs))

    @router.get('/array/history-strips')
    async def history_strips(request: Request, inputs: str, mode: str = 'cross', reference_input: int = 8, reference: str = 'raw',
                             span_days: int = 1, window_hours: float = 24., include_context: bool = True, end: float | None = None,
                             fmin: float = 390.625, fmax: float = 484.375):
        """Strip table of the History window: ``span_days`` up to ``end`` and the
        panel window before them."""
        def work():
            return table_reply(request, manifests.history(
                inputs=ids(inputs), mode=mode, reference_input=reference_input, reference=reference, span_days=span_days,
                window_hours=window_hours, include_context=include_context, end=end, fmin=fmin, fmax=fmax))
        return await in_thread(work)

    def packer(q, pair=None, view=''):
        exact = q.reference != 'raw' or q.night is not None
        hover = partial(exact_hover_values, playback) if q.encoding == 'hover' and exact else None
        return partial(pack_strip, encoding=q.encoding, fmt=q.format, pair=pair, view=view or None, hover=hover)

    @contextmanager
    def renewing():
        # A strip refused as changed or gone: tables are asked for again.
        try:
            yield
        except HTTPException as exc:
            if exc.status_code in (409, 410):
                manifests.renew()
            raise

    @router.get('/array/strip')
    async def strip(request: Request, q: Annotated[StripQuery, Depends()], bucket: int | None = None, t0: float | None = None,
                    t1: float | None = None, v: str = '', pair: int | None = None, view: str = ''):
        return await in_thread(partial(strip_reply, request, q, bucket, t0, t1, v, pair, view))

    def strip_reply(request, q, bucket, t0, t1, v, pair, view):
        spec = q.spec(bucket, t0, t1, v)
        name = check_strip(spec, q.encoding, q.format, pair, view)
        etag = f'W/"{spec.v}-{name}"'
        with renewing():
            if etag_matches(request, etag):
                # Same conditions as a full reply: content held, or source unchanged.
                if not playback.cached(spec, name, False):
                    playback.chunk_rows(spec)
                return not_modified(etag)
            work = dict(packer=packer(q, pair, view), slots=reads)
            if accepts_gzip(request):
                return movie_response(playback.wire(spec, name, False, zipper=strip_gzip, **work), request, compressed=True,
                                      cache_control=IMMUTABLE, etag=etag)
            return movie_response(playback.batch(spec, name, False, **work), request, cache_control=IMMUTABLE, etag=etag)

    @router.get('/array/strip-group')
    async def strip_group(q: Annotated[StripQuery, Depends()], part: Annotated[list[str], Query()] = []):
        """Several strips of one table in one reply, in the order asked: for each
        its gzip size (uint32, little endian) and its gzip bytes, as
        ``/array/strip`` sends them. Strips are sent as they are ready, and each
        takes its own turn for a strip thread. A strip that fails after the first
        ends the reply: the page asks for the missing ones by themselves, which
        gives the reason."""
        specs = group_specs(q, part)
        names = [check_strip(spec, q.encoding, q.format, None, '') for spec in specs]

        def packed(spec, name):
            with renewing():
                data = playback.wire(spec, name, False, packer=packer(q), slots=reads, zipper=strip_gzip)
            return len(data).to_bytes(4, 'little') + data

        first = await in_thread(partial(packed, specs[0], names[0]))

        async def body():
            yield first
            for spec, name in zip(specs[1:], names[1:]):
                try:
                    data = await in_thread(partial(packed, spec, name))
                except HTTPException:
                    return
                yield data

        # The page keeps the strips in its own store, one by one.
        return StreamingResponse(body(), media_type='application/octet-stream', headers={'Cache-Control': 'no-store'})

    return manifests
