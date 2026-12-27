import gzip
import json
import math
import threading
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import numpy as np
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

pytest.importorskip("casm_io")
pytest.importorskip("casm_vis_analysis")

from casm_monitor import vis_ops
from casm_monitor.collectors.vis import DT_S, STREAM_FULL
from casm_monitor.web import science, science_array, visibility_playback as movie, visibility_strips as strips
from casm_monitor.web.movie_transport import IMMUTABLE
from casm_monitor.web.science_array import antenna_tiles, colour_indices, colour_table, phase, time_raster
from casm_monitor.web.visibility_hover import hover_store

NCHAN = 16
POSITIONS = {2: [0, 0, 0], 8: [0, -5, 0], 18: [0, -10, 0]}
STORED = {2: 1, 8: 3, 18: 4}  # cross pair with reference 8 -> stored baseline index


@pytest.fixture
def native(monkeypatch, settings, store, shard_writer):
    """Native shards for inputs 2, 8, 18: one restart (off-grid stamps) and one missing integration."""
    inputs = [dict(packet_idx=i, antenna=i+1, station=s, position_enu_m=p, snap=k, slot='A', adc=0)
              for k, (i, s) in enumerate([(2, 'N21E1'), (8, 'N11E1'), (18, 'N01E1')]) for p in [POSITIONS[i]]]
    monkeypatch.setattr(science, 'select_layout', lambda *a: dict(id='fixture', path='unused'))
    monkeypatch.setattr(science, 'geometry', lambda *a: (inputs, []))
    monkeypatch.setattr(movie, 'beamforming_membership', lambda *a: dict(status='complete', inputs=[8, 18]))
    monkeypatch.setattr(science_array, 'beamforming_membership', lambda *a: dict(status='complete', inputs=[8, 18]))
    times = 1790000000. + np.arange(48)*DT_S
    times[20:] += .37*DT_S  # restart: a new cadence origin
    times = np.delete(times, 31)  # a missing integration
    rng = np.random.default_rng(29)
    z = (rng.integers(-50, 50, size=(len(times), 6, NCHAN)) + 1j*rng.integers(-50, 50, size=(len(times), 6, NCHAN))).astype('complex64')
    z[:, [0, 3, 5]] = np.abs(z[:, [0, 3, 5]]) * 1000  # autocorrelations: real and positive
    z[3, 1, 2] = 0
    z[4, 4, 5] = complex(np.nan, np.nan)
    z[2, 3, 1] = -7  # signed native power stays signed
    for k, t in enumerate(times):
        shard_writer.write(STREAM_FULL, z[k:k+1], t0=t, t1=t, meta=dict(t=[float(t)], inputs=[2, 8, 18], nchan=NCHAN,
                                                                     freq_top_mhz=484.25, chan_bw_mhz=1.953125))
    app = FastAPI()
    router = APIRouter(prefix='/api/science')
    playback = movie.register_routes(router, settings, store)
    manifests = strips.register_routes(router, playback)
    app.include_router(router)
    return TestClient(app), playback, manifests, z, times


def table(client, mode='cross', inputs='2,8,18', **extra):
    r = client.get('/api/science/array/strips', params=dict(inputs=inputs, mode=mode, reference_input=8, **extra))
    assert r.status_code == 200, r.text
    return strips.full_axis(r.json())


def decode(body):
    """Header and cells: float32 values, or codes with the channel residuals undone."""
    n = int.from_bytes(body[:4], 'little')
    meta = json.loads(body[4:4+n])
    data = np.frombuffer(body[4+n:], np.uint8)
    if meta['code'] == 'f32':
        return meta, data.reshape(4, -1).T.copy().view('<f4').reshape(meta['shape'])
    if meta['code'] == 'bin8':
        return meta, (np.cumsum(data.reshape(meta['shape']).astype(np.int64), axis=1) & meta.get('levels', 0xFF)).astype(np.uint32)
    lanes = data.reshape(2, -1).astype(np.int64)
    codes = ((lanes[0] << 8) | lanes[1]).reshape(meta['shape'])
    if meta['code'] == 'log16':
        codes = np.cumsum((codes >> 1) ^ -(codes & 1), axis=1) & 0xFFFF  # undo zigzag channel residuals
    return meta, codes.astype(np.uint32)


def code_values(meta, codes, k):
    """Decoded values of pair ``k``'s log codes."""
    factor, signed, step = meta['db_factor'], meta['signed'], meta['steps'][k]
    c = codes.astype(np.int64)
    m = c & 0x7FFF if signed else c
    v = 10 ** ((meta['origin_db'] + (m - 2) * step) / factor)
    v = np.where(signed & (c >= 0x8000), -v, v)
    return np.where(c == strips.CODE_MISSING, np.nan, np.where(c == strips.CODE_ZERO, 0., v))


def as_format(url, fmt):
    return url.replace(f'format={strips.STRIP_FORMAT}', f'format={fmt}')


def get(client, url, encoding, headers=None, **extra):
    # The strip URL already carries a query; httpx params would replace it.
    return client.get(url + '&' + urlencode(dict(encoding=encoding, **extra)), headers=headers)


def fetch(client, chunk, encoding, **extra):
    r = get(client, chunk['url'], encoding, **extra)
    assert r.status_code == 200, r.text
    return decode(r.content)


def target_values(z, rows, target):
    """V(target, 8) as the page tiles hold it: reversed stored pairs conjugated."""
    v = z[rows, STORED[target]]
    return np.conj(v) if target > 8 else v


def sun_stopped(z, times, freq, rows, source='sun'):
    """Stored cross pairs (2,8), (8,8), (8,18) fringe-stopped toward ``source`` over
    ``rows``, complex128 [time, pair, channel]."""
    return vis_ops.fringe_stop_source(source, z[rows][:, [1, 3, 4]], np.asarray(freq), np.asarray([POSITIONS[i] for i in (2, 8, 18)]),
                                      [(0, 1), (1, 1), (1, 2)], times[rows])


def test_table_covers_window_in_strips_of_at_most_eight(native):
    client, _, manifests, _, times = native
    m = table(client, hours=24)
    assert m['version'] == strips.TABLE_VERSION == 4 and m['format'] == strips.STRIP_FORMAT == 3
    assert m['times'] == times.tolist()
    assert m['first'] == 0 and m['end'] == times[-1] and m['integration_s'] == DT_S
    assert m['pairs'] == [[2, 8], [8, 8], [18, 8]] and len(m['freq_mhz']) == NCHAN
    assert sum(c['count'] for c in m['chunks']) == len(times)
    for c in m['chunks']:
        part = times[c['first']:c['first']+c['count']]
        assert 1 <= c['count'] <= strips.STRIP_ROWS
        assert len({(math.floor(t/movie.GRID_S), strips.strip_part(t)) for t in part}) == 1
        assert f"format={strips.STRIP_FORMAT}" in c['url'] and c['url'].count('v=' + c['v']) == 1
    assert m['freq_mhz'] == manifests.manifest(inputs=[2, 8, 18], mode='cross', reference_input=8, reference='raw', hours=24.,
                                               end=None, fmin=390.625, fmax=484.375)['freq_mhz']
    assert m['missing_rgb'] == list(colour_table('magma')[1][-1])


def test_the_page_carries_the_colours_of_the_server():
    held = json.loads((Path(strips.__file__).parents[2] / 'frontend/src/lib/stripColours.json').read_text())
    assert held == strips.colours()
    for name in strips.PALETTES:
        n, rgb = colour_table(name)
        assert held['palettes'][name] == ''.join(f'{c:02x}' for row in rgb[:n].tolist() for c in row)


def test_a_table_keeps_frequencies_that_are_not_evenly_spaced():
    even, uneven = dict(id='a', freq_mhz=[484.375 - k * .030517578125 for k in range(3072)]), dict(id='a', freq_mhz=[3., 2., .5])
    assert strips.short_axis(even) == dict(id='a', freq_axis=[484.375, -.030517578125, 3072])
    assert strips.short_axis(uneven) == strips.full_axis(uneven) == uneven
    assert strips.full_axis(strips.short_axis(even)) == even
    assert strips.short_axis(dict(freq_mhz=[400.])) == dict(freq_axis=[400., 0., 1])


def test_short_window_starts_at_its_first_integration_and_keeps_whole_strips(native):
    client, _, _, _, times = native
    hours = (times[-1] - times[30]) / 3600 + 1e-6
    m = table(client, hours=hours)
    assert m['times'][m['first']] == times[30] and m['window_start'] <= times[30]
    first = m['chunks'][0]
    assert first['first'] == 0 and first['first'] + first['count'] > m['first']  # whole strip, partly before the window


@pytest.mark.parametrize('target', [2, 8, 18])
def test_format1_strips_hold_the_tile_float_values_with_conjugation(native, target):
    client, _, _, z, _ = native
    m = table(client)
    k = [p[0] for p in m['pairs']].index(target)
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        expected = target_values(z, rows, target).T  # [channel, time]
        for encoding, quantity in (('amp', np.abs), ('real', np.real), ('imag', np.imag)):
            meta, values = fetch(client, dict(c, url=as_format(c['url'], 1)), encoding)
            assert meta['version'] == 1 and meta['code'] == 'f32'
            assert meta['layout'] == 'pair,channel,time' and meta['times'] == m['times'][rows]
            np.testing.assert_array_equal(values[k], quantity(expected).astype(np.float32))


@pytest.mark.parametrize('fmt', [2, 3])
@pytest.mark.parametrize('target', [2, 8, 18])
def test_log_codes_are_fixed_steps_of_the_tile_values(native, target, fmt):
    """Formats 2 and 3: missing and zero codes, signs, and values within half a step."""
    client, _, _, z, _ = native
    m = table(client)
    k = [p[0] for p in m['pairs']].index(target)
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        expected = target_values(z, rows, target).T
        for encoding, quantity in (('amp', np.abs), ('real', np.real), ('imag', np.imag)):
            meta, codes = fetch(client, dict(c, url=as_format(c['url'], fmt)), encoding)
            factor, signed, cross_step, auto_step = strips.LOG_CODES[fmt][encoding]
            assert meta['version'] == fmt and meta['code'] == 'log16' and meta['predictor'] == 'channel'
            assert meta['steps'][k] == (auto_step if target == 8 else cross_step) and meta['signed'] == signed
            np.testing.assert_array_equal(codes[k], strips.log_codes(quantity(expected).astype(np.float32), factor, signed,
                                                                     meta['steps'][k]))
            exact = quantity(expected).astype(np.float32).astype(float)
            got = code_values(meta, codes[k], k)
            np.testing.assert_array_equal(np.isnan(got), ~np.isfinite(exact))
            np.testing.assert_array_equal(got == 0, exact == 0)
            np.testing.assert_array_equal(np.sign(got[np.isfinite(exact)]), np.sign(exact[np.isfinite(exact)]))
            nonzero = np.isfinite(exact) & (exact != 0)
            error_db = np.abs(factor * np.log10(np.abs(got[nonzero]) / np.abs(exact[nonzero])))
            assert error_db.max(initial=0) <= meta['steps'][k] / 2 + 1e-9


def test_format3_is_the_default_with_coarser_steps_and_format2_still_served(native):
    """A new format number: new URLs and ETags, so cached format 2 strips never mix in."""
    client, playback, _, _, _ = native
    m = table(client)
    assert strips.FORMATS == (1, 2, 3, 4) and all('&format=3' in c['url'] for c in m['chunks'])
    for encoding in ('amp', 'power', 'real', 'imag'):
        two, three = strips.LOG_CODES[2][encoding], strips.LOG_CODES[3][encoding]
        assert two[:2] == three[:2] and three[2] >= two[2] and three[3] >= two[3]
    assert strips.LOG_CODES[3]['amp'][2] == .5 and strips.LOG_CODES[3]['real'][2] == strips.LOG_CODES[3]['imag'][2] == .15
    c = m['chunks'][1]
    r3, r2 = get(client, c['url'], 'amp'), get(client, as_format(c['url'], 2), 'amp')
    assert r3.status_code == r2.status_code == 200
    assert r3.headers['etag'].endswith('-strip3-amp"') and r2.headers['etag'].endswith('-strip2-amp"')
    assert decode(r3.content)[0]['version'] == 3 and decode(r2.content)[0]['version'] == 2
    # Phase keeps format 2's one-byte halved bins.
    p3, p2 = decode(get(client, c['url'], 'phase').content), decode(get(client, as_format(c['url'], 2), 'phase').content)
    assert p3[0]['code'] == p2[0]['code'] == 'bin8'
    np.testing.assert_array_equal(p3[1], p2[1])


def test_sketch_holds_every_fourth_integration_of_every_channel(native):
    """The picture drawn first: rows and channels of the full strips, in coarser fixed steps."""
    client, _, _, z, times = native
    m = table(client)
    sketch = m['sketch']
    buckets = [math.floor(t / movie.GRID_S) for t in times]
    expected = [t for b in sorted(set(buckets)) for t in [t for t, k in zip(times.tolist(), buckets) if k == b][::4]]
    assert sketch['step'] == strips.SKETCH_STEP == 4 and sketch['times'] == expected
    assert len(sketch['chunks']) == len(set(buckets)) and sum(c['count'] for c in sketch['chunks']) == len(expected)
    for c in sketch['chunks']:
        stamps = sketch['times'][c['first']:c['first'] + c['count']]
        rows = [times.tolist().index(t) for t in stamps]
        assert '&step=4' in c['url'] and '&format=4' in c['url']
        for encoding, quantity in (('amp', np.abs), ('real', np.real), ('imag', np.imag)):
            meta, codes = fetch(client, c, encoding)
            assert meta['version'] == 4 and meta['times'] == stamps and meta['shape'] == [3, NCHAN, len(rows)]
            for k, target in enumerate((2, 8, 18)):
                exact = quantity(target_values(z, rows, target).T).astype(np.float32).astype(float)
                got, seen = code_values(meta, codes[k], k), np.isfinite(exact) & (exact != 0)
                np.testing.assert_array_equal(np.isnan(got), ~np.isfinite(exact))
                error = np.abs(meta['db_factor'] * np.log10(np.abs(got[seen]) / np.abs(exact[seen])))
                assert error.max(initial=0) <= meta['steps'][k] / 2 + 1e-9
        meta, codes = fetch(client, c, 'phase')
        n, levels = meta['bins'], meta['levels']
        assert levels == 63 and codes.max() <= levels
        for k, target in enumerate((2, 8, 18)):
            bins = colour_indices(phase(target_values(z, rows, target)).T.astype(np.float32), -np.pi, np.pi, False, n)
            drawn = np.where(codes[k] == levels, n, (2 * codes[k] + 1) * n // (2 * levels))
            np.testing.assert_array_equal(drawn == n, bins == n)
            assert np.abs(drawn.astype(int) - bins.astype(int)).max() <= 5
    # Zero phase stays the palette's middle bin in both codings.
    assert [(2 * (255 * L // 510) + 1) * 510 // (2 * L) for L in strips.PHASE_LEVELS.values()] == [255] * 3


def test_only_the_newest_sketch_strip_changes_with_time(native):
    client, _, _, _, times = native
    urls = {end: [c['url'] for c in table(client, end=times[end])['sketch']['chunks']] for end in (-1, -2, -9)}
    assert urls[-1][:-1] == urls[-9][:len(urls[-1]) - 1]
    # Between sampled integrations the newest strip keeps its address too.
    newest = [t for t in times if math.floor(t / movie.GRID_S) == math.floor(times[-1] / movie.GRID_S)]
    assert (urls[-1] == urls[-2]) == bool((len(newest) - 1) % 4)


def test_sketch_addresses_are_checked(native):
    client, _, _, _, _ = native
    m = table(client)
    full, sketch = m['chunks'][0]['url'], m['sketch']['chunks'][0]['url']
    assert get(client, sketch.replace('format=4', 'format=3'), 'amp').status_code == 400
    assert get(client, full.replace('format=3', 'format=4'), 'amp').status_code == 400
    assert get(client, sketch.replace('step=4', 'step=2'), 'amp').status_code == 400
    assert get(client, sketch, 'hover', pair=0, view='amp').status_code == 400
    # Another first integration is another sample: refused, never drawn at the wrong time.
    t1 = m['sketch']['times'][m['sketch']['chunks'][0]['count'] - 1]
    assert get(client, sketch.replace(f't1={t1!r}', f't1={t1 + DT_S!r}'), 'amp').status_code == 409


def test_sketches_with_a_source_reference_match_the_full_strips(native):
    client, _, _, z, times = native
    m = table(client, reference='sun')
    c = m['sketch']['chunks'][0]
    rows = [times.tolist().index(t) for t in m['sketch']['times'][:c['count']]]
    stopped = sun_stopped(z, times, m['freq_mhz'], rows)
    meta, codes = fetch(client, c, 'real')
    got, exact = code_values(meta, codes[0], 0), np.real(stopped[:, 0]).T
    seen = np.abs(exact) > 1e-3
    assert np.abs(20 * np.log10(np.abs(got[seen] / exact[seen]))).max() <= .5 + 1e-3


def history(client, mode='cross', inputs='2,8,18', **extra):
    r = client.get('/api/science/array/history-strips', params=dict(inputs=inputs, mode=mode, reference_input=8, **extra))
    assert r.status_code == 200, r.text
    return strips.full_axis(r.json())


@pytest.mark.parametrize('mode', ('auto', 'cross'))
def test_history_tables_name_the_live_tables_strips(native, mode):
    client, _, _, _, times = native
    live, m = table(client, mode, end=times[-1]), history(client, mode, end=times[-1])
    assert [c['url'] for c in m['chunks']] == [c['url'] for c in live['chunks']]
    assert [c['url'] for c in m['sketch']['chunks']] == [c['url'] for c in live['sketch']['chunks']]
    assert m['times'] == live['times'] == times.tolist() and m['pairs'] == live['pairs']
    # An older period names the same strips, the newest aside.
    older = history(client, mode, end=times[-9])
    assert [c['url'] for c in older['chunks']][:-1] == [c['url'] for c in m['chunks']][:len(older['chunks']) - 1]


def test_a_history_table_describes_its_movie(native):
    client, playback, _, _, times = native
    ask = dict(end=times[-1], window_hours=.5, fmin=400., fmax=470.)
    m = history(client, **ask)
    movie_ = m['movie']
    old = playback.manifest(inputs=[2, 8, 18], mode='cross', reference_input=8, resolution='full', **ask)
    for name in ('first_frame', 'data_first_frame', 'start', 'end', 'window_s', 'lst', 'inputs', 'id'):
        assert movie_[name] == old[name], name
    assert len(movie_['lst']) == len(m['times']) and m['freq_mhz'] == old['freq_mhz']
    assert movie_['selection']['window_hours'] == .5 and movie_['native_resolution']
    fetch(client, m['chunks'][0], 'amp')


def test_history_tables_cover_the_window_before_the_period(native, shard_writer):
    client, _, _, z, times = native
    # One more integration a day after the 20th: the last day starts there, shown with 20 min before it.
    end = float(times[20] + 86400.)
    shard_writer.write(STREAM_FULL, z[:1], t0=end, t1=end, meta=dict(t=[end], inputs=[2, 8, 18], nchan=NCHAN, freq_top_mhz=484.25, chan_bw_mhz=1.953125))
    m = history(client, end=end, window_hours=1/3)
    first, before = m['movie']['first_frame'], m['movie']['data_first_frame']
    assert m['times'][first] == times[20] and before < first
    assert times[20] - 1200 <= m['times'][before] < times[20] - 1200 + 2*DT_S
    bare = history(client, end=end, window_hours=1/3, include_context=False)
    assert bare['times'][bare['movie']['first_frame']] == times[20]


def test_a_whole_board_fits_an_all_pairs_history(native):
    # 12 inputs with every pair of them at the array's 3,072 channels.
    assert 78 * 3072 <= movie.MAX_PAIR_CHANNELS
    client = native[0]
    m = history(client, 'matrix')
    assert m['pairs'] == [[2, 2], [2, 8], [2, 18], [8, 8], [8, 18], [18, 18]]
    fetch(client, m['chunks'][0], 'amp')


def test_boards_of_one_page_share_a_shard_list_until_a_strip_is_refused(native, store, monkeypatch):
    client, playback, _, _, times = native
    reads = []
    real = movie.row_axes
    monkeypatch.setattr(movie, 'row_axes', lambda *a, **k: reads.append(1) or real(*a, **k))
    history(client, inputs='2,8', end=times[-1])
    m = history(client, inputs='18', end=times[-1])
    assert len(reads) == 1
    store.execute('DELETE FROM shards WHERE t0 <= ?', (times[m['chunks'][0]['count'] - 1],))
    assert get(client, m['chunks'][0]['url'], 'amp').status_code == 410
    fresh = history(client, inputs='18', end=times[-1])
    assert len(reads) == 2 and len(fresh['times']) < len(m['times'])


def test_history_parameters_are_checked(native):
    client = native[0]
    for change in (dict(mode='sideways'), dict(span_days=5), dict(window_hours=25), dict(inputs='2,x'), dict(reference='mars'), dict(fmin=480., fmax=400.)):
        assert client.get('/api/science/array/history-strips', params=dict(inputs='2,8', mode='cross', reference_input=8) | change).status_code == 400


def test_ready_sketches_are_held_before_a_visit(native):
    _, playback, manifests, _, times = native
    view = dict(inputs=[dict(packet_idx=i, slot='A', adc=k) for k, i in enumerate((2, 8, 18))], default_inputs=[2, 8, 18],
                reference_input=8, t1=times[-1])
    ready = strips.ReadySketches(manifests, playback, lambda: gzip.compress(json.dumps(view).encode(), mtime=0))
    ready.prepare()
    m = manifests.manifest(inputs=[2, 8, 18], mode='cross', reference_input=8, reference='raw', hours=24., end=times[-1],
                           fmin=390.625, fmax=484.375)
    held = {(strips.strip_spec(c['url']).key, f'strip4-{e}', False) for c in m['sketch']['chunks'] for e in ('amp', 'phase')}
    assert held <= set(playback.encoded) and len(ready.specs) == 3 * len(m['sketch']['chunks'])
    playback.encoded.clear(); playback.encoded_bytes = 0
    ready.prepare()  # dropped replies are made again without new data
    assert held <= set(playback.encoded)

    def nothing_saved():
        raise strips.HTTPException(404, 'no visibilities')
    strips.ReadySketches(manifests, playback, nothing_saved).prepare()


def test_page_sets_follow_the_page():
    inputs = [dict(packet_idx=p, slot='BA'[p // 40], adc=p % 40) for p in range(80)]
    assert strips.page_sets(inputs, {5, 3, 41}) == [[3, 5, 41]]
    assert strips.page_sets(inputs, set(range(80))) == [list(range(40, 72)), list(range(72, 80)), list(range(32)), list(range(32, 40))]
    assert strips.page_sets(inputs, set()) == []


def test_strip_replies_match_runs_only(native):
    """Channel differences of noisy codes: fewer bytes than gzip level 4, the same strip."""
    client, _, _, _, _ = native
    m = table(client)
    r = get(client, m['chunks'][0]['url'], 'amp', headers={'Accept-Encoding': 'gzip'})
    assert r.status_code == 200 and r.headers['content-encoding'] == 'gzip'
    codes = np.random.default_rng(3).normal(100, 6, size=(4, 3072, 8)).astype(np.uint16)
    for body in (strips.lanes(strips.channel_residuals(codes, 16), 2), strips.channel_residuals(codes, 8).tobytes()):
        packed = strips.strip_gzip(body)
        assert gzip.decompress(packed) == body and packed == strips.strip_gzip(body)
        assert len(packed) < .97 * len(gzip.compress(body, compresslevel=4))


def test_coarse_log_codes_round_trip_within_half_a_step():
    """Format 3 steps on their own: missing, zero, signed and saturated values."""
    rng = np.random.default_rng(3)
    for encoding in ('amp', 'power', 'real', 'imag'):
        factor, signed, cross_step, auto_step = strips.LOG_CODES[3][encoding]
        for step in (cross_step, auto_step):
            x = rng.lognormal(8, 3, 5000) * (rng.choice([-1, 1], 5000) if signed else 1)
            x[:4] = [np.nan, np.inf, 0., -0.]
            codes = strips.log_codes(x, factor, signed, step)
            assert codes[:4].tolist() == [0, 0, 1, 1]
            meta = dict(db_factor=factor, signed=signed, steps=[step], origin_db=strips.CODE_ORIGIN_DB)
            got = code_values(meta, codes, 0)
            ok = np.isfinite(x) & (x != 0) & (np.abs(x) > 10 ** (strips.CODE_ORIGIN_DB / factor))
            assert np.sign(got[ok]).tolist() == np.sign(x[ok]).tolist()
            error_db = np.abs(factor * np.log10(got[ok] / x[ok]))
            assert error_db.max() <= step / 2 + 1e-9, (encoding, step)


def test_log_codes_reserve_missing_and_zero_and_saturate():
    values = np.array([np.nan, np.inf, 0., -0., 1e-30, 1e300, -3., 3.])
    codes = strips.log_codes(values, 20, True, .05)
    assert codes[:4].tolist() == [0, 0, 1, 1]
    assert codes[4] == 2 and codes[5] == 0x7FFF  # below the origin, beyond the top
    assert codes[6] == codes[7] | 0x8000
    assert strips.log_codes(np.array([-3.]), 20, False, .05)[0] == strips.log_codes(np.array([3.]), 20, False, .05)[0]
    # Unsigned: the floor code 2 holds the origin (0.01 counts) and everything below it;
    # magnitudes beyond the range saturate at 0xFFFF. float32's largest value is code 16215.
    unsigned = strips.log_codes(np.array([.01, .0099, 1e-30, .01 * 10**(.05/20), 1e300, np.finfo(np.float32).max]), 20, False, .05)
    assert unsigned.tolist() == [2, 2, 2, 3, 0xFFFF, 16215]


@pytest.mark.parametrize('target', [2, 18])
def test_phase_strips_are_the_tile_colour_bins(native, target):
    client, _, _, z, _ = native
    m = table(client)
    k = [p[0] for p in m['pairs']].index(target)
    n, _ = colour_table('twilight_shifted')
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        stored = z[rows, {2: 1, 18: 4}[target]]
        angles = phase(stored)
        angles = -angles if target > 8 else angles  # as science_array.antenna_tiles
        bins = colour_indices(angles.astype(np.float32), -np.pi, np.pi, False, n).T.astype(np.uint32)
        meta, values = fetch(client, dict(c, url=as_format(c['url'], 1)), 'phase')
        assert meta['bins'] == n and meta['code'] == 'bin16'
        np.testing.assert_array_equal(values[k], np.where(bins == n, strips.PHASE_MISSING, bins))
        meta, values = fetch(client, c, 'phase')
        assert meta['bins'] == n and meta['code'] == 'bin8'
        np.testing.assert_array_equal(values[k], np.where(bins == n, strips.PHASE_MISSING8, bins >> 1))
        # Drawn as bin 2*code + 1: at most one of the 510 bins from the tile; odd bins (zero phase) exact.
        drawn = 2 * values[k].astype(np.int64) + 1
        assert np.all(np.abs(drawn - bins)[bins != n] <= 1) and np.all((drawn == bins)[(bins % 2 == 1) & (bins != n)])
    _, first = fetch(client, m['chunks'][0], 'phase')
    if target == 2:
        assert first[k, 2, 3] == strips.PHASE_MISSING8  # exact zero: undefined phase


def test_power_strips_keep_signed_real_autocorrelations(native):
    client, _, _, z, _ = native
    m = table(client, mode='auto')
    assert m['pairs'] == [[2, 2], [8, 8], [18, 18]]
    rows = slice(0, m['chunks'][0]['count'])
    meta, values = fetch(client, dict(m['chunks'][0], url=as_format(m['chunks'][0]['url'], 1)), 'power')
    np.testing.assert_array_equal(values[1], z[rows, 3].real.T)
    assert values[1, 1, 2] == -7
    meta, codes = fetch(client, m['chunks'][0], 'power')
    assert meta['signed'] and code_values(meta, codes[1], 1)[1, 2] == pytest.approx(-7, rel=1e-3)
    r = get(client, table(client)['chunks'][0]['url'], 'power')
    assert r.status_code == 400


@pytest.mark.parametrize('source', ['sun', 'cyg-a', 'cas-a'])
def test_sun_strips_hold_values_fringe_stopped_per_chunk_and_validate(native, source):
    client, _, _, z, times = native
    raw, m = table(client), table(client, reference=source)
    assert m['reference'] == source and [c['url'].replace(f'reference={source}', 'reference=raw').split('&v=')[0] for c in m['chunks']] == \
        [c['url'].split('&v=')[0] for c in raw['chunks']]
    # The validator and source cover the Sun geometry: neither equals the raw reference's.
    assert all(a['v'] != b['v'] and a['source'] != b['source'] for a, b in zip(m['chunks'], raw['chunks']))
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        cube = np.asarray(sun_stopped(z, times, m['freq_mhz'], rows, source), dtype=np.complex64)  # as the cached cube
        whole = sun_stopped(z, times, m['freq_mhz'], slice(None), source)[rows]  # as the snapshot, complex128
        for k, target in enumerate((2, 8, 18)):
            v = np.conj(cube[:, k]) if target > 8 else cube[:, k]
            for encoding, quantity in (('amp', np.abs), ('real', np.real), ('imag', np.imag)):
                meta, values = fetch(client, dict(c, url=as_format(c['url'], 1)), encoding)
                assert meta['finite'] == np.isfinite(cube).sum(axis=2).T.tolist()
                np.testing.assert_array_equal(values[k], quantity(v).T.astype(np.float32))
                w = np.conj(whole[:, k]) if target > 8 else whole[:, k]
                np.testing.assert_allclose(values[k], quantity(w).T, rtol=1e-6, atol=1e-6)
    # A raw validator on a Sun address is refused.
    c = m['chunks'][2]
    assert get(client, c['url'].replace(f"v={c['v']}", f"v={raw['chunks'][2]['v']}"), 'amp').status_code == 409


def test_every_strip_counts_finite_cells_per_pair_and_row(native):
    """Zero is a value in every view, phase included, though its phase bin is missing."""
    client, _, _, z, _ = native
    m = table(client)
    c = m['chunks'][0]
    rows = slice(c['first'], c['first'] + c['count'])
    expected = np.isfinite(z[rows][:, [1, 3, 4]]).sum(axis=2).T.tolist()
    for encoding in ('amp', 'real', 'imag', 'phase'):
        for fmt in (1, 2, 3):
            meta, _ = fetch(client, dict(c, url=as_format(c['url'], fmt)), encoding)
            assert meta['finite'] == expected, (encoding, fmt)
    assert expected[0][3] == NCHAN  # z[3, 1, 2] == 0 counts
    later = [x for x in m['chunks'] if x['first'] <= 4 < x['first'] + x['count']][0]
    meta, _ = fetch(client, later, 'phase')
    assert meta['finite'][2][4 - later['first']] == NCHAN - 1  # z[4, 4, 5] is NaN


def test_chunk_sources_are_shared_by_antenna_sets_and_follow_stamps(native, store):
    client, playback, manifests, _, times = native
    three, one = table(client), table(client, inputs='2')
    assert [c['source'] for c in three['chunks']] == [c['source'] for c in one['chunks']]
    assert all(a['v'] != b['v'] for a, b in zip(three['chunks'], one['chunks']))
    assert len({c['source'] for c in three['chunks']}) == len(three['chunks'])
    assert table(client, mode='auto')['chunks'][0]['source'] != three['chunks'][0]['source']
    # A republished shard at the same stamps changes the source of its chunk only.
    row = store.query('SELECT id, meta FROM shards WHERE stream=? ORDER BY t0 DESC LIMIT 1', (STREAM_FULL,))[0]
    meta = json.loads(row['meta']); meta['flags'] = {'republished': True}
    store.execute('UPDATE shards SET meta=? WHERE id=?', (json.dumps(meta), row['id']))
    after = table(client)
    assert [c['source'] for c in after['chunks'][:-1]] == [c['source'] for c in three['chunks'][:-1]]
    assert after['chunks'][-1]['source'] != three['chunks'][-1]['source']


def test_antenna_group_strips_split_the_full_strip_pair_by_pair(native):
    """The page loads the panels on screen first as two antenna groups. Group
    strips hold exactly the full strip's pairs and codes; the reference
    autocorrelation (8, 8) is in one group only."""
    client = native[0]
    full, first, rest = table(client), table(client, inputs='8'), table(client, inputs='2,18')
    assert sorted(first['pairs'] + rest['pairs']) == sorted(full['pairs'])
    assert [p for p in first['pairs'] + rest['pairs'] if p == [8, 8]] == [[8, 8]]
    assert [c['source'] for c in first['chunks']] == [c['source'] for c in full['chunks']] == [c['source'] for c in rest['chunks']]
    for encoding in ('amp', 'phase'):
        for k in (0, len(full['chunks']) - 1):
            meta, cells = fetch(client, full['chunks'][k], encoding)
            for group in (first, rest):
                gmeta, gcells = fetch(client, group['chunks'][k], encoding)
                assert gmeta['times'] == meta['times']
                for j, pair in enumerate(gmeta['pairs']):
                    i = meta['pairs'].index(pair)
                    np.testing.assert_array_equal(gcells[j], cells[i])
                    assert gmeta['finite'][j] == meta['finite'][i]
                    if encoding == 'amp':
                        assert gmeta['steps'][j] == meta['steps'][i]


def test_strip_table_window_equals_the_snapshot_window(native, settings, store):
    """The page asks for the table ending at the snapshot's t1 with the snapshot's hours."""
    client, _, _, _, times = native
    for hours in (24, (times[-1] - times[30]) / 3600, (times[-1] - times[30]) / 3600 + 1e-9, 0.1):
        body = science_array.snapshot(settings, store, hours=hours, mode='cross', reference_input=8, images='none',
                                      resolution='full', statistic='latest')
        snap = json.loads(gzip.decompress(body) if body[:2] == b'\x1f\x8b' else body)
        m = table(client, hours=hours, end=snap['t1'])
        window = m['times'][m['first']:]
        assert (window[0], window[-1], len(window)) == (snap['t0'], snap['t1'], snap['samples']), hours


def test_tables_derive_once_for_concurrent_requests(native, monkeypatch):
    client, _, manifests, _, _ = native
    calls, gate, original = [], threading.Event(), strips.StripManifests.derive

    def slow(self, *a):
        calls.append(1)
        gate.wait(5)
        return original(self, *a)
    monkeypatch.setattr(strips.StripManifests, 'derive', slow)
    replies = []
    workers = [threading.Thread(target=lambda: replies.append(table(client, hours=12))) for _ in range(4)]
    for w in workers:
        w.start()
    while not calls:
        threading.Event().wait(.01)
    threading.Event().wait(.2)
    gate.set()
    for w in workers:
        w.join()
    assert len(calls) == 1 and len(replies) == 4 and all(r == replies[0] for r in replies)
    assert not manifests.flights


def companion(url):
    """Values of a tile's hover companion, as /api/science/array/hover sends them."""
    raw = gzip.decompress(hover_store.response(url.split('=')[-1]).body)
    size = int.from_bytes(raw[:4], 'little')
    meta = json.loads(raw[4:4+size])
    return np.frombuffer(raw[4+size:], '<f4').reshape(meta['shape'])


@pytest.mark.parametrize('mode,reference,views', [('cross', 'raw', ('amp', 'real', 'imag', 'phase')),
                                                  ('auto', 'raw', ('db', 'linear', 'real', 'imag', 'phase')),
                                                  ('cross', 'sun', ('amp', 'real', 'imag', 'phase')),
                                                  ('cross', 'cyg-a', ('amp', 'real', 'imag', 'phase')),
                                                  ('cross', 'cas-a', ('amp', 'real', 'imag', 'phase'))])
def test_hover_strips_equal_the_tile_hover_companion_bit_for_bit(native, mode, reference, views):
    """Same cells through science_array.antenna_tiles, the old page tile path. With
    the Sun reference the snapshot fringe-stops its whole window in complex128."""
    client, playback, _, z, times = native
    m = table(client, mode=mode, reference=reference)
    stored_index = STORED if mode == 'cross' else {2: 0, 8: 3, 18: 5}
    whole = sun_stopped(z, times, m['freq_mhz'], slice(None), reference) if reference != 'raw' else None
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        for k, (target, ref) in enumerate(m['pairs']):
            # The stored ascending pair, as the snapshot reads it.
            cube = whole[rows][:, [k]] if reference != 'raw' else z[rows][:, [stored_index[target]]]
            conjugate = mode == 'cross' and target > ref
            for view in views:
                images = {'db': 'power_db', 'linear': 'power_linear'}.get(view, view)
                tiles = antenna_tiles(cube, times[rows], 0, conjugate, mode, images, None)
                tile = tiles['power_images'][view] if view in ('db', 'linear') else tiles['images'][view]
                meta, values = fetch(client, c, 'hover', pair=k, view=view)
                assert meta['layout'] == 'time,channel' and meta['pair'] == k and meta['view'] == view
                assert meta['version'] == strips.HOVER_VERSION
                expected = companion(tile['hover_url'])
                assert values.tobytes() == expected.tobytes(), (target, view, c['first'])
    # The reply cache name and the ETag carry the hover version.
    r = get(client, m['chunks'][0]['url'], 'hover', pair=0, view=views[0])
    name = f'strip-hover{strips.HOVER_VERSION}-{views[0]}-0'
    assert name in r.headers['etag'] and any(key[1] == name for key in playback.encoded)


@pytest.mark.parametrize('change', [dict(encoding='png'), dict(encoding=''), dict(encoding='exact', pair='0'),
    dict(encoding='amp', pair='0'), dict(encoding='amp', view='amp'), dict(encoding='hover', pair='3', view='amp'),
    dict(encoding='hover', pair='0'), dict(encoding='hover', pair='0', view='db'), dict(encoding='hover', view='amp'),
    dict(encoding='power'), dict(format=None), dict(format='0'), dict(format='4'), dict(resolution='avg8'),
    dict(bucket=None), dict(v='0'*24)])
def test_strip_parameters_are_checked_before_reads(native, monkeypatch, change):
    client, *_ = native
    m = table(client)
    monkeypatch.setattr(movie.VisStore, 'series', lambda *a, **k: pytest.fail('Read arrays for an invalid strip'))
    params = dict(parse_qsl(urlsplit(m['chunks'][1]['url']).query)) | dict(encoding='amp') | change
    r = client.get('/api/science/array/strip', params={k: v for k, v in params.items() if v is not None})
    assert r.status_code in (400, 409), r.text
    assert r.status_code == 409 or 'v' not in change


@pytest.mark.parametrize('extra', [dict(hours=0), dict(hours=25), dict(mode='matrix'), dict(inputs='2,x')])
def test_table_parameters_are_checked(native, extra):
    client, *_ = native
    params = dict(inputs='2,8,18', mode='cross', reference_input=8) | extra
    assert client.get('/api/science/array/strips', params=params).status_code == 400


def test_strip_urls_survive_a_later_end_except_the_newest(native):
    client, _, _, _, times = native
    for k in range(36, len(times)):
        old = [c['url'] for c in table(client, end=float(times[k-1]))['chunks']]
        new = [c['url'] for c in table(client, end=float(times[k]))['chunks']]
        assert old[:-1] == new[:len(old)-1]
        assert len(set(new) - set(old)) == 1


def test_validator_gives_304_409_and_410(native, store):
    client, playback, _, _, times = native
    m = table(client)
    url = m['chunks'][-1]['url']
    first = get(client, url, 'amp')
    tag = first.headers['etag']
    assert first.headers['cache-control'] == IMMUTABLE
    assert get(client, url, 'amp', headers={'If-None-Match': tag}).status_code == 304
    playback.encoded.clear()
    playback.chunks.clear()
    row = store.query('SELECT id, meta FROM shards WHERE stream=? ORDER BY t0 DESC LIMIT 1', (STREAM_FULL,))[0]
    meta = json.loads(row['meta']); meta['flags'] = {'republished': True}
    store.execute('UPDATE shards SET meta=? WHERE id=?', (json.dumps(meta), row['id']))
    assert get(client, url, 'amp', headers={'If-None-Match': tag}).status_code == 409
    assert get(client, url, 'amp').status_code == 409
    oldest = m['chunks'][0]
    store.execute('DELETE FROM shards WHERE t0 <= ?', (times[oldest['count'] - 1],))
    assert get(client, oldest['url'], 'real').status_code == 410


def group_url(m, chunks, encoding='amp'):
    """Address of several strips of one table as one request, as the page builds it."""
    split = urlsplit(chunks[0]['url'])
    shared = [(k, v) for k, v in parse_qsl(split.query) if k not in ('bucket', 't0', 't1', 'v')]
    parts = [('part', ','.join(dict(parse_qsl(urlsplit(c['url']).query))[k] for k in ('bucket', 't0', 't1', 'v'))) for c in chunks]
    return f'{split.path}-group?' + urlencode([*shared, ('encoding', encoding), *parts])


def frames(body):
    """The gzip strips of a joined reply."""
    out = []
    while body:
        size = int.from_bytes(body[:4], 'little')
        out.append(body[4:4+size])
        body = body[4+size:]
    return out


@pytest.mark.parametrize('encoding', ['amp', 'phase'])
def test_a_joined_reply_holds_the_same_strips_in_the_order_asked(native, encoding):
    client = native[0]
    m = table(client)
    chunks = m['chunks'][::-1][:3]
    r = client.get(group_url(m, chunks, encoding))
    assert r.status_code == 200 and r.headers['cache-control'] == 'no-store'
    assert [gzip.decompress(f) for f in frames(r.content)] == [get(client, c['url'], encoding).content for c in chunks]


def test_a_joined_request_is_checked_before_reads(native, monkeypatch):
    client = native[0]
    m = table(client)
    url = group_url(m, m['chunks'][:1])
    monkeypatch.setattr(movie.PlaybackStore, '_read_cube', lambda *a: pytest.fail('read'))
    bare = url[:url.index('&part=')]
    part = url[url.index('&part='):]
    for bad in (bare, bare + '&part=1,2,3', bare + '&part=a,b,c,d', bare + part*(strips.GROUP_STRIPS+1),
                url.replace('encoding=amp', 'encoding=hover')):
        assert client.get(bad).status_code == 400, bad


def test_a_strip_that_fails_in_a_joined_reply_gives_its_status_first_or_ends_the_reply(native, store):
    client, playback, _, _, times = native
    m = table(client)
    oldest, newest = m['chunks'][0], m['chunks'][-1]
    store.execute('DELETE FROM shards WHERE t0 <= ?', (times[oldest['count'] - 1],))
    assert client.get(group_url(m, [oldest, newest])).status_code == 410
    r = client.get(group_url(m, [newest, oldest]))
    assert r.status_code == 200
    assert [gzip.decompress(f) for f in frames(r.content)] == [get(client, newest['url'], 'amp').content]


def test_strips_share_the_playback_reply_budget_and_one_read(native, monkeypatch):
    client, playback, _, _, _ = native
    m = table(client)
    reads, original = [], movie.PlaybackStore._read_cube
    gate = threading.Event()

    def counted(self, spec):
        reads.append(spec.key)
        gate.wait(5)
        return original(self, spec)
    monkeypatch.setattr(movie.PlaybackStore, '_read_cube', counted)
    url = m['chunks'][2]['url']
    replies = []
    workers = [threading.Thread(target=lambda: replies.append(get(client, url, 'amp').content))
               for _ in range(3)]
    for w in workers:
        w.start()
    gate.set()
    for w in workers:
        w.join()
    assert len(reads) == 1 and len(set(replies)) == 1
    names = [key[1] for key in playback.encoded]
    assert f'strip{strips.STRIP_FORMAT}-amp' in names
    assert 0 < playback.encoded_bytes <= playback.encoded_limit
    # Other quantities of the same strip reuse its cube.
    get(client, url, 'phase')
    assert len(reads) == 1


def test_browser_raster_rule_matches_time_raster(native):
    """The fixture's restart needs sub-integration columns; the table carries the stamps for them."""
    client, _, _, _, times = native
    m = table(client)
    rows, start, end = time_raster(np.asarray(m['times'][m['first']:]))
    assert len(rows) > len(times) and start == times[0] - DT_S/2 and end == times[-1] + DT_S/2


def test_table_reply_is_the_fastapi_json_encoded_once(native):
    """The table route sends the bytes FastAPI's JSONResponse would, gzipped when asked."""
    from fastapi.responses import JSONResponse
    client, _, manifests, _, _ = native
    params = dict(inputs='2,8,18', mode='cross', reference_input=8, hours=24)
    plain = client.get('/api/science/array/strips', params=params, headers={'Accept-Encoding': 'identity'})
    packed = client.get('/api/science/array/strips', params=params, headers={'Accept-Encoding': 'gzip'})
    assert 'content-encoding' not in plain.headers and packed.headers['content-encoding'] == 'gzip'
    assert plain.headers['vary'] == packed.headers['vary'] == 'Accept-Encoding'
    selection = dict(inputs=[2, 8, 18], mode='cross', reference_input=8, reference='raw', hours=24., end=None,
                     fmin=390.625, fmax=484.375)
    assert plain.content == packed.content == JSONResponse(strips.short_axis(manifests.manifest(**selection))).body
    # Encoded once while the table is held; dropped with it.
    assert manifests.reply(**selection) is manifests.reply(**selection)
    for k in range(strips.MANIFEST_ENTRIES):
        table(client, hours=round(.2 + k * 23.7 / strips.MANIFEST_ENTRIES, 6))
    assert set(manifests.encoded) <= set(manifests.entries) and len(manifests.entries) == strips.MANIFEST_ENTRIES


def test_snapshot_without_spectra_is_the_full_reply_less_spectra(native, settings, store):
    from fastapi import HTTPException

    def read(**extra):
        body = science_array.snapshot(settings, store, hours=24, mode='cross', reference_input=8, resolution='full',
                                      statistic='latest', **extra)
        return json.loads(gzip.decompress(body) if body[:2] == b'\x1f\x8b' else body)
    full, light = read(images='none'), read(images='none', spectra='none')
    assert full['panels'] and all(p['spectra'] for p in full['panels'])
    assert light == dict(full, panels=[dict(p, spectra={}) for p in full['panels']])
    assert read(images='none') == full  # the full body is still served beside the light one
    bare = read(images='none', spectra='none', matrix='none')
    assert light['matrix'] and bare == {k: v for k, v in light.items() if k != 'matrix'}
    for extra in (dict(images='amp', spectra='none'), dict(images='none', spectra='some'), dict(images='amp', spectra='amp'),
                  dict(images='amp', matrix='none'), dict(images='none', matrix='some')):
        with pytest.raises(HTTPException) as e:
            read(**extra)
        assert e.value.status_code == 400
    # The route passes the parameter through.
    app = FastAPI()
    router = APIRouter(prefix='/api/science')
    science_array.register_routes(router, settings, store)
    app.include_router(router)
    r = TestClient(app).get('/api/science/array', params=dict(hours=24, mode='cross', reference_input=8, resolution='full',
                                                                statistic='latest', images='none', spectra='none'))
    assert r.status_code == 200 and r.json() == light
    assert TestClient(app).get('/api/science/array', params=dict(images='amp', spectra='none')).status_code == 400


@pytest.mark.parametrize('mode', ['auto', 'cross'])
@pytest.mark.parametrize('statistic', ['latest', 'mean'])
def test_snapshot_of_one_quantity_holds_its_spectra_in_steps(native, settings, store, mode, statistic):
    from tests.test_spectrum_codes import decode

    def read(**extra):
        return json.loads(gzip.decompress(science_array.snapshot(
            settings, store, hours=24, mode=mode, reference_input=8, resolution='full', statistic=statistic, images='none', **extra)))
    full = read()
    for quantity in science_array.QUANTITIES:
        coded = read(spectra=quantity)
        scale = coded.pop('spectrum_codes')
        for old, new in zip(full['panels'], coded['panels']):
            assert list(new['spectra']) == [quantity]
            assert list(new['spectra'][quantity]) == (['latest', 'mean'] if statistic == 'mean' else ['latest'])
            for kind, text in new['spectra'][quantity].items():
                want, out = np.array(old['spectra'][quantity][kind], dtype=float), decode(text, scale)
                assert out.shape == (NCHAN,) and np.array_equal(np.isnan(out), np.isnan(want))
                close = np.isclose(out, want, rtol=0 if quantity == 'phase' else 1.2e-3, atol=9e-4 if quantity == 'phase' else 0)
                assert (close | np.isnan(want)).all()
        assert dict(coded, panels=[dict(p, spectra={}) for p in coded['panels']]) == science_array.without_spectra(full)


def test_table_requests_with_an_end_skip_the_playback_manifest_until_a_strip_is_refused(native, monkeypatch):
    client, playback, manifests, _, times = native
    calls, original = [], playback.manifest
    monkeypatch.setattr(playback, 'manifest', lambda **kw: calls.append(kw.get('end')) or original(**kw))
    end = float(times[-1])
    first = table(client, end=end)
    assert table(client, end=end) == first and len(calls) == 1
    table(client), table(client)
    assert calls[1:] == [None, None]  # no explicit end: the window moves, asked every time
    c = first['chunks'][1]
    assert get(client, c['url'].replace(f"v={c['v']}", 'v=' + '0'*24), 'amp').status_code == 409
    assert table(client, end=end) == first and calls[3:] == [end]  # a refused strip: asked again


def test_one_position_checks_its_shard_axes_once_for_every_antenna_set(native, monkeypatch):
    client, playback, _, _, _ = native
    calls, original = [], movie.row_axes
    monkeypatch.setattr(movie, 'row_axes', lambda *a: calls.append((a[3], a[4])) or original(*a))
    sets = [table(client, inputs=inputs) for inputs in ('2', '2,8', '2,8,18', '18')]
    position = [c for c in sets[0]['chunks'] if c['count'] > 1][1]
    t0, t1 = (float(dict(parse_qsl(urlsplit(position['url']).query))[k]) for k in ('t0', 't1'))
    for m in sets:
        c = next(c for c in m['chunks'] if c['url'].split('&inputs=')[0] == position['url'].split('&inputs=')[0])
        assert fetch(client, c, 'amp')[0]['shape'][0] == len(m['inputs'])
    assert calls.count((t0, t1)) == 1
