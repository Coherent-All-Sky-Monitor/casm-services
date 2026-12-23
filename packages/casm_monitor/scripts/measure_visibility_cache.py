"""Bounded saved-data cache benchmark; no board calls or production writes.

Uses the real render/snapshot functions, read-only SQLite and a NEW private
artifact directory. OS caches remain intact. Run with one BLAS/OpenMP thread.
The first call is application-cold, not a cold disk. --soak-seconds repeats
overlapping raw reads to test memory stability without regenerating figures.
"""
import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import resource
import time

import numpy as np
from PIL import Image

from casm_monitor.config import load_settings
from casm_monitor.store import Store
from casm_monitor.web import science, science_array, vis
from casm_monitor.web.visibility_cache import RowCache
from casm_monitor.web.visibility_metrics import capture


def digest_arrays(arrays):
    return {name: hashlib.sha256(np.ascontiguousarray(value).tobytes()).hexdigest()
            for name, value in arrays.items()}


def memory():
    fields = dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    return {name: fields.get(name, '').strip() for name in ('VmRSS','RssAnon','RssFile','VmHWM')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--end', type=float, default=None)
    parser.add_argument('--soak-seconds', type=float, default=0)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    settings = load_settings(args.config)
    end = args.end or (int(time.time()//60)*60)
    req = science.ScienceRequest(pairs=[(8,17)],t0=end-86400,t1=end,
        fmin=390.625,fmax=484.375,reference='raw',kind='amplitude_waterfall')
    report = dict(started=time.time(), selection=req.model_dump(), cases=[],
                  scope='Read-only saved shards; scratch artifacts; no OS cache clearing or services changed')
    source = Path(science.__file__).parent
    report['source_hashes'] = {name: hashlib.sha256((source/name).read_bytes()).hexdigest()
        for name in ('science.py','science_array.py','vis.py','visibility_cache.py','visibility_metrics.py')}
    cache = RowCache(128*1024**2)
    def measure(name, fn):
        with capture() as profile:
            start = time.perf_counter()
            result = fn()
            elapsed = time.perf_counter()-start
        record = dict(name=name, seconds=elapsed, stages=profile.stages,
                      counts=profile.counts, gauges=profile.gauges, memory=memory(), cache=cache.stats())
        report['cases'].append(record)
        print(json.dumps(record), flush=True)
        (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
        return result, record
    with Store(settings.db_path, read_only=True, store_root=settings.store_root) as reader:
        # Fix the measured manifest/membership across the A/B. This read-only
        # transaction lasts only through the bounded benchmark, not the service.
        reader.query('BEGIN')
        expected = None
        for name, enabled in [('render_off_1',False),('render_cold',True),('render_warm_1',True),
                              ('render_off_2',False),('render_warm_2',True)]:
            vis.ROW_CACHE = cache if enabled else RowCache(0)
            local = replace(settings, observation_cache_root=args.output/name)
            result, record = measure(name, lambda: science.render_product(local,reader,req))
            dest = science.cache_dir(local)/'science'/result['id']
            with np.load(dest/'data.npz') as arrays:
                record['arrays'] = digest_arrays(arrays)
            with Image.open(dest/'plot-0.png') as image:
                record['pixels'] = hashlib.sha256(np.asarray(image).tobytes()).hexdigest()
            signature = (record['arrays'], record['pixels'], result['provenance']['source_shards'])
            if expected is None:
                expected = signature
            assert signature == expected, 'Cached render differs from uncached output'
        for mode in ('auto','cross'):
            expected = None
            for name, enabled in [(mode+'_off',False),(mode+'_cold',True),(mode+'_warm',True)]:
                vis.ROW_CACHE = cache if enabled else RowCache(0)
                # Force reassembly, so a higher-level exact-window hit cannot hide reads.
                science_array._CACHE.clear()
                body, record = measure(name, lambda: science_array.snapshot(settings,reader,mode=mode,
                    images='none' if mode=='auto' else 'amp'))
                import gzip
                record['body_sha256'] = hashlib.sha256(gzip.decompress(body)).hexdigest()
                if expected is None:
                    expected = record['body_sha256']
                assert record['body_sha256'] == expected, 'Snapshot contents changed during comparison'
        vis.ROW_CACHE = cache
        vstore = vis.VisStore(settings,reader)
        until = time.monotonic()+args.soak_seconds
        rounds = 0
        before = memory()
        opened = 0
        start = time.perf_counter()
        while time.monotonic() < until:
            shift = (rounds%60)*.001  # Same samples, distinct exact request bounds.
            with capture() as profile:
                vstore.series('vis_avg8',req.t0+shift,req.t1+shift,req.pairs,allow_full_fallback=False)
            opened += profile.counts.get('shard_opens',0)
            rounds += 1
        report['soak'] = dict(rounds=rounds, seconds=time.perf_counter()-start, shard_opens=opened,
                              before=before, after=memory(), cache=cache.stats())
    report['finished'] = time.time()
    report['max_rss_kib'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'soak':report['soak'],'output':str(args.output)}),flush=True)


if __name__ == '__main__':
    main()
