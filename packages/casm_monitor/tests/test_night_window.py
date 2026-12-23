"""Night-window search and the checked-in OVRO table."""
import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

pytest.importorskip("casm_vis_analysis")

from casm_monitor.web import night_window as nw
from casm_monitor.web.calibration_planning import LOCAL

T0 = 1_800_000_000.  # a multiple of STEP_S
FLUX = {'cyg-a': 4000., 'cas-a': 3000.}
# Largest start or end difference (min) between the table and a fresh search of
# another year (2026-2030 measured: 5 min, one search step; table header).
DRIFT_MIN = 5


def night(n, dark, cyg, cas, start=T0):
    """``n`` one-minute samples; ``dark`` (i, j) inclusive with the Sun at -20 deg, else +5."""
    times = start + 60. * np.arange(n)
    sun = np.full(n, 5.)
    sun[dark[0]:dark[1] + 1] = -20.
    return times, {'sun': sun, 'cyg-a': np.broadcast_to(np.asarray(cyg, float), n), 'cas-a': np.broadcast_to(np.asarray(cas, float), n)}


def test_a_source_that_never_sets_and_ties_go_to_the_later_window():
    cyg = np.where(np.arange(700) < 300, -10., 30.)  # Cyg A rises at sample 300; Cas A stays at 6 deg
    times, alt = night(700, (0, 699), cyg, 6.)
    found = nw.search(times, alt, FLUX)
    # Every window before Cyg A rises scores 3000 sin(6 deg); the latest such start on the 5-min grid wins.
    assert (found['i'], found['j']) == (175, 295) and not found['short'] and found['dark_minutes'] == 699
    assert found['score'] == pytest.approx(3000 * math.sin(math.radians(6.)))


def test_the_score_weights_flux_by_elevation_and_the_lowest_wins():
    n = 400
    cyg = np.interp(np.arange(n), [0, n - 1], [40., -20.])  # Cyg A setting
    cas = np.interp(np.arange(n), [0, n - 1], [5., 25.])  # Cas A rising
    times, alt = night(n, (0, n - 1), cyg, cas)
    found = nw.search(times, alt, FLUX)
    weight = 4000 * np.maximum(0, np.sin(np.radians(cyg))) + 3000 * np.maximum(0, np.sin(np.radians(cas)))
    scores = {i: weight[i:i + 121].mean() for i in range(0, n - 120, 5)}
    best = min(scores.values())
    assert found['score'] == pytest.approx(best) and found['i'] == max(i for i, s in scores.items() if s == pytest.approx(best, abs=1e-9))
    assert found['j'] - found['i'] == nw.TARGET_MINUTES


def test_candidates_start_on_the_utc_step_grid_inside_the_dark():
    times, alt = night(400, (37, 300), -5., 6., start=T0 + 60.)  # samples off the grid by one minute
    found = nw.search(times, alt, FLUX)
    assert times[found['i']] % nw.STEP_S == 0 and found['i'] >= 37 and found['j'] <= 300
    times, alt = night(400, (37, 250), -5., 6.)
    alt['sun'][150] = -10.  # at the threshold counts as dark: one stretch of 213 min
    found = nw.search(times, alt, FLUX)
    assert not found['short'] and found['dark_minutes'] == 213
    alt['sun'][150] = -9.99  # just above: two stretches, 112 and 99 min, both under 120: the longer is used whole
    found = nw.search(times, alt, FLUX)
    assert found['short'] and (found['i'], found['j']) == (37, 149) and found['dark_minutes'] == 112


def test_short_nights():
    times, alt = night(300, (100, 190), -5., 6.)  # 90 min of dark
    found = nw.search(times, alt, FLUX)
    assert found['short'] and (found['i'], found['j']) == (100, 190) and found['dark_minutes'] == 90
    times, alt = night(300, (100, 160), -5., 6.)  # 60 min: still used
    assert nw.search(times, alt, FLUX)['short']
    times, alt = night(300, (100, 159), -5., 6.)  # 59 min: no window that night
    assert nw.search(times, alt, FLUX) is None
    times, alt = night(300, (0, -1), -5., 6.)
    alt['sun'][:] = 5.
    assert nw.search(times, alt, FLUX) is None


def test_the_table_has_one_row_per_day_of_a_leap_year():
    table = nw.table()
    days = [d.strftime('%m-%d') for d in nw.year_of_mornings(2028)]
    assert list(table) == days and len(days) == 366 and '02-29' in table
    header = [line for line in open(nw.TABLE) if line.startswith('#')]
    text = ''.join(header)
    for part in ('lat 37.2339', 'Sun at or below -10 deg', 'Window: 120 min', 'Cyg A, Cas A', 'cyg-a 4448 Jy', 'cas-a 3159 Jy',
                 'astropy', 'scripts/make_night_window_table.py', 'Drift against a fresh search'):
        assert part in text, part
    for key, row in table.items():
        start = datetime.strptime(row['start_utc'], '%H:%M')
        end = datetime.strptime(row['end_utc'], '%H:%M')
        assert ((end - start).seconds // 60) == row['minutes']
        assert row['minutes'] == 120 or row['short_night'] and 60 <= row['minutes'] < 120
        assert row['sun'][1] <= -10 and row['dark_minutes'] >= row['minutes']


def test_lookup_is_utc_so_daylight_saving_does_not_move_the_window():
    for change in (date(2027, 3, 14), date(2027, 11, 7)):
        clocks = []
        for morning in (change - timedelta(days=1), change, change + timedelta(days=1)):
            start, end, row = nw.lookup(morning)
            assert datetime.fromtimestamp(start, timezone.utc).strftime('%H:%M') == row['start_utc']
            assert end - start == 60 * row['minutes'] and nw.morning_of(end) == morning
            a, b = nw.night_span(morning)
            assert a <= start < end <= b
            local = datetime.fromtimestamp(start, LOCAL)
            clocks.append((start % 86400, local.hour * 3600 + local.minute * 60))
        # UTC time of day moves by at most one step a night; the PT clock moves an hour more across the change.
        utc, pt = clocks[2][0] - clocks[0][0], clocks[2][1] - clocks[0][1]
        assert abs(utc) <= 2 * nw.STEP_S and abs(pt - utc) == 3600


def test_morning_of_splits_nights_at_noon_pt():
    assert nw.morning_of(datetime(2026, 12, 7, 11, 59, tzinfo=LOCAL).timestamp()) == date(2026, 12, 7)
    assert nw.morning_of(datetime(2026, 12, 7, 12, 0, tzinfo=LOCAL).timestamp()) == date(2026, 12, 8)


@pytest.mark.parametrize('morning,tolerance', [
    (date(2028, 1, 15), 0), (date(2028, 2, 29), 0), (date(2028, 6, 20), 0), (date(2028, 11, 5), 0),  # the generation year: exact
    (date(2027, 3, 15), DRIFT_MIN), (date(2027, 7, 30), DRIFT_MIN), (date(2029, 9, 15), DRIFT_MIN), (date(2030, 12, 15), DRIFT_MIN),
])
def test_a_fresh_search_matches_the_table(morning, tolerance):
    """Fails when thresholds, scoring or the ephemeris change without regenerating the table."""
    row, start, end = nw.fresh(morning)
    t_start, t_end, t_row = nw.lookup(morning)
    assert abs(start - t_start) <= 60 * tolerance and abs(end - t_end) <= 60 * tolerance
    if tolerance == 0:
        # The shipped scores use the generation ephemeris. Compute fresh scores
        # with the installed IERS data while checking the published values too.
        reference_scores = {'01-15': 400.5, '02-29': 400.1, '06-20': 3597.5, '11-05': 934.9}
        assert t_row['score_jy'] == reference_scores[t_row['month_day']]
        altitudes = nw.info_altitudes(np.arange(start, end + 60, 60))
        score = sum(flux * np.maximum(0., np.sin(np.radians(altitudes[source]))).mean()
                    for source, flux in nw.fluxes().items())
        assert row == {k: v for k, v in zip(nw.COLUMNS, [t_row['month_day'], t_row['start_utc'], t_row['end_utc'], t_row['minutes'],
                                                            t_row['dark_minutes'], int(t_row['short_night']), round(float(score), 1),
                                                            *[x for s in nw.RANGES for x in t_row[s]]])}
