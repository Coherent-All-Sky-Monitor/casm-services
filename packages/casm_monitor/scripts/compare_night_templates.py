#!/usr/bin/env python
"""Evidence for the night template of cross-correlations: estimator and window length.

Read-only. Lists vis_full shards from the monitor store (SQLite opened
read-only) and reads their Zarr arrays directly; nothing is written to the
store. The windows come from the Calibration tab's static-window suggestion
(``calibration_planning.sky_plan``) of each retained local date: windows of
15-180 min centred on it, and the same lengths ending at its end (Sun at or
below -10 deg throughout). Baselines are the beamforming antennas' crosses
(packet 29, antenna 30, left out). 420-430 MHz is left out of every summary.

Estimators compared: complex mean, per-channel median of Real and Imag, and a
3-sigma clipped mean (MAD about the median). Metrics, per baseline then the
median over a group:

* repeat: median over channels of |S_A - S_B| / mean(|S_A|, |S_B|) between
  templates of two nights at the same length.
* adjacent: median over channels of mean_t |V_B - S_A|^2 / mean_t |V_B|^2 over
  night B's 30 min suggestion window, template S_A from an adjacent night A
  (1 = nothing removed); ``self`` uses B's own mean (the floor of that window).
* converge: median over channels of |S_L - S_180| / |S_180| on one night.
* noise: radiometer noise of the template, sqrt(A_i A_j / (dnu tau N)) / |S|
  (the median's asymptotic noise is 1.2533 times this).
* fringe turns of Cyg A and Cas A over the window at 437.5 MHz.
* burst: an all-channel burst of 30 x median_t |V| at one random phase added to
  one (two) integrations of a window ending at the suggestion's end; median
  |S_burst - S| / |S|.
* gap: 15% of that window's integrations (at least two) removed; median |S_gap - S| / |S|.

    python scripts/compare_night_templates.py --out <output_dir>/compare.json
"""
import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import numpy as np
import zarr

from casm_monitor.collectors.vis import DT_S, STREAM_FULL
from casm_monitor.config import load_settings
from casm_monitor.store import ShardReader, Store
from casm_monitor.web.calibration_planning import LOCAL, sky_plan
from casm_monitor.web.science import geometry, select_layout
from casm_monitor.web.science_array import beamforming_membership

LENGTHS = (15, 30, 60, 120, 180)  # minutes
DNU = 30517.578125  # native channel width, Hz
EXCLUDE = (420., 430.)  # MHz, left out of summaries
LEFT_OUT = {29}  # packet of antenna 30


def triu(n, i, j):
    return i * n - i * (i - 1) // 2 + (j - i)


def mean_template(z, minimum):
    finite = np.isfinite(z)
    acc = np.zeros(z.shape[1:], np.complex128)
    for k in range(len(z)):
        acc += np.where(finite[k], z[k], 0)
    n = finite.sum(axis=0)
    with np.errstate(invalid='ignore', divide='ignore'):
        out = acc / n
    out[n < minimum] = np.nan
    return out


def median_template(z, minimum):
    finite = np.isfinite(z)
    re = np.where(finite, z.real, np.nan).astype(np.float64)
    im = np.where(finite, z.imag, np.nan).astype(np.float64)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        out = np.nanmedian(re, axis=0) + 1j * np.nanmedian(im, axis=0)
    out[finite.sum(axis=0) < minimum] = np.nan
    return out


def clipped_template(z, minimum, k=3.):
    finite = np.isfinite(z)
    re = np.where(finite, z.real, np.nan).astype(np.float64)
    im = np.where(finite, z.imag, np.nan).astype(np.float64)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        keep = finite.copy()
        for x in (re, im):
            med = np.nanmedian(x, axis=0)
            sig = 1.4826 * np.nanmedian(np.abs(x - med), axis=0)
            keep &= (np.abs(x - med) <= k * sig) | (sig == 0)
        acc = np.where(keep, re + 1j * im, 0).sum(axis=0)
        out = acc / keep.sum(axis=0)
    out[finite.sum(axis=0) < minimum] = np.nan
    return out


ESTIMATORS = {'mean': mean_template, 'median': median_template, 'clipped': clipped_template}


def minimum_of(t0, t1):
    return math.ceil(.8 * (t1 - t0) / DT_S)


def read_span(rows, inputs, pairs, threads):
    """[time, pair, channel] complex64 for ``pairs`` (packet IDs), stamps, freq."""
    def one(row):
        meta = row['meta']
        rank = {p: k for k, p in enumerate(meta['inputs'])}
        n = len(meta['inputs'])
        flat, missing = [], []
        for k, (i, j) in enumerate(pairs):
            if i in rank and j in rank:
                a, b = sorted((rank[i], rank[j]))
                flat.append(triu(n, a, b))
            else:
                flat.append(0)
                missing.append(k)
        arr = zarr.open_group(store=row['path'], mode='r')['data']
        cube = np.asarray(arr.oindex[flat, :]) if arr.ndim == 2 else np.asarray(arr.oindex[0, flat, :])
        cube = np.array(cube, np.complex64)
        cube[missing] = np.nan
        return cube, float(meta['t'][0])
    with ThreadPoolExecutor(threads) as pool:
        out = list(pool.map(one, rows))
    order = np.argsort([t for _, t in out])
    z = np.stack([out[k][0] for k in order])
    t = np.asarray([out[k][1] for k in order])
    meta = rows[0]['meta']
    f = meta['freq_top_mhz'] - np.arange(meta['nchan']) * meta['chan_bw_mhz']
    return z, t, f


def fringe_turns(name, b_enu, t0, t1, freq_hz):
    from casm_vis_analysis.fringe_stop import geometric_delay
    from casm_vis_analysis.sources import source_enu
    grid = np.arange(t0, t1 + 1, 60.)
    tau = np.asarray(geometric_delay(source_enu(name, grid), b_enu)).reshape(len(grid), -1)
    return np.abs(np.diff(tau, axis=0)).sum(axis=0) * freq_hz


def band_median(x, good):
    with np.errstate(invalid='ignore'):
        return np.nanmedian(x[..., good], axis=-1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--config', default=None)
    ap.add_argument('--out', required=True)
    ap.add_argument('--threads', type=int, default=8)
    args = ap.parse_args()
    settings = load_settings(args.config)
    store = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    shards = ShardReader(store)
    span = store.query("SELECT MIN(t0) AS a, MAX(t1) AS b FROM shards WHERE stream=?", (STREAM_FULL,))[0]
    first, last = float(span['a']), float(span['b'])
    layout = select_layout(last - 86400, last)
    ants, _ = geometry(layout['path'])
    members = beamforming_membership(settings, store, ants)
    inputs = sorted(set(members['inputs']) - LEFT_OUT)
    pos = {a['packet_idx']: np.asarray(a['position_enu_m'], float) for a in ants}
    station = {a['packet_idx']: a['station'] for a in ants}
    crosses = [(i, j) for k, i in enumerate(inputs) for j in inputs[k + 1:]]
    autos = [(i, i) for i in inputs]
    pairs = crosses + autos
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

    # Retained local dates whose suggestion lies inside the saved data.
    nights = {}
    day = datetime.fromtimestamp(last, LOCAL).date()
    for back in range(8):
        d = (day - timedelta(days=back)).isoformat()
        s = sky_plan(d)['suggestion']
        if s and s['dark'] and first <= s['selection'][1] - 180 * 60 and s['selection'][1] + 105 * 60 <= last:
            nights[d] = s
    dates = sorted(nights)
    print('nights', dates, 'inputs', inputs, len(crosses), 'crosses')

    templates, evals, info, burst, gap, cost = {}, {}, {}, {}, {}, {}
    rng = np.random.default_rng(7)
    good = None
    for d in dates:
        s0, s1 = nights[d]['selection']
        c = .5 * (s0 + s1)
        windows = {('centred', L): (c - 30 * L, c + 30 * L) for L in LENGTHS}
        windows.update({('dark', L): (s1 - 60 * L, s1) for L in LENGTHS})
        lo, hi = min(w[0] for w in windows.values()), max(w[1] for w in windows.values())
        rows = shards.list(STREAM_FULL, t0=lo, t1=hi)
        t_read = time.perf_counter()
        z, t, f = read_span(rows, inputs, pairs, args.threads)
        print(d, len(rows), 'shards read in', round(time.perf_counter() - t_read, 1), 's')
        good = (f < EXCLUDE[0]) | (f > EXCLUDE[1])
        zc, za = z[:, :len(crosses)], z[:, len(crosses):].real
        plan = sky_plan(d)
        track = {tr['id']: np.asarray(tr['altitude_deg']) for tr in plan['tracks']}
        grid = np.asarray(plan['times'])
        alt = lambda name, x: float(np.interp(x, grid, track[name]))
        for key, (w0, w1) in windows.items():
            sel = (t >= w0) & (t <= w1)
            n = int(sel.sum())
            minimum = minimum_of(w0, w1)
            amps = za[sel].mean(axis=0)
            ii = [inputs.index(i) for i, _ in crosses]
            jj = [inputs.index(j) for _, j in crosses]
            noise = np.sqrt(np.abs(amps[ii] * amps[jj]) / (DNU * DT_S * max(n, 1)))
            info[(d, key)] = dict(start=w0, end=w1, integrations=n, minimum=minimum,
                                  alt={name: [alt(name, w0), alt(name, w1)] for name in ('sun', 'cyg-a', 'cas-a', 'tau-a')})
            for name, fn in ESTIMATORS.items():
                tic = time.perf_counter()
                S = fn(zc[sel], minimum)
                elapsed = time.perf_counter() - tic
                templates[(d, key, name)] = S
                cost.setdefault((name, key[1]), []).append(elapsed / len(crosses) * 1e3)
                evals[(d, key, name, 'noise')] = band_median(noise / np.abs(S), good) * (1.2533 if name == 'median' else 1.)
        # Night B side of the adjacent-night residual: the 30 min suggestion window.
        sel = (t >= s0) & (t <= s1)
        evals[(d, 'V')] = zc[sel].astype(np.complex128)
        # Burst and gap sensitivity on the windows ending at the suggestion's end.
        for L in LENGTHS:
            w0, w1 = windows[('dark', L)]
            zw = zc[(t >= w0) & (t <= w1)]
            minimum = minimum_of(w0, w1)
            scale = np.nanmedian(np.abs(zw), axis=0)
            picks = rng.choice(len(zw), size=max(2, int(.15 * len(zw))), replace=False)
            phase = np.exp(2j * np.pi * rng.random())
            for name, fn in ESTIMATORS.items():
                S = templates[(d, ('dark', L), name)]
                for hits in (1, 2):
                    zb = zw.copy()
                    zb[picks[:hits]] += (30 * scale * phase).astype(np.complex64)
                    burst[(d, name, hits, L)] = band_median(np.abs(fn(zb, minimum) - S) / np.abs(S), good)
                gap[(d, name, L)] = band_median(np.abs(fn(np.delete(zw, picks, axis=0), minimum) - S) / np.abs(S), good)
        del z, zc, za

    def group_stats(values):
        return {g: float(np.nanmedian(values[idx])) for g, idx in groups.items()}

    result = dict(nights={d: dict(selection=nights[d]['selection'], altitude_max_deg=nights[d]['altitude_max_deg'],
                                  local=[datetime.fromtimestamp(x, LOCAL).strftime('%Y-%m-%d %H:%M') for x in nights[d]['selection']])
                          for d in dates},
                  windows={f'{d} {k[0]} {k[1]}': dict(v, local=[datetime.fromtimestamp(x, LOCAL).strftime('%H:%M') for x in (v['start'], v['end'])])
                           for (d, k), v in info.items()},
                  inputs=inputs, stations=[station[i] for i in inputs],
                  groups={g: len(idx) for g, idx in groups.items()}, metrics={})
    adjacent = [(a, b) for a, b in zip(dates, dates[1:])] + [(b, a) for a, b in zip(dates, dates[1:])]
    pairs_nights = [(a, b) for k, a in enumerate(dates) for b in dates[k + 1:]]
    freq_hz = 437.5e6
    for kind in ('centred', 'dark'):
        for L in LENGTHS:
            key = (kind, L)
            for name in ESTIMATORS:
                rep = np.nanmedian([band_median(np.abs(templates[(a, key, name)] - templates[(b2, key, name)])
                                                / (.5 * (np.abs(templates[(a, key, name)]) + np.abs(templates[(b2, key, name)]))), good)
                                    for a, b2 in pairs_nights], axis=0)
                adj, own = [], []
                for a, b2 in adjacent:
                    V = evals[(b2, 'V')]
                    p_raw = np.mean(np.abs(V) ** 2, axis=0)
                    adj.append(band_median(np.mean(np.abs(V - templates[(a, key, name)]) ** 2, axis=0) / p_raw, good))
                    own.append(band_median(np.mean(np.abs(V - V.mean(axis=0)) ** 2, axis=0) / p_raw, good))
                conv = np.nanmedian([band_median(np.abs(templates[(d, key, name)] - templates[(d, (kind, 180), name)])
                                                 / np.abs(templates[(d, (kind, 180), name)]), good) for d in dates], axis=0)
                noise = np.nanmedian([evals[(d, key, name, 'noise')] for d in dates], axis=0)
                result['metrics'][f'{kind} {L} {name}'] = dict(
                    repeat=group_stats(rep), adjacent=group_stats(np.nanmedian(adj, axis=0)),
                    self=group_stats(np.nanmedian(own, axis=0)), converge=group_stats(conv), noise=group_stats(noise),
                    cost_ms_per_pair=float(np.median(cost[(name, L)])))
            w0 = info[(dates[-1], key)]['start']
            w1 = info[(dates[-1], key)]['end']
            result['metrics'][f'{kind} {L} fringe'] = {
                src: group_stats(fringe_turns(src, b, w0, w1, freq_hz)) for src in ('cyg_a', 'cas_a')}
    result['burst'] = {f'{name} {hits} {L}': group_stats(np.nanmedian([burst[(d, name, hits, L)] for d in dates], axis=0))
                       for name in ESTIMATORS for hits in (1, 2) for L in LENGTHS}
    result['gap'] = {f'{name} {L}': group_stats(np.nanmedian([gap[(d, name, L)] for d in dates], axis=0))
                     for name in ESTIMATORS for L in LENGTHS}
    with open(args.out, 'w') as fh:
        json.dump(result, fh, indent=1)
    print('wrote', args.out)


if __name__ == '__main__':
    main()
