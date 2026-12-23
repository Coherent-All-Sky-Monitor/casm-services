"""Night template of cross-correlations (the static crosstalk term), subtracted on request.

The template S_ij(f) of a stored cross pair (i < j) is one per-channel
statistic of the stored visibility V_ij(t, f) over a quiet window, from finite
samples only (:func:`estimate`): the complex mean (default) or the median of
the real and imaginary parts, as the operator chooses. A channel with fewer
than ``minimum`` finite samples has no template, and its subtracted cells are
missing rather than unsubtracted. V' = V - S is formed in complex128 on the
stored pair before display conjugation and before Sun fringe-stopping, the
order of the calibration solve (bf_weights_generator ``solve_calibration``
subtracts the static, then fringe-stops). Autocorrelations are never changed.

The default window is the night-window table's (:mod:`.night_window`: 120
min of dark time with the lowest Cyg A and Cas A score, precomputed for OVRO)
for the most recent night whose window ends by the display window's end, lies
in retained data and holds at least ``MIN_FRACTION`` of its expected
integrations for every selected antenna; older nights are tried while their
window is retained. The operator can request a window (Unix start and end).

Templates are held per stored pair, window, source shard identities and
estimator in a byte-bounded LRU (``TEMPLATE_BYTES``), computed once per key at
a time. Nothing is written and nothing is acquired.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import warnings
from collections import OrderedDict
from concurrent.futures import Future
from datetime import datetime, timedelta

import numpy as np
from fastapi import HTTPException

from ..collectors.vis import DT_S
from . import night_window
from .calibration_planning import LOCAL, SUN_LIMIT_DEG

# Template statistics the operator chooses from; the name enters URLs,
# validators, source hashes and cache keys.
ESTIMATORS = ('mean', 'median')
DEFAULT_ESTIMATOR = 'mean'
# Integrations a window needs, per selected antenna, and finite samples a
# channel needs: this fraction of the window's duration over the integration time.
MIN_FRACTION = .8
# Requested windows: shortest (the short-night floor of the table) and longest (bounds one template read).
MIN_WINDOW_S = 60 * 60.
MAX_WINDOW_S = 3 * 3600.
# Nights tried back from the display window's end (native retention is 3 days).
LOOKBACK_DAYS = 8
# Template cache: about 48 KiB per stored pair (3072 complex128 channels); 64 MiB
# holds 1,300 pair windows, All pairs of 15 antennas (105 crosses) for 12 windows.
TEMPLATE_BYTES = 64 * 1024**2
ENTRY_OVERHEAD = 1024
# Cross pairs read together for one template computation: 79 integrations x 16
# pairs x 3072 channels of complex64 is 31 MB at most; the median holds about
# three float64 copies of one component (93 MB) while it runs.
TEMPLATE_BATCH = 16
UNAVAILABLE = 'Night template unavailable'
# Refusals of one chunk (422: the browser shows them, no table renewal); the
# frontend matches EXPIRED (nightTemplate.ts) to fall back to the automatic window.
LAYOUT_CHANGED = 'antenna layout changed after the template night, set a window after the change'
OTHER_CHANNELS = 'the template night was recorded with other frequency channels, set a window recorded with the current ones'
EXPIRED = 'the requested window starts before the oldest retained data'


def estimate(z, minimum, estimator=DEFAULT_ESTIMATOR):
    """Template [pair, channel] complex128 of ``z`` [time, pair, channel] from
    its finite samples: ``mean``, the complex mean summed in time order in
    complex128; ``median``, the median of the real and of the imaginary parts in
    float64. NaN where a channel has fewer than ``minimum`` finite samples."""
    finite = np.isfinite(z)
    count = finite.sum(axis=0)
    if estimator == 'mean':
        total = np.zeros(z.shape[1:], np.complex128)
        for k in range(len(z)):
            total += np.where(finite[k], z[k], 0)
        with np.errstate(invalid='ignore', divide='ignore'):
            out = total / count
    elif estimator == 'median':
        out = np.empty(z.shape[1:], np.complex128)
        for part, take in ((0, np.real), (1, np.imag)):
            x = np.where(finite, take(z).astype(np.float64), np.nan)
            with np.errstate(invalid='ignore'), warnings.catch_warnings():
                warnings.simplefilter('ignore', RuntimeWarning)  # all-NaN channels
                value = np.nanmedian(x, axis=0)
            if part:
                out.imag = value
            else:
                out.real = value
    else:
        raise ValueError(f'unknown estimator {estimator!r}')
    out[count < minimum] = complex(np.nan, np.nan)
    return out


def parse_estimator(text):
    """``mean`` or ``median``; 400 otherwise."""
    if text not in ESTIMATORS:
        raise HTTPException(400, 'The night template statistic is mean or median')
    return text


def minimum(window):
    """Integrations (and finite samples per channel) a window needs."""
    return math.ceil(MIN_FRACTION * (window[1] - window[0]) / DT_S)


def parse_window(text):
    """``start,end`` in Unix seconds; 400 unless finite, increasing and 60 min to 3 h long."""
    try:
        t0, t1 = (float(x) for x in str(text).split(','))
    except ValueError:
        raise HTTPException(400, 'Give the night template window as start,end in Unix seconds')
    if not (math.isfinite(t0) and math.isfinite(t1) and MIN_WINDOW_S <= t1 - t0 <= MAX_WINDOW_S):
        raise HTTPException(400, 'A night template window is 60 minutes to 3 hours long')
    return t0, t1


def window_query(window):
    """Canonical text of a window in a URL: shortest round-trip floats."""
    return f'{window[0]!r},{window[1]!r}'


def digest(ids):
    return hashlib.sha256(json.dumps(ids, separators=(',', ':')).encode()).hexdigest()[:24]


def recorded(rows, inputs, window):
    """The ``inputs`` that some shard with stamps in ``window`` holds. Shards
    list the collector's wired inputs when written; an input wired later is in
    none of the night's shards, and its baselines have no template (missing)."""
    held = set()
    for r in rows:
        meta = r.get('meta') or {}
        if any(window[0] <= float(t) <= window[1] for t in (meta.get('t') or [r['t0']])):
            held |= set(meta.get('inputs') or ())
    return sorted(set(inputs) & held)


def covered(rows, inputs, window):
    """Saved integrations in ``window`` from shards that hold every one of
    ``inputs`` recorded in the window (:func:`recorded`); 0 if none is."""
    need = set(recorded(rows, inputs, window))
    if not need:
        return 0
    return sum(1 for r in rows if need <= set((r.get('meta') or {}).get('inputs') or ())
               for t in ((r.get('meta') or {}).get('t') or [r['t0']]) if window[0] <= float(t) <= window[1])


def check_layout(window, t0, t1):
    """422 unless the night window and [t0, t1] (Unix s) share one dated layout:
    templates are keyed by stored packet pair, which a new layout can reassign."""
    from .science import select_layout
    try:
        night = select_layout(*window)['id']
    except HTTPException:
        night = None  # no dated layout covers the window, or it spans a change
    if night != select_layout(t0, t1)['id']:
        raise HTTPException(422, f'{UNAVAILABLE}: {LAYOUT_CHANGED}')


def pt(t):
    """Unix time as 'Dec 4 09:31 PT'."""
    d = datetime.fromtimestamp(t, LOCAL)
    return f'{d:%b} {d.day} {d:%H:%M} PT'


def chosen(window, rows, inputs, count, need, estimator, **public):
    from .visibility_cache import manifest_identity
    ids = [manifest_identity(r) for r in rows]
    absent = sorted(set(inputs) - set(recorded(rows, inputs, window)))
    return dict(window=(float(window[0]), float(window[1])), rows=rows, ids=ids, digest=digest(ids), estimator=estimator,
                public=dict(start=float(window[0]), end=float(window[1]), integrations=count,
                            expected=round((window[1] - window[0]) / DT_S, 2), minimum=need, estimator=estimator,
                            minutes=round((window[1] - window[0]) / 60), sun_limit_deg=SUN_LIMIT_DEG,
                            inputs=sorted(set(inputs)), unrecorded=absent, **public))


def choose(shards, stream, inputs, end, start, explicit=None, estimator=DEFAULT_ESTIMATOR):
    """The template window for ``inputs``. ``end`` is the display window's end,
    ``start`` the oldest retained stamp. Default: the table window
    (:mod:`.night_window`) of the latest night whose window ends by ``end``,
    lies in retained data and holds MIN_FRACTION of its expected integrations
    for every one of ``inputs``, else the night before (a table lookup, no
    ephemeris). ``explicit`` (start, end) must lie in retained data and hold
    MIN_FRACTION; its elevations come from the ephemeris, with warnings.
    Returns the window, its shard rows and identities, the estimator and what
    the operator line states; 404 with the reason when no window qualifies."""
    if explicit is not None:
        if explicit[0] < start:
            raise HTTPException(404, f'{UNAVAILABLE}: {EXPIRED} ({pt(start)})')
        if explicit[1] > end:
            raise HTTPException(404, f'{UNAVAILABLE}: the requested window ends after the newest data ({pt(end)})')
        rows = shards.list(stream, t0=explicit[0], t1=explicit[1])
        count, need = covered(rows, inputs, explicit), minimum(explicit)
        if count < need:
            raise HTTPException(404, f'{UNAVAILABLE}: the requested window holds {count} of the {need} integrations '
                                     'needed for these antennas')
        altitude = night_window.explicit_altitudes(explicit)
        return chosen(explicit, rows, inputs, count, need, estimator, rule='explicit', target_minutes=None,
                      short_night=False, dark_minutes=None, score_jy=None, altitude_range_deg=altitude,
                      warnings=night_window.warnings_of(altitude))
    morning = night_window.morning_of(end)
    for back in range(LOOKBACK_DAYS):
        found = night_window.lookup(morning - timedelta(days=back))
        if found is None:
            continue  # no dark stretch of SHORT_MINUTES that night
        window, row = found[:2], found[2]
        if window[1] > end:
            continue  # tonight's window has not ended
        if window[0] < start:
            break  # older nights are not retained either
        rows = shards.list(stream, t0=window[0], t1=window[1])
        count, need = covered(rows, inputs, window), minimum(window)
        if count >= need:
            return chosen(window, rows, inputs, count, need, estimator, rule='table',
                          target_minutes=night_window.TARGET_MINUTES, short_night=row['short_night'],
                          dark_minutes=row['dark_minutes'], score_jy=row['score_jy'],
                          altitude_range_deg={s: row[s] for s in night_window.RANGES}, warnings=[])
    raise HTTPException(404, f'{UNAVAILABLE}: no night window in the retained data holds {round(100 * MIN_FRACTION)}% '
                             'of its integrations for these antennas')


def frozen_copy(value):
    """A read-only copy: a view of the batch array would pin all of it, uncounted."""
    value = np.array(value, copy=True)
    value.flags.writeable = False
    return value


class TemplateCache:
    """Templates by key, byte-bounded LRU; one computation per key at a time.
    ``copy`` makes the held value (anything with ``nbytes``) from a computed one."""

    def __init__(self, limit=TEMPLATE_BYTES, copy=frozen_copy):
        self.limit, self.bytes = limit, 0
        self.copy = copy
        self.entries = OrderedDict()
        self.flights = {}
        self.lock = threading.Lock()

    def get(self, base, pairs, read):
        """{pair: template} for ``pairs``; ``read(batch)`` computes missing ones
        as {pair: array}. Keys are ``base + (pair,)``. A pair another caller is
        computing is waited for after this caller's own pairs are done."""
        out, mine, waits = {}, [], {}
        with self.lock:
            for p in pairs:
                key = base + (p,)
                if key in self.entries:
                    self.entries.move_to_end(key)
                    out[p] = self.entries[key]
                elif key in self.flights:
                    waits[p] = self.flights[key]
                else:
                    self.flights[key] = Future()
                    mine.append(p)
        try:
            for k in range(0, len(mine), TEMPLATE_BATCH):
                batch = mine[k:k + TEMPLATE_BATCH]
                values = read(batch)
                with self.lock:
                    for p in batch:
                        key, value = base + (p,), self.copy(values[p])
                        if key not in self.entries:
                            self.entries[key] = value
                            self.bytes += value.nbytes + ENTRY_OVERHEAD
                        self.flights.pop(key).set_result(value)
                        out[p] = value
                    while self.bytes > self.limit and self.entries:
                        _, old = self.entries.popitem(last=False)
                        self.bytes -= old.nbytes + ENTRY_OVERHEAD
        except BaseException as exc:
            with self.lock:
                for p in mine:
                    flight = self.flights.pop(base + (p,), None)
                    if flight is not None:
                        flight.set_exception(exc)
            raise
        for p, flight in waits.items():
            out[p] = flight.result()
        return out

    def stats(self):
        with self.lock:
            return dict(bytes=self.bytes, entries=len(self.entries), flights=len(self.flights), limit=self.limit)


TEMPLATES = TemplateCache()


def subtract(z, pairs, templates, mask):
    """complex128 copy of ``z`` [time, pair, channel] with each cross pair's
    template (stored pair, over the stored channels; ``mask`` selects ``z``'s
    channels) subtracted; autocorrelations unchanged."""
    out = np.asarray(z, dtype=np.complex128).copy()
    for k, (i, j) in enumerate(pairs):
        if i != j:
            out[:, k] -= templates[(min(i, j), max(i, j))][mask]
    return out
