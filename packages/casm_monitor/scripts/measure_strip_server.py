#!/usr/bin/env python
"""Server cost of the page waterfall strips: cold view, one-integration update, peak RSS.

Read-only GETs against a separate monitor instance (default 127.0.0.1:8074;
never the production workspace). Restart that instance first for a cold
measurement. Strips are fetched as the browser does: four at a time, gzip.
With --tiles the same view is requested from the previous server-drawn path
(`/api/science/array?images=...`) for comparison; restart in between.

    python scripts/measure_strip_server.py --pid PID [--wait-update] [--tiles]
"""
import argparse
import gzip
import json
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

DEFAULT_INPUTS = '31,8,9,35,25,14,23,22,21,18,44,43,41,39,37'


def get(url):
    """Body as sent on the wire (gzip when the server compresses)."""
    request = urllib.request.Request(url, headers={'Accept-Encoding': 'gzip'})
    with urllib.request.urlopen(request, timeout=600) as r:
        return r.read()


def get_json(url):
    request = urllib.request.Request(url, headers={'Accept-Encoding': 'gzip'})
    with urllib.request.urlopen(request, timeout=600) as r:
        body = r.read()
        return json.loads(gzip.decompress(body) if r.headers.get('Content-Encoding') == 'gzip' else body)


def memory(pid):
    fields = {}
    for line in open(f'/proc/{pid}/status'):
        key, _, value = line.partition(':')
        if key in ('VmRSS', 'VmHWM'):
            fields[key] = round(int(value.split()[0]) / 1024, 1)  # MiB
    return fields


def wait_for_integration(args):
    history = f'{args.base}/api/science/array/history?resolution=full'
    end = get_json(history)['end']
    while get_json(history)['end'] == end:
        time.sleep(5)


def table(args, end=None):
    q = dict(inputs=args.inputs, mode=args.mode, reference_input=8, reference='raw', hours=24, fmin=390.625, fmax=484.375)
    if end is not None:
        q['end'] = repr(end)
    t = time.perf_counter()
    m = get_json(f'{args.base}/api/science/array/strips?{urllib.parse.urlencode(q)}')
    return m, time.perf_counter() - t


def strips(args, urls):
    t = time.perf_counter()
    with ThreadPoolExecutor(4) as pool:
        sizes = list(pool.map(lambda u: len(get(args.base + u)), urls))
    return time.perf_counter() - t, sum(sizes)


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--base', default='http://127.0.0.1:8074')
    p.add_argument('--pid', type=int, required=True, help='PID of that instance, for RSS')
    p.add_argument('--inputs', default=DEFAULT_INPUTS)
    p.add_argument('--mode', default='cross')
    p.add_argument('--encoding', default='amp')
    p.add_argument('--wait-update', action='store_true', help='also time the first update after a new integration')
    p.add_argument('--tiles', action='store_true', help='time the previous server-drawn view instead')
    args = p.parse_args()
    out = dict(before=memory(args.pid))
    if args.tiles:
        images = 'power_db' if args.mode == 'auto' else args.encoding
        q = urllib.parse.urlencode(dict(resolution='full', statistic='latest', mode=args.mode, reference='raw',
                                        reference_input=8, hours=24, fmin=390.625, fmax=484.375, images=images))
        t = time.perf_counter()
        size = len(get(f'{args.base}/api/science/array?{q}'))
        out.update(tiles_cold_s=round(time.perf_counter() - t, 2), tiles_bytes=size, after=memory(args.pid))
        if args.wait_update:
            wait_for_integration(args)
            t = time.perf_counter()
            size = len(get(f'{args.base}/api/science/array?{q}'))
            out.update(tiles_update_s=round(time.perf_counter() - t, 2), tiles_update_bytes=size,
                       after_update=memory(args.pid))
        print(json.dumps(out))
        return
    m, manifest_s = table(args)
    urls = [c['url'] + f'&encoding={args.encoding}' for c in m['chunks']]
    cold_s, size = strips(args, urls)
    out.update(manifest_cold_s=round(manifest_s, 2), strips=len(urls), strips_cold_s=round(cold_s, 2),
               wire_bytes=size, after_cold=memory(args.pid))
    warm_s, _ = strips(args, urls)
    out['strips_warm_s'] = round(warm_s, 2)
    if args.wait_update:
        wait_for_integration(args)
        m2, manifest_s = table(args)
        new = [c['url'] + f'&encoding={args.encoding}' for c in m2['chunks']]
        changed = [u for u in new if u not in set(urls)]
        update_s, size = strips(args, changed)
        out.update(update_manifest_s=round(manifest_s, 2), update_strips=len(changed),
                   update_strips_s=round(update_s, 2), update_bytes=size, after_update=memory(args.pid))
    print(json.dumps(out))


if __name__ == '__main__':
    main()
