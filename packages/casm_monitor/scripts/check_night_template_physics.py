#!/usr/bin/env python
"""Physical sanity of the night template on real data, read-only.

For the beamforming antennas (packet 29, antenna 30, left out), with the
template S of one night window (the server's default rule unless --night is
given; the template as in night_mean.estimate, recomputed here from the shards):

* median over channels of |mean_t (V - S)| / |mean_t V| on the template night
  and on an adjacent night's window of the same local times;
* per baseline, median over time and channel of |V| at night, |V| by day and
  |V - S| by day (a day window around solar transit);
* the baselines and 5 MHz bands where |S| is largest.

420-430 MHz is left out of every number. Numbers only; no interpretation.

    python scripts/check_night_template_physics.py --night START,END --day START,END --out physics.json
"""
import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

from casm_monitor.collectors.vis import DT_S, STREAM_FULL
from casm_monitor.config import load_settings
from casm_monitor.store import ShardReader, Store
from casm_monitor.web.calibration_planning import LOCAL
from casm_monitor.web.science import geometry, select_layout
from casm_monitor.web.science_array import beamforming_membership

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare_night_templates import read_span  # noqa: E402

EXCLUDE = (420., 430.)
LEFT_OUT = {29}


def window(text):
    a, b = (float(x) for x in text.split(','))
    return a, b


def mean_template(z, window_):
    finite = np.isfinite(z)
    total = np.where(finite, z, 0).astype(np.complex128).sum(axis=0)
    count = finite.sum(axis=0)
    with np.errstate(invalid='ignore', divide='ignore'):
        s = total / count
    s[count < math.ceil(.8 * (window_[1] - window_[0]) / DT_S)] = np.nan
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--config', default=None)
    ap.add_argument('--night', required=True, type=window, help='template window, Unix start,end')
    ap.add_argument('--day', required=True, type=window, help='day window, Unix start,end')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    settings = load_settings(args.config)
    store = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    shards = ShardReader(store)
    layout = select_layout(args.night[0], args.night[1])
    ants, _ = geometry(layout['path'])
    pos = {a['packet_idx']: np.asarray(a['position_enu_m'], float) for a in ants if a['position_enu_m'] is not None}
    inputs = sorted(set(beamforming_membership(settings, store, ants)['inputs']) - LEFT_OUT)
    crosses = [(i, j) for k, i in enumerate(inputs) for j in inputs[k + 1:]]
    station = {a['packet_idx']: a['station'] for a in ants}

    def read(w):
        z, t, f = read_span(shards.list(STREAM_FULL, t0=w[0], t1=w[1]), inputs, crosses, 8)
        sel = (t >= w[0]) & (t <= w[1])
        return z[sel], f

    zn, f = read(args.night)
    good = (f < EXCLUDE[0]) | (f > EXCLUDE[1])
    S = mean_template(zn, args.night)
    adjacent = (args.night[0] - 86400, args.night[1] - 86400)
    za, _ = read(adjacent)
    zd, _ = read(args.day)

    def ratio(z):
        with np.errstate(invalid='ignore', divide='ignore'):
            r = np.abs(np.nanmean(z - S, axis=0)) / np.abs(np.nanmean(z, axis=0))
        return np.nanmedian(r[:, good], axis=1)  # per baseline

    own, adj = ratio(zn), ratio(za)
    med = lambda z: np.nanmedian(np.abs(z[:, :, good]).reshape(len(z), len(crosses), -1).transpose(1, 0, 2).reshape(len(crosses), -1), axis=1)
    night_v, day_v, day_res = med(zn), med(zd), med(zd - S)
    s_amp = np.nanmedian(np.abs(S[:, good]), axis=1)
    b = np.asarray([pos[j] - pos[i] for i, j in crosses])
    orient = np.where(np.abs(b[:, 0]) > np.abs(b[:, 1]), 'EW', 'NS')
    bands = np.floor(f / 5) * 5
    band_amp = {float(x): float(np.nanmedian(np.abs(S[:, (bands == x) & good]))) for x in np.unique(bands[good])}
    top = np.argsort(-s_amp)[:8]
    local = lambda w: [datetime.fromtimestamp(x, LOCAL).strftime('%Y-%m-%d %H:%M') for x in w]
    out = dict(
        inputs=inputs, night=local(args.night), adjacent=local(adjacent), day=local(args.day),
        integrations=dict(night=len(zn), adjacent=len(za), day=len(zd)),
        mean_residual_ratio=dict(template_night=dict(median=float(np.nanmedian(own)), max=float(np.nanmax(own))),
                                 adjacent_night=dict(median=float(np.nanmedian(adj)), p10=float(np.nanpercentile(adj, 10)),
                                                     p90=float(np.nanpercentile(adj, 90)),
                                                     by_orientation={o: float(np.nanmedian(adj[orient == o])) for o in ('EW', 'NS')})),
        day_change=dict(
            median_night_v=float(np.median(night_v)), median_day_v=float(np.median(day_v)), median_day_residual=float(np.median(day_res)),
            by_orientation={o: dict(night_v=float(np.median(night_v[orient == o])), day_v=float(np.median(day_v[orient == o])),
                                    day_residual=float(np.median(day_res[orient == o])),
                                    day_minus_night=float(np.median((day_v - night_v)[orient == o])))
                            for o in ('EW', 'NS')}),
        largest_template=[dict(pair=[int(crosses[k][0]), int(crosses[k][1])], stations=[station[crosses[k][0]], station[crosses[k][1]]],
                               orientation=str(orient[k]), baseline_enu_m=[round(float(x), 2) for x in b[k]],
                               median_abs_s=float(s_amp[k]), night_v=float(night_v[k]), day_v=float(day_v[k]),
                               day_residual=float(day_res[k])) for k in top],
        bands_by_template=sorted(({'band_mhz': [x, x + 5], 'median_abs_s': v} for x, v in band_amp.items()),
                                 key=lambda r: -r['median_abs_s'])[:6],
        bands_lowest=sorted(({'band_mhz': [x, x + 5], 'median_abs_s': v} for x, v in band_amp.items()),
                            key=lambda r: r['median_abs_s'])[:3])
    text = json.dumps(out, indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
