#!/usr/bin/env python
"""Evidence for the night window table of the Visibilities night template.

Read-only. (a) Prints table rows (night_window.lookup) for the 15th of each
month, the shortest night and the nights around the daylight-saving changes of
--year, in PT and UTC. (b) On the retained nights, compares the table window
with the Calibration tab's suggestion rule at the same length
(calibration_planning.suggest_window: Sun at or below -10 deg throughout, then the
lowest maximum altitude of Cyg A, Cas A, Tau A): between-night repeatability of
the template and the adjacent-night residual (night A's template on night B's
window), per baseline group, for the mean and median templates. Metrics and
groups as scripts/compare_night_templates.py; 420-430 MHz and packet 29
(antenna 30) left out.

    python scripts/compare_night_windows.py --year 2027 --out <output_dir>/results/windows.json
"""
import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare_night_templates as cmp  # noqa: E402

from casm_monitor.collectors.vis import STREAM_FULL  # noqa: E402
from casm_monitor.config import load_settings  # noqa: E402
from casm_monitor.store import ShardReader, Store  # noqa: E402
from casm_monitor.web import night_window as nw  # noqa: E402
from casm_monitor.web.calibration_planning import LOCAL, suggest_window  # noqa: E402
from casm_monitor.web.science import geometry, select_layout  # noqa: E402
from casm_monitor.web.science_array import beamforming_membership  # noqa: E402

ESTIMATORS = ('mean', 'median')


def dst_mornings(year):
    """Mornings around each change of the PT offset in ``year``: the one before, the one
    whose night holds the change, the one after."""
    out, day = [], date(year, 1, 2)
    offset = lambda d: datetime(d.year, d.month, d.day, 12, tzinfo=LOCAL).utcoffset()
    while day.year == year:
        if offset(day) != offset(day - timedelta(days=1)):
            out += [day - timedelta(days=1), day, day + timedelta(days=1)]
        day += timedelta(days=1)
    return out


def row_text(morning):
    found = nw.lookup(morning)
    if found is None:
        return dict(morning=morning.isoformat(), row=None)
    s, e, row = found
    clock = lambda t, z: datetime.fromtimestamp(t, z).strftime('%H:%M')
    return dict(morning=morning.isoformat(), pt=f'{clock(s, LOCAL)} to {clock(e, LOCAL)}', utc=f'{clock(s, timezone.utc)} to {clock(e, timezone.utc)}',
                offset_h=datetime.fromtimestamp(s, LOCAL).utcoffset().total_seconds() / 3600, minutes=row['minutes'],
                dark_minutes=row['dark_minutes'], score_jy=row['score_jy'], sun_max=row['sun'][1], cyg_a=row['cyg-a'], cas_a=row['cas-a'],
                tau_a=row['tau-a'], vir_a=row['vir-a'], galactic_centre=row['galactic-centre'])


def table_rows(year):
    rows = nw.table()
    shortest = min(rows.values(), key=lambda r: r['dark_minutes'])
    picks = [('15th', date(year, m, 15)) for m in range(1, 13)]
    month, day = map(int, shortest['month_day'].split('-'))
    picks.append(('shortest night', date(year, month, day)))
    picks += [('daylight saving', d) for d in dst_mornings(year)]
    return [dict(row_text(d), why=why) for why, d in picks]


def windows_on_retained(shards, first, last):
    """Mornings whose table and tab-rule windows both lie in the saved data."""
    out = {}
    day = datetime.fromtimestamp(last, LOCAL).date()
    for back in range(8):
        morning = day - timedelta(days=back)
        found = nw.lookup(morning)
        if found is None:
            continue
        s, e, row = found
        dark = suggest_window(morning.isoformat(), int(row['minutes']))
        if not dark or not dark['dark']:
            continue
        both = dict(table=(s, e), dark=tuple(dark['selection']))
        if all(first <= a and b <= last for a, b in both.values()):
            out[morning.isoformat()] = both
    return dict(sorted(out.items()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--config', default=None)
    ap.add_argument('--year', type=int, default=2027)
    ap.add_argument('--threads', type=int, default=8)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()
    result = dict(rows=table_rows(args.year))
    for r in result['rows']:
        print(r['why'], r['morning'], r.get('pt'), 'PT |', r.get('utc'), 'UTC | dark', r.get('dark_minutes'), 'min | Sun max', r.get('sun_max'),
              '| Cyg A', r.get('cyg_a'), '| Cas A', r.get('cas_a'), '| score', r.get('score_jy'))

    settings = load_settings(args.config)
    store = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    shards = ShardReader(store)
    span = store.query('SELECT MIN(t0) AS a, MAX(t1) AS b FROM shards WHERE stream=?', (STREAM_FULL,))[0]
    first, last = float(span['a']), float(span['b'])
    layout = select_layout(last - 86400, last)
    ants, _ = geometry(layout['path'])
    inputs = sorted(set(beamforming_membership(settings, store, ants)['inputs']) - cmp.LEFT_OUT)
    pos = {a['packet_idx']: np.asarray(a['position_enu_m'], float) for a in ants}
    crosses = [(i, j) for k, i in enumerate(inputs) for j in inputs[k + 1:]]
    b = np.asarray([pos[j] - pos[i] for i, j in crosses])
    ew, ns = np.abs(b[:, 0]), np.abs(b[:, 1])
    orient = np.where(ew > ns, 'EW', 'NS')
    ew_bin = np.digitize(ew, [.5, 1., 1.5])
    labels = ['<0.5 m', '0.5-1 m', '1-1.5 m', '>=1.5 m']
    groups = {}
    for k in range(len(crosses)):
        groups.setdefault(f'{orient[k]} EW {labels[ew_bin[k]]}', []).append(k)
    groups = dict(sorted(groups.items()))
    groups['all'] = list(range(len(crosses)))
    nights = windows_on_retained(shards, first, last)
    dates = list(nights)
    print('nights', dates, len(crosses), 'crosses')
    clock = lambda t: datetime.fromtimestamp(t, LOCAL).strftime('%H:%M')
    result['nights'] = {d: {k: dict(start=w[0], end=w[1], pt=f'{clock(w[0])} to {clock(w[1])}') for k, w in v.items()} for d, v in nights.items()}

    templates, V, good = {}, {}, None
    for d, both in nights.items():
        lo, hi = min(w[0] for w in both.values()), max(w[1] for w in both.values())
        z, t, f = cmp.read_span(shards.list(STREAM_FULL, t0=lo, t1=hi), inputs, crosses, args.threads)
        good = (f < cmp.EXCLUDE[0]) | (f > cmp.EXCLUDE[1])
        for rule, (w0, w1) in both.items():
            sel = (t >= w0) & (t <= w1)
            V[(d, rule)] = z[sel].astype(np.complex128)
            for name in ESTIMATORS:
                templates[(d, rule, name)] = cmp.ESTIMATORS[name](z[sel], cmp.minimum_of(w0, w1))
        del z

    group_stats = lambda values: {g: float(np.nanmedian(values[idx])) for g, idx in groups.items()}
    adjacent = list(zip(dates, dates[1:])) + [(b2, a) for a, b2 in zip(dates, dates[1:])]
    pairs_nights = [(a, b2) for k, a in enumerate(dates) for b2 in dates[k + 1:]]
    result['groups'] = {g: len(idx) for g, idx in groups.items()}
    result['metrics'] = {}
    for rule in ('table', 'dark'):
        for name in ESTIMATORS:
            T = lambda d: templates[(d, rule, name)]
            rep = np.nanmedian([cmp.band_median(np.abs(T(a) - T(b2)) / (.5 * (np.abs(T(a)) + np.abs(T(b2)))), good) for a, b2 in pairs_nights], axis=0)
            adj, own = [], []
            for a, b2 in adjacent:
                v = V[(b2, rule)]
                p_raw = np.mean(np.abs(v) ** 2, axis=0)
                adj.append(cmp.band_median(np.mean(np.abs(v - T(a)) ** 2, axis=0) / p_raw, good))
                own.append(cmp.band_median(np.mean(np.abs(v - v.mean(axis=0)) ** 2, axis=0) / p_raw, good))
            result['metrics'][f'{rule} {name}'] = dict(repeat=group_stats(rep), adjacent=group_stats(np.nanmedian(adj, axis=0)),
                                                       self=group_stats(np.nanmedian(own, axis=0)))
    for name in ESTIMATORS:
        # The two rules' templates of one night against each other.
        result['metrics'][f'table vs dark {name}'] = dict(same_night=group_stats(np.nanmedian([cmp.band_median(
            np.abs(templates[(d, 'table', name)] - templates[(d, 'dark', name)]) / np.abs(templates[(d, 'dark', name)]), good) for d in dates], axis=0)))
    for key, m in result['metrics'].items():
        print(key, json.dumps({k: {g: round(x, 4) for g, x in v.items()} for k, v in m.items()}))
    with open(args.out, 'w') as fh:
        json.dump(result, fh, indent=1, default=str)
    print('wrote', args.out)


if __name__ == '__main__':
    main()
