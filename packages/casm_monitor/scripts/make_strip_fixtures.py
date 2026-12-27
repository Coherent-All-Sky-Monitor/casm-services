#!/usr/bin/env python
"""Write the page's colours, frontend/src/lib/stripColours.json, and
frontend/tests/strip-fixtures.json: numpy limits, time_raster columns,
format 2 to 4 strips and hover strips that the browser strip code must reproduce
exactly (frontend/tests/visibility-strips.test.mjs, strip-sketch.test.mjs).

Limit cells come from an integer formula, exact in float32, mirrored in the
test. Strips come from the server's own pack_strip; the hover reference is the
tile hover companion from science_array.antenna_tiles. The ``sun`` entry is a
Sun-referenced cross cube: strips from the complex64 cube the playback path
caches, hover values and the tile from complex128 fringe-stopped values.
"""
import base64
import gzip
import json
from pathlib import Path

import numpy as np

from casm_monitor import vis_ops
from casm_monitor.collectors.vis import DT_S
from casm_monitor.web import visibility_strips as strips
from casm_monitor.web.science_array import antenna_tiles, colour_indices, time_raster
from casm_monitor.web.visibility_hover import hover_store
from casm_monitor.web.visibility_playback import ChunkSpec

OUT = Path(__file__).resolve().parents[1] / 'frontend' / 'tests' / 'strip-fixtures.json'
COLOURS = OUT.parents[1] / 'src' / 'lib' / 'stripColours.json'
SEGMENTS = [(0, 0, 2, 8), (0, 1, 2, 8), (1, 0, 0, 3), (1, 1, 0, 3)]  # strip, pair, first row, end row
CHANNELS = 5
POSITIONS = {2: [3.1, -25.7, 0.2], 8: [0., 0., 0.], 18: [40.3, -60.2, 0.5]}  # Sun entry, ENU m


def value(s, p, c, t):
    g = s*1000 + p*100 + c*10 + t
    if g % 37 == 0:
        return float('nan')
    if g % 41 == 0:
        return 0.
    if g % 43 == 0:
        return float('inf')
    return float(((g*7919) % 10007) - 5003) * .5**(g % 5)


def limits(pair):
    """science_array.image_tile limit rules over one pair's window cells."""
    cells = [value(s, p, c, t) for s, p, start, end in SEGMENTS if p == pair
             for c in range(CHANNELS) for t in range(start, end)]
    a = np.asarray(cells, np.float32).astype(float)
    finite = a[np.isfinite(a)]
    positive = finite[finite > 0]
    lo, hi = np.percentile(positive, [2, 98])
    amp = [float(lo), float(max(hi, lo*1.01))]
    lo, hi = np.percentile(10*np.log10(positive), [2, 98])
    db = [float(lo), float(max(hi, lo + max(abs(lo)*.01, 1e-12)))]
    lo, hi = np.percentile(finite, [2, 98])
    linear = [float(lo), float(max(hi, lo + max(abs(lo)*.01, 1e-12)))]
    limit = max(float(np.percentile(np.abs(finite), 98)), 1e-12)
    return dict(amp=amp, db=db, linear=linear, signed=[-limit, limit])


def cube():
    """Three integrations, inputs 2, 8, 18 (reference 8), six channels: wide range, zero, NaN, signs."""
    rng = np.random.default_rng(5)
    z = (rng.normal(size=(3, 3, 6)) + 1j*rng.normal(size=(3, 3, 6))) * 10**rng.uniform(0, 8, size=(3, 3, 6))
    z[:, 1] = np.abs(z[:, 1])  # the reference autocorrelation: real and positive
    z[0, 0, 1] = 0
    z[1, 2, 3] = complex(np.nan, np.nan)
    z[2, 0, 4] = -5 - 0j
    return z.astype('complex64')


def companion(url):
    """Body of the tile's /array/hover reply, as the browser receives it."""
    return gzip.decompress(hover_store.response(url.split('=')[-1]).body)


def sun_cube(spec, stamps):
    """(complex64 cube as the playback path caches it, complex128 stored pairs):
    the cross cube fringe-stopped toward the Sun."""
    freq = np.linspace(484.375, 390.625, 6)
    stored_pairs = [tuple(sorted(p)) for p in spec.pairs]
    raw = cube()
    for k, (i, j) in enumerate(spec.pairs):
        if i > j:
            raw[:, k] = np.conj(raw[:, k])  # cube() is in V(target, reference) order; store ascending
    ids = sorted({i for p in stored_pairs for i in p})
    rank = {i: k for k, i in enumerate(ids)}
    stopped = vis_ops.fringe_stop_sun(raw, freq, np.asarray([POSITIONS[i] for i in ids]),
                                      [(rank[i], rank[j]) for i, j in stored_pairs], np.asarray(stamps))
    z = np.asarray(stopped, dtype=np.complex64)
    for k, (i, j) in enumerate(spec.pairs):
        if i > j:
            z[:, k] = z[:, k].conj()
    z[~np.isfinite(z)] = complex(np.nan, np.nan)
    stopped[~np.isfinite(stopped)] = complex(np.nan, np.nan)
    return z, stopped


def encoded(fmt=2, with_hover=True):
    """Server strips (format ``fmt``, with hover strips when asked) for the browser decoder, and what they must give."""
    stamps = [1790000000. + k*DT_S for k in range(3)]
    out = {}
    for name in ('cross', 'auto', 'sun'):
        mode, reference = ('cross', 'sun') if name == 'sun' else (name, 'raw')
        spec = ChunkSpec('full', 5, stamps[0], stamps[-1], (2, 8, 18), mode, 8 if mode == 'cross' else None,
                         reference, 390.625, 484.375, v='abc')
        z = cube()
        if mode == 'auto':
            z = np.abs(z).astype('complex64')
            z[2, 0, 4] = -5  # signed native power
        stopped = None
        if reference == 'sun':
            z, stopped = sun_cube(spec, stamps)
        entry = dict(mode=mode, reference=reference, pairs=[list(p) for p in spec.pairs], times=stamps, strips={}, hover={})
        for encoding in (('amp', 'real', 'imag', 'phase') if mode == 'cross' else ('power', 'phase')):
            body = strips.pack_strip(spec, z, stamps, encoding=encoding, fmt=fmt)
            n = int.from_bytes(body[:4], 'little')
            meta = json.loads(body[4:4+n])
            if encoding == 'phase':
                bins, nbins = strips.phase_bins(spec, z)
                levels = strips.PHASE_LEVELS[fmt]
                expected = np.where(bins == nbins, levels, bins.astype(int) * levels // nbins)
                entry['strips'][encoding] = dict(body=base64.b64encode(body).decode(), codes=expected.ravel().tolist(),
                                                 **({} if fmt < 4 else {'exact': bins.ravel().tolist()}))
                continue
            values = np.moveaxis({'amp': np.abs, 'power': np.real, 'real': np.real, 'imag': np.imag}[encoding](z), 0, -1)
            codes = np.stack([strips.log_codes(values[k], meta['db_factor'], meta['signed'], step)
                              for k, step in enumerate(meta['steps'])])
            # Decoded float32 values and the tile's colour bins for them, at fixed limits.
            c = codes.astype(np.int64)
            mag = c & 0x7FFF if meta['signed'] else c
            steps = np.asarray(meta['steps'])[:, None, None]
            v = 10 ** ((meta['origin_db'] + (mag - 2) * steps) / meta['db_factor'])
            v = np.where(meta['signed'] & (c >= 0x8000), -v, v)
            v = np.where(c == strips.CODE_MISSING, np.nan, np.where(c == strips.CODE_ZERO, 0., v)).astype(np.float32)
            kinds = {'amp': [('amp', [1e2, 1e7])], 'power': [('db', [5., 75.]), ('linear', [0., 3e7])],
                     'real': [('signed', [-1e6, 1e6])], 'imag': [('signed', [-1e6, 1e6])]}[encoding]
            bins = {}
            for kind, (lo, hi) in kinds:
                a = v.astype(float)
                if kind == 'db':
                    with np.errstate(invalid='ignore', divide='ignore'):
                        a = np.where(a > 0, 10 * np.log10(a), np.nan)
                bins[kind] = dict(limits=[lo, hi], bins=colour_indices(a, lo, hi, kind == 'amp', 256).ravel().tolist())
            entry['strips'][encoding] = dict(body=base64.b64encode(body).decode(), codes=codes.ravel().tolist(),
                                             values=[None if not np.isfinite(x) else float(x) for x in v.ravel()],
                                             bins=bins)
        entry['finite'] = np.isfinite(z).sum(axis=2).T.tolist()
        views = (('amp', 'real', 'imag', 'phase') if mode == 'cross' else ('db', 'linear', 'phase')) if with_hover else ()
        for k, (target, ref) in enumerate(spec.pairs):
            conjugate = mode == 'cross' and target > ref
            # The tile reads the stored pair; with the Sun reference, complex128 after fringe-stopping.
            stored = stopped[:, [k]] if stopped is not None else np.conj(z[:, [k]]) if conjugate else z[:, [k]]
            for view in views:
                images = {'db': 'power_db', 'linear': 'power_linear'}.get(view, view)
                tiles = antenna_tiles(stored, stamps, 0, conjugate, mode, images, None)
                tile = tiles['power_images'][view] if view in ('db', 'linear') else tiles['images'][view]
                hover = (lambda spec, pair, view: strips.stored_hover(stopped[:, pair], view, conjugate)) if stopped is not None else None
                body = strips.pack_strip(spec, z, stamps, encoding='hover', pair=k, view=view, hover=hover)
                entry['hover'][f'{view}/{k}'] = dict(body=base64.b64encode(body).decode(),
                                                     tile=base64.b64encode(companion(tile['hover_url'])).decode())
        out[name] = entry
    return out


def main():
    t = 1790000000.
    cases = dict(aligned=[t + k*DT_S for k in range(6)],
                 gap=[t + k*DT_S for k in (0, 1, 2, 5, 6)],
                 restart=[t + k*DT_S for k in range(4)] + [t + (k + .37)*DT_S for k in range(4, 9)],
                 irregular=[t, t + DT_S*.5, t + DT_S*2.2, t + DT_S*2.9],
                 single=[t])
    rasters = {}
    for name, stamps in cases.items():
        columns, start, end = time_raster(np.asarray(stamps))
        rasters[name] = dict(stamps=stamps, columns=columns.tolist(), start=start, end=end)
    OUT.write_text(json.dumps(dict(segments=SEGMENTS, channels=CHANNELS, limits=[limits(0), limits(1)],
                                   integration_s=DT_S, rasters=rasters, encoded=encoded(),
                                   encoded3=encoded(3, with_hover=False), encoded4=encoded(4, with_hover=False))) + '\n')
    COLOURS.write_text(json.dumps(strips.colours(), indent=1) + '\n')


if __name__ == '__main__':
    main()
