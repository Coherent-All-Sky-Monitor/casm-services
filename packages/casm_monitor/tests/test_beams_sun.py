"""Solar predictions use live-date geometry, independent of retention choices."""
from datetime import datetime
import json
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

pytest.importorskip("bf_weights_generator")

from casm_monitor.beams import solar, order
from casm_monitor.beams.config import BeamSettings


def response(power, altitude=None):
    n = len(power)
    return dict(times=SimpleNamespace(unix=np.arange(n)*60.), response=np.array([power]),
                src_alt=np.full(n, 39.) if altitude is None else np.array(altitude), src_az=np.full(n, 166.))


def test_contiguous_half_power_daytime_window_and_peak():
    # Earlier sidelobe and a stronger below-horizon sample must not widen it.
    r = response([.8, .1, .2, .6, .95, .7, .3, .99], [39]*7+[-1])
    p = solar.passage(r, 0, 39, 166, '2026-10-28')
    assert p['start'] == pytest.approx(165.)
    assert p['end'] == pytest.approx(330.)
    assert p['peak'] == 240.
    assert p['peak_response'] == .95
    assert p['basis'] == 'array_factor_half_power'


def test_weak_far_or_below_horizon_has_no_half_power_transit():
    assert solar.passage(response([.1, .4, .1]), 0, 39, 166, '2026-10-28') is None
    assert solar.passage(response([.1, .9, .1]), 0, 10, 20, '2026-10-28') is None
    assert solar.passage(response([.1, .9, .1], [-1]*3), 0, 39, 166, '2026-10-28') is None


def test_cb200_prediction_exists_without_schedule_and_tracks_local_date(tmp_path, monkeypatch):
    from casm_t2.weights_registry import Registry
    product = dict(product_id='known', alt_deg=[39.]*512, az_deg=[166.]*512)
    monkeypatch.setattr(Registry, 'product_at', lambda self, t: (product, 'ok'))
    calls = []
    def prediction(cfg, prod, beams, day):
        calls.append((prod['product_id'], beams, day))
        return {'200': dict(solar_model_day=day, solar_passages=[dict(local_date=day, start=1., end=2., peak=1.5,
                            peak_response=.95, basis='array_factor_half_power')], fwhm_az_deg=10., fwhm_alt_deg=6.)}
    monkeypatch.setattr(order, 'predict_today', prediction)
    # 06:59 UTC is still October 28 PDT, despite the stale/raw observation date.
    now = datetime.fromisoformat('2026-10-29T06:59:00+00:00').timestamp()
    h = dict(observation='2026-10-27-22:23:23', t0=now-60, beams=[200, 'IB'], family='cb',
             dt=.001, fch1=484.375, channels=3072, foff=-.030517578125)
    cfg = BeamSettings(root=tmp_path/'cache', campaign_root=tmp_path/'no-plan', registry_root=tmp_path/'registry')
    snap = {'local': {'writers': [{'header': h}]}}
    rows = {r['beam']: r for r in order.order_series(cfg, snap, now).values()}
    assert rows['200']['window'] is None
    assert rows['200']['solar_passages'][0]['local_date'] == '2026-10-28'
    assert rows['200']['fwhm_az_deg'] == 10.
    assert not rows['IB']['solar_passages']
    order.order_series(cfg, snap, now+120)
    assert [c[2] for c in calls] == ['2026-10-28', '2026-10-29']
    monkeypatch.setattr(Registry, 'product_at', lambda self, t: (None, 'partial'))
    assert all(not r['solar_passages'] for r in order.order_series(cfg, snap, now).values())


def test_daily_cache_and_two_element_fwhm(tmp_path, monkeypatch):
    from bf_weights_generator import plot_transit
    path = tmp_path/'weights.h5'
    frequency = 437.5e6
    with h5py.File(path, 'w') as h:
        h['pointings/alt_deg'] = [60.]
        h['pointings/az_deg'] = [180.]
        h['array_config/positions_enu'] = [[0., 0., 0.], [5., 0., 0.]]
        h['array_config/active_mask'] = [True, True]
        h['frequencies_hz'] = [frequency, frequency]
    calls = []
    def model(weights, source, **kwargs):
        calls.append(kwargs['date'])
        r = response([.2, .9, .2]); r['src_alt'][:] = 60.; r['src_az'][:] = 180.
        return r
    monkeypatch.setattr(plot_transit, 'array_factor_response', model)
    cfg = BeamSettings(root=tmp_path/'cache')
    p = dict(product_id='one', h5_path=str(path))
    a = solar.predict_today(cfg, p, [0], '2026-10-28')['0']
    # Independent two-element response: cos^2(pi D/lambda * delta(direction)).
    expected = 2*np.degrees(np.arcsin(299792458/frequency/(4*5*.5)))*.5
    assert a['fwhm_az_deg'] == pytest.approx(expected, abs=.21)
    assert a['fwhm_alt_deg'] is None  # E-W pair has no altitude resolution on this cut.
    solar._predict.cache_clear()  # persistence across worker restarts
    assert solar.predict_today(cfg, p, [0], '2026-10-28')['0'] == a
    assert calls == ['2026-10-28']
    solar.predict_today(cfg, p, [0], '2026-10-29')
    solar.predict_today(cfg, {**p, 'product_id': 'two'}, [0], '2026-10-29')
    assert calls == ['2026-10-28', '2026-10-29', '2026-10-29']
