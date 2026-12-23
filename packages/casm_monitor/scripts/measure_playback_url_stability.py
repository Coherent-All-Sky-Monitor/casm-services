"""Count playback chunk URLs that change when the end time advances.

Reads the saved store only and builds manifests without fixed scales, so no
visibility arrays are read. For each movie, the end advances by one
integration and by one hour from a pinned end; a changed URL is one the
browser has not buffered and must download.

    PYTHONPATH=. python scripts/measure_playback_url_stability.py --end 1796185000
    git show 55d5b29:casm_monitor/web/visibility_playback.py > OLD.py
    PYTHONPATH=. python scripts/measure_playback_url_stability.py --end 1796185000 --old OLD.py
"""
import argparse
import importlib.util
import json
import sys

from casm_monitor.collectors.vis import DT_S
from casm_monitor.config import load_settings
from casm_monitor.store import Store
from casm_monitor.web import visibility_playback as new
from casm_io.site import site_path

INPUTS = [31, 8, 9, 35, 25, 14, 23, 22, 21, 18, 44, 43, 41, 39, 37]
MOVIES = [dict(mode='auto', include_context=False), dict(mode='cross', include_context=True)]
STEPS = [('one integration', DT_S), ('one hour', 3600.)]


def load_old(path):
    spec = importlib.util.spec_from_file_location('casm_monitor.web._old_visibility_playback', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def urls(module, service, m):
    """Chunk addresses the browser would request, without encoding parameters."""
    if 'chunks' in m:
        return [c['url'] for c in m['chunks']]
    return [f"id={m['id']}&base={b}" for b in range(0, len(m['times']), module.CHUNK_SIZE)]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--end', type=float, required=True, help='pinned Unix end time, at least one hour before the newest data')
    parser.add_argument('--old', help='earlier visibility_playback.py to measure instead of the current one')
    parser.add_argument('--config')
    args = parser.parse_args()
    module = load_old(args.old) if args.old else new
    settings = load_settings(site_path('playback_config', override=args.config))
    reader = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    for span in (1, 2):
        for movie in MOVIES:
            service = module.PlaybackStore(settings, reader)
            kw = dict(inputs=INPUTS, reference_input=8, resolution='full', span_days=span, defer_limits=True,
                      encoding='power' if movie['mode'] == 'auto' else 'complex', **movie)
            before = urls(module, service, service.manifest(end=args.end, **kw))
            for label, step in STEPS:
                after = urls(module, service, service.manifest(end=args.end + step, **kw))
                added = [u for u in after if u not in set(before)]
                print(json.dumps(dict(implementation='old' if args.old else 'new', hours=24*span, step=label,
                                      context=movie['include_context'], mode=movie['mode'], chunks_before=len(before),
                                      chunks_after=len(after), changed=len(added),
                                      dropped=len([u for u in before if u not in set(after)]),
                                      unchanged=len(after) - len(added))), flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
