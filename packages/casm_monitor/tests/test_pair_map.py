"""The All pairs map: which samples a block holds, from which source, and with which processing."""
import dataclasses
import json
import runpy
from pathlib import Path

import numpy as np
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

pytest.importorskip("casm_io")
pytest.importorskip("casm_vis_analysis")

from casm_monitor import vis_ops
from casm_monitor.collectors.vis import (DT_S, INTEGRATION_BYTES, INTEGRATIONS_PER_FILE, N_BASELINES_FULL, NCHAN, STREAM_FULL,
                                         obs_start_unix, read_run)
from casm_monitor.web import night_mean, night_window, pair_map, science, visibility_playback as movie
from casm_monitor.web.movie_transport import IMMUTABLE

FREQ_TOP, WIDTH = 484.375, .030517578125
# Packet inputs and their correlator inputs, which differ above 63.
CORR = {2: 2, 8: 8, 70: 68}
INPUTS = sorted(CORR)
PAIRS = [(i, j) for k, i in enumerate(INPUTS) for j in INPUTS[k:]]
PAIRS_TEXT = '2:2.8.70;8:8.70;70:70'
CROSS = [k for k, (i, j) in enumerate(PAIRS) if i != j]
POSITIONS = {2: [0, 0, 0], 8: [0, -5, 0], 70: [12, -10, 0]}
OBS = ['2026-09-21-10:00:00', '2026-09-21-13:00:07']
# Integration numbers per observation: across two recorded files, one missing.
NUMBERS = [[n for n in range(20, 60) if n != 41], list(range(12))]
USED = 96  # channels with a signal; the others hold zeros in both sources


def rows_of(numbers=NUMBERS):
    return [(obs, n) for obs, ns in zip(OBS, numbers) for n in ns]


def time_of(obs, n):
    return obs_start_unix(obs) + n * DT_S


@pytest.fixture
def values():
    """complex64 [integration, pair, channel] of whole numbers, as the correlator writes them."""
    rng = np.random.default_rng(5)
    z = np.zeros((len(rows_of()), len(PAIRS), NCHAN), np.complex64)
    z[..., :USED] = rng.integers(-900, 900, (*z.shape[:2], USED)) + 1j * rng.integers(-900, 900, (*z.shape[:2], USED))
    z[:, CROSS, :USED] += 400 + 250j  # a static term
    autos = [k for k in range(len(PAIRS)) if k not in CROSS]
    z[:, autos] = np.abs(z[:, autos]).round() * 1000
    return z


@pytest.fixture
def saved(monkeypatch, tmp_path, settings, store, shard_writer, values):
    """Three inputs as shards, and as recorded files on request."""
    settings = dataclasses.replace(settings, vis_dir=tmp_path / 'recorded')
    settings.vis_dir.mkdir()
    inputs = [dict(packet_idx=i, antenna=i + 1, station=f'N{k}E1', position_enu_m=POSITIONS[i], snap=k, slot='A', adc=0)
              for k, i in enumerate(INPUTS)]
    monkeypatch.setattr(science, 'select_layout', lambda *a: dict(id='fixture', path='unused'))
    monkeypatch.setattr(science, 'geometry', lambda *a: (inputs, []))

    class Saved:
        z = values
        times = np.array([time_of(*row) for row in rows_of()])

        def shard(self, k, held=INPUTS, z=None, **meta):
            obs, n = rows_of()[k]
            keep = [PAIRS.index((i, j)) for a, i in enumerate(held) for j in held[a:]]
            t = time_of(obs, n)
            shard_writer.write(STREAM_FULL, (self.z if z is None else z)[k:k + 1][:, keep], t0=t, t1=t, meta=dict(dict(
                t=[t], inputs=held, corr_inputs=[CORR[i] for i in held], obs=obs, file_idx=n // INTEGRATIONS_PER_FILE,
                int_idx=n % INTEGRATIONS_PER_FILE, nchan=NCHAN, freq_top_mhz=FREQ_TOP, chan_bw_mhz=WIDTH, freq_order='descending'), **meta))

        def shards(self, z=None):
            for k in range(len(self.z)):
                self.shard(k, z=z)

        def record(self):
            """The same numbers in sparse correlator files, among 8,256 baselines."""
            for obs, numbers in zip(OBS, NUMBERS):
                for file in {n // INTEGRATIONS_PER_FILE for n in numbers}:
                    with open(settings.vis_dir / f'{obs}.dat.{file}', 'wb') as f:
                        f.truncate(INTEGRATIONS_PER_FILE * INTEGRATION_BYTES)
            for k, (obs, n) in enumerate(rows_of()):
                path = settings.vis_dir / f'{obs}.dat.{n // INTEGRATIONS_PER_FILE}'
                data = np.memmap(path, '<i4', 'r+', offset=n % INTEGRATIONS_PER_FILE * INTEGRATION_BYTES, shape=(NCHAN, N_BASELINES_FULL, 2))
                for p, (i, j) in enumerate(PAIRS):
                    b = pair_map.baseline_of(CORR[i], CORR[j], 128)
                    data[:USED, b, 0], data[:USED, b, 1] = self.z[k, p, :USED].real, self.z[k, p, :USED].imag

        def client(self):
            router = APIRouter(prefix='/api/science')
            self.maps = pair_map.register_routes(router, movie.register_routes(router, settings, store))
            app = FastAPI()
            app.include_router(router)
            return TestClient(app)

    out = Saved()
    out.settings = settings
    return out


def table(client, **query):
    r = client.get('/api/science/array/pair-map', params=dict(dict(hours=24), **query))
    assert r.status_code == 200, r.text
    return r.json()


def everything(step=1):
    return [f'{obs}~{ns[0]}~{ns[-1] + 1}~{step}' for obs, ns in zip(OBS, NUMBERS)]


def ask(client, status=200, **query):
    query = dict(dict(quantity='amp', pairs=PAIRS_TEXT, at=everything(), first=0, stop=USED, step=1, offset=85, format=2), **query)
    r = client.get('/api/science/array/pair-map/block', params=query)
    assert r.status_code == status, r.text
    return decode(r.content) if status == 200 else r.json()['detail']


def decode(body):
    """Header and codes [pair, channel, time], with the differences undone."""
    size = int.from_bytes(body[:4], 'little')
    meta, raw = json.loads(body[4:4 + size]), np.frombuffer(body[4 + size:], np.uint8)
    if meta['code'] == 'bin8':
        d = raw.reshape(meta['shape']).astype(np.int64)
        mask = meta['levels']
    else:
        high, low = raw.reshape(2, *meta['shape']).astype(np.int64)
        d = high << 8 | low
        d, mask = (d >> 1) ^ -(d & 1), 0xFFFF
    d[:, :, 0] = np.cumsum(d[:, :, 0], axis=1)
    return meta, np.cumsum(d, axis=2) & mask


def numbers(meta, codes):
    """Decoded values of log codes."""
    step = np.array([meta['steps'][int(i == j)] for i, j in PAIRS])[:, None, None]
    m = codes & 0x7FFF if meta['signed'] else codes
    v = 10 ** ((meta['origin_db'] + (m - 2) * step) / meta['db_factor'])
    v = np.where(meta['signed'] & (codes >= 0x8000), -v, v)
    return np.where(codes == 0, np.nan, np.where(m == 1, 0., v))


def assert_holds(meta, codes, expected):
    """Codes [pair, channel, time] are within half a step of ``expected`` [time, pair, channel]."""
    expected, got = np.moveaxis(expected, 0, -1), numbers(meta, codes)
    np.testing.assert_array_equal(np.isnan(got), np.isnan(expected))
    fine = np.isfinite(expected)
    np.testing.assert_array_equal(np.sign(got[fine]), np.sign(expected[fine]))
    seen = fine & (np.abs(expected) >= .02)  # the codes end at 40 dB below one count
    step = np.broadcast_to(np.array([meta['steps'][int(i == j)] for i, j in PAIRS])[:, None, None], got.shape)
    error = np.abs(20 * np.log10(np.abs(got[seen]) / np.abs(expected[seen])))
    assert (error <= step[seen] / 2 + 1e-6).all()


def test_the_table_lists_saved_integrations_by_observation(saved):
    saved.shards()
    t = table(saved.client())
    assert t['version'] == pair_map.FORMAT and t['inputs'] == INPUTS and t['channels'] == NCHAN and t['integration_s'] == DT_S
    assert [(s['obs'], s['n']) for s in t['segments']] == list(zip(OBS, NUMBERS))
    for s, obs in zip(t['segments'], OBS):
        assert s['start'] == pytest.approx(obs_start_unix(obs), abs=1e-3)
    assert t['freq_top_mhz'] == FREQ_TOP and abs(t['channel_width_mhz']) == WIDTH


def test_the_table_ends_and_starts_where_asked(saved):
    saved.shards()
    client, end = saved.client(), time_of(OBS[0], 50) + 1
    t = table(client, hours=.5, end=end)
    assert [(s['obs'], s['n']) for s in t['segments']] == [(OBS[0], [n for n in NUMBERS[0] if end - 1800 <= time_of(OBS[0], n) <= end])]
    assert client.get('/api/science/array/pair-map', params=dict(hours=.01)).status_code == 400
    assert client.get('/api/science/array/pair-map', params=dict(hours=1, end=1.)).status_code == 404


def test_the_table_names_inputs_that_every_integration_has(saved):
    for k in range(10):
        saved.shard(k, held=[2, 8] if k == 4 else INPUTS)
    client = saved.client()
    assert table(client)['inputs'] == [2, 8]
    assert '(' not in ask(client, 409, at=[f'{OBS[0]}~20~30~1'])


@pytest.mark.parametrize('quantity,part', [('amp', np.abs), ('real', np.real), ('imag', np.imag)])
@pytest.mark.parametrize('fmt', pair_map.FORMATS)
def test_a_block_holds_every_saved_sample(saved, quantity, part, fmt):
    saved.shards()
    meta, codes = ask(saved.client(), quantity=quantity, format=fmt)
    assert meta['channels'] == list(range(USED)) and meta['layout'] == 'pair,channel,time'
    assert meta['at'] == [[obs, ns] for obs, ns in zip(OBS, NUMBERS)]
    assert_holds(meta, codes, part(saved.z[..., :USED]).astype(float))


@pytest.mark.parametrize('fmt', pair_map.FORMATS)
def test_phase_bins_hold_the_angle(saved, fmt):
    saved.shards()
    meta, codes = ask(saved.client(), quantity='phase', format=fmt)
    levels = meta['levels']
    assert codes.max() < levels
    angle = np.moveaxis(np.angle(saved.z[..., :USED]), 0, -1)
    middle = ((codes + .5) / levels * 2 - 1) * np.pi
    off = np.abs((middle - angle + np.pi) % (2 * np.pi) - np.pi)
    assert off.max() <= np.pi / levels + 2 * np.pi / 510


def test_missing_samples_stay_missing(saved):
    z = saved.z.copy()
    z[3, 1, 7] = complex(np.nan, np.nan)
    z[5, 2, 9] = 0
    saved.shards(z)
    meta, codes = ask(saved.client())
    assert codes[1, 7, 3] == 0 and codes[2, 9, 5] == 1
    assert (codes == 0).sum() == 1


def test_recorded_files_and_shards_give_the_same_block(saved, monkeypatch):
    """Few channels of many pairs come from the recorded files, by correlator input."""
    saved.shards()
    reads = []
    read = pair_map.read_recorded
    monkeypatch.setattr(pair_map, 'read_recorded', lambda *a: reads.append(a) or read(*a))
    query = dict(quantity='real', first=64, stop=72, step=2, at=[f'{OBS[0]}~20~60~8', f'{OBS[1]}~0~12~8'])
    from_shards = ask(saved.client(), **query)
    assert not reads
    saved.record()
    from_files = ask(saved.client(), **query)
    assert len(reads) == 7
    assert from_files[0] == from_shards[0] and from_files[0]['channels'] == [65, 67, 69, 71]
    np.testing.assert_array_equal(from_files[1], from_shards[1])
    # And as the correlator reader reads them.
    run = read_run(saved.settings.vis_dir, OBS[0], 1, 4, 1, sorted(CORR.values()))
    _, codes = from_files
    whole = np.asarray(run['vis'])[0].reshape(NCHAN, -1) if np.asarray(run['vis']).shape[1] == NCHAN else np.asarray(run['vis'])[0].T
    assert_holds(from_files[0], codes[..., 2:3], whole[[65, 67, 69, 71]].T[None].real.astype(float))


def test_a_file_that_is_gone_or_short_is_read_from_the_shard(saved):
    saved.shards()
    saved.record()
    client = saved.client()
    query = dict(first=64, stop=68, at=[f'{OBS[0]}~40~41~1'])
    path = saved.settings.vis_dir / f'{OBS[0]}.dat.1'
    first = ask(client, **query)
    with open(path, 'r+b') as f:
        f.truncate(5 * INTEGRATION_BYTES)
    np.testing.assert_array_equal(ask(client, quantity='real', **query)[1] > 0, True)
    path.unlink()
    second = ask(saved.client(), **query)
    np.testing.assert_array_equal(first[1], second[1])


def test_finer_channel_steps_only_add_channels(saved):
    saved.shards()
    client, at = saved.client(), [f'{OBS[0]}~20~21~1']
    whole = ask(client, at=at)[1][..., 0]
    got = []
    for k in range(5, -1, -1):
        meta, codes = ask(client, at=at, step=2**k, **({'skip': 2**(k + 1)} if k < 5 else {}))
        assert all(c % 2**k == 85 % 2**k for c in meta['channels'])
        np.testing.assert_array_equal(codes[..., 0], whole[:, meta['channels']])
        got += meta['channels']
    assert sorted(got) == list(range(USED))


def test_a_step_of_integrations_counts_from_the_start_of_the_observation(saved):
    saved.shards()
    client = saved.client()
    meta, codes = ask(client, at=[f'{OBS[0]}~21~60~4'])
    # 41 was never saved: it is absent, not zero.
    assert meta['at'] == [[OBS[0], [n for n in range(21, 60, 4) if n != 41]]]
    whole = ask(client, at=[f'{OBS[0]}~20~60~1'])[1]
    np.testing.assert_array_equal(codes, whole[..., [NUMBERS[0].index(n) for n in meta['at'][0][1]]])


def test_fringe_stopping_matches_the_other_views(saved):
    saved.shards()
    meta, codes = ask(saved.client(), quantity='real', reference='sun')
    freq = FREQ_TOP - WIDTH * np.arange(USED)
    order = [(INPUTS.index(i), INPUTS.index(j)) for i, j in PAIRS]
    expected = vis_ops.fringe_stop_source('sun', saved.z[..., :USED].astype(np.complex128), freq,
                                          np.array([POSITIONS[i] for i in INPUTS], float), order, saved.times)
    got, want = numbers(meta, codes), np.moveaxis(expected.real, 0, -1)
    np.testing.assert_allclose(got, want, rtol=.02, atol=1.)


def test_an_input_without_a_position_has_no_fringe_stopped_cross_pairs(saved, monkeypatch):
    inputs = [dict(packet_idx=i, antenna=i + 1, station=f'N{k}E1', position_enu_m=None if i == 70 else POSITIONS[i], snap=k, slot='A', adc=0)
              for k, i in enumerate(INPUTS)]
    monkeypatch.setattr(science, 'geometry', lambda *a: (inputs, []))
    saved.shards()
    client, at = saved.client(), [f'{OBS[0]}~20~22~1']
    _, codes = ask(client, reference='sun', at=at)
    with_70 = [k for k in CROSS if 70 in PAIRS[k]]
    assert not codes[with_70].any()
    assert codes[[k for k in range(len(PAIRS)) if k not in with_70]].all()
    assert ask(client, at=at)[1].all()


def test_the_window_mean_is_one_spectrum(saved):
    z = saved.z.copy()
    z[3, 1, 7] = complex(np.nan, np.nan)
    z[:, 2, 9] = complex(np.nan, np.nan)
    saved.shards(z)
    client, used = saved.client(), z[..., :USED].astype(np.complex128)
    for quantity, mean in (('amp', np.nanmean(np.abs(used), axis=0)), ('real', np.nanmean(used.real, axis=0))):
        meta, codes = ask(client, quantity=quantity, statistic='mean')
        assert meta['integrations'] == len(z) and meta['shape'] == [len(PAIRS), USED, 1]
        assert_holds(meta, codes, mean[None])


def test_the_night_template_leaves_autocorrelations_alone(saved, monkeypatch):
    saved.shards()
    window = (float(saved.times[0]), float(saved.times[0]) + 3600)
    row = dict(short_night=False, dark_minutes=700, score_jy=400., minutes=60)
    ranges = {name: [-30., -20.] for name in ('sun', 'cyg-a', 'cas-a', 'tau-a', 'vir-a', 'galactic-centre')}
    monkeypatch.setattr(night_window, 'lookup', lambda morning: (*window, dict(row, **ranges)) if morning == night_window.morning_of(window[1]) else None)
    monkeypatch.setattr(night_window, 'explicit_altitudes', lambda w: ranges)
    client = saved.client()
    night = table(client, night='auto')['night']
    assert (night['start'], night['end']) == window
    for estimator in night_mean.ESTIMATORS:
        meta, codes = ask(client, quantity='real', night=f"{night['start']},{night['end']}", night_estimator=estimator)
        inside = (saved.times >= window[0]) & (saved.times <= window[1])
        z = saved.z[..., :USED].astype(np.complex128)
        template = night_mean.estimate(z[inside], night_mean.minimum(window), estimator)
        expected = z.copy()
        expected[:, CROSS] -= template[CROSS]
        np.testing.assert_allclose(numbers(meta, codes), np.moveaxis(expected.real, 0, -1), rtol=.02, atol=1.)


def test_a_block_is_bounded_and_names_what_is_wrong(saved, monkeypatch):
    saved.shards()
    client = saved.client()
    for wrong in (dict(quantity='power'), dict(format=9), dict(v=99), dict(reference='moon'), dict(statistic='median'),
                  dict(pairs='8:2'), dict(pairs='2:2.2'), dict(pairs='x'), dict(first=5, stop=5), dict(stop=NCHAN + 1),
                  dict(step=4, skip=6), dict(step=4, skip=4), dict(first=0, stop=1, step=64), dict(at=[f'{OBS[0]}~9~9~1']),
                  dict(at=['nonsense']), dict(at=['nonsense~0~1~1'])):
        assert ask(client, 400, **wrong), wrong
    assert ask(client, 409, pairs='2:3')
    assert ask(client, 410, at=[f'{OBS[0]}~41~42~1']) == pair_map.GONE
    monkeypatch.setattr(pair_map, 'MAX_CELLS', 100)
    assert 'too large' in ask(client, 400, quantity='imag')
    monkeypatch.undo()


def test_a_block_is_kept_by_the_browser_and_by_the_server(saved, monkeypatch):
    saved.shards()
    client = saved.client()
    url = '/api/science/array/pair-map/block'
    query = dict(quantity='amp', pairs=PAIRS_TEXT, at=everything(), stop=8)
    first = client.get(url, params=query)
    assert first.headers['cache-control'] == IMMUTABLE and first.headers['content-encoding'] == 'gzip'
    monkeypatch.setattr(saved.maps, 'block', lambda **k: pytest.fail('read again'))
    assert client.get(url, params=query).content == first.content
    plain = client.get(url, params=query, headers={'Accept-Encoding': 'identity'})
    assert 'content-encoding' not in plain.headers and plain.content == first.content
    again = client.get(url, params=query, headers={'If-None-Match': first.headers['etag']})
    assert again.status_code == 304 and not again.content


def test_shards_of_an_opened_table_are_not_listed_again(saved, monkeypatch):
    """Also across the integration that was never saved."""
    saved.shards()
    client = saved.client()
    table(client)
    monkeypatch.setattr(saved.maps, 'listed', lambda *a: pytest.fail('listed again'))
    ask(client)


def test_held_values_stay_within_their_bound():
    held = pair_map.Held(10, len)
    for k in range(5):
        held.get(k, lambda: b'1234')
    assert held.bytes == 8 and list(held.values) == [3, 4]
    with pytest.raises(ValueError):
        held.get('bad', lambda: int('x'))
    assert held.get('bad', lambda: b'1') == b'1'


def test_the_page_decodes_what_the_server_writes():
    """The blocks the browser tests decode are this server's (scripts/make_pair_map_fixtures.py)."""
    root = Path(pair_map.__file__).parents[2]
    made = runpy.run_path(str(root / 'scripts/make_pair_map_fixtures.py'))['fixtures']()
    # The last digit of numpy's magnitude and angle depends on the processor; the codes are exact.
    for name, values in made['values'].items():
        made['values'][name] = [v if v is None else pytest.approx(v, rel=1e-6) for v in values]
    assert json.loads((root / 'frontend/tests/pair-map-fixtures.json').read_text()) == made
