#!/usr/bin/env python3
"""Match each live Kafka bandpass row to the visibility autocorrelation it resembles.

Read-only: the Kafka frame mirror and the vis latest-integration mirror of a
store. Prints, per row, the best-matching input, its slot and ADC from the
layout, the correlation, the runner-up and whether ``rowmap.formula_row``
gives that row.

    python scripts/measure_kafka_rows.py LAYOUT_CSV [STORE_LATEST_DIR]
"""
import csv
import sys
import time
from pathlib import Path

import numpy as np

# The repo this script sits in, ahead of any installed copy.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from casm_io.correlator.baselines import triu_flat_index  # noqa: E402

from casm_monitor.collectors import rowmap  # noqa: E402
from casm_io.site import site_path


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    layout = {int(r['packet_idx']): r for r in csv.DictReader(open(argv[0]))}
    latest = argv[1] if len(argv) > 1 else str(site_path('monitor_store_root') / 'latest')
    k = np.load(f'{latest}/kafka_bp_frame.npz')
    v = np.load(f'{latest}/vis_latest.npz')
    rows = [int(r) for r in k['rows']]
    power = 10 ** (np.asarray(k['power_db'], np.float64) / 10)
    inputs = [int(p) for p in v['inputs']]
    n = len(inputs)
    autos = np.stack([np.abs(v['vis'][triu_flat_index(n, i, i)]) for i in range(n)]).astype(np.float64)
    corr = rowmap.correlation_matrix(power, autos, rowmap.band_mask(np.asarray(v['freq_mhz'])))
    stamp = lambda t: time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(float(t)))  # noqa: E731
    print(f"kafka frame {stamp(k['ts'])}, vis {stamp(v['ts'])} obs {v['obs']}")
    print('row  best_packet slot adc  corr  runner_packet runner_corr  margin  formula_row')
    agree = 0
    for a, row in enumerate(rows):
        best, runner = np.argsort(corr[a])[::-1][:2]
        p = inputs[best]
        lab = layout.get(p, {})
        ok = rowmap.formula_row(p) == row
        agree += ok
        print(f"{row:3d}  {p:3d}  {lab.get('slot', '?'):>2} {lab.get('adc', '?'):>3}  {corr[a, best]:.3f}  "
              f"{inputs[runner]:3d}  {corr[a, runner]:.3f}  {corr[a, best] - corr[a, runner]:.3f}  "
              f"{'yes' if ok else 'no'}")
    print(f'{agree} of {len(rows)} rows match rowmap.formula_row')


if __name__ == '__main__':
    main()
