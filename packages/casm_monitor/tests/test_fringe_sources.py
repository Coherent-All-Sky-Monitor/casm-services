"""Cyg A and Cas A fringe-stop references: names, numerics, validation and the stated elevation."""
import gzip
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException

pytest.importorskip("casm_vis_analysis")

from casm_monitor import vis_ops
from casm_monitor.cal_defaults import KNOWN_SOURCES
from casm_monitor.web import calibration_planning, science, science_array as array, vis
from casm_monitor.web.visibility_playback import bucket_of, fringe_positions, parse_chunk

FREQ = np.linspace(484.375, 390.625, 7)
POSITIONS = np.asarray([[0., 0., 0.], [.4, -5., 0.], [1.9, -9.5, 0.]])
PAIRS = [(0, 1), (1, 2), (0, 2), (1, 1)]
T = 1796680000. + np.arange(6) * 137.438953472


def test_offered_references_are_known_sources():
    assert vis_ops.FRINGE_REFERENCES == ('raw', 'sun', 'cyg-a', 'cas-a')
    assert set(vis_ops.FRINGE_REFERENCES) - {'raw'} <= set(KNOWN_SOURCES)


def test_the_sun_path_is_the_source_path_bit_for_bit():
    rng = np.random.default_rng(3)
    v = (rng.normal(size=(len(T), len(PAIRS), len(FREQ))) + 1j * rng.normal(size=(len(T), len(PAIRS), len(FREQ)))).astype(np.complex64)
    a = vis_ops.fringe_stop_sun(v, FREQ, POSITIONS, PAIRS, T)
    b = vis_ops.fringe_stop_source('sun', v, FREQ, POSITIONS, PAIRS, T)
    assert a.tobytes() == b.tobytes()
    assert vis_ops.sun_delays(POSITIONS, PAIRS, T).tobytes() == vis_ops.source_delays('sun', POSITIONS, PAIRS, T).tobytes()


@pytest.mark.parametrize('source', ['cyg-a', 'cas-a'])
def test_source_fringe_stop_equals_independent_numpy(source):
    """tau = (r_j - r_i) . s / c from the source direction, V exp(-2 pi i f tau) in complex128."""
    from casm_vis_analysis.sources import source_enu
    rng = np.random.default_rng(5)
    v = rng.normal(size=(len(T), len(PAIRS), len(FREQ))) + 1j * rng.normal(size=(len(T), len(PAIRS), len(FREQ)))
    s = source_enu(source, T)
    b = np.asarray([POSITIONS[j] - POSITIONS[i] for i, j in PAIRS])
    tau = s @ b.T / 299792458.
    expected = v * np.exp(1j * vis_ops.FRINGE_STOP_SIGN * 2 * np.pi * tau[:, :, None] * FREQ[None, None, :] * 1e6)
    got = vis_ops.fringe_stop_source(source, v, FREQ, POSITIONS, PAIRS, T)
    np.testing.assert_allclose(got, expected, rtol=1e-12, atol=1e-12)
    assert np.array_equal(got[:, 3], v[:, 3]), 'a zero baseline is unchanged'
    assert not np.allclose(got, vis_ops.fringe_stop_source('sun', v, FREQ, POSITIONS, PAIRS, T))


def address(**extra):
    t0 = 1796680000.
    return dict(dict(bucket=bucket_of(t0), t0=t0, t1=t0, inputs='2,8', mode='cross', reference_input=8, reference='raw',
                     resolution='full', fmin=390.625, fmax=484.375, v='0' * 24), **extra)


@pytest.mark.parametrize('reference', ['raw', 'sun', 'cyg-a', 'cas-a'])
def test_chunk_addresses_take_each_offered_reference(reference):
    spec = parse_chunk(**address(reference=reference))
    assert spec.reference == reference
    positions = {2: [0., 0., 0.], 8: [.4, -5., 0.]}
    assert fringe_positions(spec, positions) == (None if reference == 'raw' else [[2, 0., 0., 0.], [8, .4, -5., 0.]])


@pytest.mark.parametrize('reference', ['tau-a', 'vir-a', 'cal', 'Sun'])
def test_chunk_addresses_refuse_references_not_offered(reference):
    with pytest.raises(HTTPException) as e:
        parse_chunk(**address(reference=reference))
    assert e.value.status_code == 400


def test_detail_requests_take_the_source_references():
    for reference in ('raw', 'sun', 'cyg-a', 'cas-a'):
        assert science.ScienceRequest(pairs=[[8, 18]], t0=0., t1=1., reference=reference).reference == reference
        assert science.REFERENCE_TITLES[reference]
    with pytest.raises(Exception):
        science.ScienceRequest(pairs=[[8, 18]], t0=0., t1=1., reference='tau-a')


def test_reference_altitude_states_range_and_spans_below_the_horizon(monkeypatch):
    track = {}
    monkeypatch.setattr(calibration_planning, 'altitude_tracks',
                        lambda times, sources: [dict(id=sources[0][0], altitude_deg=list(track['f'](np.asarray(times))))])
    track['f'] = lambda t: np.where((t >= 1200) & (t <= 2400), -5., 30.)
    a = calibration_planning.reference_altitude('cyg-a', 0., 3600., step_s=600.)
    assert a == dict(source='cyg-a', min_deg=-5., max_deg=30., below=[[1200., 2400.]], step_s=600.)
    track['f'] = lambda t: np.where(t < 1000, -1., np.where(t > 3000, -2., 10.))
    assert calibration_planning.reference_altitude('cas-a', 0., 3600.)['below'] == [[0., 600.], [3600., 3600.]]


def test_reference_altitude_on_the_real_sky():
    """Cas A is circumpolar at OVRO; Cyg A sets."""
    day = 1796680000.
    assert calibration_planning.reference_altitude('cas-a', day, day + 86400)['below'] == []
    cyg = calibration_planning.reference_altitude('cyg-a', day, day + 86400)
    assert cyg['min_deg'] < 0 < cyg['max_deg'] and cyg['below']


def test_snapshot_states_the_elevation_only_for_source_references(monkeypatch, settings):
    inputs = [dict(packet_idx=8, antenna=9, station='N21E1', position_enu_m=[0, 0, 0]),
              dict(packet_idx=18, antenna=19, station='N11E2', position_enu_m=[.4, -5, 0])]
    times = np.array([1000, 1000 + array.DT_S]); freq = np.array([430, 420, 410]); cube = np.ones((2, 2, 3), complex)
    monkeypatch.setattr(science, 'select_layout', lambda *a: dict(id='fixture', path='unused'))
    monkeypatch.setattr(science, 'geometry', lambda *a: (inputs, []))
    monkeypatch.setattr(science, 'bounded_rows', lambda *a, **kw: [dict(id=1, t0=times[0], t1=times[-1], meta={'t': times.tolist()})])
    monkeypatch.setattr(science, 'load_selection', lambda *a: (cube, times, freq, [], 0))
    monkeypatch.setattr(vis, 'input_positions', lambda path: {8: [0., 0., 0.], 18: [.4, -5., 0.]})
    vs = SimpleNamespace(series=lambda *a, **k: (np.ones((1, 3, 3), complex), times[-1:], freq, [8, 18]),
                         shards=SimpleNamespace(list=lambda *a, **k: []))
    monkeypatch.setattr(array, 'VisStore', lambda *a: vs)
    reader = SimpleNamespace(query=lambda *a: [dict(t=times[-1])], latest_scalars=lambda: {})
    monkeypatch.setattr(array, 'inspected_deployment', lambda *a: dict(inspection_state='complete', product_id='p', positions=[]))
    asked = []
    monkeypatch.setattr(array, 'reference_altitude',
                        lambda s, t0, t1: asked.append((s, t0, t1)) or dict(source=s, min_deg=-3., max_deg=40., below=[[t0, t0]], step_s=600.))
    array._CACHE.clear()
    for reference in ('raw', 'sun'):
        body = json.loads(gzip.decompress(array.snapshot(settings, reader, mode='cross', reference=reference)))
        assert 'reference_altitude' not in body and body['reference'] == reference
    body = json.loads(gzip.decompress(array.snapshot(settings, reader, mode='cross', reference='cas-a')))
    assert body['reference'] == 'cas-a' and body['reference_altitude']['source'] == 'cas-a'
    assert asked == [('cas-a', float(times[0]), float(times[-1]))]
    with pytest.raises(HTTPException):
        array.snapshot(settings, reader, mode='cross', reference='tau-a')
    array._CACHE.clear()


def test_cyg_a_point_source_from_an_independent_direction_is_stopped_flat():
    """A point source at Cyg A, its direction from astropy's hour angle and declination
    (HADec frame, then spherical trigonometry; not source_enu's AltAz path): the Cyg A
    reference leaves a flat phase, the raw phase winds, and the transit elevation is 86.5 deg."""
    from astropy import units as u
    from astropy.coordinates import EarthLocation, HADec, SkyCoord
    from astropy.time import Time
    from casm_monitor.web.calibration_planning import offline_ephemeris
    site = EarthLocation(lat=37.2339 * u.deg, lon=-118.2821 * u.deg, height=1222. * u.m)
    cyg = SkyCoord(299.868167 * u.deg, 40.733917 * u.deg, frame='icrs')
    # Two hours around the 2026-12-07 transit (about 22:46 UTC), every 137 s.
    times = datetime(2026, 12, 7, 21, 45, tzinfo=timezone.utc).timestamp() + np.arange(53) * 137.438953472
    with offline_ephemeris():
        hd = cyg.transform_to(HADec(obstime=Time(times, format='unix'), location=site))
    h, d, lat = hd.ha.rad, hd.dec.rad, np.radians(37.2339)
    s = np.column_stack([-np.cos(d) * np.sin(h),
                         np.cos(lat) * np.sin(d) - np.sin(lat) * np.cos(d) * np.cos(h),
                         np.sin(lat) * np.sin(d) + np.cos(lat) * np.cos(d) * np.cos(h)])
    elevation = np.degrees(np.arcsin(s[:, 2]))
    assert abs(elevation.max() - 86.5) < .1 and abs(np.degrees(h[np.argmax(elevation)])) < .6
    positions = np.asarray([[0., 0., 0.], [5., 0., 0.], [0., -10., 0.], [20., -25., .3]])
    pairs = [(0, 1), (0, 2), (0, 3), (1, 3)]
    b = np.asarray([positions[j] - positions[i] for i, j in pairs])
    freq = np.linspace(484.375, 390.625, 9)
    tau = s @ b.T / 299792458.
    v = 1e4 * np.exp(2j * np.pi * tau[:, :, None] * freq[None, None, :] * 1e6)  # what the fringe stop removes
    stopped = vis_ops.fringe_stop_source('cyg-a', v, freq, positions, pairs, times)
    drift = np.abs(np.angle(stopped * np.conj(stopped[:1])))
    raw = np.abs(np.angle(v * np.conj(v[:1])))
    assert drift.max() < .01, drift.max()
    assert raw.max() > 1., 'the source winds in phase before stopping'
    alt = calibration_planning.altitude_tracks(times[[np.argmax(elevation)]], (('cyg-a', 'Cyg A'),))[0]['altitude_deg']
    assert abs(alt[0] - elevation.max()) < .05  # the server's elevation track agrees
