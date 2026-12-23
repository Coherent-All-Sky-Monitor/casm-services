"""Pooled array rendering and encoding equal the serial reference path byte for byte."""
import base64
from collections import OrderedDict
import gzip
import io
import json
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace
import zlib

import numpy as np
import pytest
from fastapi import HTTPException

from casm_monitor.web import science_array as array, work_pools
from casm_monitor.web.science_array import components, finite_list, hover_store, preview_values, time_raster
from casm_monitor.web.visibility_metrics import capture, count


# Serial reference: the single-threaded implementation the pooled path replaced.
def reference_image_tile(values, stamps, quantity, *, power_scale=None):
    from matplotlib import colormaps
    from PIL import Image, features
    a = np.asarray(values, dtype=float)
    rows, time_start, time_end = time_raster(stamps)
    if a.ndim != 2 or a.shape[0] != len(stamps) or not a.shape[1]:
        raise HTTPException(409, 'Visibility image dimensions do not match timestamps')
    if power_scale == 'db':
        with np.errstate(invalid='ignore', divide='ignore'):
            a = np.where(a > 0, 10 * np.log10(a), np.nan)
    finite = a[np.isfinite(a)]
    if power_scale is not None:
        if power_scale not in ('db', 'linear'):
            raise ValueError('Unknown power scale')
        lo, hi = np.percentile(finite, [2, 98]) if len(finite) else (0., 1.)
        hi = max(float(hi), float(lo) + max(abs(float(lo)) * .01, 1e-12))
        cmap, logarithmic = 'magma', False
    elif quantity == 'phase':
        lo, hi, cmap, logarithmic = -np.pi, np.pi, 'twilight_shifted', False
    elif quantity == 'amp':
        positive = finite[finite > 0]
        lo, hi = np.percentile(positive, [2, 98]) if len(positive) else (1., 10.)
        hi = max(float(hi), float(lo) * 1.01)
        cmap, logarithmic = 'magma', True
    else:
        limit = float(np.percentile(np.abs(finite), 98)) if len(finite) else 1.
        limit = max(limit, 1e-12)
        lo, hi, cmap, logarithmic = -limit, limit, 'RdBu_r', False
    if logarithmic:
        scaled = (np.log10(np.maximum(a, lo)) - np.log10(lo)) / (np.log10(hi) - np.log10(lo))
    else:
        scaled = (a - lo) / (hi - lo)
    rgb = colormaps[cmap](np.clip(np.nan_to_num(scaled), 0, 1), bytes=True)[..., :3]
    rgb[~np.isfinite(a)] = (29, 35, 43)
    pixels = np.full((len(rows), a.shape[1], 3), (29,35,43), dtype=np.uint8)
    present = rows >= 0
    pixels[present] = rgb[rows[present]]
    image = Image.fromarray(np.swapaxes(pixels, 0, 1))
    buf = io.BytesIO()
    webp = a.shape[1] > 512 and features.check('webp')
    if webp:
        image.save(buf, format='WEBP', lossless=True, method=0, quality=30)
    else:
        image.save(buf, format='PNG', compress_level=1)
    scale = io.BytesIO()
    Image.fromarray(colormaps[cmap](np.linspace(0, 1, 256), bytes=True)[None, :, :3]).save(scale, format='PNG')
    return dict(src=f'data:image/{"webp" if webp else "png"};base64,'+base64.b64encode(buf.getvalue()).decode(),
                scale='data:image/png;base64,'+base64.b64encode(scale.getvalue()).decode(),
                min=float(lo), max=float(hi), log=logarithmic,
                width=image.width, height=image.height,
                time_start=time_start, time_end=time_end,
                hover_url=hover_store.put(a, stamps, rows))


def reference_panel_images(z, stamps, inputs, reference_input, mode, images='all', native=False):
    result = []
    for k, entry in enumerate(inputs):
        previews = preview_values(z[:, k:k+1], None if native else 128) if images != 'none' else None
        conjugate = mode == 'cross' and entry['packet_idx'] > reference_input
        tiles = {}
        for q in ('real', 'imag', 'amp', 'phase'):
            if images in ('all', q):
                sign = -1 if conjugate and q in ('imag', 'phase') else 1
                tiles[q] = reference_image_tile(sign*previews[q][:, 0], stamps, q)
        power = {scale: reference_image_tile(previews['real'][:, 0], stamps, 'amp', power_scale=scale)
                 for scale in ('db', 'linear') if mode == 'auto' and images in ('all', 'power_'+scale)}
        result.append(dict(images=tiles, power_images=power))
    return result


def reference_make_panels(z, stamps, freq, inputs, pairs, reference_input, mode, images='all'):
    tiles = reference_panel_images(z, stamps, inputs, reference_input, mode, images)
    latest, averaged = components(z[-1]), components(z, axis=0)
    panels = []
    for k, entry in enumerate(inputs):
        p = entry['packet_idx']
        conjugate = mode == 'cross' and p > reference_input
        spectra = {}
        for q in ('real', 'imag', 'amp', 'phase'):
            sign = -1 if conjugate and q in ('imag','phase') else 1
            spectra[q] = dict(latest=finite_list(sign*latest[q][k]), mean=finite_list(sign*averaged[q][k]))
        panels.append(dict(input=p, pair=list(pairs[k]), is_auto=pairs[k][0]==pairs[k][1],
                           **tiles[k], spectra=spectra,
                           valid_fraction=float(np.mean(np.isfinite(z[:,k])))))
    return panels


def reference_body(entry, images):
    result = entry['result']
    if images != 'none':
        tiles = reference_panel_images(entry['z'], entry['t'], result['inputs'], result['reference_input'],
                                       result['mode'], images, result.get('native_resolution', False))
        result = dict(result, panels=[dict(p, **tile) for p, tile in zip(result['panels'], tiles)])
    return json.dumps(result, allow_nan=False, separators=(',', ':')).encode()


@pytest.fixture(params=[1, 4], ids=['serial', 'pool4'])
def workers(request, monkeypatch):
    monkeypatch.setattr(work_pools, 'ARRAY_WORKERS', request.param)
    return request.param


def stamps_with_gap_and_restart():
    # Regular run, a three-integration outage, then a run on a new cadence origin.
    first = np.arange(9) * array.DT_S
    second = (13 + np.arange(7)) * array.DT_S + .37 * array.DT_S
    return np.concatenate([first, second])


def synthetic_cube(n_chan, seed=0, n_inputs=3):
    t = stamps_with_gap_and_restart()
    rng = np.random.default_rng(seed)
    shape = (len(t), n_inputs, n_chan)
    z = (rng.lognormal(size=shape) * np.exp(1j * rng.uniform(-np.pi, np.pi, shape))).astype(np.complex64)
    z[rng.random(shape) < .03] = np.nan
    z[:, 0, :7] = 0              # exact zeros: undefined phase, excluded from amp limits
    z[4, 1, :] = np.nan          # one wholly invalid integration
    z[:, 1, -3:] = -2 + 0j       # negative real part, zero imaginary part
    return z, t


def decoded(body):
    stream = zlib.decompressobj(31)
    raw = stream.decompress(body)
    assert stream.eof and stream.unused_data == b''  # exactly one gzip member
    return raw


@pytest.mark.parametrize('values', [
    np.linspace(-3, 5, 640).reshape(16, 40).astype(np.float32),
    np.linspace(1e-3, 1e3, 16 * 600).reshape(16, 600),
    np.full((16, 600), np.nan),
    np.zeros((16, 40)),
    np.full((16, 40), 2.5, dtype=np.float32),
])
@pytest.mark.parametrize('quantity,power_scale', [
    ('real', None), ('imag', None), ('amp', None), ('phase', None), ('amp', 'db'), ('amp', 'linear')])
def test_image_tile_equals_reference(values, quantity, power_scale):
    values = values.copy()
    t = stamps_with_gap_and_restart()[:len(values)]
    if values.shape[1] > 3:
        values[2, 1], values[3, 2], values[5, 3] = np.inf, -np.inf, np.nan
    expected = reference_image_tile(values, t, quantity, power_scale=power_scale)
    assert array.image_tile(values, t, quantity, power_scale=power_scale) == expected


def test_image_tile_limits_hit_top_and_bottom_bins_exactly():
    # Values equal to the percentile limits exercise x == 0 and x == 1 exactly.
    values = np.repeat(np.array([[1., 10., 100.] * 200]), 4, axis=0)
    t = np.arange(4) * array.DT_S
    for quantity in ('real', 'amp', 'phase'):
        assert array.image_tile(values, t, quantity) == reference_image_tile(values, t, quantity)
    edges = np.repeat(np.array([[-np.pi, np.pi, 0.] * 200]), 4, axis=0).astype(np.float32)
    assert array.image_tile(edges, t, 'phase') == reference_image_tile(edges, t, 'phase')


@pytest.mark.parametrize('n_chan,native', [(600, True), (40, True), (300, False)])
@pytest.mark.parametrize('mode', ['auto', 'cross'])
def test_panels_equal_reference(workers, n_chan, native, mode):
    z, t = synthetic_cube(n_chan)
    inputs = [dict(packet_idx=p) for p in (3, 8, 18)]
    for images in array.IMAGE_VIEWS:
        expected = reference_panel_images(z, t, inputs, 8, mode, images, native)
        assert array.panel_images(z, t, inputs, 8, mode, images, native) == expected
    pairs = [(p, p) if mode == 'auto' else tuple(sorted((p, 8))) for p in (3, 8, 18)]
    f = np.linspace(480, 390, n_chan)
    for images in ('all', 'amp', 'none'):
        expected = reference_make_panels(z, t, f, inputs, pairs, 8, mode, images)
        assert array.make_panels(z, t, f, inputs, pairs, 8, mode, images) == expected


def entry_for(z, t, mode, native, **extra):
    inputs = [dict(packet_idx=p, label='N21E1 – ref' if p == 8 else 'x') for p in (3, 8, 18)]
    pairs = [(p, p) if mode == 'auto' else tuple(sorted((p, 8))) for p in (3, 8, 18)]
    f = np.linspace(480, 390, z.shape[-1])
    panels = array.make_panels(z, t, f, inputs, pairs, 8, mode, images='none')
    result = dict(inputs=inputs, reference_input=8, mode=mode, panels=panels, freq_mhz=f.tolist(),
                  native_resolution=native, matrix=dict(amp=[[1.5, None], [None, 2.]]),
                  provenance=dict(note='0.1–24 h, “quoted” \\ path', empty={}, items=[]), **extra)
    return dict(result=result, z=z, t=t, bodies=OrderedDict())


@pytest.mark.parametrize('n_chan,native', [(600, True), (300, False)])
@pytest.mark.parametrize('mode', ['auto', 'cross'])
def test_bodies_equal_serial_json_and_are_one_gzip_member(workers, n_chan, native, mode):
    z, t = synthetic_cube(n_chan, seed=n_chan)
    entry = entry_for(z, t, mode, native)
    for images in array.IMAGE_VIEWS:
        body = array.snapshot_body(entry, images)
        assert decoded(body) == reference_body(entry, images)
        assert gzip.decompress(body) == reference_body(entry, images)


@pytest.mark.skipif(shutil.which('gzip') is None, reason='gzip tool not installed')
def test_body_passes_gzip_tool_check(workers):
    z, t = synthetic_cube(600, seed=5)
    body = array.snapshot_body(entry_for(z, t, 'auto', True), 'all')
    subprocess.run(['gzip', '-t'], input=body, check=True)


@pytest.mark.parametrize('marker', ['blob', 'slot'])
def test_placeholder_text_in_data_falls_back_to_identical_output(workers, marker):
    z, t = synthetic_cube(40, seed=7)
    text = (array._BLOB if marker == 'blob' else array._SLOT) + '000000'
    entry = entry_for(z, t, 'cross', True, note=text, tail=f'"{text}"')
    for images in ('amp', 'all', 'none'):
        assert decoded(array.snapshot_body(entry, images)) == reference_body(entry, images)


def test_pair_batch_body_equals_serial_json(workers):
    z, t = synthetic_cube(600, seed=11)
    tiles = [reference_image_tile(preview_values(z[:, k:k+1], None)['amp'][:, 0], t, 'amp') for k in range(3)]
    result = dict(panels=[dict(pair=[k, 8], tile=tile) for k, tile in enumerate(tiles)], samples=len(t))
    assert decoded(array.gzip_json(result)) == json.dumps(result, allow_nan=False, separators=(',', ':')).encode()


@pytest.mark.parametrize('value', [
    {}, [], {'a': []}, [[], {}], {'é': '“x”', 'n': None, 'f': [1.5, -0., 1e300, None]},
    {'panels': [{'images': {}, 'spectra': {'amp': {'latest': [1.25, None], 'mean': []}}}]},
    {1: 'int keys fall back to one dumps call', 'b': 2},
    [{'a': [{'b': [[1, 2], [3]]}]}, [1, 'two', None]],
])
def test_json_chunks_equal_one_dumps_call(value):
    assert ''.join(array._json_chunks(value)) == array._json(value)


def test_json_chunks_reject_nan_like_dumps():
    with pytest.raises(ValueError):
        array._json_chunks({'a': [float('nan')]})


def test_gzip_parts_primes_blocks_and_keeps_order(workers, monkeypatch):
    monkeypatch.setattr(array, 'GZIP_BLOCK', 4096)
    rng = np.random.default_rng(3)
    words = [rng.choice(list(b'abcdefgh'), 6).astype(np.uint8).tobytes() for _ in range(50)]
    text = b' '.join(words[i] for i in rng.integers(0, 50, 20000))
    blob = base64.b64encode(rng.bytes(9000))
    parts = [(text[:30000], False), (blob, True), (text[30000:], False), (b'', True), (b'}', False)]
    body = array.gzip_parts(parts)
    assert decoded(body) == b''.join(data for data, _ in parts)
    # Primed blocks reach back across block edges: within 10% of one-shot level 3.
    assert len(body) < 1.1 * len(gzip.compress(b''.join(d for d, _ in parts), compresslevel=3))


def snapshot_fixture(monkeypatch, settings, load):
    from casm_monitor.web import science
    inputs = [dict(packet_idx=8, antenna=9, station='N21E1', position_enu_m=[0, 0, 0]),
              dict(packet_idx=18, antenna=19, station='N11E2', position_enu_m=[.4, -5, 0])]
    times = np.array([1000, 1000 + array.DT_S])
    monkeypatch.setattr(science, 'select_layout', lambda *a: dict(id='fixture', path='unused'))
    monkeypatch.setattr(science, 'geometry', lambda *a: (inputs, []))
    monkeypatch.setattr(science, 'bounded_rows',
                        lambda *a, **kw: [dict(id=1, t0=times[0], t1=times[-1], meta={'t': times.tolist()})])
    monkeypatch.setattr(science, 'load_selection', load)
    series = []
    vs = SimpleNamespace(series=lambda *a, **k: series.append(1) or
                         (np.ones((1, 3, 600), complex), times[-1:], np.linspace(480, 390, 600), [8, 18]),
                         shards=SimpleNamespace(list=lambda *a, **k: []))
    monkeypatch.setattr(array, 'VisStore', lambda *a: vs)
    monkeypatch.setattr(array, 'inspected_deployment', lambda *a: dict(inspection_state='pending'))
    reader = SimpleNamespace(query=lambda *a: [dict(t=times[-1])], latest_scalars=lambda: {})
    array._CACHE.clear()
    return reader, times, series


def run_threads(n, target):
    barrier, results, errors = threading.Barrier(n), [None] * n, [None] * n

    def run(i):
        barrier.wait()
        try:
            results[i] = target(i)
        except BaseException as exc:
            errors[i] = exc
    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
        assert not thread.is_alive()
    return results, errors


def test_concurrent_cold_requests_compute_once(workers, monkeypatch, settings):
    loads, tiles = [], []
    z = synthetic_cube(600, seed=2, n_inputs=2)[0][:2]

    def load(*a):
        loads.append(1)
        time.sleep(.3)  # every other request arrives while this read is in flight
        return z, np.array([1000, 1000 + array.DT_S]), np.linspace(480, 390, 600), [], 0
    reader, _, series = snapshot_fixture(monkeypatch, settings, load)
    render = array.image_tile
    monkeypatch.setattr(array, 'image_tile', lambda *a, **k: tiles.append(1) or render(*a, **k))
    kwargs = dict(mode='cross', images='amp', resolution='full', statistic='mean')
    bodies, errors = run_threads(8, lambda i: array.snapshot(settings, reader, **kwargs))
    assert errors == [None] * 8
    assert len(loads) == 1 and len(series) == 1 and len(tiles) == 2
    assert all(body == bodies[0] for body in bodies)
    # A different view of the same key renders once more, without rereading.
    views, errors = run_threads(6, lambda i: array.snapshot(settings, reader, **dict(
        kwargs, images=('phase', 'none')[i % 2])))
    assert errors == [None] * 6 and len(loads) == 1 and len(tiles) == 4
    assert len({body for body in views}) == 2
    array._CACHE.clear()


def test_concurrent_cold_failure_reaches_every_waiter_and_is_not_cached(workers, monkeypatch, settings):
    loads = []

    def load(*a):
        loads.append(1)
        time.sleep(.3)
        raise HTTPException(404, 'fixture: no saved data')
    reader, _, _ = snapshot_fixture(monkeypatch, settings, load)
    _, errors = run_threads(5, lambda i: array.snapshot(settings, reader, mode='cross', images='amp'))
    assert len(loads) == 1
    assert all(isinstance(e, HTTPException) and e.status_code == 404 for e in errors)
    assert not array._FLIGHTS
    with pytest.raises(HTTPException):
        array.snapshot(settings, reader, mode='cross', images='amp')
    assert len(loads) == 2
    array._CACHE.clear()


def test_pool_preserves_order_errors_and_profile(monkeypatch):
    monkeypatch.setattr(work_pools, 'ARRAY_WORKERS', 4)
    started, finished = [], []

    def task(i):
        started.append(i)
        time.sleep(.1 if i < 3 else 0 if i == 3 else .3)  # item 3 fails before 0-2 finish
        count('pool_tasks')
        finished.append(i)
        if i in (3, 4):
            raise ValueError(i)
        return i * i
    assert work_pools.ordered_map('array', task, range(3)) == [0, 1, 4]
    started.clear(), finished.clear()
    with pytest.raises(ValueError, match='3'):
        work_pools.ordered_map('array', task, range(12))
    # Queued tasks were dropped; none still runs after the error is raised.
    assert sorted(started) == sorted(finished) and len(started) < 12
    with capture() as profile:
        work_pools.ordered_map('array', task, range(3))
    assert profile.counts['pool_tasks'] == 3


def test_nested_pool_calls_run_inline_without_deadlock(monkeypatch):
    monkeypatch.setattr(work_pools, 'ARRAY_WORKERS', 2)
    outer_threads = []

    def inner(i):
        return threading.current_thread().name

    def outer(i):
        outer_threads.append(threading.current_thread().name)
        # Every worker is busy here; a queued inner task would never start.
        return work_pools.ordered_map('array', inner, range(4))
    done = []
    thread = threading.Thread(target=lambda: done.append(work_pools.ordered_map('array', outer, range(4))))
    thread.start()
    thread.join(10)
    assert not thread.is_alive() and len(done) == 1
    assert all(name.startswith('casm-array') for name in outer_threads)
    # Each outer task ran its inner tasks itself, in its own worker thread.
    assert all(len(set(names)) == 1 and names[0].startswith('casm-array') for names in done[0])
