#!/usr/bin/env python
"""Write the night-window table of the night template (casm_monitor/web/night_windows_ovro.csv).

Runs night_window.search on every night of --year (a leap year, so 02-29 has a
row) from the Calibration tab's ephemeris (calibration_planning.altitude_tracks,
local IERS tables only) and writes one row per month and day of the night's PT
morning date. With --drift-years it also searches those years and compares
each night with the table window placed in that year: start and end
differences, the Sun's highest altitude in the table window and its score
against that year's best. The results go into the table header. Read-only
apart from --out.

    python scripts/make_night_window_table.py --year 2028 --drift-years 2026,2027,2029,2030 --out casm_monitor/web/night_windows_ovro.csv
"""
import argparse
import csv
import io
import json
import sys
from concurrent.futures import ProcessPoolExecutor
import numpy as np

from casm_monitor.web import night_window as nw
from casm_monitor.web.calibration_planning import SUN_LIMIT_DEG

CHUNK_DAYS = 31  # ephemeris batch: 44,640 one-minute samples


def year_altitudes(year):
    """One-minute times of every night of ``year`` and their altitudes."""
    mornings = nw.year_of_mornings(year)
    start, stop = nw.night_span(mornings[0])[0], nw.night_span(mornings[-1])[1]
    times = np.arange(start, stop, 60.)
    parts = [nw.info_altitudes(times[k:k + CHUNK_DAYS * 1440]) for k in range(0, len(times), CHUNK_DAYS * 1440)]
    return times, {s: np.concatenate([p[s] for p in parts]) for s in parts[0]}


def search_year(year):
    """{month_day: (row, start, end, slice bounds)} for every night of ``year``, plus the arrays."""
    times, alts = year_altitudes(year)
    out = {}
    for morning in nw.year_of_mornings(year):
        a, b = (int(np.searchsorted(times, t)) for t in nw.night_span(morning))
        sub = {s: v[a:b] for s, v in alts.items()}
        found = nw.search(times[a:b], sub)
        key = f'{morning.month:02d}-{morning.day:02d}'
        if found is None:
            out[key] = (None, None, None)
            continue
        out[key] = (nw.row_of(morning, times[a:b], sub, found), float(times[a + found['i']]), float(times[a + found['j']]))
    return year, out, times, alts


def drift(table, year, found, times, alts):
    """Per night of ``year``: the table window against that year's search."""
    flux = nw.fluxes()
    weight = sum(flux[s] * np.maximum(0., np.sin(np.radians(alts[s]))) for s, _ in nw.SCORE_SOURCES)
    out = []
    for morning in nw.year_of_mornings(year):
        key = f'{morning.month:02d}-{morning.day:02d}'
        row, start, end = found[key]
        ref = table.get(key)
        if ref is None or row is None:
            out.append(dict(night=morning.isoformat(), missing=True))
            continue
        w = nw.place(ref, morning)
        i, j = (int(np.searchsorted(times, t)) for t in w)
        score = float(np.mean(weight[i:j + 1]))
        out.append(dict(night=morning.isoformat(), start_min=round((w[0] - start) / 60.), end_min=round((w[1] - end) / 60.),
                        sun_max_deg=round(float(np.max(alts['sun'][i:j + 1])), 2), score_jy=round(score, 1),
                        best_jy=row['score_jy'], excess=round(score / row['score_jy'] - 1, 4) if row['score_jy'] else 0.))
    return out


def header(year, drift_summary, command):
    from astropy import __version__ as astropy_version
    from casm_io.constants import OVRO_ELEV_M, OVRO_LAT_DEG, OVRO_LON_DEG
    from casm_vis_analysis.sources import CATALOG, SOURCE_CATALOG
    flux = nw.fluxes()
    pos = {s: CATALOG[s.replace('-', '_')].to_string('hmsdms', precision=1) for s in ('cyg-a', 'cas-a', 'tau-a', 'vir-a')}
    lines = [
        'Night windows of the Visibilities night template, OVRO. One row per month and day of the night\'s PT morning date;',
        'a night runs from noon PT the day before to noon PT. start_utc/end_utc are UTC times of day (the window lies once in',
        'the night), minutes its length; elevations (deg) are min and max over the window\'s one-minute samples, for review.',
        f'Site: lat {OVRO_LAT_DEG} deg, lon {OVRO_LON_DEG} deg, height {OVRO_ELEV_M} m (casm_io.constants).',
        f'Dark: Sun at or below {SUN_LIMIT_DEG} deg throughout (the Calibration tab threshold, calibration_planning.SUN_LIMIT_DEG).',
        f'Window: {nw.TARGET_MINUTES} min, starts every {nw.STEP_S // 60} min of UTC, inside one dark stretch; if the longest dark',
        f'stretch is shorter than {nw.TARGET_MINUTES} min, that whole stretch when at least {nw.SHORT_MINUTES} min (short_night 1), else no row.',
        'Score: time mean over the window of sum_s F_s max(0, sin(elevation_s)), s in Cyg A, Cas A; lowest wins, ties the later window.',
        f'F_s at {nw.SCORE_MHZ:g} MHz from casm_vis_analysis.sources.source_flux (flux_400 and alpha of SOURCE_CATALOG): '
        + ', '.join(f'{s} {flux[s]:.0f} Jy ({SOURCE_CATALOG[s.replace("-", "_")]["flux_400"]:g} Jy at 400 MHz, alpha '
                    f'{SOURCE_CATALOG[s.replace("-", "_")]["alpha"]:g})' for s, _ in nw.SCORE_SOURCES) + '.',
        'Positions (ICRS, casm_vis_analysis.sources.CATALOG): ' + ', '.join(f'{s} {p}' for s, p in pos.items())
        + f', Galactic centre (Sgr A*) {" ".join(nw.GALACTIC_CENTRE)}. Tau A, Vir A and the Galactic centre are reported, not scored.',
        f'Ephemeris: astropy {astropy_version} AltAz at OVRO without refraction, Sun from get_sun, local IERS tables only'
        ' (calibration_planning.altitude_tracks); one-minute samples.',
        f'Generated for the nights of {year} (a leap year): {command}',
        'At run time a window needs 80% of its expected integrations for the selected antennas, else the night before is tried.',
    ]
    lines += drift_summary
    return ''.join(f'# {line}\n' for line in lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--year', type=int, default=2028)
    ap.add_argument('--drift-years', default='2026,2027,2029,2030')
    ap.add_argument('--jobs', type=int, default=3)
    ap.add_argument('--out', default=str(nw.TABLE))
    ap.add_argument('--drift-out', default='', help='per-night drift JSON')
    args = ap.parse_args()
    if args.year % 4:
        sys.exit('Use a leap year so 02-29 has a row')
    years = [args.year] + [int(y) for y in args.drift_years.split(',') if y]
    with ProcessPoolExecutor(min(args.jobs, len(years))) as pool:
        results = {y: (found, times, alts) for y, found, times, alts in pool.map(search_year, years)}
    found = results[args.year][0]
    table = {k: v[0] for k, v in found.items() if v[0] is not None}
    per_year = {y: drift(table, y, *results[y]) for y in years if y != args.year}
    rows = [d for y in per_year.values() for d in y if not d.get('missing')]
    summary = []
    if rows:
        worst = max(rows, key=lambda d: max(abs(d['start_min']), abs(d['end_min'])))
        over5 = sum(max(abs(d['start_min']), abs(d['end_min'])) > 5 for d in rows)
        sun = max(rows, key=lambda d: d['sun_max_deg'])
        excess = max(rows, key=lambda d: d['excess'])
        summary = [
            f'Drift against a fresh search for {", ".join(map(str, per_year))} ({len(rows)} nights): worst start or end difference'
            f' {max(abs(worst["start_min"]), abs(worst["end_min"]))} min ({worst["night"]}); {over5} nights differ by more than 5 min;'
            f' the Sun reaches at most {sun["sun_max_deg"]} deg in a table window ({sun["night"]}); the table window\'s score is at most'
            f' {100 * excess["excess"]:.1f}% above that night\'s best ({excess["night"]}).',
        ]
    command = ' '.join(['python scripts/make_night_window_table.py', f'--year {args.year}', f'--drift-years {args.drift_years}'])
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=nw.COLUMNS, lineterminator='\n')
    writer.writeheader()
    for key in sorted(table):
        writer.writerow(table[key])
    with open(args.out, 'w') as f:
        f.write(header(args.year, summary, command) + text.getvalue())
    if args.drift_out:
        with open(args.drift_out, 'w') as f:
            json.dump(per_year, f, indent=0)
    print('\n'.join(summary) or 'no drift years')
    print(f'{len(table)} rows to {args.out}')


if __name__ == '__main__':
    main()
