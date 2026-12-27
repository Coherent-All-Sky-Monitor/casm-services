#!/usr/bin/env python
"""Compare browser-coloured strip waterfalls with the server's tiles, pixel by pixel.

Read-only GETs against a monitor instance (default 127.0.0.1:8074). For the
live window the server tile comes from ``/api/science/array?images=...``; with
``--t0``/``--t1`` (saved-integration stamps, for example around a gap) it comes
from ``/api/science/array/pairs`` for crosses; auto power has no fixed-window
endpoint, so its tiles are drawn in this process by science_array.antenna_tiles
from the store (read-only, ``--config`` as the instance). The browser code runs under node through
scripts/strip_pixels.mjs, twice: with its own limits (the page result) and with
the tile's limits (encoding alone). Reports identical-pixel fractions and the
distribution of colour-level differences (palette index, 256 levels; 510 for
phase) per antenna and over all antennas. ``--width PX`` compares at a displayed
width: the page panel's sampled raster against the tile scaled to PX columns by
nearest neighbour (column floor((x + 0.5) * R / PX)), as image-rendering:
pixelated draws it.

``--matrix ORDER --column J`` checks one All pairs column: reference ORDER[J],
rows ORDER[0..J] in matrix order (the diagonal last), from the column's own
table, against /array/pairs tiles row:reference over the snapshot's t0..t1
(or ``--t0``/``--t1``). ``--hover`` also compares each cell's hover strips
with the tile's hover companion, bit for bit on every window sample.

    python scripts/check_strip_pixels.py --mode cross --quantity amp --inputs 8,9,31
    python scripts/check_strip_pixels.py --reference sun --t0 ... --t1 ... --inputs 2,8,18
    python scripts/check_strip_pixels.py --quantity phase --matrix 37,2,8,31 --column 2 --hover
"""
import argparse
import base64
import gzip
import io
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent


def get_bytes(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={'Accept-Encoding': 'gzip'}), timeout=600) as r:
        body = r.read()
        if r.headers.get('Content-Encoding') == 'gzip':
            body = gzip.decompress(body)
    return body


def get_json(url):
    return json.loads(get_bytes(url))


def framed(body):
    """JSON header and payload of a strip or hover reply."""
    n = int.from_bytes(body[:4], 'little')
    return json.loads(body[4:4+n]), body[4+n:]


def compare_hover(base, chunks, k, view, tile):
    """Hover strips of table row `k` against the tile's hover companion on every window sample."""
    meta, payload = framed(get_bytes(base + tile['hover_url']))
    expected = np.frombuffer(payload, '<f4').reshape(meta['shape'])
    row_of = {t: i for i, t in enumerate(meta['times'])}
    got = np.full(expected.shape, np.nan, '<f4')
    seen = np.zeros(len(row_of), bool)
    for c in chunks:
        h, payload = framed(get_bytes(f"{base}{c['url']}&encoding=hover&view={view}&pair={k}"))
        # f32 strips send the four bytes of each value as four planes.
        values = np.frombuffer(payload, np.uint8).reshape(4, -1).T.copy().view('<f4').reshape(h['shape'])
        for i, t in enumerate(h['times']):
            if t in row_of:
                got[row_of[t]] = values[i]
                seen[row_of[t]] = True
    same = got.view('<u4') == expected.view('<u4')
    finite = np.isfinite(got) & np.isfinite(expected)
    return dict(samples=int(seen.sum()), window_samples=len(row_of), cells=int(same.size), identical=float(same.mean()),
                nan_mismatch=int(np.sum(np.isfinite(got) != np.isfinite(expected))),
                max_abs_diff=float(np.max(np.abs(got[finite] - expected[finite]))) if finite.any() else 0.)


def tile_rgb(tile):
    data = base64.b64decode(tile['src'].split(',', 1)[1])
    return np.asarray(Image.open(io.BytesIO(data)).convert('RGB'))


def run_node(args, inputs, end, hours, out, limits=None):
    cmd = ['node', str(HERE / 'strip_pixels.mjs'), '--base', args.base, '--mode', args.mode, '--quantity', args.quantity,
           '--power-scale', args.power_scale, '--inputs', ','.join(map(str, inputs)), '--end', repr(end),
           '--hours', repr(hours), '--reference-input', str(args.reference_input), '--reference', args.reference,
           '--out', str(out)] + (['--format', str(args.format)] if args.format else []) \
        + (['--width', str(args.width)] if args.width else []) + (['--order', 'keep'] if args.matrix else [])
    if limits:
        path = out.with_suffix('.limits.json')
        path.write_text(json.dumps(limits))
        cmd += ['--limits', str(path)]
    subprocess.run(cmd, check=True, stdout=sys.stderr)
    return json.loads((out / 'meta.json').read_text())


def local_auto_tiles(args, inputs, fmin, fmax):
    """Auto power tiles for [t0, t1], drawn by the server's own tile code; read-only store access."""
    from types import SimpleNamespace
    from casm_monitor.config import load_settings
    from casm_monitor.store import Store
    from casm_monitor.web.science import bounded_rows, load_selection, select_layout
    from casm_monitor.web.science_array import antenna_tiles
    from casm_monitor.web.vis import VisStore
    from casm_monitor.collectors.vis import STREAM_FULL
    settings = load_settings(args.config)
    vstore = VisStore(settings, Store(settings.db_path, read_only=True, store_root=settings.store_root))
    layout, pairs = select_layout(args.t0, args.t1), [(a, a) for a in inputs]
    rows = bounded_rows(vstore, STREAM_FULL, args.t0, args.t1, pairs, max_cells=64_000_000)
    req = SimpleNamespace(pairs=pairs, reference=args.reference, resolution='full', fmin=fmin, fmax=fmax)
    z, t, _, _, _ = load_selection(vstore, req, args.t0, args.t1, layout, rows)
    if not np.allclose([t[0], t[-1]], [args.t0, args.t1], rtol=0, atol=.001):
        sys.exit('t0/t1 must be saved integration stamps')
    images = f'power_{args.power_scale}'
    return {a: antenna_tiles(z, t, k, False, 'auto', images, None)['power_images'][args.power_scale]
            for k, a in enumerate(inputs)}


def compare(tile, bins, palette, missing):
    n = len(palette)
    table = np.vstack([np.asarray(palette, np.uint8), np.asarray([missing], np.uint8), np.asarray([[255, 0, 255]], np.uint8)])
    drawn = table[bins]
    same = np.all(drawn == tile, axis=-1)
    # Colour levels of each tile pixel: the run of palette indices with its colour
    # (missing = n). twilight_shifted repeats 8 colours in adjacent pairs.
    word = lambda rgb: (rgb[..., 0].astype(np.int64) << 16) | (rgb[..., 1].astype(np.int64) << 8) | rgb[..., 2]
    first, last = {}, {}
    for i, c in enumerate(word(table[:-1]).tolist()):
        first.setdefault(c, i)
        last[c] = i
    keys, inverse = np.unique(word(tile).ravel(), return_inverse=True)
    lo = np.asarray([first.get(k, -1) for k in keys.tolist()])[inverse].reshape(bins.shape)
    hi = np.asarray([last.get(k, -1) for k in keys.tolist()])[inverse].reshape(bins.shape)
    unknown = int(np.sum(~same & (lo < 0)))
    # A value on one side and none on the other is a presence error, not a level step.
    presence = int(np.sum((lo == n) != (bins >= n)))
    both = (lo >= 0) & (lo < n) & (bins < n)
    b = bins.astype(int)
    gap = np.where(same, 0, np.maximum(np.maximum(lo - b, b - hi), 0))[both]
    counts = np.bincount(np.minimum(gap, 3), minlength=4)
    return dict(identical=float(same.mean()), differing=int((~same).sum()), max_level_diff=int(gap.max()) if gap.size else 0,
                level_counts=[int(c) for c in counts], presence_mismatch=presence, unknown_colours=unknown)


def summary(rows, label):
    counts = np.sum([r[label]['level_counts'] for r in rows], axis=0)
    total = max(int(counts.sum()), 1)
    return dict(level_fraction={k: float(c / total) for k, c in zip(('0', '1', '2', '>2'), counts)},
                max_level_diff=max(r[label]['max_level_diff'] for r in rows),
                presence_mismatch=sum(r[label]['presence_mismatch'] for r in rows),
                unknown_colours=sum(r[label]['unknown_colours'] for r in rows), cells=int(counts.sum()))


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--base', default='http://127.0.0.1:8074')
    p.add_argument('--mode', default='cross')
    p.add_argument('--quantity', default='amp')
    p.add_argument('--power-scale', default='db')
    p.add_argument('--inputs', help='antennas (not with --matrix)')
    p.add_argument('--matrix', help='All pairs: antennas in matrix order')
    p.add_argument('--column', type=int, default=-1, help='All pairs column index (default the last)')
    p.add_argument('--hover', action='store_true', help='also compare hover values with the tile hover companion')
    p.add_argument('--reference-input', type=int, default=8)
    p.add_argument('--reference', default='raw', choices=('raw', 'sun'))
    p.add_argument('--format', type=int, choices=(1, 2), help='strip format (default: the server default)')
    p.add_argument('--hours', type=float, default=24)
    p.add_argument('--t0', type=float)
    p.add_argument('--t1', type=float)
    p.add_argument('--config', default=os.environ.get('CASM_MONITOR_CONFIG'), help='settings for local auto tiles')
    p.add_argument('--width', type=int, help='displayed width in device pixels (default: the full raster)')
    p.add_argument('--out', default=os.path.join(os.environ.get('TMPDIR', '.'), 'strip-pixels'))
    args = p.parse_args()
    fmin, fmax = 390.625, 484.375
    tiles = {}
    if args.matrix:
        if args.mode != 'cross' or args.quantity not in ('amp', 'real', 'imag', 'phase'):
            sys.exit('All pairs: cross amp/real/imag/phase only')
        order = [int(s) for s in args.matrix.split(',')]
        j = args.column % len(order)
        args.reference_input, inputs = order[j], order[:j + 1]
        if args.t0 is None:
            q = urllib.parse.urlencode(dict(resolution='full', statistic='latest', mode='cross', reference=args.reference,
                                            reference_input=args.reference_input, hours=args.hours, fmin=fmin, fmax=fmax, images='none'))
            snap = get_json(f'{args.base}/api/science/array?{q}')
            args.t0, args.t1 = snap['t0'], snap['t1']
    else:
        inputs = [int(s) for s in args.inputs.split(',')]
    if args.matrix:
        # Every row of the column, the diagonal (the reference autocorrelation) included.
        for k in range(0, len(inputs), 16):
            batch = inputs[k:k + 16]
            q = urllib.parse.urlencode(dict(pairs=','.join(f'{a}:{args.reference_input}' for a in batch), t0=repr(args.t0),
                                            t1=repr(args.t1), quantity=args.quantity, reference=args.reference,
                                            resolution='full', fmin=fmin, fmax=fmax))
            for panel in get_json(f'{args.base}/api/science/array/pairs?{q}')['panels']:
                tiles[panel['pair'][0]] = panel['tile']
        end, hours = args.t1, (args.t1 - args.t0 + 5e-4) / 3600
    elif args.t0 is not None and args.mode == 'auto':
        if args.quantity != 'amp':
            sys.exit('Fixed auto windows: power (amp) only')
        tiles = local_auto_tiles(args, inputs, fmin, fmax)
        end, hours = args.t1, (args.t1 - args.t0 + 5e-4) / 3600
    elif args.t0 is not None:
        if args.mode != 'cross' or args.quantity not in ('amp', 'real', 'imag', 'phase'):
            sys.exit('Fixed windows use /array/pairs: cross amp/real/imag/phase only')
        targets = [a for a in inputs if a != args.reference_input]
        for k in range(0, len(targets), 16):
            batch = targets[k:k + 16]
            q = urllib.parse.urlencode(dict(pairs=','.join(f'{a}:{args.reference_input}' for a in batch), t0=repr(args.t0),
                                            t1=repr(args.t1), quantity=args.quantity, reference=args.reference,
                                            resolution='full', fmin=fmin, fmax=fmax))
            body = get_json(f'{args.base}/api/science/array/pairs?{q}')
            for panel in body['panels']:
                tiles[panel['pair'][0]] = panel['tile']
        # Half a millisecond of slack keeps t0 inside the strip window despite rounding.
        end, hours, inputs = args.t1, (args.t1 - args.t0 + 5e-4) / 3600, targets
    else:
        images = f'power_{args.power_scale}' if args.mode == 'auto' and args.quantity == 'amp' else args.quantity
        q = urllib.parse.urlencode(dict(resolution='full', statistic='latest', mode=args.mode, reference=args.reference,
                                        reference_input=args.reference_input, hours=args.hours, fmin=fmin, fmax=fmax, images=images))
        body = get_json(f'{args.base}/api/science/array?{q}')
        key = 'power_images' if args.mode == 'auto' and args.quantity == 'amp' else 'images'
        name = args.power_scale if key == 'power_images' else args.quantity
        for panel in body['panels']:
            if panel['input'] in inputs:
                tiles[panel['input']] = panel[key][name]
        end, hours = body['t1'], args.hours
    column = f'-m{args.reference_input}' if args.matrix else ''
    out = Path(args.out) / f'{args.mode}-{args.quantity}-{args.power_scale}-{args.reference}{column}-f{args.format or 0}-w{args.width or 0}-{int(end)}'
    own = run_node(args, inputs, end, hours, out / 'own')
    fixed = run_node(args, inputs, end, hours, out / 'fixed',
                     limits={a: [tiles[a]['min'], tiles[a]['max']] for a in inputs})
    manifest = get_json(f'{args.base}/api/science/array/strips?' + urllib.parse.urlencode(dict(
        inputs=','.join(map(str, inputs if args.matrix else sorted(inputs))), mode=args.mode, reference_input=args.reference_input, reference=args.reference,
        hours=repr(hours), end=repr(end), fmin=fmin, fmax=fmax)))
    colours = json.loads((Path(__file__).resolve().parents[1] / 'frontend/src/lib/stripColours.json').read_text())
    palette = np.frombuffer(bytes.fromhex(colours['palettes'][own['palette']]), np.uint8).reshape(-1, 3).tolist()
    missing = manifest['missing_rgb']
    rows, worst = [], dict(own=1.0, fixed=1.0)
    for a in inputs:
        rgb = tile_rgb(tiles[a])
        if own['width'] < rgb.shape[1]:
            # The tile as pixelated scaling shows it at the displayed width.
            rgb = rgb[:, np.floor((np.arange(own['width']) + .5) * rgb.shape[1] / own['width']).astype(int)]
        if rgb.shape[:2] != (own['height'], own['width']):
            sys.exit(f'antenna {a}: tile {rgb.shape[:2]} vs strip raster {(own["height"], own["width"])}')
        row = dict(antenna=a, tile_limits=[tiles[a]['min'], tiles[a]['max']], strip_limits=own['antennas'][str(a)]['limits'])
        for label, meta, folder in (('own', own, out / 'own'), ('fixed', fixed, out / 'fixed')):
            bins = np.fromfile(folder / f'{a}.bins', dtype='<u2').reshape(meta['height'], meta['width'])
            row[label] = compare(rgb, bins, palette, missing)
            worst[label] = min(worst[label], row[label]['identical'])
        if args.hover:
            # A strip's pair index follows the table's `pairs`, not the request's input order.
            k = [target for target, _ in manifest['pairs']].index(a)
            row['hover'] = compare_hover(args.base, manifest['chunks'], k, args.quantity, tiles[a])
        rows.append(row)
    result = dict(mode=args.mode, quantity=args.quantity, power_scale=args.power_scale, reference=args.reference, end=end, hours=hours,
                  width=own['width'], full_width=own['full_width'], height=own['height'], window_samples=own['window_samples'],
                  gaps=int(own['width'] != own['window_samples']), strips=own['strips'], wire_bytes=own['wire_bytes'],
                  format=args.format or manifest.get('format'), levels=len(palette), worst_identical=worst,
                  own=summary(rows, 'own'), fixed=summary(rows, 'fixed'), antennas=rows)
    if args.matrix:
        result.update(matrix=order, column=j, reference_input=args.reference_input, rows=inputs)
    if args.hover:
        result['hover'] = dict(identical_min=min(r['hover']['identical'] for r in rows),
                               nan_mismatch=sum(r['hover']['nan_mismatch'] for r in rows),
                               max_abs_diff=max(r['hover']['max_abs_diff'] for r in rows),
                               uncovered=sum(r['hover']['window_samples'] - r['hover']['samples'] for r in rows))
    (out / 'result.json').write_text(json.dumps(result, indent=1))
    print(json.dumps({k: v for k, v in result.items() if k != 'antennas'}))
    for row in rows:
        print(row['antenna'], 'own', row['own'], 'fixed', row['fixed'], *(('hover', row['hover']) if 'hover' in row else ()))


if __name__ == '__main__':
    main()
