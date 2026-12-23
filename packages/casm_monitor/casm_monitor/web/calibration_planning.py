"""Read-only sky planner using canonical source tracks and an operator ranking."""
from contextlib import contextmanager
from datetime import date as calendar_date, datetime, time, timedelta
from functools import lru_cache
from threading import Lock
from zoneinfo import ZoneInfo
import warnings

import numpy as np

LOCAL = ZoneInfo('America/Los_Angeles')
SOURCES = (('sun', 'Sun'), ('cyg-a', 'Cyg A'), ('cas-a', 'Cas A'), ('tau-a', 'Tau A'))
# A window is dark when the Sun stays at or below this altitude (deg); the night template uses it too.
SUN_LIMIT_DEG = -10
_LOCK = Lock()


@contextmanager
def offline_ephemeris():
    """Local ephemerides only, never an IERS download; one computation at a time."""
    from astropy.utils import iers
    with _LOCK, warnings.catch_warnings(), iers.conf.set_temp('auto_download', False), iers.conf.set_temp('auto_max_age', None):
        warnings.simplefilter('ignore', iers.IERSWarning)
        yield


def altitude_tracks(times, sources=SOURCES):
    """Altitude (deg, rounded to 1e-4) of each source at ``times`` (Unix s) at
    OVRO, with the Calibration tab's altitude caps: [{id, label, cap_deg, altitude_deg}]."""
    from casm_vis_analysis.sources import source_altaz
    from casm_vis_analysis.offsource import DEFAULT_ALTITUDE_CAPS_OVRO
    caps = dict(DEFAULT_ALTITUDE_CAPS_OVRO)
    with offline_ephemeris():
        return [dict(id=name, label=label, cap_deg=caps.get(name),
                     altitude_deg=np.round(source_altaz(name, times)[0], 4).tolist())
                for name, label in sources]


def reference_altitude(source, t0, t1, step_s=600.):
    """Elevation of fringe-stop source ``source`` over [t0, t1] (Unix s), sampled
    every ``step_s`` and at ``t1``: min and max (deg, 0.1) and the spans below the
    horizon as [first, last] sample times."""
    times = np.unique(np.r_[np.arange(float(t0), float(t1), step_s), float(t1)])
    alt = np.asarray(altitude_tracks(times, ((source, source),))[0]['altitude_deg'])
    below, spans = alt < 0, []
    for k in np.flatnonzero(below & ~np.r_[False, below[:-1]]):
        j = k
        while j + 1 < len(times) and below[j + 1]:
            j += 1
        spans.append([float(times[k]), float(times[j])])
    return dict(source=source, min_deg=round(float(alt.min()), 1), max_deg=round(float(alt.max()), 1), below=spans, step_s=step_s)


def _suggest_static_window(times: np.ndarray, tracks: list[dict], minutes: int = 30) -> dict | None:
    """Rank full ``minutes``-long windows (30 on the tab) on the one-minute grid, endpoints included.

    Prefer Sun at/below -10 degrees throughout. Within dark windows minimise
    the maximum above-horizon altitude in Cyg A, Cas A, Tau A order.
    If no dark window exists, offer the least solar-contaminated window with
    a warning, leaving the operator free to choose and beamform.
    Exact ties pick the earliest window. This is an altitude-only UI suggestion,
    not a change to canonical quiet-window caps or the calibration recipe.
    """
    if len(times) <= minutes:
        return None
    by_id = {track['id']: track for track in tracks}
    maxima = np.array([
        np.max(np.lib.stride_tricks.sliding_window_view(
            np.asarray(by_id[source]['altitude_deg']), minutes + 1), axis=-1)
        for source, _ in SOURCES
    ])
    finite = np.all(np.isfinite(maxima), axis=0)
    eligible = np.flatnonzero((maxima[0] <= SUN_LIMIT_DEG) & finite)
    dark = bool(len(eligible))
    if not dark:
        eligible = np.flatnonzero(finite)
    if not len(eligible):
        return None
    scores = np.maximum(maxima, 0.)
    index = min(eligible, key=lambda i: (() if dark else (maxima[0, i],)) + (*scores[1:, i], times[i]))
    exceeded = [source for k, (source, _) in enumerate(SOURCES)
                if maxima[k, index] >= by_id[source]['cap_deg']]
    return dict(selection=[float(times[index]), float(times[index + minutes])],
                minutes=minutes,
                sun_limit_deg=SUN_LIMIT_DEG, dark=dark,
                warning=None if dark else 'No full dark window: expect bright solar contamination. You can still select a window and beamform.',
                altitude_max_deg={source: float(maxima[k, index])
                                  for k, (source, _) in enumerate(SOURCES)},
                meets_altitude_caps=not exceeded, exceeded_caps=exceeded)


def suggest_window(date: str, minutes: int = 30) -> dict | None:
    """The tab's static-window suggestion for a local date (``sky_plan``'s own
    for 30 minutes), ranked the same way for another length (the comparison
    the night-window evidence scripts measure the table against)."""
    plan = sky_plan(date)
    if minutes == 30:
        return plan['suggestion']
    return _suggest_static_window(np.asarray(plan['times']), plan['tracks'], minutes)


@lru_cache(maxsize=32)
def sky_plan(date: str) -> dict:
    """Selected local date, 00:00 through 23:59, sampled each minute.

    Uses civil-day boundaries, including 23/25-hour daylight-saving days.
    No visibility reads, template construction or jobs.
    Suggestions rank night-time source altitudes, not measured data quality.
    Canonical fixed-cut windows are returned separately, without relaxed caps.
    """
    from casm_vis_analysis.offsource import DEFAULT_ALTITUDE_CAPS_OVRO, find_quiet_windows

    day = calendar_date.fromisoformat(date)
    if day.isoformat() != date:
        raise ValueError('Use a date in YYYY-MM-DD form')
    start = datetime.combine(day, time(), LOCAL)
    end = datetime.combine(day + timedelta(days=1), time(), LOCAL)
    times = np.arange(start.timestamp(), end.timestamp(), 60.)
    caps = dict(DEFAULT_ALTITUDE_CAPS_OVRO)
    # This is display planning with local ephemerides, never an IERS download.
    tracks = altitude_tracks(times)
    with offline_ephemeris():
        candidates = find_quiet_windows(times, altitude_caps=caps, min_duration_s=15 * 60)
    windows = []
    for candidate in candidates:
        # Offer a bounded template interval centred within the qualifying range.
        minutes = min(30, int(candidate['duration_s'] // 60))
        t0 = float(candidate['t_start'] + ((candidate['duration_s'] // 60 - minutes) // 2) * 60)
        windows.append(dict(start=candidate['t_start'], end=candidate['t_end'],
                            selection=[t0, t0 + minutes * 60], minutes=minutes))
    return dict(date=date, time_zone=LOCAL.key, times=times.tolist(), tracks=tracks,
                windows=windows, suggestion=_suggest_static_window(times, tracks),
                cadence_s=60, minimum_minutes=15,
                coverage_checked=False, hardware_compatibility_checked=False)
