"""Delay model subtraction: the fit against casm_vis_analysis.delay, window choice, order, addresses and values."""
import hashlib
import json
import threading
from urllib.parse import parse_qsl, urlsplit

import numpy as np
import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

pytest.importorskip("casm_vis_analysis")

from casm_vis_analysis import delay as reference_delay
from casm_monitor import vis_ops
from casm_monitor.collectors.vis import DT_S, STREAM_FULL
from casm_monitor.web import (delay_model, night_mean, night_window, science, science_array, sky_events,
                              visibility_playback as movie, visibility_strips as strips)
from casm_monitor.web.visibility_cache import manifest_identity
from test_night_mean import POSITIONS, STORED, Shards, fake_lookup, layouts_by_time, rows_at, ulps
from test_visibility_strips import as_format, fetch, get

NCHAN = 16
FREQ = 484.25 - np.arange(NCHAN) * 1.953125  # Nyquist delay 256 ns
T0 = 1790000000.
TRANSIT = T0 + 3500.
FIT = (TRANSIT - 1800., TRANSIT + 1800.)  # stamps 13..38: 26 integrations, 21 needed
NIGHT = (T0, T0 + 3600.)
TAU_28, TAU_818, TAU_SECOND = 40., -70., 150.  # residual delays (ns) after fringe-stopping
BLANK = 9  # channel of (8, 18) with no finite sample in the fit window
PAIRS3 = [(0, 1), (1, 1), (1, 2)]  # stored (2, 8), (8, 8), (8, 18) by rank of (2, 8, 18)
POS = np.asarray([POSITIONS[i] for i in (2, 8, 18)], float)


def signals(times):
    """Fringe-stopped (2, 8): one residual delay; (8, 18): a second, weaker delay component too."""
    one = 1000 * np.exp(-1j * (2 * np.pi * TAU_28 * 1e-3 * FREQ + 0.4))
    two = 1000 * (np.exp(-1j * (2 * np.pi * TAU_818 * 1e-3 * FREQ - 1.1))
                  + 0.5 * np.exp(-1j * (2 * np.pi * TAU_SECOND * 1e-3 * FREQ + 2.0)))
    return np.broadcast_to(np.stack([one, two]), (len(times), 2, NCHAN))


def make_delayed(monkeypatch, settings, store, shard_writer, source='sun'):
    """Native shards for inputs 2, 8, 18 whose cross pairs, fringe-stopped toward
    ``source``, are point sources with residual delays (signals) plus noise."""
    inputs = [dict(packet_idx=i, antenna=i+1, station=s, position_enu_m=POSITIONS[i], snap=k, slot='A', adc=0)
              for k, (i, s) in enumerate([(2, 'N21E1'), (8, 'N11E1'), (18, 'N01E1')])]
    monkeypatch.setattr(science, 'select_layout', lambda *a: dict(id='fixture', path='unused'))
    monkeypatch.setattr(science, 'geometry', lambda *a: (inputs, []))
    from casm_monitor.web import vis
    monkeypatch.setattr(vis, 'input_positions', lambda path: {i: np.asarray(p, float) for i, p in POSITIONS.items()})
    monkeypatch.setattr(movie, 'beamforming_membership', lambda *a: dict(status='complete', inputs=[8, 18]))
    monkeypatch.setattr(science_array, 'beamforming_membership', lambda *a: dict(status='complete', inputs=[8, 18]))
    monkeypatch.setattr(night_mean, 'TEMPLATES', night_mean.TemplateCache())
    monkeypatch.setattr(delay_model, 'FITS', night_mean.TemplateCache(delay_model.FIT_BYTES, copy=delay_model.Fit.frozen))
    times = np.delete(T0 + np.arange(40) * DT_S, 6)
    rng = np.random.default_rng(17)
    noise = lambda *shape: rng.normal(size=shape) + 1j * rng.normal(size=shape)
    stopped = signals(times) + 5 * noise(len(times), 2, NCHAN)
    unit = vis_ops.fringe_stop_source(source, np.ones((len(times), 2, NCHAN), complex), FREQ, POS, [(0, 1), (1, 2)], times)
    z = np.zeros((len(times), 6, NCHAN), np.complex64)
    z[:, [1, 4]] = stopped / unit  # stored values: fringe-stopping gives the signals back
    z[:, 2] = 300 * noise(len(times), NCHAN)
    z[:, [0, 3, 5]] = 1e6 + np.abs(noise(len(times), 3, NCHAN))
    fit_rows = (times >= FIT[0]) & (times <= FIT[1])
    z[fit_rows, 4, BLANK] = complex(np.nan, np.nan)
    for k, t in enumerate(times):
        shard_writer.write(STREAM_FULL, z[k:k+1], t0=t, t1=t, meta=dict(t=[float(t)], inputs=[2, 8, 18], nchan=NCHAN,
                                                                      freq_top_mhz=484.25, chan_bw_mhz=1.953125))
    monkeypatch.setattr(night_window, 'lookup', fake_lookup({night_window.morning_of(NIGHT[1]): NIGHT}))
    asked = []

    def transits(name, t0, t1):
        asked.append(name)
        return [t for t in (TRANSIT,) if t0 <= t <= t1]
    monkeypatch.setattr(delay_model, 'transits', transits)
    monkeypatch.setattr(delay_model, 'sun_range', lambda w: [12.3, 30.1])
    science_array._PAIR_CACHE.clear()
    app = FastAPI()
    router = APIRouter(prefix='/api/science')
    playback = movie.register_routes(router, settings, store)
    strips.register_routes(router, playback)
    science_array.register_routes(router, settings, store)
    app.include_router(router)
    return TestClient(app), playback, z, times, asked


@pytest.fixture
def delayed(monkeypatch, settings, store, shard_writer):
    yield make_delayed(monkeypatch, settings, store, shard_writer)
    science_array._PAIR_CACHE.clear()


def table(client, inputs='2,8,18', **extra):
    r = client.get('/api/science/array/strips', params=dict(dict(inputs=inputs, mode='cross', reference_input=8,
                                                                 reference='sun'), **extra))
    assert r.status_code == 200, r.text
    return strips.full_axis(r.json())


def finite_mean(v):
    """Per-component sums of finite samples over their count (axis 0); NaN without any."""
    finite = np.isfinite(v)
    count = finite.sum(axis=0)
    with np.errstate(invalid='ignore', divide='ignore'):
        return np.where(finite, v.real, 0).sum(axis=0) / count + 1j * (np.where(finite, v.imag, 0).sum(axis=0) / count)


def reference_correction(mean, model):
    """Correction by casm_vis_analysis.delay itself, over FREQ."""
    ones = np.ones((1, NCHAN, 1), complex)
    if model == 'phasor':
        fitted = reference_delay.phasor_fit(mean[None, :, None], FREQ)
        out = reference_delay.phasor_apply(ones, FREQ, fitted)[0, :, 0]
        out[~np.isfinite(mean)] = complex(np.nan, np.nan)
        return out
    fitted = reference_delay.linear_fit(mean[None, :, None], FREQ, freq_mask=np.isfinite(mean))
    return reference_delay.linear_apply(ones, FREQ, dict(slope=fitted['slope'][0], intercept=fitted['intercept'][0]))[0, :, 0]


def independent(z, times, model, source='sun', night=None):
    """Stored (2, 8), (8, 8), (8, 18) in complex128 as the cube's arithmetic orders it, by plain NumPy and
    casm_vis_analysis.delay: night template subtracted (``night`` [6, channel]), fringe-stopped, delay model removed."""
    stored = z[:, [1, 3, 4]].astype(np.complex128)
    if night is not None:
        stored[:, [0, 2]] -= night[[1, 4]][None]
    stopped = vis_ops.fringe_stop_source(source, stored, FREQ, POS, PAIRS3, times)
    if model is None:
        return stopped
    mean = finite_mean(stopped[(times >= FIT[0]) & (times <= FIT[1])])
    out = stopped.copy()
    for k in (0, 2):
        out[:, k] *= reference_correction(mean[k], model)
    return out


def shown(values, target):
    """V(target, 8) of a stored-pair column [time, channel] as the strips hold it (complex64, reversed pairs conjugated)."""
    v = values.astype(np.complex64)
    return np.conj(v) if target > 8 else v


def column(target):
    return {2: 0, 8: 1, 18: 2}[target]


def strip_complex(client, chunk, k):
    """Format-1 strip values of pair ``k`` as complex [channel, time]."""
    url = as_format(chunk['url'], 1)
    _, re = fetch(client, dict(chunk, url=url), 'real')
    _, im = fetch(client, dict(chunk, url=url), 'imag')
    return re[k] + 1j * im[k].astype(np.float64)


# The fit: the port against casm_vis_analysis.delay.

def test_the_linear_fit_matches_linear_fit_to_rounding():
    rng = np.random.default_rng(5)
    casm = 484.375 - np.arange(3072) * 0.030517578125
    uneven = np.sort(rng.uniform(400, 480, 300))[::-1]  # no common grid: the direct sums
    for f, taus in ((casm, rng.uniform(-950, 950, 6)), (FREQ, [-200., -3.3, 0., 77.7, 250.]), (uneven, [-400., 13.1, 600.])):
        for tau in taus:
            v = np.exp(-1j * (2 * np.pi * tau * 1e-3 * f + rng.uniform(-3, 3))) + .3 * (rng.normal(size=len(f)) + 1j * rng.normal(size=len(f)))
            v[rng.random(len(f)) < .2] = complex(np.nan, np.nan)  # missing channels: left out of the search
            good = np.isfinite(v) & delay_model.fit_channels(f)
            expected = reference_delay.linear_fit(v[None, :, None], f, freq_mask=good)
            got = delay_model.linear_params(v, f)
            assert abs(got['slope'] - expected['slope'][0]) < 1e-9 and abs(got['intercept'] - expected['intercept'][0]) < 1e-9
            assert abs(got['delay_ns'] - expected['delay_ns'][0]) < 1e-7
            # The quality as linear_fit defines and thresholds it.
            assert abs(got['r_squared'] - expected['r_squared'][0]) < 1e-9
            assert got['peak_to_secondary_ratio'] == pytest.approx(expected['peak_to_secondary_ratio'][0], rel=1e-9)
            assert got['low_quality'] == bool(expected['low_quality'][0]) and got['channels'] == good.sum()
            np.testing.assert_allclose(delay_model.correction(v, f, 'linear'),
                                       reference_delay.linear_apply(np.ones((1, len(f), 1)), f, expected)[0, :, 0], rtol=0, atol=1e-9)
    assert delay_model.linear_params(np.full(NCHAN, complex(np.nan, np.nan)), FREQ) is None
    assert np.isnan(delay_model.correction(np.full(NCHAN, complex(np.nan, np.nan)), FREQ, 'linear')).all()


def test_the_phasor_is_phasor_fit_and_a_channel_without_samples_is_missing():
    rng = np.random.default_rng(6)
    z = rng.normal(size=(9, 2, NCHAN)) + 1j * rng.normal(size=(9, 2, NCHAN))
    z[:, 1, 4] = complex(np.nan, np.nan)
    z[2, 0, 7] = complex(np.nan, np.nan)
    mean = delay_model.time_mean(z)
    np.testing.assert_allclose(mean[0], finite_mean(z)[0], rtol=1e-14)
    for k in (0, 1):
        got = delay_model.correction(mean[k], FREQ, 'phasor')
        expected = reference_delay.phasor_apply(np.ones((1, NCHAN, 1)), FREQ, dict(phasor_phase=np.angle(mean[k])))[0, :, 0]
        ok = np.isfinite(mean[k])
        np.testing.assert_array_equal(got[ok], expected[ok])
        assert np.isnan(got[~ok]).all() and (~ok).sum() == (1 if k else 0)
    out = delay_model.apply(z, [(2, 8), (8, 18)], {(2, 8): delay_model.Fit(np.ones(NCHAN), {}),
                                                   (8, 18): delay_model.fit_pair(mean[1], FREQ, 'phasor')}, np.ones(NCHAN, bool))
    assert np.isnan(out[:, 1, 4]).all() and np.isfinite(out[:, 1, 3]).all()


def test_a_known_residual_delay_goes_flat_and_a_second_component_shows_only_under_linear():
    times = np.arange(20.)
    s = signals(times)
    mean = delay_model.time_mean(s)
    for model in delay_model.MODELS:
        flat = s[:, 0] * delay_model.correction(mean[0], FREQ, model)
        assert np.max(np.abs(np.angle(flat))) < 1e-9, model
    linear = s[:, 1] * delay_model.correction(mean[1], FREQ, 'linear')
    phasor = s[:, 1] * delay_model.correction(mean[1], FREQ, 'phasor')
    assert np.std(np.angle(linear[0])) > .2  # the second component stays visible
    assert np.max(np.abs(np.angle(delay_model.time_mean(phasor[:, None])[0]))) < 1e-12  # gone from the time-mean
    fitted = delay_model.linear_params(mean[0], FREQ)
    assert abs(fitted['delay_ns'] + TAU_28) < 1e-6  # phase(f) = slope f + intercept, slope = -2 pi tau
    assert fitted['r_squared'] > .99 and not fitted['low_quality'] and not fitted['at_edge']


def test_names_windows_and_digests_are_checked():
    assert delay_model.parse_model('linear') == 'linear' and delay_model.parse_model('phasor') == 'phasor'
    assert delay_model.requested('off') is None and delay_model.requested(None) is None
    assert delay_model.requested('linear') == 'linear'
    for bad in ('off', 'per_freq_phasor', '', None):
        with pytest.raises(HTTPException) as exc:
            delay_model.parse_model(bad)
        assert exc.value.status_code == 400
    assert delay_model.parse_window(night_mean.window_query(FIT)) == FIT
    for bad in ('1,2', f'{FIT[0]},{FIT[0] + 1800}', 'nan,nan', 'a,b'):
        with pytest.raises(HTTPException):
            delay_model.parse_window(bad)
    with pytest.raises(HTTPException):
        delay_model.parse_digest('xyz')


# Fit window choice.

def stamps(window):
    return list(np.arange(window[0], window[1] + 1e-6, DT_S))


def test_choose_takes_the_latest_complete_transit_with_enough_integrations(monkeypatch):
    day = 86164.1  # transits a sidereal day apart
    end = T0 + 3 * 86400
    found = [end - 7200 - k * day for k in range(3)]  # the latest window ended an hour before the end
    monkeypatch.setattr(delay_model, 'transits', lambda name, t0, t1: sorted(t for t in found + [end - 600] if t0 <= t <= t1))
    monkeypatch.setattr(delay_model, 'sun_range', lambda w: [-40., -20.])
    windows = [(round(t) - 1800., round(t) + 1800.) for t in found]
    rows = rows_at(sum((stamps(w) for w in windows), []))
    chosen = delay_model.choose(Shards(rows), STREAM_FULL, 'cyg-a', end, 0., 'linear', [2, 8, 18])
    assert chosen['window'] == windows[0] and chosen['model'] == 'linear'  # the transit 10 min ago has not ended
    public = chosen['public']
    assert public == dict(model='linear', source='cyg-a', transit=round(found[0]), start=windows[0][0], end=windows[0][1],
                          minutes=60, integrations=27, minimum=21, sun_elevation_deg=[-40., -20.], unrecorded=[],
                          search_ns=1000., excluded_mhz=[420., 430.])
    assert chosen['ids'] == [manifest_identity(r) for r in chosen['rows']] and chosen['digest'] == night_mean.digest(chosen['ids'])
    # Coverage under 80%: the transit before.
    gap = [t for t in stamps(windows[0]) if not windows[0][0] + 600 < t < windows[0][0] + 1800]
    rows = rows_at(gap + stamps(windows[1]))
    assert delay_model.choose(Shards(rows), STREAM_FULL, 'cyg-a', end, 0., 'phasor')['window'] == windows[1]
    # Older transits not retained: 422 with the reason, nothing older asked.
    with pytest.raises(HTTPException) as exc:
        delay_model.choose(Shards(rows_at(gap)), STREAM_FULL, 'cyg-a', end, windows[0][0] - 60, 'linear')
    assert exc.value.status_code == 422
    assert exc.value.detail == 'Delay model unavailable: no Cyg A transit in the retained data holds 80% of its integrations'
    # An antenna absent from the window is named (its baselines have no fit).
    chosen = delay_model.choose(Shards(rows_at(stamps(windows[0]), inputs=(2, 8))), STREAM_FULL, 'cyg-a', end, 0., 'linear', [2, 8, 18])
    assert chosen['public']['unrecorded'] == [18]


def test_transits_and_sun_elevation_come_from_the_ephemeris():
    # 2026-12-21: the Sun transits OVRO near 11:50 PT at about 29 deg; Cas A is circumpolar.
    t0 = 1797811200.  # 2026-12-21 00:00 UTC
    sun = delay_model.transits('sun', t0, t0 + 86400)
    assert len(sun) == 1 and abs(sun[0] - (t0 + 19.8 * 3600)) < 900
    low, high = delay_model.sun_range((sun[0] - 1800, sun[0] + 1800))
    assert 28 < high < 30.5 and high - low < 2
    assert len(delay_model.transits('cas-a', t0, t0 + 86400)) == 1
    assert delay_model.sun_range((sun[0] - 1800, sun[0] + 1800)) == [low, high]  # held
    assert len(delay_model._SUN) <= delay_model.SUN_MEMO


# Strip tables, strips and hover.

@pytest.mark.parametrize('model', delay_model.MODELS)
def test_strips_hold_fringe_stopped_values_with_the_delay_model_removed(delayed, model):
    client, playback, z, times, asked = delayed
    m = table(client, delay_model=model)
    public = m['delay']
    assert public['model'] == model and public['source'] == 'sun' and (public['start'], public['end']) == FIT
    assert public['integrations'] == 26 and public['minimum'] == 21 and public['sun_elevation_deg'] == [12.3, 30.1]
    expected = independent(z, times, model)
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        for target in (2, 8, 18):
            k = column(target)
            v = shown(expected[rows, k], target).T
            meta, re = fetch(client, dict(c, url=as_format(c['url'], 1)), 'real')
            _, im = fetch(client, dict(c, url=as_format(c['url'], 1)), 'imag')
            assert ulps(re[k], v.real) <= 1 and ulps(im[k], v.imag) <= 1, (target, c['first'])
            whole = expected[rows, k]
            whole = np.conj(whole) if target > 8 else whole
            for view, quantity in (('amp', np.abs), ('real', np.real), ('imag', np.imag), ('phase', np.angle)):
                _, hover = fetch(client, c, 'hover', pair=k, view=view)
                assert ulps(hover, quantity(whole)) <= 1, (target, view)


def test_a_point_source_goes_flat_and_a_second_delay_stays_under_linear(delayed):
    client, playback, z, times, _ = delayed
    w = (times >= FIT[0]) & (times <= FIT[1])
    values = {}
    for model in delay_model.MODELS:
        m = table(client, delay_model=model)
        values[model] = np.concatenate([np.stack([strip_complex(client, c, k) for k in (0, 2)], axis=0)
                                        for c in m['chunks']], axis=2)  # [pair, channel, time]
    for model, v in values.items():
        # (2, 8): one residual delay, flat to the noise (5 in 1000) at every integration.
        assert np.nanmax(np.abs(np.angle(v[0]))) < .03, model
    linear, phasor = values['linear'][1], values['phasor'][1]
    ok = np.arange(NCHAN) != BLANK
    assert np.std(np.angle(np.nanmean(linear[ok][:, w], axis=1))) > .2  # V(18, 8): the second component shows
    assert np.max(np.abs(np.angle(np.nanmean(phasor[ok][:, w], axis=1)))) < 1e-5  # gone in the fit-window mean
    raw = table(client)
    before = np.concatenate([strip_complex(client, c, 0) for c in raw['chunks']], axis=1)
    assert np.std(np.angle(np.nanmean(before[:, w], axis=1))) > 1  # fringe-stopped only: the 40 ns slope


def test_a_channel_without_fit_samples_is_missing_under_the_phasor_only(delayed):
    client, _, z, times, _ = delayed
    w = (times >= FIT[0]) & (times <= FIT[1])
    for model in delay_model.MODELS:
        m = table(client, delay_model=model)
        v = np.concatenate([strip_complex(client, c, 2) for c in m['chunks']], axis=1)  # V(18, 8) [channel, time]
        assert np.isnan(v[BLANK, w]).all()  # no input there
        if model == 'phasor':
            assert np.isnan(v[BLANK]).all()  # never left unchanged
        else:
            assert np.isfinite(v[BLANK, ~w]).all()  # the linear model covers every channel
        assert np.isfinite(v[BLANK + 1]).all()


def test_the_order_is_night_template_then_fringe_stop_then_delay_model(delayed):
    client, _, z, times, _ = delayed
    m = table(client, delay_model='linear', night='auto')
    assert (m['night']['start'], m['night']['end']) == NIGHT and m['delay']['start'] == FIT[0]
    inside = z[(times >= NIGHT[0]) & (times <= NIGHT[1])].astype(np.complex128)
    night = finite_mean(inside)
    night[np.isfinite(inside).sum(axis=0) < night_mean.minimum(NIGHT)] = complex(np.nan, np.nan)
    expected = independent(z, times, 'linear', night=night)
    wrong = independent(z, times, 'linear')  # the fit without the night template
    c = m['chunks'][-1]
    rows = slice(c['first'], c['first'] + c['count'])
    for target in (2, 18):
        k = column(target)
        meta, re = fetch(client, dict(c, url=as_format(c['url'], 1)), 'real')
        assert ulps(re[k], shown(expected[rows, k], target).real.T) <= 1
        assert np.nanmax(np.abs(re[k] - shown(wrong[rows, k], target).real.T)) > 1
        _, hover = fetch(client, c, 'hover', pair=k, view='imag')
        whole = expected[rows, k]
        assert ulps(hover, (np.conj(whole) if target > 8 else whole).imag) <= 1


def test_autocorrelations_are_unchanged_and_requests_are_checked(delayed):
    client, *_ = delayed
    plain, sub = table(client), table(client, delay_model='phasor')
    k = column(8)
    for a, b in zip(plain['chunks'], sub['chunks']):
        for encoding in ('amp', 'real', 'phase'):
            np.testing.assert_array_equal(fetch(client, a, encoding)[1][k], fetch(client, b, encoding)[1][k])
    for extra in (dict(reference='raw'), dict(mode='auto'), dict(delay_model='flat')):
        r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', reference_input=8, reference='sun',
                                                                 delay_model='linear') | extra)
        assert r.status_code == 400, extra
    q = dict(parse_qsl(urlsplit(sub['chunks'][0]['url']).query))
    for change in (dict(reference='raw'), dict(resolution='avg8'), dict(delay_model='flat'), {'delay_digest': None},
                   dict(delay_window='1,2'), dict(mode='auto')):
        params = {key: v for key, v in (q | dict(encoding='amp') | change).items() if v is not None}
        assert client.get('/api/science/array/strip', params=params).status_code == 400, change


def test_the_fit_identity_is_in_every_address_and_key(delayed):
    client, playback, z, times, asked = delayed
    plain, linear, phasor = table(client), table(client, delay_model='linear'), table(client, delay_model='phasor')
    assert 'delay' not in plain and linear['id'] != plain['id'] != phasor['id'] != linear['id']
    window = night_mean.window_query(FIT)
    digest = dict(parse_qsl(urlsplit(linear['chunks'][0]['url']).query))['delay_digest']
    rows = movie.VisStore(playback.settings, playback.reader).shards.list(STREAM_FULL, t0=FIT[0], t1=FIT[1])
    assert digest == night_mean.digest([manifest_identity(r) for r in rows])
    for a, b, c in zip(plain['chunks'], linear['chunks'], phasor['chunks']):
        assert len({a['v'], b['v'], c['v']}) == 3 and len({a['source'], b['source'], c['source']}) == 3
        assert b['url'] == a['url'].replace(f"&v={a['v']}", f"&delay_model=linear&delay_window={window}&delay_digest={digest}&v={b['v']}")
        assert c['url'] == b['url'].replace('delay_model=linear', 'delay_model=phasor').replace(f"&v={b['v']}", f"&v={c['v']}")
        tags = {get(client, x['url'], 'real').headers['etag'] for x in (a, b, c)}
        assert len(tags) == 3
        # Swapping the model name in an address is refused, never served.
        assert get(client, b['url'].replace('delay_model=linear', 'delay_model=phasor'), 'real').status_code == 409
    # The night identity enters too: other addresses and other fit keys.
    night = table(client, delay_model='linear', night='auto')
    assert all(x['v'] != y['v'] for x, y in zip(linear['chunks'], night['chunks']))
    assert get(client, night['chunks'][0]['url'], 'real').status_code == 200
    keys = {key[:-1] for key in delay_model.FITS.entries}
    assert {key[2] for key in keys} == {'linear', 'phasor'} and {key[7] is None for key in keys} == {True, False}
    assert all(key[3] == FIT and key[5] == 'sun' for key in keys)


def test_a_changed_fit_window_shard_changes_every_delay_address(delayed, store):
    client, _, z, times, _ = delayed
    hours = 0.2  # display strips: the last integrations; the changed shard is earlier in the fit window
    plain, sub = table(client, hours=hours), table(client, hours=hours, delay_model='linear')
    row = store.query('SELECT id, meta FROM shards WHERE stream=? ORDER BY t0 LIMIT 1 OFFSET 13', (STREAM_FULL,))[0]
    assert FIT[0] <= json.loads(row['meta'])['t'][0] < float(dict(parse_qsl(urlsplit(plain['chunks'][0]['url']).query))['t0'])
    meta = json.loads(row['meta']); meta['flags'] = {'republished': True}
    store.execute('UPDATE shards SET meta=? WHERE id=?', (json.dumps(meta), row['id']))
    plain2, sub2 = table(client, hours=hours), table(client, hours=hours, delay_model='linear')
    assert [(c['v'], c['source']) for c in plain2['chunks']] == [(c['v'], c['source']) for c in plain['chunks']]
    assert all(a['v'] != b['v'] and a['source'] != b['source'] for a, b in zip(sub['chunks'], sub2['chunks']))
    assert get(client, sub['chunks'][0]['url'], 'amp').status_code == 409


def test_option_off_addresses_keep_the_base_formulas(delayed):
    """Without delay_model the validator and source hash the same parts as before the option existed."""
    client, playback, z, times, _ = delayed
    m = table(client)
    rows = movie.VisStore(playback.settings, playback.reader).shards.list(STREAM_FULL, t0=times[0], t1=times[-1])
    for c in m['chunks']:
        q = dict(parse_qsl(urlsplit(c['url']).query))
        assert 'delay_model' not in q
        spec = movie.parse_chunk(bucket=int(q['bucket']), t0=float(q['t0']), t1=float(q['t1']), inputs=q['inputs'],
                                 mode=q['mode'], reference_input=int(q['reference_input']), reference=q['reference'],
                                 resolution=q['resolution'], fmin=float(q['fmin']), fmax=float(q['fmax']), v=q['v'])
        assert spec.delay is None and len(spec.params) == 10
        ids = [manifest_identity(r) for r in movie.overlapping(rows, spec.t0, spec.t1)]
        positions = [[i, *map(float, POSITIONS[i])] for i in (2, 8, 18)]
        base = hashlib.sha256(json.dumps([movie.FORMAT, spec.params, positions, ids], separators=(',', ':')).encode())
        assert c['v'] == base.hexdigest()[:24]


def test_no_qualifying_transit_is_a_plain_422(delayed, monkeypatch):
    client, *_ = delayed
    monkeypatch.setattr(delay_model, 'transits', lambda name, t0, t1: [])
    for path, params in (('strips', dict(inputs='2,8,18', reference_input=8)),
                         ('pairs', dict(pairs='18:8', t0=T0 + 20 * DT_S, t1=T0 + 30 * DT_S, resolution='full', quantity='phase'))):
        r = client.get(f'/api/science/array/{path}', params=params | dict(reference='cas-a', delay_model='linear'))
        assert r.status_code == 422
        assert r.json()['detail'] == 'Delay model unavailable: no Cas A transit in the retained data holds 80% of its integrations'


def test_a_layout_change_after_the_fit_window_refuses_per_chunk(delayed, monkeypatch):
    client, _, z, times, _ = delayed
    m = table(client, delay_model='linear')
    monkeypatch.setattr(science, 'select_layout', layouts_by_time(FIT[0] + 60))
    late = [c for c in m['chunks'] if float(dict(parse_qsl(urlsplit(c['url']).query))['t0']) >= FIT[0] + 60]
    early = [c for c in m['chunks'] if float(dict(parse_qsl(urlsplit(c['url']).query))['t0']) < FIT[0] + 60]
    assert late and early
    for c in late:  # the fit window is in the old layout
        r = get(client, c['url'], 'amp')
        assert r.status_code == 422 and r.json()['detail'] == f'{delay_model.UNAVAILABLE}: {delay_model.LAYOUT_CHANGED}'
        k = column(2)
        assert get(client, c['url'], 'hover', pair=k, view='phase').status_code == 422
    for c in early:
        assert get(client, c['url'], 'amp').status_code == 200
    for c in table(client)['chunks']:  # without the delay model nothing changes
        assert get(client, c['url'], 'amp').status_code == 200


def test_the_pair_route_applies_the_same_fit(delayed):
    client, _, z, times, _ = delayed
    rows = slice(26, 39)  # the snapshot ends after the fit window, as the strip table's end
    params = dict(pairs='18:8,2:8', t0=times[26], t1=times[38], resolution='full', reference='sun')
    for model in delay_model.MODELS:
        expected = independent(z, times, model)
        r = client.get('/api/science/array/pairs', params=params | dict(quantity='phase', delay_model=model))
        assert r.status_code == 200, r.text
        result = r.json()
        assert result['delay'] == table(client, delay_model=model)['delay']
        for k, target in enumerate((18, 2)):
            v = shown(expected[rows, column(target)], target)
            tile = science_array.image_tile(science_array.preview_value(v[:, None], None, 'phase')[:, 0], times[rows], 'phase')
            assert result['panels'][k]['tile'] == tile, (model, target)
    plain = client.get('/api/science/array/pairs', params=params | dict(quantity='phase')).json()
    assert 'delay' not in plain
    assert client.get('/api/science/array/pairs', params=params | dict(delay_model='linear', reference='raw')).status_code == 400
    assert client.get('/api/science/array/pairs', params=params | dict(delay_model='linear', resolution='avg8')).status_code == 400


def test_fits_are_computed_once_per_key_and_held_as_copies(delayed, monkeypatch):
    client, playback, *_ = delayed
    calls, gate = [], threading.Event()
    original = delay_model.fit

    def slow(*a, **k):
        calls.append(a[3])
        gate.wait(5)
        return original(*a, **k)
    m = table(client, delay_model='linear')  # the table computes its pairs' fits
    assert len(delay_model.FITS.entries) == 2
    monkeypatch.setattr(delay_model, 'FITS', night_mean.TemplateCache(delay_model.FIT_BYTES, copy=delay_model.Fit.frozen))
    monkeypatch.setattr(delay_model, 'fit', slow)
    results = []
    threads = [threading.Thread(target=lambda: results.append(get(client, m['chunks'][0]['url'], 'real').status_code))
               for _ in range(3)]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join()
    assert results == [200, 200, 200] and len(calls) == 1
    held = list(delay_model.FITS.entries.values())
    assert held and all(not v.correction.flags.writeable and v.correction.base is None for v in held)
    with pytest.raises(TypeError):
        held[0].quality['missing'] = True  # read-only


# Fit quality, the fit channels and the minimum rule.

CASM = 484.375 - np.arange(3072) * 0.030517578125


def test_noise_only_means_are_flagged_low_quality():
    rng = np.random.default_rng(8)
    for _ in range(5):
        v = rng.normal(size=3072) + 1j * rng.normal(size=3072)
        got = delay_model.linear_params(v, CASM)
        expected = reference_delay.linear_fit(v[None, :, None], CASM, freq_mask=delay_model.fit_channels(CASM))
        assert got['low_quality'] and bool(expected['low_quality'][0])
        assert got['r_squared'] < .01 and abs(got['r_squared'] - expected['r_squared'][0]) < 1e-9


def test_a_delay_outside_the_search_range_is_low_quality_and_at_the_edge_on_a_whole_band():
    whole = np.ones(3072, bool)
    for tau in (1500., -2400.):
        v = np.exp(1j * 2 * np.pi * tau * 1e-3 * CASM)
        assert delay_model.linear_params(v, CASM)['low_quality']  # the 420-430 MHz gap scatters the peak
        got = delay_model.linear_params(v, CASM, whole)
        expected = reference_delay.linear_fit(v[None, :, None], CASM)
        assert got['at_edge'] and abs(got['delay_ns']) > delay_model.TAU_MAX_NS - 20 and got['low_quality']
        assert np.sign(got['delay_ns']) == np.sign(tau) and bool(expected['low_quality'][0])
    inside = delay_model.linear_params(np.exp(1j * 2 * np.pi * 900e-3 * CASM), CASM)
    assert not inside['at_edge'] and not inside['low_quality'] and abs(inside['delay_ns'] - 900) < .01


def test_a_zero_or_missing_mean_has_no_fit_and_its_cells_are_missing():
    for mean in (np.zeros(NCHAN, complex), np.full(NCHAN, complex(np.nan, np.nan))):
        for model in delay_model.MODELS:
            item = delay_model.fit_pair(mean, FREQ, model)
            assert np.isnan(item.correction).all() and item.quality['missing'] and item.quality['channels'] == 0, model
    assert delay_model.linear_params(np.zeros(NCHAN, complex), FREQ) is None  # never the -1000 ns grid edge
    rows = delay_model.baselines({(2, 8): delay_model.fit_pair(np.zeros(NCHAN, complex), FREQ, 'linear')})
    assert rows == [dict(pair=[2, 8], channels=0, missing=True)]


def test_the_linear_fit_leaves_out_420_to_430_mhz_and_corrects_every_channel():
    rng = np.random.default_rng(9)
    v = np.exp(1j * 2 * np.pi * 120e-3 * CASM)
    band = ~delay_model.fit_channels(CASM)
    assert CASM[band].min() >= 420 and CASM[band].max() <= 430 and band.sum() in (327, 328)
    v[band] = 50 * np.exp(1j * rng.uniform(-np.pi, np.pi, band.sum()))  # strong junk in the bad band
    got = delay_model.linear_params(v, CASM)
    assert abs(got['delay_ns'] - 120) < .01 and got['channels'] == 3072 - band.sum() and got['r_squared'] > .999
    whole = delay_model.linear_params(v, CASM, np.ones(3072, bool))  # the junk would dominate
    assert whole['r_squared'] < .5
    item = delay_model.fit_pair(v, CASM, 'linear')
    assert np.isfinite(item.correction).all()
    flat = v * item.correction
    assert np.max(np.abs(np.angle(flat[~band]))) < 1e-3
    # The phasor fits each channel on its own: the band included.
    assert np.isfinite(delay_model.fit_pair(v, CASM, 'phasor').correction).all()


def test_a_channel_under_the_minimum_samples_has_no_mean():
    rng = np.random.default_rng(10)
    z = rng.normal(size=(26, 1, NCHAN)) + 1j * rng.normal(size=(26, 1, NCHAN))
    z[:6, 0, 3] = complex(np.nan, np.nan)  # 20 of 26 finite
    z[:5, 0, 4] = complex(np.nan, np.nan)  # 21 of 26
    need = night_mean.minimum(FIT)
    assert need == 21
    mean = delay_model.time_mean(z, need)[0]
    assert np.isnan(mean[3]) and np.isfinite(np.delete(mean, 3)).all()
    fits = delay_model.fit(z, np.arange(26.), FREQ, [(2, 8)], 'phasor', 'sun', POSITIONS, minimum=need)
    assert np.isnan(fits[(2, 8)].correction[3]) and np.isfinite(np.delete(fits[(2, 8)].correction, 3)).all()


def test_the_table_reports_each_baseline_fit(delayed):
    client, playback, z, times, _ = delayed
    stopped = independent(z, times, None)
    mean = finite_mean(stopped[(times >= FIT[0]) & (times <= FIT[1])])
    m = table(client, delay_model='linear')
    rows = {tuple(b['pair']): b for b in m['delay']['baselines']}
    assert set(rows) == {(2, 8), (8, 18)}
    for pair, k in (((2, 8), 0), ((8, 18), 2)):
        want = delay_model.linear_params(mean[k], FREQ)
        got = rows[pair]
        assert got['delay_ns'] == round(want['delay_ns'], 2) and got['r_squared'] == round(want['r_squared'], 4)
        assert got['low_quality'] == want['low_quality'] and got['at_edge'] == want['at_edge'] and not got['missing']
    assert abs(rows[(2, 8)]['delay_ns'] + TAU_28) < .5 and not rows[(2, 8)]['low_quality']
    assert m['delay']['search_ns'] == 1000. and m['delay']['excluded_mhz'] == [420., 430.]
    phasor = table(client, delay_model='phasor')['delay']
    assert 'search_ns' not in phasor
    assert ({tuple(b['pair']): (b['channels'], b['missing']) for b in phasor['baselines']}
            == {(2, 8): (NCHAN, False), (8, 18): (NCHAN - 1, False)})


def test_off_is_the_same_as_absent_on_every_route(delayed, monkeypatch):
    client, *_ = delayed
    monkeypatch.setattr(science, 'input_positions', lambda path: {i: np.asarray(p, float) for i, p in POSITIONS.items()})
    base = dict(inputs='2,8,18', mode='cross', reference_input=8, reference='sun')
    a = client.get('/api/science/array/strips', params=base)
    b = client.get('/api/science/array/strips', params=base | dict(delay_model='off'))
    assert a.status_code == b.status_code == 200 and a.content == b.content
    auto = client.get('/api/science/array/strips', params=base | dict(mode='auto', delay_model='off'))
    assert auto.status_code == 200 and 'delay' not in auto.json()
    for c in a.json()['chunks']:
        x, y = get(client, c['url'], 'real'), get(client, c['url'] + '&delay_model=off', 'real')
        assert x.status_code == y.status_code == 200 and x.content == y.content and x.headers['etag'] == y.headers['etag']
    _, _, _, times, _ = delayed
    pairs = dict(pairs='18:8,2:8', t0=times[26], t1=times[38], resolution='full', reference='sun', quantity='phase')
    x = client.get('/api/science/array/pairs', params=pairs)
    y = client.get('/api/science/array/pairs', params=pairs | dict(delay_model='off'))
    assert x.status_code == y.status_code == 200 and x.content == y.content
    assert len(science_array._PAIR_CACHE) == 1  # one cache key


def test_the_pair_route_checks_reference_and_end_before_choosing_a_fit(delayed, monkeypatch):
    client, *_ = delayed
    monkeypatch.setattr(science_array, 'delay_fit_choice', lambda *a: pytest.fail('chose a fit'))
    times = delayed[3]
    pairs = dict(pairs='18:8', t0=times[26], t1=times[38], resolution='full', quantity='phase', delay_model='linear')
    for change in (dict(reference='moon'), dict(reference='sun', t1='nan'), dict(reference='sun', t1='inf')):
        r = client.get('/api/science/array/pairs', params=pairs | change)
        assert r.status_code == 400, (change, r.text)


def test_the_view_antennas_name_the_unrecorded_ones_and_enter_the_keys(delayed):
    client, *_ = delayed
    plain = table(client, delay_model='linear')
    wider = table(client, delay_model='linear', delay_inputs='2,8,18,30')
    assert plain['delay']['unrecorded'] == [] and wider['delay']['unrecorded'] == [30]
    for bad in (dict(delay_inputs='2,8'), dict(delay_model='off', delay_inputs='2,8,18')):
        r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', mode='cross', reference_input=8,
                                                                 reference='sun', delay_model='linear') | bad)
        assert r.status_code == 400, bad
    times = delayed[3]
    pairs = dict(pairs='18:8,2:8', t0=times[26], t1=times[38], resolution='full', reference='sun',
                 quantity='phase', delay_model='linear')
    one = client.get('/api/science/array/pairs', params=pairs).json()
    two = client.get('/api/science/array/pairs', params=pairs | dict(delay_inputs='2,8,18,30')).json()
    assert one['delay']['unrecorded'] == [] and two['delay']['unrecorded'] == [30]
    assert two['delay']['baselines'] == one['delay']['baselines'] == plain['delay']['baselines']
    assert client.get('/api/science/array/pairs', params=pairs | dict(delay_inputs='2,8')).status_code == 400


def test_the_sun_elevation_of_a_window_is_computed_once(monkeypatch):
    calls, waiting, gate, change = [], [0], threading.Event(), threading.Condition()

    def slow(name, times):
        with change:
            calls.append(name)
            change.notify_all()
        gate.wait(5)
        return np.linspace(10., 20., len(times))

    class Counted(delay_model.Future):
        def result(self, timeout=None):
            with change:
                waiting[0] += 1
                change.notify_all()
            return super().result(timeout)
    monkeypatch.setattr(sky_events, '_elevations', slow)
    monkeypatch.setattr(delay_model, 'Future', Counted)
    monkeypatch.setattr(delay_model, '_SUN', type(delay_model._SUN)())
    window = (T0 + 123., T0 + 3723.)
    results = []
    threads = [threading.Thread(target=lambda: results.append(delay_model.sun_range(window))) for _ in range(3)]
    for t in threads:
        t.start()
    with change:  # one computing, two waiting for it, before the computation may end
        assert change.wait_for(lambda: len(calls) == 1 and waiting[0] == 2, timeout=5)
    gate.set()
    for t in threads:
        t.join()
    assert results == [[10., 20.]] * 3 and calls == ['sun'] and not delay_model._SUN_FLIGHTS


def dated_layouts(boundary):
    """Two dated layouts split at ``boundary`` (Unix s), as select_layout chooses
    them: a span across it is refused."""
    from datetime import datetime, timezone

    def select(t0, t1, *a):
        if t0 < boundary <= t1:
            raise HTTPException(400, 'Split this selection at the dated layout boundary')
        new = t0 >= boundary
        return dict(id='new' if new else 'old', path='new' if new else 'old',
                    date=datetime.fromtimestamp(boundary if new else 0., timezone.utc).isoformat())
    return select


EARLY = T0 - 3 * 86400. + 1800.  # a transit before the table's 24 h


def write_early_window(shard_writer, nchan=NCHAN):
    """Shards of the fit window around EARLY (27 integrations) with ``nchan`` channels."""
    for k in range(27):
        t = EARLY - 1800. + k * DT_S
        shard_writer.write(STREAM_FULL, np.ones((1, 6, nchan), np.complex64), t0=t, t1=t,
                           meta=dict(t=[float(t)], inputs=[2, 8, 18], nchan=nchan, freq_top_mhz=484.25,
                                     chan_bw_mhz=31.25 / nchan))


@pytest.mark.parametrize('boundary', [T0 - 2 * 86400., EARLY], ids=['fit window in the old layout', 'fit window spans the change'])
def test_the_table_refuses_a_fit_window_of_another_layout_before_fitting(delayed, monkeypatch, shard_writer, boundary):
    client, *_ = delayed
    write_early_window(shard_writer)
    monkeypatch.setattr(delay_model, 'transits', lambda name, t0, t1: [t for t in (EARLY,) if t0 <= t <= t1])
    wired = science.geometry('unused')[0]
    # The old layout does not wire input 18: fitting there would have no position for it.
    monkeypatch.setattr(science, 'geometry', lambda path: ([a for a in wired if path != 'old' or a['packet_idx'] != 18], []))
    monkeypatch.setattr(science, 'select_layout', dated_layouts(boundary))
    assert table(client)['chunks']  # the table's 24 h lie in the new layout
    r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', mode='cross', reference_input=8, reference='sun',
                                                            delay_model='linear'))
    assert r.status_code == 422 and r.json()['detail'] == f'{delay_model.UNAVAILABLE}: {delay_model.LAYOUT_CHANGED}'
    assert len(delay_model.FITS.entries) == 0, 'refused before any fit'


def test_the_table_refuses_a_fit_window_with_other_channels_before_fitting(delayed, monkeypatch, shard_writer):
    client, *_ = delayed
    write_early_window(shard_writer, nchan=8)  # the window was recorded with 8 channels
    monkeypatch.setattr(delay_model, 'transits', lambda name, t0, t1: [t for t in (EARLY,) if t0 <= t <= t1])
    assert len(table(client)['freq_mhz']) == NCHAN
    r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', mode='cross', reference_input=8, reference='sun',
                                                            delay_model='linear'))
    assert r.status_code == 422 and r.json()['detail'] == f'{delay_model.UNAVAILABLE}: {delay_model.OTHER_CHANNELS}'
    assert len(delay_model.FITS.entries) == 0, 'refused before any fit'


def test_a_fit_without_a_position_for_an_antenna_is_a_plain_422():
    z = np.ones((3, 2, NCHAN), complex)
    with pytest.raises(HTTPException) as e:
        delay_model.fit(z, T0 + np.arange(3) * DT_S, FREQ, [(2, 8), (8, 18)], 'linear', 'sun', {2: POSITIONS[2], 8: POSITIONS[8]})
    assert e.value.status_code == 422 and e.value.detail == f'{delay_model.UNAVAILABLE}: {delay_model.LAYOUT_CHANGED}'


def test_missing_channels_do_not_move_the_search_limit_margin():
    rng = np.random.default_rng(12)
    v = np.exp(1j * 2 * np.pi * 77.7e-3 * CASM) + .05 * (rng.normal(size=3072) + 1j * rng.normal(size=3072))
    scattered = v.copy()
    scattered[rng.random(3072) < .3] = complex(np.nan, np.nan)  # 30% of channels missing at random
    alternate = v.copy()
    alternate[::2] = complex(np.nan, np.nan)  # every other channel missing
    assert delay_model.first_null_ns(delay_model.fit_channels(CASM), 0.030517578125) == pytest.approx(18.4, abs=.05)
    for mean in (scattered, alternate):
        got = delay_model.linear_params(mean, CASM)
        assert abs(got['delay_ns'] - 77.7) < .05 and got['r_squared'] > .9
        assert not got['at_edge'] and not got['low_quality']
    # The margin is the band's: a delay 10 ns inside the limit is at the edge however many channels are missing.
    near = np.exp(1j * 2 * np.pi * 990e-3 * CASM)
    near[::2] = complex(np.nan, np.nan)
    assert delay_model.linear_params(near, CASM)['at_edge']
