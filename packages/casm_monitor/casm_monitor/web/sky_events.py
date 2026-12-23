"""Sun, Cyg A, Cas A and Tau A elevation, rise, transit and set at OVRO, for the elevation strip under the
Visibilities dynamic spectra.

Elevation is the geometric elevation of the source centre (astropy AltAz at
OVRO, no refraction; ``casm_vis_analysis.sources.source_altaz``), the
convention of the Calibration tab and of the fringe-stop elevation line
(``calibration_planning.reference_altitude``: below the horizon means
elevation < 0). Rise and set are the 0 deg crossings; a transit is the
elevation maximum (``calibration_checks.transit_center``'s rule); a lower
transit the minimum. Cas A never sets at OVRO (lowest about 6 deg), so it has
upper and lower transits only; Sun, Cyg A and Tau A have rise, transit and set.

Events and 5 min elevation samples are computed once per UTC day (bounded LRU,
one computation per day at a time) under the shared offline-ephemeris lock,
never on the event loop.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
from collections import OrderedDict
from concurrent.futures import Future
from functools import partial

import anyio
import numpy as np
from fastapi import HTTPException, Request, Response

from .calibration_planning import offline_ephemeris
from .movie_transport import etag_matches, not_modified

# Source id (frontend and fringe-stop name), catalogue name and the kinds emitted.
SOURCES = (('sun', 'sun', ('rise', 'transit', 'set')),
           ('cyg-a', 'cyg_a', ('rise', 'transit', 'set')),
           ('cas-a', 'cas_a', ('transit', 'lower_transit')),
           ('tau-a', 'tau_a', ('rise', 'transit', 'set')))
VERSION = 3
DAY_S = 86400
STEP_S = 300.     # coarse elevation samples, also the reply's elevation samples
FINE_S = 30.      # refinement samples around each candidate event
PAD_S = 3600.     # samples beyond each UTC day, so events at its edges are found
SAMPLES = int(DAY_S // STEP_S) + 1  # held per day: its start to the next day's start
MAX_SPAN_S = 8 * DAY_S
# Unix range accepted (2000-01-01 to 2100-01-01 UTC): the offline IERS tables cover it.
MIN_T, MAX_T = 946684800., 4102444800.
DAYS = 32         # days held; a request covers at most 9
THREADS = 2       # route worker threads; the ephemeris lock serialises the work anyway
CACHE_CONTROL = 'private, max-age=86400'

_LOCK = threading.Lock()  # guards _DAYS and _FLIGHTS only; never held across the ephemeris
_DAYS: OrderedDict[int, dict] = OrderedDict()
_FLIGHTS: dict[int, Future] = {}


def _elevations(name, times):
    from casm_vis_analysis.sources import source_altaz
    return np.asarray(source_altaz(name, np.asarray(times, float))[0], float)


def _candidates(t, alt):
    """Coarse candidates: (kind, k) with the event between samples k and k + 1
    (crossings) or near sample k (extrema)."""
    up = alt >= 0
    out = [('rise' if up[k + 1] else 'set', k) for k in np.flatnonzero(up[1:] != up[:-1])]
    inner = np.arange(1, len(alt) - 1)
    out += [('transit', k) for k in inner[(alt[inner] > alt[inner - 1]) & (alt[inner] >= alt[inner + 1])]]
    out += [('lower_transit', k) for k in inner[(alt[inner] < alt[inner - 1]) & (alt[inner] <= alt[inner + 1])]]
    return out


def _refine(kind, t, k, ft, fa):
    """Event time and elevation from the fine samples ``ft``, ``fa`` around candidate ``k``."""
    if kind in ('rise', 'set'):
        up = fa >= 0
        j = int(np.flatnonzero(up[1:] != up[:-1])[0])
        a, b = fa[j], fa[j + 1]
        time = ft[j] + FINE_S * a / (a - b)
        return float(time), 0.
    j = int(np.argmax(fa) if kind == 'transit' else np.argmin(fa))
    j = min(max(j, 1), len(fa) - 2)
    a, b, c = fa[j - 1], fa[j], fa[j + 1]
    curve = a - 2 * b + c
    offset = 0. if curve == 0 else .5 * (a - c) / curve
    return float(ft[j] + offset * FINE_S), float(b - .25 * (a - c) * offset)


def _compute_day(day):
    """Events of UTC day ``day`` (Unix // 86400) and its elevations every STEP_S from its start to the next
    day's start (deg, 2 decimals): {source: {up_at_start, events: [(kind, time, deg)], samples}}."""
    d0 = day * DAY_S
    t = np.arange(d0 - PAD_S, d0 + DAY_S + PAD_S + STEP_S / 2, STEP_S)
    start = int(round(PAD_S / STEP_S))  # sample at d0
    out = {}
    with offline_ephemeris():
        for source, name, kinds in SOURCES:
            alt = _elevations(name, t)
            found = [(kind, k) for kind, k in _candidates(t, alt) if kind in kinds]
            # One refinement call per source: FINE_S samples over the bracket of each candidate.
            grids = [t[k] + np.arange(0., STEP_S + FINE_S / 2, FINE_S) if kind in ('rise', 'set')
                     else t[k] + np.arange(-STEP_S, STEP_S + FINE_S / 2, FINE_S) for kind, k in found]
            fine = _elevations(name, np.concatenate(grids)) if grids else np.empty(0)
            events, at = [], 0
            for (kind, k), grid in zip(found, grids):
                time, deg = _refine(kind, t, k, grid, fine[at:at + len(grid)])
                at += len(grid)
                if d0 <= time < d0 + DAY_S:
                    events.append((kind, time, deg))
            out[source] = dict(up_at_start=bool(alt[start] >= 0), events=sorted(events, key=lambda e: e[1]),
                               samples=tuple(round(float(a), 2) for a in alt[start:start + SAMPLES]))
    return out


def day_events(day):
    """One UTC day's events, computed once (concurrent callers share one computation or its error)."""
    with _LOCK:
        held = _DAYS.get(day)
        if held is not None:
            _DAYS.move_to_end(day)
            return held
        flight = _FLIGHTS.get(day)
        owner = flight is None
        if owner:
            flight = _FLIGHTS[day] = Future()
    if not owner:
        return flight.result()
    try:
        value = _compute_day(day)
    except BaseException as exc:
        with _LOCK:
            _FLIGHTS.pop(day, None)
        flight.set_exception(exc)
        raise
    with _LOCK:
        _DAYS[day] = value
        _DAYS.move_to_end(day)
        while len(_DAYS) > DAYS:
            _DAYS.popitem(last=False)
        _FLIGHTS.pop(day, None)
    flight.set_result(value)
    return value


def check_span(start, end):
    """(start, end) as floats, or 400 with the reason."""
    if start is None or end is None or not (math.isfinite(start) and math.isfinite(end)):
        raise HTTPException(400, 'Give finite Unix start and end times')
    if end <= start:
        raise HTTPException(400, 'The end must be after the start')
    if end - start > MAX_SPAN_S:
        raise HTTPException(400, 'A sky-event span is at most 8 days')
    if start < MIN_T or end > MAX_T:
        raise HTTPException(400, 'Times must fall between 2000 and 2100')
    return float(start), float(end)


def events(start, end):
    """Events with start <= time <= end, each source's up intervals clipped to the span, and its
    elevations every STEP_S from the last sample at or before ``start`` to the first at or after ``end``."""
    start, end = check_span(start, end)
    days = range(int(start // DAY_S), int(end // DAY_S) + 1)
    held = [day_events(d) for d in days]
    out, up = [], {}
    for source, _, _ in SOURCES:
        spans, state, since = [], None, start
        for day in held:
            track = day[source]
            if state is None:
                state = track['up_at_start']
                # Events of the first day before the span set the state at its start.
                for kind, time, _ in track['events']:
                    if time < start and kind in ('rise', 'set'):
                        state = kind == 'rise'
            for kind, time, deg in track['events']:
                if not start <= time <= end:
                    continue
                out.append(dict(source=source, kind=kind, time=round(time, 1), elevation_deg=round(deg, 1)))
                if kind == 'rise' and not state:
                    state, since = True, time
                elif kind == 'set' and state:
                    spans.append([round(since, 1), round(time, 1)])
                    state = False
        if state:
            spans.append([round(since, 1), round(end, 1)])
        up[source] = spans
    out.sort(key=lambda e: (e['time'], e['source']))
    # Day boundaries are sample times: each held day gives its samples but the last, the final day all.
    first, last = math.floor(start / STEP_S) * STEP_S, math.ceil(end / STEP_S) * STEP_S
    at = int(round((first - days[0] * DAY_S) / STEP_S))
    count = int(round((last - first) / STEP_S)) + 1
    deg = {}
    for source, _, _ in SOURCES:
        series = [v for day in held[:-1] for v in day[source]['samples'][:-1]] + list(held[-1][source]['samples'])
        deg[source] = series[at:at + count]
    elevation = dict(start=first, step_s=int(STEP_S), deg=deg)
    return dict(version=VERSION, start=start, end=end, horizon_deg=0, refraction=False, events=out, up=up,
                elevation=elevation)


def etag(start, end):
    return 'W/"sky%d-%s"' % (VERSION, hashlib.sha256(json.dumps([start, end]).encode()).hexdigest()[:16])


def register_routes(router):
    threads = anyio.CapacityLimiter(THREADS)

    @router.get('/sky-events')
    async def sky_events(request: Request, start: float | None = None, end: float | None = None):
        start, end = check_span(start, end)
        tag = etag(start, end)
        # The events of a span never change: a held reply stays valid.
        if etag_matches(request, tag):
            return not_modified(tag, CACHE_CONTROL)
        async with threads:
            body = await anyio.to_thread.run_sync(partial(events, start, end))
        return Response(json.dumps(body, separators=(',', ':')).encode(), media_type='application/json',
                        headers={'Cache-Control': CACHE_CONTROL, 'ETag': tag})
