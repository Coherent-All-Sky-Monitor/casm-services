#!/usr/bin/env python
"""Independent check of the night template subtraction against a running monitor.

Reads the template window's and the display chunks' vis_full shards directly
with Zarr (store SQLite opened read-only), forms V - S in complex128 with plain
NumPy (the template as per-component sums of finite samples over their count,
none where a channel has fewer than 80% of the window's integrations), and
compares it with the server's hover strips (float32) and coded strips. Covers
a conjugated pair (target above the reference), a pair the other way round, the
reference autocorrelation (never changed), a chunk next to a gap in the saved
stamps when the window has one, and the fringe-stopped references (--references:
Sun, Cyg A, Cas A), stopped after the subtraction with an independent NumPy
fringe-stop (delay from the casm_vis_analysis source direction, V exp(-2 pi i f tau)
in complex128; --no-night checks the references alone). --estimator
median forms the template as the median of the finite Re and of the finite Im
samples instead; --window START,END (Unix s) requests that window in place of
the table's.

With --compare-off URL (an instance of the code before the option, on the same
store) it instead checks that without the option this instance answers byte for
byte as that one (status, headers, body), raw and Sun: strip tables at a fixed
end, every strip of the cross tables in the table's format and 1 and its 304
revalidation, hover strips, All pairs batches, array snapshots with each image
variant at avg8 and full, playback manifests with every chunk in each encoding
and a 304, error replies, and /render (window-mean spectra and a waterfall; PNGs,
range files and arrays compared, the reply without its product id, code hash and
render time). Both instances need their own observation root
(CASM_MONITOR_OBSERVATION_ROOT, CASM_MONITOR_WORKSPACE=1) for /render, holding
the same membership.json (copy one root's file to the other, then restart
that instance): snapshots and playback manifests carry its inspection time.

Point it at your own instances only; the production port is refused.

    python scripts/check_night_mean.py --base http://127.0.0.1:8088 --out check.json
    python scripts/check_night_mean.py --base http://127.0.0.1:8088 --estimator median --window 1796634000,1796641200
    python scripts/check_night_mean.py --base http://127.0.0.1:8088 --references cyg-a,cas-a [--no-night]
    python scripts/check_night_mean.py --base http://127.0.0.1:8088 --compare-off http://127.0.0.1:8089
"""
import argparse
import gzip
import io
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import zarr

from casm_monitor import vis_ops
from casm_monitor.collectors.vis import DT_S, STREAM_FULL
from casm_monitor.config import load_settings
from casm_monitor.store import ShardReader, Store
from casm_monitor.web.science import geometry, select_layout
from casm_monitor.web.science_array import beamforming_membership, colour_indices

PRODUCTION_PORT = 8061
CODE_MISSING, CODE_ZERO = 0, 1
LEFT_OUT = {29}  # packet of antenna 30


def own(base):
    split = urllib.parse.urlsplit(base)
    assert split.hostname in ('127.0.0.1', 'localhost') and split.port not in (None, PRODUCTION_PORT), \
        f'refusing {base}: point the check at your own instance'
    return base


def fetch(base, path, params=None, query=None, raw=False):
    """Body (decompressed unless ``raw``); with ``raw`` also the headers that make the reply."""
    url = own(base) + path + ('?' + (query or urllib.parse.urlencode(params or {})))
    req = urllib.request.Request(url, headers={'Accept-Encoding': 'gzip'})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            body = r.read()
            if raw:
                return body, {k: r.headers.get(k) for k in ('ETag', 'Cache-Control', 'Content-Encoding', 'Content-Type', 'Vary')}
            return gzip.decompress(body) if r.headers.get('Content-Encoding') == 'gzip' else body
    except urllib.error.HTTPError as exc:
        raise SystemExit(f'{exc.code} from {url}: {exc.read()[:300]!r}')


HEADERS = ('ETag', 'Cache-Control', 'Content-Encoding', 'Content-Type', 'Vary')


def reply(base, path, query='', headers=None, data=None):
    """Status, the headers that make the reply and the raw body; an HTTP error is a reply too."""
    req = urllib.request.Request(own(base) + path + ('?' + query if query else ''), data=data,
                                 headers={'Accept-Encoding': 'gzip', **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return r.status, {k: r.headers.get(k) for k in HEADERS}, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k: exc.headers.get(k) for k in HEADERS}, exc.read()


def unzip(r):
    return gzip.decompress(r[2]) if r[1].get('Content-Encoding') == 'gzip' else r[2]


def render_parts(base, request):
    """A /render reply without what names the run (product id, code hash, render time), its PNGs and arrays."""
    answer = reply(base, '/api/science/render', data=json.dumps(request).encode(), headers={
        'Content-Type': 'application/json', 'Origin': base, 'x-casm-workspace': '1'})
    if answer[0] != 200:
        return answer[0], unzip(answer)
    r = json.loads(unzip(answer))
    pid = r['id']
    pngs = [unzip(reply(base, im['url'])) for im in r['images']]
    ranges = [unzip(reply(base, im['range_url'])).replace(pid.encode(), b'') for im in r['images']]
    with np.load(io.BytesIO(unzip(reply(base, r['data_url'])))) as z:
        arrays = {k: z[k] for k in z.files}
    r['provenance'] = {k: v for k, v in r['provenance'].items() if k not in ('code', 'rendered_at')}
    text = json.dumps({k: v for k, v in r.items() if k not in ('id', 'images', 'metadata_url', 'data_url')}, sort_keys=True)
    return answer[0], text, pngs, ranges, arrays


def same_render(a, b):
    if len(a) != len(b) or a[:-1] != b[:-1]:
        return False
    return len(a) == 2 or (a[-1].keys() == b[-1].keys() and all(np.array_equal(a[-1][k], b[-1][k]) for k in a[-1]))


def compare_off(base, other, inputs, ref, hours):
    """Without the option, `base` must answer as `other` byte for byte: status, headers and body
    (a /render reply apart from its product id, code hash and render time)."""
    plain = json.loads(fetch(base, '/api/science/array/strips', dict(inputs=','.join(map(str, inputs)), mode='cross', reference_input=ref, hours=hours)))
    end = plain['times'][-3]  # a fixed end both instances hold
    out = dict(end=end, compared=0, differ=[], by_kind={}, unexpected=[])

    def check(kind, path, params=None, query=None, headers=None, newest=False, status=200):
        q = query or urllib.parse.urlencode(params or {})
        a, b = reply(base, path, q, headers), reply(other, path, q, headers)
        for _ in range(3 if newest else 0):
            # The reply names the newest data: one instance can read it an integration before the other.
            if a == b:
                break
            time.sleep(5)
            b, a = reply(other, path, q, headers), reply(base, path, q, headers)
        out['compared'] += 1
        n = out['by_kind'].setdefault(kind, [0, 0])
        n[0] += 1
        if a == b:
            n[1] += 1
        else:
            out['differ'].append(f'{kind}: {path}?{q} ({a[0]} / {b[0]})')
        # Equal replies of the wrong kind (both 400 where a strip was meant) prove nothing.
        if not (a[0] >= 400 if status == 'error' else a[0] == status):
            out['unexpected'].append(f'{kind}: {path}?{q} ({a[0]})')
        return a
    tables = {}
    for name, extra in (('cross', {}), ('sun', dict(reference='sun')), ('auto', dict(mode='auto'))):
        params = dict(inputs=','.join(map(str, inputs)), mode='cross', reference_input=ref, hours=hours, end=end) | extra
        tables[name] = json.loads(unzip(check('strip table', '/api/science/array/strips', params)))
    m = tables['cross']
    for name in ('cross', 'sun'):
        for c in tables[name]['chunks']:
            q = c['url'].split('?', 1)[1]
            for enc in ('amp', 'phase'):
                status, headers, _ = check('strip, table format', '/api/science/array/strip', query=q + f'&encoding={enc}')
                # A browser revalidating: 304 with the same validator.
                check('strip 304', '/api/science/array/strip', query=q + f'&encoding={enc}', headers={'If-None-Match': headers['ETag']}, status=304)
            check('strip, format 1', '/api/science/array/strip', query=q.replace(f"&format={tables[name]['format']}", '&format=1') + '&encoding=amp')
    for name in ('cross', 'sun'):
        q = tables[name]['chunks'][-1]['url'].split('?', 1)[1]
        for view in ('amp', 'phase', 'real', 'imag'):
            check('hover strip', '/api/science/array/strip', query=q + f'&encoding=hover&pair=0&view={view}')
    for c in tables['auto']['chunks']:
        check('strip, table format', '/api/science/array/strip', query=c['url'].split('?', 1)[1] + '&encoding=power')
    t = m['times']
    pairs = ','.join(f'{i}:{j}' for k, i in enumerate(inputs[:5]) for j in inputs[k:5])
    for reference in ('raw', 'sun'):
        for quantity in ('amp', 'phase'):
            for resolution in ('full', 'avg8'):
                check('All pairs batch', '/api/science/array/pairs', dict(pairs=pairs, t0=t[m['first']], t1=t[-1], resolution=resolution,
                                                                          quantity=quantity, reference=reference))
    # Array snapshots as the page reads them, and the server-drawn image variants at both resolutions.
    for mode, reference, view in (('cross', 'raw', 'spectrum'), ('cross', 'sun', 'spectrum'), ('cross', 'sun', 'dynamic'), ('auto', 'raw', 'spectrum')):
        q = dict(resolution='full', statistic='latest', mode=mode, reference=reference, reference_input=ref, hours=hours,
                 fmin=390.625, fmax=484.375, images='none', **({'spectra': 'none'} if view == 'dynamic' else {}))
        check('array snapshot', '/api/science/array', q, newest=True)
    for reference in ('raw', 'sun'):
        for resolution in ('avg8', 'full'):
            for images in ('all', 'amp', 'phase', 'real', 'imag'):
                q = dict(resolution=resolution, statistic='mean', mode='cross', reference=reference, reference_input=ref, hours=hours, images=images)
                check('array snapshot', '/api/science/array', q, newest=True)
    for images in ('all', 'power_db', 'power_linear'):
        check('array snapshot', '/api/science/array', dict(mode='auto', hours=hours, images=images), newest=True)
    # History playback: manifests at a fixed end, every chunk in each encoding it accepts, and a revalidation.
    for mode, reference, resolution in (('cross', 'raw', 'avg8'), ('cross', 'sun', 'avg8'), ('cross', 'raw', 'full'), ('cross', 'sun', 'full'),
                                        ('auto', 'raw', 'avg8')):
        q = dict(inputs=','.join(map(str, inputs[:5])), mode=mode, reference_input=ref, reference=reference,
                 span_days=1, window_hours=1, end=end, resolution=resolution, defer_limits='true')
        movie = json.loads(unzip(check('playback manifest', '/api/science/array/playback', q, newest=True)))
        for c in movie['chunks']:
            cq = c['url'].split('?', 1)[1]
            etags = {enc: check('playback chunk', '/api/science/array/playback-chunk', query=cq + f'&encoding={enc}')[1]['ETag']
                     for enc in ('complex', 'preview') + (('power',) if mode == 'auto' else ())}
            check('playback chunk 304', '/api/science/array/playback-chunk', query=cq + '&encoding=complex', headers={'If-None-Match': etags['complex']},
                  status=304)
    # Error replies: status and body.
    sq = m['chunks'][-1]['url'].split('?', 1)[1]
    cq = movie['chunks'][-1]['url'].split('?', 1)[1]
    tampered = urllib.parse.urlencode({k: ('0' * 24 if k == 'v' else v) for k, v in urllib.parse.parse_qsl(sq)})
    errors = [('/api/science/array/strips', 'inputs=x&mode=cross'), ('/api/science/array/strips', f'inputs={ref}&reference=moon'),
              ('/api/science/array/strips', f'inputs={ref}&mode=matrix'), ('/api/science/array/strips', f'inputs={ref}&hours=0'),
              ('/api/science/array/strip', tampered + '&encoding=amp'), ('/api/science/array/strip', sq + '&encoding=bogus'),
              ('/api/science/array/strip', sq.replace(f"&format={m['format']}", '&format=7') + '&encoding=amp'),
              ('/api/science/array/strip', sq.replace('bucket=', 'bucket=1') + '&encoding=amp'), ('/api/science/array/strip', 'inputs=8&encoding=amp'),
              ('/api/science/array/strip', sq + '&encoding=hover&pair=999&view=amp'),
              ('/api/science/array/playback-chunk', cq.replace(cq.split('&v=')[1], '0' * 24) + '&encoding=complex'),
              ('/api/science/array/playback-chunk', cq + '&encoding=bogus'), ('/api/science/array/playback-chunk', cq.replace('mode=auto', 'mode=cross') + '&encoding=power'),
              ('/api/science/array/playback-chunk', 'id=x'), ('/api/science/array/playback', 'inputs=8&buffer_bytes=1'),
              ('/api/science/array/playback', 'inputs=x'), ('/api/science/array/playback', 'inputs=8&reference=moon'),
              ('/api/science/array', 'mode=bogus'), ('/api/science/array', 'mode=cross&reference=moon'), ('/api/science/array', 'images=bogus'),
              ('/api/science/array/pairs', f't0={t[0]}&t1={t[-1]}&pairs=x'), ('/api/science/array/pairs', f't0={t[0]}&t1={t[-1]}&pairs=8:9&quantity=bogus'),
              ('/api/science/array/hover', 'id=missing')]
    for path, q in errors:
        check('error reply', path, query=q, status='error')
    # The detailed inspector (/render): spectra with the window mean and waterfalls, avg8 and full.
    for reference in ('raw', 'sun'):
        for kind, resolution in (('amplitude_spectrum', 'avg8'), ('phase_spectrum', 'avg8'), ('real_spectrum', 'avg8'), ('phase_waterfall', 'avg8'),
                                 ('amplitude_spectrum', 'full')):
            request = dict(pairs=[[inputs[0], inputs[1]], [inputs[1], inputs[2]]], t0=t[-30], t1=t[-1], kind=kind, spectrum_statistic='mean',
                           reference=reference, resolution=resolution, fmin=390.625, fmax=484.375)
            a, b = render_parts(base, request), render_parts(other, request)
            out['compared'] += 1
            n = out['by_kind'].setdefault('render', [0, 0])
            n[0] += 1
            if same_render(a, b):
                n[1] += 1
            else:
                out['differ'].append(f'render: {json.dumps(request)}')
            if a[0] != 200:
                out['unexpected'].append(f'render: {json.dumps(request)} ({a[0]}: {a[1][:200]!r})')
    out['identical'] = not out['differ'] and not out['unexpected']
    out['strip_urls_with_night'] = sum('night' in c['url'] for tbl in tables.values() for c in tbl['chunks'])
    out['strip_urls_with_delay_model'] = sum('delay_model' in c['url'] for tbl in tables.values() for c in tbl['chunks'])
    return out


def decode(body):
    """Header and cells of a strip: float32 values, or codes with the channel residuals undone."""
    n = int.from_bytes(body[:4], 'little')
    meta = json.loads(body[4:4 + n])
    data = np.frombuffer(body[4 + n:], np.uint8)
    if meta['code'] == 'f32':
        return meta, data.reshape(4, -1).T.copy().view('<f4').reshape(meta['shape'])
    if meta['code'] == 'bin8':
        return meta, (np.cumsum(data.reshape(meta['shape']).astype(np.int64), axis=1) & 0xFF)
    lanes = data.reshape(2, -1).astype(np.int64)
    codes = ((lanes[0] << 8) | lanes[1]).reshape(meta['shape'])
    if meta['code'] == 'log16':
        codes = np.cumsum((codes >> 1) ^ -(codes & 1), axis=1) & 0xFFFF
    return meta, codes


def code_values(meta, codes, k):
    factor, signed, step = meta['db_factor'], meta['signed'], meta['steps'][k]
    m = codes & 0x7FFF if signed else codes
    v = 10 ** ((meta['origin_db'] + (m - 2) * step) / factor)
    v = np.where(signed & (codes >= 0x8000), -v, v)
    return np.where(codes == CODE_MISSING, np.nan, np.where(codes == CODE_ZERO, 0., v))


def triu(n, i, j):
    return i * n - i * (i - 1) // 2 + (j - i)


def read_rows(rows, pairs):
    """[time, pair, channel] complex64 of stored ``pairs`` (packet IDs), stamps, MHz."""
    cubes, stamps = [], []
    for row in rows:
        meta = row['meta']
        rank = {p: k for k, p in enumerate(meta['inputs'])}
        n = len(meta['inputs'])
        flat = [triu(n, *sorted((rank[i], rank[j]))) if i in rank and j in rank else 0 for i, j in pairs]
        absent = [k for k, (i, j) in enumerate(pairs) if i not in rank or j not in rank]
        arr = zarr.open_group(store=row['path'], mode='r')['data']
        cube = np.asarray(arr.oindex[flat, :])[None] if arr.ndim == 2 else np.asarray(arr.oindex[:, flat, :])
        cube = np.array(cube, np.complex64)
        cube[:, absent] = np.nan
        cubes.append(cube)
        stamps += [float(t) for t in meta['t']]
    order = np.argsort(stamps, kind='stable')
    z = np.concatenate(cubes)[order]
    meta = rows[0]['meta']
    f = meta['freq_top_mhz'] - np.arange(meta['nchan']) * meta['chan_bw_mhz']
    return z, np.asarray(stamps)[order], f


def template(z, t, window, estimator='mean'):
    """Per channel, float64: mean (sum over count) or median of the finite Re and of the finite
    Im samples; NaN under 80% of the window's integrations."""
    v = z[(t >= window[0]) & (t <= window[1])].astype(np.complex128)
    finite = np.isfinite(v)
    count = finite.sum(axis=0)
    with np.errstate(invalid='ignore', divide='ignore'):
        if estimator == 'median':
            s = np.empty(v.shape[1:], np.complex128)
            for idx in np.ndindex(*v.shape[1:]):
                keep = finite[(slice(None),) + idx]
                col = v[(slice(None),) + idx][keep]
                s[idx] = complex(np.median(col.real), np.median(col.imag)) if keep.any() else complex(np.nan, np.nan)
        else:
            s = np.where(finite, v.real, 0).sum(axis=0) / count + 1j * (np.where(finite, v.imag, 0).sum(axis=0) / count)
    s[count < math.ceil(.8 * (window[1] - window[0]) / DT_S)] = complex(np.nan, np.nan)
    return s, int(finite.any(axis=(1, 2)).sum())


def fringe_stop(source, v, freq, first, second, t):
    """V [time, channel] of stored pair (first, second) stopped toward ``source``, complex128:
    tau = (r_second - r_first) . s / c, V exp(i sign 2 pi f tau)."""
    from casm_vis_analysis.sources import source_enu
    tau = source_enu(source, t) @ (np.asarray(second, float) - np.asarray(first, float)) / 299792458.
    return v * np.exp(1j * vis_ops.FRINGE_STOP_SIGN * 2 * np.pi * tau[:, None] * np.asarray(freq)[None, :] * 1e6)


def ulps(server, exact):
    """Max |difference| in float32 units in the last place (of the larger value), max absolute
    difference, and cells whose missing state disagrees."""
    a, b = np.asarray(server, np.float64), np.asarray(exact, np.float64)
    disagree = int((np.isnan(a) != np.isnan(b)).sum())
    ok = ~np.isnan(a) & ~np.isnan(b)
    if not ok.any():
        return 0., 0., disagree
    diff = np.abs(a[ok] - b[ok])
    scale = np.spacing(np.maximum(np.abs(a[ok]), np.abs(b[ok])).astype(np.float32)).astype(np.float64)
    return float(np.max(diff / scale)), float(np.max(diff)), disagree


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://127.0.0.1:8088')
    ap.add_argument('--config', default=None)
    ap.add_argument('--reference-input', type=int, default=8)
    ap.add_argument('--hours', type=float, default=24.)
    ap.add_argument('--out', default=None)
    ap.add_argument('--compare-off', default=None, help='instance of the code before the option, same store')
    ap.add_argument('--estimator', choices=('mean', 'median'), default='mean')
    ap.add_argument('--window', default=None, help='requested window START,END (Unix s); default the table window')
    ap.add_argument('--references', default='raw,sun', help='comma list of raw, sun, cyg-a, cas-a')
    ap.add_argument('--no-night', action='store_true', help='check the references without the night template')
    args = ap.parse_args()
    own(args.base)
    settings = load_settings(args.config)
    store = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    shards = ShardReader(store)
    span = store.query('SELECT MAX(t1) AS b FROM shards WHERE stream=?', (STREAM_FULL,))[0]
    layout = select_layout(float(span['b']) - 86400, float(span['b']))
    ants, _ = geometry(layout['path'])
    positions = {a['packet_idx']: np.asarray(a['position_enu_m'], float) for a in ants if a['position_enu_m'] is not None}
    inputs = sorted(set(beamforming_membership(settings, store, ants)['inputs']) - LEFT_OUT)
    ref = args.reference_input
    if args.compare_off:
        out = compare_off(args.base, args.compare_off, inputs, ref, args.hours)
        print(json.dumps(out, indent=1))
        if args.out:
            Path(args.out).write_text(json.dumps(out, indent=1))
        sys.exit(0 if out['identical'] else 1)
    report = dict(base=args.base, inputs=inputs, reference_input=ref, estimator=None if args.no_night else args.estimator,
                  requested=args.window, cases=[])
    query = {} if args.no_night else dict(night=args.window or 'auto', night_estimator=args.estimator)
    for reference in args.references.split(','):
        m = json.loads(fetch(args.base, '/api/science/array/strips', dict(
            inputs=','.join(map(str, inputs)), mode='cross', reference_input=ref, reference=reference,
            hours=args.hours, **query)))
        stored = sorted({tuple(sorted(p)) for p in map(tuple, m['pairs'])})
        assert m['reference'] == reference and all(f'reference={reference}&' in c['url'] for c in m['chunks'])
        if args.no_night:
            assert 'night' not in m and not any('night' in c['url'] for c in m['chunks'])
            f = read_rows(shards.list(STREAM_FULL, t0=m['times'][-1], t1=m['times'][-1]), stored)[2]
            S = np.zeros((len(stored), len(f)), np.complex128)
        else:
            window = (m['night']['start'], m['night']['end'])
            assert m['night']['estimator'] == args.estimator and all(f'night_estimator={args.estimator}' in c['url'] for c in m['chunks'])
            if args.window:
                assert window == tuple(map(float, args.window.split(','))) and m['night']['rule'] == 'explicit', m['night']
            report.setdefault('night', m['night'])
            zn, tn, f = read_rows(shards.list(STREAM_FULL, t0=window[0], t1=window[1]), stored)
            S, found = template(zn, tn, window, args.estimator)
            report.setdefault('night_window', dict(start=window[0], end=window[1], integrations_read=found,
                                                    server_integrations=m['night']['integrations']))
        times = np.asarray(m['times'])
        # Chunks: the window's first, a middle one, the newest, and the first one after a gap in the saved stamps (if any).
        first = next(k for k, c in enumerate(m['chunks']) if c['first'] + c['count'] > m['first'])
        picks = {'first': first, 'middle': (first + len(m['chunks'])) // 2, 'newest': len(m['chunks']) - 1}
        for k, c in enumerate(m['chunks'][1:], 1):
            if times[c['first']] - times[c['first'] - 1] > 1.5 * DT_S:
                picks['after gap'] = k
        targets = sorted({p[0] for p in m['pairs']})
        chosen = [a for a in (max(targets), min(targets)) if a != ref] + [ref]
        for label, k in picks.items():
            c = m['chunks'][k]
            rows = shards.list(STREAM_FULL, t0=times[c['first']], t1=times[c['first'] + c['count'] - 1])
            z, t, _ = read_rows(rows, stored)
            assert np.array_equal(t, times[c['first']:c['first'] + c['count']]), 'stamps differ from the table'
            for target in chosen:
                kp = [p[0] for p in m['pairs']].index(target)
                pair = tuple(sorted((target, ref)))
                sp = stored.index(pair)
                v = z[:, sp].astype(np.complex128) - (S[sp] if target != ref else 0)
                cube = np.asarray(v, np.complex64)  # as the server's cached cube (raw reference)
                if reference != 'raw':
                    v = fringe_stop(reference, v, f, positions[pair[0]], positions[pair[1]], t)
                conj = target > ref
                shown = np.conj(v) if conj else v
                case = dict(reference=reference, chunk=label, first=c['first'], target=target, conjugated=conj,
                            subtracted=target != ref, rows=c['count'])
                for view, fn in (('amp', np.abs), ('real', np.real), ('imag', np.imag), ('phase', np.angle)):
                    meta, hover = decode(fetch(args.base, '/api/science/array/strip',
                                               query=c['url'].split('?', 1)[1] + f'&encoding=hover&pair={kp}&view={view}'))
                    exact = fn(shown)
                    if view == 'phase':
                        exact = np.where(np.abs(shown) > 0, exact, np.nan)
                    u, d, disagree = ulps(hover, exact)
                    case[f'hover_{view}'] = dict(max_ulp=u, max_abs=d, missing_disagree=disagree)
                # Coded strips (formats 2 and 3) against the exact values: within half a code step.
                exact_c = np.conj(cube) if conj else cube
                if reference != 'raw':
                    exact_c = np.asarray(shown, np.complex64)
                for enc, fn in (('amp', np.abs), ('real', np.real), ('imag', np.imag)):
                    meta, codes = decode(fetch(args.base, '/api/science/array/strip', query=c['url'].split('?', 1)[1] + f'&encoding={enc}'))
                    got = code_values(meta, codes[kp], kp).T  # [time, channel]
                    exact = fn(exact_c).astype(np.float32).astype(float)
                    nz = np.isfinite(exact) & (exact != 0) & np.isfinite(got) & (got != 0)
                    err = np.abs(meta['db_factor'] * np.log10(np.abs(got[nz]) / np.abs(exact[nz])))
                    above = np.abs(exact[nz]) >= .01
                    case[f'code_{enc}'] = dict(step_db=meta['steps'][kp], max_db=float(err[above].max(initial=0)),
                                               min_abs=float(np.nanmin(np.abs(exact))),
                                               within_half_step=bool(np.all(err[above] <= meta['steps'][kp] / 2 + 1e-6)),
                                               below_floor=int((~above).sum()), cells=int(np.isfinite(exact).sum()),
                                               missing_disagree=int((np.isnan(got) != ~np.isfinite(exact)).sum()))
                meta, bins = decode(fetch(args.base, '/api/science/array/strip', query=c['url'].split('?', 1)[1] + '&encoding=phase'))
                n = meta['bins']
                ang = np.where(np.abs(exact_c) > 0, np.angle(exact_c), np.nan).astype(np.float32)
                want = colour_indices(ang.T, -np.pi, np.pi, False, n).astype(np.int64)
                drawn = 2 * bins[kp] + 1
                valid = (want != n) & (bins[kp] != 0xFF)
                case['code_phase'] = dict(bins=n, max_bin_error=int(np.abs(drawn - want)[valid].max(initial=0)),
                                          missing_disagree=int(((want == n) != (bins[kp] == 0xFF)).sum()))
                report['cases'].append(case)
    worst = dict(hover_ulp=max(c[f'hover_{v}']['max_ulp'] for c in report['cases'] for v in ('amp', 'real', 'imag', 'phase')),
                 hover_missing_disagree=sum(c[f'hover_{v}']['missing_disagree'] for c in report['cases'] for v in ('amp', 'real', 'imag', 'phase')),
                 code_within_half_step=all(c[f'code_{e}']['within_half_step'] for c in report['cases'] for e in ('amp', 'real', 'imag')),
                 code_max_db=max(c[f'code_{e}']['max_db'] for c in report['cases'] for e in ('amp', 'real', 'imag')),
                 below_floor=sum(c[f'code_{e}']['below_floor'] for c in report['cases'] for e in ('amp', 'real', 'imag')),
                 phase_max_bin_error=max(c['code_phase']['max_bin_error'] for c in report['cases']))
    report['worst'] = worst
    report['by_reference'] = {r: dict(hover_ulp=max(c[f'hover_{v}']['max_ulp'] for c in report['cases'] if c['reference'] == r for v in ('amp', 'real', 'imag', 'phase')),
                                      hover_max_abs=max(c[f'hover_{v}']['max_abs'] for c in report['cases'] if c['reference'] == r for v in ('amp', 'real', 'imag')),
                                      cases=sum(c['reference'] == r for c in report['cases']))
                              for r in args.references.split(',')}
    print('by reference', json.dumps(report['by_reference']))
    for c in report['cases']:
        print(f"{c['reference']:5s} {c['chunk']:9s} target {c['target']:2d} conj {int(c['conjugated'])} sub {int(c['subtracted'])}: "
              + ' '.join(f"{v} {c[f'hover_{v}']['max_ulp']:.2f} ulp" for v in ('amp', 'real', 'imag', 'phase'))
              + f" | codes {max(c[f'code_{e}']['max_db'] for e in ('amp', 'real', 'imag')):.4f} dB, phase bins {c['code_phase']['max_bin_error']}")
    report['gaps'] = 'none in the window' if not any(c['chunk'] == 'after gap' for c in report['cases']) else 'covered'
    print('worst', json.dumps(worst), '| gap chunk:', report['gaps'])
    if args.out:
        with open(args.out, 'w') as fh:
            json.dump(report, fh, indent=1)
    sys.exit(0 if worst['hover_ulp'] <= 1 and worst['hover_missing_disagree'] == 0 and worst['code_within_half_step'] else 1)


if __name__ == '__main__':
    main()
