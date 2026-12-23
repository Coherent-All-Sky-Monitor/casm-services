#!/usr/bin/env python
"""Cold cost and peak memory of night templates, in process, read-only.

Chooses the default window for --inputs as the server does
(PlaybackStore.choose_night) and computes the templates of either the cross
view's pairs (each input against --reference, ``--case view``) or every cross
pair of the inputs (All pairs, ``--case all``) through PlaybackStore.night_templates,
with an empty template and row cache. Run one case per process: ru_maxrss is
the process peak. The OS page cache is not dropped.

    python scripts/measure_night_template_cost.py --case view
    python scripts/measure_night_template_cost.py --case all --estimator median
"""
import argparse
import json
import resource
import time
from types import SimpleNamespace

from casm_monitor.collectors.vis import STREAM_FULL
from casm_monitor.config import load_settings
from casm_monitor.store import Store
from casm_monitor.web import night_mean
from casm_monitor.web.science import geometry, select_layout
from casm_monitor.web.science_array import beamforming_membership
from casm_monitor.web.visibility_playback import PlaybackStore


def peak_mib():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--config', default=None)
    ap.add_argument('--inputs', default='', help='packet inputs; default the recorded beamforming set (the page default)')
    ap.add_argument('--reference', type=int, default=8)
    ap.add_argument('--case', choices=('view', 'all'), required=True)
    ap.add_argument('--estimator', choices=night_mean.ESTIMATORS, default=night_mean.DEFAULT_ESTIMATOR)
    args = ap.parse_args()
    settings = load_settings(args.config)
    reader = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    if args.inputs:
        inputs = sorted({int(x) for x in args.inputs.split(',')})
    else:
        now = time.time()
        ants, _ = geometry(select_layout(now - 3600, now)['path'])
        inputs = sorted(beamforming_membership(settings, reader, ants)['inputs'])
    playback = PlaybackStore(settings, reader)
    start_mib = peak_mib()
    t = time.perf_counter()
    template = playback.choose_night(inputs, playback.availability(STREAM_FULL)['end'], estimator=args.estimator)
    choose_s = time.perf_counter() - t
    if args.case == 'view':
        pairs = [(min(i, args.reference), max(i, args.reference)) for i in inputs if i != args.reference]
    else:
        pairs = [(i, j) for k, i in enumerate(inputs) for j in inputs[k + 1:]]
    spec = SimpleNamespace(night=template['window'], stream=STREAM_FULL, estimator=args.estimator)
    t = time.perf_counter()
    out = playback.night_templates(spec, pairs, template['rows'], template['ids'])
    cold_s = time.perf_counter() - t
    t = time.perf_counter()
    playback.night_templates(spec, pairs, template['rows'], template['ids'])
    warm_s = time.perf_counter() - t
    print(json.dumps(dict(case=args.case, estimator=args.estimator, inputs=inputs, pairs=len(pairs), window=template['public'], shards=len(template['rows']),
                          choose_s=round(choose_s, 3), cold_s=round(cold_s, 3), warm_s=round(warm_s, 6),
                          template_bytes=sum(v.nbytes for v in out.values()), cache=night_mean.TEMPLATES.stats(),
                          peak_rss_mib_before=round(start_mib, 1), peak_rss_mib=round(peak_mib(), 1)), indent=1))


if __name__ == '__main__':
    raise SystemExit(main())
