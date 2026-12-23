"""Night windows of the night template: a precomputed table for OVRO.

:func:`search` picks one window per night: within the night's dark time (Sun
at or below the Calibration tab's ``SUN_LIMIT_DEG`` throughout), the
``TARGET_MINUTES`` window, on a ``STEP_S`` grid, with the lowest sky score;
ties go to the later window. The score is the time mean over the window's
one-minute samples of sum_s F_s max(0, sin(elevation_s)) for Cyg A and Cas A,
F_s their flux density at ``SCORE_MHZ`` (casm_vis_analysis ``source_flux``),
in Jy: a source below the horizon adds nothing, and a source that never sets
(Cas A at OVRO) adds its weighted elevation everywhere. A night whose longest
dark stretch is shorter than ``TARGET_MINUTES`` uses that whole stretch when it
is at least ``SHORT_MINUTES`` long; a shorter night has no window.

``scripts/make_night_window_table.py`` runs the search for every night of a
leap year and writes ``night_windows_ovro.csv``: one row per month and day of
the night's PT morning date, start and end as UTC time of day. Source
positions are sidereal and the Sun repeats yearly to within minutes over the
leap cycle, so one table serves every year (drift in the table header). At run
time the window of a night is a table lookup only; the table is in UTC, so a
daylight-saving change does not move it. A night runs from noon PT before its
morning date to noon PT on it.
"""
from __future__ import annotations

import csv
import math
import threading
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import numpy as np

from .calibration_planning import LOCAL, SUN_LIMIT_DEG, altitude_tracks, offline_ephemeris

TABLE = Path(__file__).with_name('night_windows_ovro.csv')
TARGET_MINUTES = 120
SHORT_MINUTES = 60
STEP_S = 300  # candidate starts: every 5 min of UTC
TIE = 1e-9  # relative score difference counted as a tie
SCORE_MHZ = 440.
SCORE_SOURCES = (('cyg-a', 'Cyg A'), ('cas-a', 'Cas A'))
TRACKED = (('sun', 'Sun'), *SCORE_SOURCES, ('tau-a', 'Tau A'), ('vir-a', 'Vir A'))
# Reported for the chosen window, not scored.
INFO_SOURCES = (('tau-a', 'Tau A'), ('vir-a', 'Vir A'), ('galactic-centre', 'Galactic centre'))
GALACTIC_CENTRE = ('17h45m40.04s', '-29d00m28.1s')  # Sgr A*, ICRS
RANGES = ('sun', 'cyg-a', 'cas-a', 'tau-a', 'vir-a', 'galactic-centre')
COLUMNS = ('month_day', 'start_utc', 'end_utc', 'minutes', 'dark_minutes', 'short_night', 'score_jy',
           *(f'{s.replace("-", "_")}_{k}_deg' for s in RANGES for k in ('min', 'max')))


@lru_cache(maxsize=1)
def fluxes():
    """Flux density (Jy) of the scored sources at SCORE_MHZ."""
    from casm_vis_analysis.sources import source_flux
    return {s: float(source_flux(s.replace('-', '_'), np.asarray([SCORE_MHZ]))[0]) for s, _ in SCORE_SOURCES}


def night_span(morning):
    """(start, end) Unix s of the night of ``morning`` (a PT date): noon PT the day before to noon PT."""
    noon = time(12)
    return (datetime.combine(morning - timedelta(days=1), noon, LOCAL).timestamp(),
            datetime.combine(morning, noon, LOCAL).timestamp())


def dark_runs(sun):
    """Maximal runs [i, j] (inclusive sample indices) with the Sun at or below SUN_LIMIT_DEG."""
    dark = np.r_[False, np.asarray(sun) <= SUN_LIMIT_DEG, False].astype(np.int8)
    edges = np.flatnonzero(np.diff(dark))
    return [(int(a), int(b) - 1) for a, b in zip(edges[::2], edges[1::2])]


def search(times, altitudes, flux=None):
    """The night's window from one-minute samples ``times`` (Unix s, uniform 60 s)
    and ``altitudes`` {source id: deg} with 'sun' and the scored sources.
    Returns {i, j (inclusive sample indices), score (Jy), short, dark_minutes}
    or None when the night has no dark stretch of SHORT_MINUTES."""
    times = np.asarray(times, dtype=float)
    flux = fluxes() if flux is None else flux
    runs = dark_runs(altitudes['sun'])
    if not runs:
        return None
    length = [round((times[j] - times[i]) / 60) for i, j in runs]
    weight = sum(flux[s] * np.maximum(0., np.sin(np.radians(np.asarray(altitudes[s], dtype=float))))
                 for s, _ in SCORE_SOURCES)
    candidates = [(i, i + TARGET_MINUTES) for (a, b), n in zip(runs, length) if n >= TARGET_MINUTES
                  for i in range(a, b - TARGET_MINUTES + 1) if times[i] % STEP_S == 0]
    short = not candidates
    if short:
        k = int(np.argmax(length))
        if length[k] < SHORT_MINUTES:
            return None
        candidates = [runs[k]]
    scores = np.asarray([np.mean(weight[i:j + 1]) for i, j in candidates])
    # Ties (equal to rounding): the later window.
    k = int(np.flatnonzero(scores <= scores.min() * (1 + TIE) + TIE)[-1])
    best = (float(scores[k]), *candidates[k])
    return dict(i=best[1], j=best[2], score=best[0], short=short, dark_minutes=max(length))


def info_altitudes(times):
    """{source id: altitude deg} of every tracked source and the Galactic centre at ``times``."""
    from astropy.coordinates import AltAz, SkyCoord
    from astropy.time import Time
    from casm_vis_analysis.sources import OVRO_LOCATION
    out = {t['id']: np.asarray(t['altitude_deg']) for t in altitude_tracks(times, TRACKED)}
    with offline_ephemeris():
        frame = AltAz(obstime=Time(np.atleast_1d(times), format='unix'), location=OVRO_LOCATION)
        gc = SkyCoord(*GALACTIC_CENTRE, frame='icrs').transform_to(frame)
    out['galactic-centre'] = np.round(gc.alt.deg, 4)
    return out


def ranges(altitudes, i, j):
    """{source id: [min, max]} deg over samples i..j, to 0.1 deg."""
    return {s: [round(float(np.min(altitudes[s][i:j + 1])), 1), round(float(np.max(altitudes[s][i:j + 1])), 1)]
            for s in RANGES}


def row_of(morning, times, altitudes, found):
    """Table row of a night from its search result."""
    clock = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime('%H:%M')  # noqa: E731
    start, end = float(times[found['i']]), float(times[found['j']])
    row = dict(month_day=f'{morning.month:02d}-{morning.day:02d}', start_utc=clock(start), end_utc=clock(end),
               minutes=round((end - start) / 60), dark_minutes=found['dark_minutes'], short_night=int(found['short']),
               score_jy=round(found['score'], 1))
    for s, (lo, hi) in ranges(altitudes, found['i'], found['j']).items():
        row[f'{s.replace("-", "_")}_min_deg'], row[f'{s.replace("-", "_")}_max_deg'] = lo, hi
    return row


def fresh(morning):
    """Search one night from the ephemeris: (row or None, start, end Unix s)."""
    a, b = night_span(morning)
    times = np.arange(a, b, 60.)
    altitudes = info_altitudes(times)
    found = search(times, altitudes)
    if found is None:
        return None, None, None
    return row_of(morning, times, altitudes, found), float(times[found['i']]), float(times[found['j']])


@lru_cache(maxsize=1)
def table():
    """{'MM-DD': row} from the checked-in table; numeric fields parsed."""
    with open(TABLE, newline='') as f:
        rows = list(csv.DictReader(line for line in f if not line.startswith('#')))
    out = {}
    for r in rows:
        r['minutes'], r['dark_minutes'], r['short_night'] = int(r['minutes']), int(r['dark_minutes']), r['short_night'] == '1'
        r['score_jy'] = float(r['score_jy'])
        for s in RANGES:
            key = s.replace('-', '_')
            r[s] = [float(r.pop(f'{key}_min_deg')), float(r.pop(f'{key}_max_deg'))]
        out[r['month_day']] = r
    return out


def place(row, morning):
    """(start, end) Unix s of a table row in the night of ``morning``: its UTC
    time of day falls once in the night's span (windows are dark, far from noon)."""
    a, b = night_span(morning)
    hour, minute = (int(x) for x in row['start_utc'].split(':'))
    for day in (morning - timedelta(days=1), morning):
        start = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc).timestamp()
        if a <= start < b:
            return start, start + 60. * int(row['minutes'])
    return None


def lookup(morning):
    """(start, end, row) of the table window of the night of ``morning`` (a PT date), or None."""
    row = table().get(f'{morning.month:02d}-{morning.day:02d}')
    window = place(row, morning) if row is not None else None
    return (*window, row) if window else None


def morning_of(t):
    """PT morning date of the night holding Unix time ``t``."""
    local = datetime.fromtimestamp(t, LOCAL)
    return local.date() + timedelta(days=1) if local.time() >= time(12) else local.date()


# Requested windows whose elevations are held: every table of a view (All pairs:
# one per column) names one window, computed once instead of once per table.
ALTITUDE_WINDOWS = 64
_ALTITUDE_LOCK = threading.Lock()


@lru_cache(maxsize=ALTITUDE_WINDOWS)
def _explicit_altitudes(window):
    times = np.arange(window[0], window[1] + 1., 60.)
    return ranges(info_altitudes(times), 0, len(times) - 1)


def explicit_altitudes(window):
    """{source id: [min, max]} deg over a requested window, one-minute samples
    (ephemeris; not on the default path). One computation per window at a time;
    each caller gets its own lists."""
    with _ALTITUDE_LOCK:
        held = _explicit_altitudes((float(window[0]), float(window[1])))
    return {s: list(r) for s, r in held.items()}


def warnings_of(altitude):
    """Plain warnings for a requested window: the Sun above SUN_LIMIT_DEG, or Cyg A
    or Cas A above the Calibration tab's altitude cap."""
    from casm_vis_analysis.offsource import DEFAULT_ALTITUDE_CAPS_OVRO
    out = []
    if altitude['sun'][1] > SUN_LIMIT_DEG:
        out.append(f'Sun up to {altitude["sun"][1]:.1f} deg, above {SUN_LIMIT_DEG} deg')
    for s, label in SCORE_SOURCES:
        cap = DEFAULT_ALTITUDE_CAPS_OVRO[s]
        if altitude[s][1] > cap:
            out.append(f'{label} up to {altitude[s][1]:.0f} deg, above the Calibration tab cap of {cap:g} deg')
    return out


def year_of_mornings(year):
    """Every PT morning date of ``year``."""
    day, out = date(year, 1, 1), []
    while day.year == year:
        out.append(day)
        day += timedelta(days=1)
    return out


def drift_minutes(a, b):
    return abs(a - b) / 60. if a is not None and b is not None else math.inf
