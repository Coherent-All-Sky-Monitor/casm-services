#!/usr/bin/env python
"""Phase rate before and after fringe-stopping toward Cyg A and Cas A, on real data.

Read-only. Reads vis_full shards (store SQLite opened read-only) of a few
beamforming baselines (packet 29, antenna 30, left out) over a window, removes
the night template (complex mean of the table window, as the page's default),
and measures the phase rate (rad/s) per channel as the angle of the lag-one
product sum_t V(t+1) conj(V(t)) over the integration time, then the median over
440-450 MHz and 450-484 MHz channels (420-430 MHz left out). Rates: raw, the
geometric rate predicted for the source, and after
vis_ops.fringe_stop_source (the server's function) for Cyg A, Cas A and the Sun.
A source that dominates the subtracted visibility gives a raw rate near its
predicted rate and a stopped rate near zero.

    python scripts/check_fringe_sources.py --t0 2026-12-07T01:40:00Z --t1 2026-12-07T03:40:00Z --out FILE
"""
import argparse
import json
from datetime import datetime

import numpy as np

from casm_monitor import vis_ops
from casm_monitor.collectors.vis import DT_S, STREAM_FULL
from casm_monitor.config import load_settings
from casm_monitor.store import ShardReader, Store
from casm_monitor.web import night_mean
from casm_monitor.web.calibration_planning import altitude_tracks
from casm_monitor.web.night_window import lookup, morning_of
from casm_monitor.web.science import geometry, select_layout
from casm_monitor.web.science_array import beamforming_membership

LEFT_OUT = {29}
BANDS = {'440-450 MHz': (440., 450.), '450-484 MHz': (450., 484.375)}
SOURCES = ('cyg-a', 'cas-a', 'sun')


def read(shards, t0, t1, pairs):
    """[time, pair, channel] complex128 of stored ascending ``pairs``, stamps, MHz."""
    import zarr
    cubes, stamps = [], []
    for row in shards.list(STREAM_FULL, t0=t0, t1=t1):
        meta = row['meta']
        rank = {p: k for k, p in enumerate(meta['inputs'])}
        n = len(meta['inputs'])
        flat = [rank[i] * n - rank[i] * (rank[i] - 1) // 2 + (rank[j] - rank[i]) for i, j in pairs]
        arr = zarr.open_group(store=row['path'], mode='r')['data']
        cube = np.asarray(arr.oindex[flat, :])[None] if arr.ndim == 2 else np.asarray(arr.oindex[:, flat, :])
        cubes.append(np.asarray(cube, np.complex128))
        stamps += [float(t) for t in meta['t']]
    order = np.argsort(stamps)
    meta = row['meta']
    f = meta['freq_top_mhz'] - np.arange(meta['nchan']) * meta['chan_bw_mhz']
    return np.concatenate(cubes)[order], np.asarray(stamps)[order], f


def rate(z, t):
    """Phase rate (rad/s) per [pair, channel] from consecutive integrations only."""
    step = np.diff(t)
    ok = np.abs(step - DT_S) < 1
    lag = (z[1:] * np.conj(z[:-1]))[ok]
    return np.angle(np.nansum(lag, axis=0)) / DT_S


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--config', default=None)
    ap.add_argument('--t0', required=True, help='UTC ISO time')
    ap.add_argument('--t1', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()
    t0 = datetime.fromisoformat(args.t0.replace('Z', '+00:00')).timestamp()
    t1 = datetime.fromisoformat(args.t1.replace('Z', '+00:00')).timestamp()
    settings = load_settings(args.config)
    store = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    shards = ShardReader(store)
    ants, _ = geometry(select_layout(t1 - 3600, t1)['path'])
    inputs = sorted(set(beamforming_membership(settings, store, ants)['inputs']) - LEFT_OUT)
    pos = {a['packet_idx']: np.asarray(a['position_enu_m'], float) for a in ants}
    station = {a['packet_idx']: a['station'] for a in ants}
    crosses = [(i, j) for k, i in enumerate(inputs) for j in inputs[k + 1:]]
    b = {p: pos[p[1]] - pos[p[0]] for p in crosses}
    # Longest east-west and north-south baselines, and the longest overall.
    picks = sorted({max(crosses, key=lambda p: abs(b[p][0])), max(crosses, key=lambda p: abs(b[p][1])),
                    max(crosses, key=lambda p: np.hypot(*b[p][:2]))})
    z, t, f = read(shards, t0, t1, picks)
    start, end, _ = lookup(morning_of(t1))
    zn, tn, _ = read(shards, start, end, picks)
    S = night_mean.estimate(zn.astype(np.complex64), night_mean.minimum((start, end)))
    v = z - S[None]
    alt = {tr['id']: tr['altitude_deg'] for tr in altitude_tracks(np.asarray([t0, (t0 + t1) / 2, t1]), [(s, s) for s in SOURCES])}
    used = sorted({i for p in picks for i in p})
    rank = {u: k for k, u in enumerate(used)}
    positions = np.asarray([pos[u] for u in used])
    idx = [(rank[i], rank[j]) for i, j in picks]
    out = dict(window=[t0, t1], night_window=[start, end], integrations=len(t), elevation_deg=alt,
               baselines=[dict(pair=p, stations=[station[p[0]], station[p[1]]], enu_m=b[p].round(2).tolist()) for p in picks], rates={})
    raw = rate(v, t)
    for name, (lo, hi) in BANDS.items():
        band = (f >= lo) & (f <= hi)
        row = {'raw': np.median(raw[:, band], axis=1).tolist()}
        for s in SOURCES:
            tau = vis_ops.source_delays(s, positions, idx, t)
            # Predicted fringe rate: d(2 pi f tau)/dt at the band centre, the sign of the stored product.
            predicted = -vis_ops.FRINGE_STOP_SIGN * 2 * np.pi * np.median(f[band]) * 1e6 * np.diff(tau, axis=0).mean(axis=0) / np.diff(t).mean()
            stopped = rate(vis_ops.fringe_stop_source(s, v, f, positions, idx, t), t)
            row[f'{s} predicted'] = predicted.tolist()
            row[f'{s} stopped'] = np.median(stopped[:, band], axis=1).tolist()
        out['rates'][name] = row
    for name, row in out['rates'].items():
        print(name)
        for k, vals in row.items():
            print(f'  {k:16s}', ' '.join(f'{x * 1e3:8.3f}' for x in vals), 'mrad/s')
    print('baselines', [(x['stations'], x['enu_m']) for x in out['baselines']])
    print('elevation', json.dumps({k: [round(a, 1) for a in v] for k, v in alt.items()}))
    with open(args.out, 'w') as fh:
        json.dump(out, fh, indent=1)


if __name__ == '__main__':
    main()
