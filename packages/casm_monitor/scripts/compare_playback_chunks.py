"""Compare content-addressed playback chunks with the earlier id/base implementation.

Reads the saved store only. For each selection, both implementations build a
manifest for the same end time; every integration present in both is compared
bit for bit (float32 words, including NaN payloads), with its timestamp and
pair order. Fixed plot scales are compared as JSON.

    git show 55d5b29:casm_monitor/web/visibility_playback.py > OLD.py
    PYTHONPATH=. python scripts/compare_playback_chunks.py --old OLD.py --end 1796185000
"""
import argparse
import importlib.util
import json
import sys

import numpy as np

from casm_monitor.config import load_settings
from casm_monitor.store import Store
from casm_monitor.web import visibility_playback as new
from casm_io.site import site_path

INPUTS = [31, 8, 9, 35, 25, 14, 23, 22, 21, 18, 44, 43, 41, 39, 37]
CASES = [
    dict(mode='auto', encoding='power', resolution='full', span_days=1, include_context=False),
    dict(mode='cross', encoding='complex', resolution='full', span_days=1, include_context=True, reference='raw'),
    dict(mode='cross', encoding='complex', resolution='full', span_days=1, include_context=False, reference='sun'),
    dict(mode='cross', encoding='preview', resolution='full', span_days=1, include_context=False, reference='raw'),
    dict(mode='matrix', encoding='complex', resolution='full', span_days=1, include_context=False, inputs=INPUTS[:4]),
    dict(mode='cross', encoding='complex', resolution='avg8', span_days=2, include_context=True, reference='raw'),
]


def decode(data):
    n = int.from_bytes(data[:4], 'little')
    meta = json.loads(data[4:4+n])
    raw = np.frombuffer(data[4+n:], dtype='u1')
    if meta.get('byte_shuffle') == 4:  # lanes of byte 0, 1, 2, 3 back to words
        raw = raw.reshape(4, -1).T.copy()
    return meta, raw.view('<u4').reshape(meta['shape'])


def load_old(path):
    spec = importlib.util.spec_from_file_location('casm_monitor.web._old_visibility_playback', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--old', required=True, help='earlier visibility_playback.py')
    parser.add_argument('--end', type=float, required=True, help='pinned Unix end time')
    parser.add_argument('--config')
    args = parser.parse_args()
    old = load_old(args.old)
    settings = load_settings(site_path('playback_config', override=args.config))
    reader = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    results = []
    for case in CASES:
        case = dict(case)
        encoding = case.pop('encoding')
        kw = dict(inputs=case.pop('inputs', INPUTS), reference_input=8, end=args.end, **case)
        a, b = old.PlaybackStore(settings, reader), new.PlaybackStore(settings, reader)
        ma, mb = a.manifest(**kw), b.manifest(**kw)
        old_rows = {}
        for base in range(0, len(ma['times']), old.CHUNK_SIZE):
            meta, words = decode(a.batch(ma['id'], base, encoding, True if encoding != 'preview' else False))
            assert meta['pairs'] == [list(p) for p in ma['pairs']]
            old_rows.update({t: words[k] for k, t in enumerate(meta['times'])})
        compared = identical = 0
        for c, spec in zip(mb['chunks'], b.manifests[mb['id']]['specs']):
            meta, words = decode(b.batch(spec, encoding, encoding != 'preview'))
            assert meta['times'] == mb['times'][c['first']:c['first']+c['count']]
            assert meta['pairs'] == [list(p) for p in mb['pairs']] == [list(p) for p in ma['pairs']]
            for k, t in enumerate(meta['times']):
                if t in old_rows:
                    compared += 1
                    identical += int(np.array_equal(old_rows[t], words[k]))
        view_a = ma['times']
        view_b = mb['times'][mb['data_first_frame'] if kw['include_context'] else mb['first_frame']:]
        results.append(dict(case=dict(kw, inputs=len(kw['inputs']), encoding=encoding), old_times=len(ma['times']),
                            new_times=len(mb['times']), new_chunks=len(mb['chunks']), compared=compared,
                            identical=identical, same_view_times=view_a == view_b,
                            same_limits=ma['limits'] == mb['limits']))
        print(json.dumps(results[-1]), flush=True)
    ok = all(r['compared'] and r['compared'] == r['identical'] and r['same_view_times'] and r['same_limits'] for r in results)
    print('ALL IDENTICAL' if ok else 'MISMATCH')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
