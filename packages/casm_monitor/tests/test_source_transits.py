"""Source history uses bounded native data and the canonical cross-power API."""
from datetime import datetime, timezone
from types import SimpleNamespace
import gzip
import json

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

pytest.importorskip("bf_weights_generator")

from bf_weights_generator import CalibrationWeights
from casm_io.constants import C_LIGHT_M_S
from casm_io.correlator.mapping import AntennaMapping
from casm_monitor.collectors.vis import DT_S, STREAM_FULL
from casm_monitor.observation import file_identity
from casm_monitor.web import science_transit, source_transits as st
from casm_monitor.web.source_history import build_router


def mapping(reverse=False):
    return AntennaMapping(pd.DataFrame(dict(
        antenna_id=[9,19], snap_id=[0,1], adc=[8,6], packet_index=[1,0] if reverse else [0,1],
        x_m=[0.,3.], y_m=[0.,10.], z_m=[0.,1.], functional=[1,1], include_in_beamforming=[1,1])))


@pytest.mark.parametrize('text,expected', [('Sun','sun'),('cyg-a','cyg_a'),('Cyg A','cyg_a'),
    ('CYGNUS_A','cyg_a'),('cas-a','cas_a'),('Cas A','cas_a'),('Cassiopeia A','cas_a'),
    ('tau-a','tau_a'),('Tau A','tau_a'),('Taurus A','tau_a'),('Crab',None),('B0329',None),('unknown',None)])
def test_aliases(text, expected):
    assert st.source_key(text) == expected


@pytest.mark.parametrize('source,day,code', [('other','2026-09-24',404),('sun','2026-9-24',400),
    ('sun','2026-02-30',400),('sun','2026-09-24T00:00',400)])
def test_invalid_selection(source, day, code):
    with pytest.raises(HTTPException) as error:
        st.transit_time(source, day)
    assert error.value.status_code == code


@pytest.mark.parametrize('reverse', [False,True])
def test_beam_closure_gain_sign_channel_order_missing_and_autos(reverse):
    freq = np.array([480.,470.,460.,450.,440.,430.])
    alt,az = 60.,30.
    direction = np.array([np.sin(np.deg2rad(az))*np.cos(np.deg2rad(alt)),
                          np.cos(np.deg2rad(az))*np.cos(np.deg2rad(alt)),np.sin(np.deg2rad(alt))])
    # Distinct amplitude and phase per antenna/frequency; ascending calibration
    # rows deliberately reverse the antenna order and native channel ordering.
    weights = np.array([2*np.exp(1j*np.arange(6)*.4), .7*np.exp(-1j*np.arange(6)*.3)])
    cal = CalibrationWeights(weights=weights[::-1,::-1].copy(), flags=np.array([1,1,1,0,1,1],bool)[::-1],
        frequencies_hz=freq[::-1]*1e6, ant_ids=np.array([19,9]), ref_ant_id=9)
    # Calibration with a nonfinite weight also masks that entire channel.
    cal.weights[0,1] = np.nan
    expected = np.array([6.,-4.,10.])[:,None] * np.ones((3,6))
    phase = 2*np.pi*(direction @ np.array([3.,10.,1.]))/C_LIGHT_M_S*freq*1e6
    baseline = expected/2*np.exp(1j*phase)/(weights[0]*weights[1].conj())
    vis = np.full((3,6,3),1e15+0j)
    vis[:,:,1] = baseline.conj() if reverse else baseline
    vis[2,1,1] = np.nan
    data = dict(vis=vis,freq_mhz=freq,time_unix=np.arange(3)*DT_S)
    power,good = st.beam_spectrum(data,mapping(reverse),cal,(alt,az))
    np.testing.assert_array_equal(good,[1,1,1,0,0,1])
    expected[:,~good] = np.nan
    expected[2,1] = np.nan
    np.testing.assert_allclose(power,expected,rtol=2e-6,equal_nan=True)
    assert (power[1,good] < 0).all()  # No abs(), auto leakage or double calibration.


def test_beam_is_the_sum_of_the_maintained_beam_function():
    """The page computes the phases of its fixed beam once; the result must
    stay that of casm_vis_analysis, also for inputs stored out of antenna order."""
    from casm_vis_analysis.beam_power import beam_power_vs_time
    rng = np.random.default_rng(7)
    n,freq = 6,484.375-np.arange(40)*.75
    ants = np.array([3,1,8,5,2,13])
    order = rng.permutation(n)
    ant = AntennaMapping(pd.DataFrame(dict(antenna_id=ants,snap_id=0,adc=np.arange(n),packet_index=order,
        x_m=rng.uniform(-20,20,n),y_m=rng.uniform(-60,60,n),z_m=rng.uniform(-1,1,n),functional=1,include_in_beamforming=1)))
    shape = (4,len(freq),n*(n+1)//2)
    vis = (rng.normal(size=shape)+1j*rng.normal(size=shape)).astype(np.complex64)
    cal = CalibrationWeights(weights=rng.normal(size=(n,len(freq)))+1j*rng.normal(size=(n,len(freq))),
        flags=rng.random(len(freq))>.2,frequencies_hz=freq*1e6,ant_ids=ants[::-1].copy(),ref_ant_id=1)
    data = dict(vis=vis,freq_mhz=freq,time_unix=np.arange(4)*DT_S)
    power,good = st.beam_spectrum(data,ant,cal,(71.,203.))
    maintained = beam_power_vs_time({**data,'freq_mask':~good},ant,sources=[('beam',71.,203.)],
                                    cal_weights=cal,sign=-1,return_spectrum=True)
    np.testing.assert_allclose(power[:,good],maintained['spectrum']['beam'],atol=1e-4)
    assert np.isnan(power[:,~good]).all() and np.ptp(power[:,good]) > 10


@pytest.mark.parametrize('issue', ['shift','all_flagged','shape'])
def test_calibration_mismatch_refused(issue):
    freq = np.array([480.,470.,460.])
    cal = CalibrationWeights(weights=np.ones((2,3),complex),flags=np.ones(3,bool),
        frequencies_hz=freq*1e6,ant_ids=np.array([9,19]),ref_ant_id=9)
    if issue == 'shift':
        cal.frequencies_hz += 1e5
    elif issue == 'all_flagged':
        cal.flags[:] = False
    else:
        cal.weights = cal.weights[:,:2]
    with pytest.raises(HTTPException) as error:
        st.beam_spectrum(dict(freq_mhz=freq),mapping(),cal,(60.,30.))
    assert error.value.status_code == 409


def test_native_keeps_first_file_and_missing_samples(monkeypatch, settings, store):
    stamps = np.arange(4)*DT_S
    freq = 484.375-np.arange(3072)*.030517578125
    rows = [dict(id=i,meta=dict(t=[t],flags=dict(first_of_file=i in (0,2)),
        nchan=3072,freq_top_mhz=freq[0],chan_bw_mhz=.030517578125)) for i,t in enumerate(stamps)]
    z = np.ones((4,3,3072),np.complex64)
    z[1,1,3] = np.nan
    def series(stream,t0,t1,pairs,**kw):
        assert stream == STREAM_FULL and pairs == [(0,0),(0,1),(1,1)]
        assert kw == {'allow_full_fallback':False}
        return z,stamps,freq,[0,1]
    monkeypatch.setattr(science_transit,'VisStore',lambda *a:SimpleNamespace(
        shards=SimpleNamespace(list=lambda *a,**k:rows),series=series))
    data,_,_,_ = science_transit.native_inputs(store,mapping(),[9,19],0,stamps[-1],settings,preserve_missing=True)
    np.testing.assert_array_equal(data['time_unix'],stamps)
    assert np.isnan(data['vis'][1,3,1])
    ordinary,_,_,_ = science_transit.native_inputs(store,mapping(),[9,19],0,stamps[-1],settings)
    np.testing.assert_array_equal(ordinary['time_unix'],stamps[[0,2,3]])


@pytest.mark.parametrize('issue',['averaged','too_many','mixed_axis','read_budget'])
def test_native_limits_before_read(monkeypatch,settings,store,issue):
    samples = 56 if issue=='too_many' else 53 if issue=='mixed_axis' else 55
    nchan = 384 if issue=='averaged' else 3072
    rows = [dict(id=1,meta=dict(t=(np.arange(samples)*DT_S).tolist(),nchan=nchan,
        freq_top_mhz=484.375,chan_bw_mhz=.030517578125))]
    if issue=='mixed_axis':
        rows.append(dict(id=2,meta=dict(t=[9000],nchan=3072,freq_top_mhz=484.,chan_bw_mhz=.030517578125)))
    def no_read(*args,**kwargs):
        pytest.fail('Oversized/non-native request reached the array reader')
    monkeypatch.setattr(science_transit,'VisStore',lambda *a:SimpleNamespace(
        shards=SimpleNamespace(list=lambda *a,**k:rows),series=no_read))
    ants=list(range(32 if issue=='read_budget' else 2))
    with pytest.raises(HTTPException) as error:
        science_transit.native_inputs(store,SimpleNamespace(packet_index=lambda a:a),ants,0,9000,settings,preserve_missing=True)
    assert error.value.status_code==400


def test_catalog_native_dates_and_no_future_transit(monkeypatch, settings):
    last = datetime(2026,9,24,23,tzinfo=timezone.utc).timestamp()
    reader = SimpleNamespace(query=lambda sql,args:[dict(t0=last-2*86400,t1=last)])
    def peak(source,date):
        return datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()+22*3600
    monkeypatch.setattr(st,'transit_time',peak)
    monkeypatch.setattr(st,'calibration_catalog',lambda s:[dict(id='a'*32,path='/cal/current.h5')])
    monkeypatch.setattr(st,'select_layout',lambda *a:dict(path='/layout.csv'))
    monkeypatch.setattr(st,'file_identity',lambda path:dict(path=path,size=10,mtime_ns=1))
    def shards(stream,t0,t1):
        assert stream == STREAM_FULL
        mid=(t0+t1)/2
        times=[t for t in [mid-DT_S,mid,mid+DT_S] if last-2*86400 <= t <= last]
        return [dict(meta=dict(t=times))] if times else []
    monkeypatch.setattr(st,'VisStore',lambda *a:SimpleNamespace(shards=SimpleNamespace(list=shards)))
    result = st.catalog(settings,reader,'sun')
    assert [r['date'] for r in result['transits']] == ['2026-09-23']
    assert result['max_transits'] == 3 and result['completed_windows_only']
    assert len(result['transits'][0]['cache_key']) == 64
    assert all(r['partial'] for r in result['transits'])
    assert result['calibration']['name'] == 'current.h5'
    assert result['coverage']['stream'] == STREAM_FULL
    monkeypatch.setattr(st,'transit_time',lambda source,date:peak(source,date)+7200)
    assert st.catalog(settings,reader,'sun')['transits'][0]['date'] == '2026-09-23'


def test_catalog_keeps_three_completed_windows_and_keys_layout(monkeypatch, settings):
    last = datetime(2026,9,25,12,tzinfo=timezone.utc).timestamp()
    reader = SimpleNamespace(query=lambda *a:[dict(t0=last-7*86400,t1=last)])
    monkeypatch.setattr(st,'transit_time',lambda source,day:datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()+3600)
    monkeypatch.setattr(st,'calibration_catalog',lambda s:[dict(id='a'*32,path='/cal/deployed.h5')])
    monkeypatch.setattr(st,'select_layout',lambda *a:dict(path='/layout.csv'))
    monkeypatch.setattr(st,'file_identity',lambda path:dict(path=path,size=10,mtime_ns=1))
    monkeypatch.setattr(st,'VisStore',lambda *a:SimpleNamespace(shards=SimpleNamespace(
        list=lambda stream,t0,t1:[dict(meta=dict(t=[t0,t0+DT_S,t1]))])))
    result = st.catalog(settings,reader,'sun')
    assert [r['date'] for r in result['transits']] == ['2026-09-25','2026-09-24','2026-09-23']
    assert st.catalog(settings,reader,'sun')['transits'] == result['transits']
    monkeypatch.setattr(st,'file_identity',lambda path:dict(path=path,size=10,mtime_ns=2))
    assert st.catalog(settings,reader,'sun')['transits'][0]['cache_key'] != result['transits'][0]['cache_key']


def test_calibration_catalog_ignores_trial_calibrations(tmp_path, settings):
    import csv
    cal = tmp_path/'deployed.h5'
    cal.write_bytes(b'deployed')
    ledger = tmp_path/'deployed.csv'
    with ledger.open('w') as f:
        writer = csv.DictWriter(f,fieldnames=['cal_file'])
        writer.writeheader()
        writer.writerow({'cal_file':str(cal)})
    from dataclasses import replace
    settings = replace(settings,deployed_weights_csv=ledger)
    before = science_transit.calibration_catalog(settings)
    (tmp_path/'newer_trial.h5').write_bytes(b'not uploaded')
    assert science_transit.calibration_catalog(settings) == before
    assert before[0]['path'] == str(cal)


@pytest.fixture
def snapshot_fixture(monkeypatch,tmp_path):
    import bf_weights_generator
    calpath,layoutpath = tmp_path/'cal.h5',tmp_path/'layout.csv'
    calpath.write_text('cal fixture')
    layoutpath.write_text('layout fixture')
    item = dict(id='a'*32,**file_identity(calpath))
    monkeypatch.setattr(st,'calibration_catalog',lambda s:[item])
    monkeypatch.setattr(st,'transit_time',lambda *a:5000)
    monkeypatch.setattr(st,'select_layout',lambda *a:dict(path=str(layoutpath),id='layout'))
    monkeypatch.setattr(AntennaMapping,'load',lambda *a:mapping())
    cal = SimpleNamespace(ant_ids=np.array([9,19]))
    monkeypatch.setattr(bf_weights_generator,'load_calibration_weights',lambda *a:cal)
    rows = [dict(id=1,t1=5300,meta=dict(t=(5000+np.arange(3)*DT_S).tolist()))]
    monkeypatch.setattr(st,'VisStore',lambda *a:SimpleNamespace(shards=SimpleNamespace(list=lambda *a,**k:rows)))
    calls = []
    def native(*args,**kwargs):
        calls.append(kwargs)
        return dict(time_unix=5000+np.arange(3)*DT_S,freq_mhz=np.array([480.,470.,460.])),mapping(),rows,1234
    monkeypatch.setattr(st,'native_inputs',native)
    monkeypatch.setattr(st,'beam_spectrum',lambda *a,**k:(np.array([[1,2,3],[-1,-2,-3],[4,5,6]]),np.ones(3,bool)))
    return item,cal,calls,rows,calpath


def pictured(body):
    """``(times, columns, values)`` of a stored ``.values`` file."""
    raw = gzip.decompress(body)
    size = int.from_bytes(raw[:4],'little')
    meta = json.loads(raw[4:4+size])
    return np.array(meta['times']),np.array(meta['columns']),np.frombuffer(raw[4+size:],'<f4').reshape(meta['shape'])


def test_snapshot_current_cal_and_signed_picture_of_every_channel(snapshot_fixture, settings, store):
    item,cal,calls,rows,_ = snapshot_fixture
    result,files = st.snapshot(settings,store,'sun','2026-09-24',item['id'])
    json.dumps(jsonable_encoder(result),allow_nan=False)
    beam, = result['pols']
    assert beam['pol'] is None  # a layout of one polarization
    times,columns,values = pictured(files['all.values'])
    measured = np.isin(times,beam['light_curve']['time_unix'])
    np.testing.assert_array_equal(values[measured],[[1,2,3],[-1,-2,-3],[4,5,6]])
    assert beam['light_curve']['cross_power'] == [2.,-2.,5.]
    assert beam['light_curve']['channels'] == 3
    assert beam['light_curve']['freq_range_mhz'] == [460.,480.]
    # The picture has a row per channel and the edges of the whole window. Three
    # of its 105 integrations have data; the others stay empty.
    assert np.isnan(values[~measured]).all() and measured.sum() == 3 and len(times) in (104,105)
    assert beam['tile']['height'] == 3 and beam['tile']['width'] == len(columns) >= 800
    assert abs(beam['tile']['time_start']-(5000-7200)) <= DT_S and abs(beam['tile']['time_end']-(5000+7200)) <= DT_S
    assert beam['tile']['min'] < 0 < beam['tile']['max']
    folder,_,name = beam['tile']['src'].rpartition('/')
    assert name in files and folder.rpartition('/')[2] == st.figure_key('sun','2026-09-24',st.calibration(settings),st.select_layout())
    assert beam['antenna_ids'] == [9,19]
    assert result['details']['stream'] == STREAM_FULL
    assert result['details']['background'] == 'No static or off-source subtraction'
    assert calls == [dict(preserve_missing=True)]
    with pytest.raises(HTTPException) as error:
        st.snapshot(settings,store,'sun','2026-09-24','b'*32)
    assert error.value.status_code == 409 and len(calls) == 1


@pytest.mark.parametrize('source', list(st.SOURCES))
def test_native_band_median_flags_missing_and_source_identity(snapshot_fixture, monkeypatch, settings, store, source):
    item,_,_,_,_ = snapshot_fixture
    power = np.array([[2.,900.,6.],[-2.,800.,-6.],[4.,700.,np.nan]])
    monkeypatch.setattr(st,'beam_spectrum',lambda *a,**k:(power,np.array([True,False,True])))
    result,_ = st.snapshot(settings,store,source,'2026-09-24',item['id'])
    assert result['source'] == source and result['name'] == st.SOURCES[source]
    assert result['pols'][0]['light_curve']['cross_power'] == [4.,-4.,None]
    assert result['pols'][0]['light_curve']['channels'] == 2
    json.dumps(jsonable_encoder(result),allow_nan=False)


def test_interference_in_a_channel_does_not_move_the_curve(snapshot_fixture, monkeypatch, settings, store):
    item,_,_,_,_ = snapshot_fixture
    clean = np.array([[1.,2.,3.],[4.,5.,6.],[1.,2.,3.]])
    hit = clean.copy()
    hit[1,2] = 1e9
    hit[2,0] = -1e9
    curves = []
    for power in (clean,hit):
        monkeypatch.setattr(st,'beam_spectrum',lambda *a,**k:(power,np.ones(3,bool)))
        curves.append(st.snapshot(settings,store,'sun','2026-09-24',item['id'])[0]['pols'][0]['light_curve']['cross_power'])
    assert curves[0] == curves[1] == [2.,5.,2.]


def test_no_silent_antenna_subset(snapshot_fixture, settings, store):
    item,cal,calls,_,_ = snapshot_fixture
    cal.ant_ids = np.array([9,19,42])
    with pytest.raises(HTTPException) as error:
        st.snapshot(settings,store,'sun','2026-09-24',item['id'])
    assert error.value.status_code == 409 and calls == []


def test_changed_cal_during_read_refused(snapshot_fixture, monkeypatch, settings, store):
    item,_,_,_,calpath = snapshot_fixture
    def beam(*a,**k):
        calpath.write_text('changed calibration fixture')
        return np.ones((3,3)),np.ones(3,bool)
    monkeypatch.setattr(st,'beam_spectrum',beam)
    with pytest.raises(HTTPException) as error:
        st.snapshot(settings,store,'sun','2026-09-24',item['id'])
    assert error.value.status_code == 409


def test_stationary_phasing_is_fixed_not_tracking():
    from casm_vis_analysis.sources import source_enu
    freq=np.array([470.,450.,430.])
    times=1_790_000_000+np.arange(3)*1200
    # Inject a moving point source; phase only to its middle-time direction.
    direction=source_enu('cyg_a',times)
    baseline=np.array([3.,10.,1.])
    phase=2*np.pi*(direction@baseline)[:,None]/C_LIGHT_M_S*freq[None,:]*1e6
    vis=np.zeros((3,3,3),complex);vis[:,:,1]=np.exp(1j*phase)
    cal=CalibrationWeights(weights=np.ones((2,3),complex),flags=np.ones(3,bool),
        frequencies_hz=freq*1e6,ant_ids=np.array([9,19]),ref_ant_id=9)
    from casm_vis_analysis.sources import source_altaz
    alt,az=source_altaz('cyg_a',times[1:2])
    fixed,good=st.beam_spectrum(dict(vis=vis,time_unix=times,freq_mhz=freq),mapping(),cal,(alt[0],az[0]))
    expected=2*np.cos(phase-phase[1])
    np.testing.assert_allclose(fixed,expected,atol=1e-6)
    assert not np.allclose(fixed[0],fixed[1])
    np.testing.assert_allclose(fixed[1],2,atol=1e-6)


def test_four_hour_window_streams_small_chunks(monkeypatch,settings,store):
    stamps=5000+np.arange(105)*DT_S
    rows=[dict(id=1,meta=dict(t=stamps.tolist()))]
    bounds=[]
    def native(reader,m,ants,t0,t1,*args,**kwargs):
        times=stamps[(stamps>=t0)&(stamps<=t1)]
        assert 3<=len(times)<=26
        bounds.append((t0,t1))
        return dict(time_unix=times,freq_mhz=np.array([480.,470.,460.])),mapping(),rows,100
    monkeypatch.setattr(st,'native_inputs',native)
    seen=[]
    def beam(data,m,cal,pointing):
        seen.append(pointing)
        return np.ones((len(data['time_unix']),3)),np.ones(3,bool)
    monkeypatch.setattr(st,'beam_spectrum',beam)
    power,good,times,freq,used,size=st.window_spectrum(settings,store,mapping(),[9,19],None,(60.,0.),rows,stamps[0],stamps[-1])
    np.testing.assert_array_equal(times,stamps)
    assert power.shape==(105,3) and len(bounds)==5 and size==500
    assert seen==[(60.,0.)]*5 and len(used)==1


def test_router_separates_beams_pdmp_and_validates_identity(monkeypatch,settings,store,tmp_path):
    app = FastAPI()
    app.state.settings,app.state.reader = settings,store
    app.include_router(build_router(tmp_path))
    monkeypatch.setattr(st,'catalog',lambda s,r,name:dict(kind='visibility_beam',source=name))
    monkeypatch.setattr(st,'saved_figure',lambda s,source,day,cid:json.dumps(dict(source=source,date=day,calibration_id=cid)).encode())
    monkeypatch.setattr(st,'snapshot',lambda *a:pytest.fail('A visitor waits for a computation'))
    with TestClient(app) as client:
        assert client.get('/api/sources?q=cyg-a').json()['source'] == 'cyg_a'
        assert client.get('/api/sources?q=sun').json()['kind'] == 'visibility_beam'
        assert client.get('/api/sources?q=cas-a').json()['source'] == 'cas_a'
        assert client.get('/api/sources?q=tau-a').json()['source'] == 'tau_a'
        assert 'kind' not in client.get('/api/sources?q=B0329').json()
        url = '/api/sources/transits/sun/2026-09-24'
        assert client.get(url,params=dict(calibration_id='../../cal.h5')).status_code == 422
        assert client.get(url,params=dict(calibration_id='a'*32)).json()['calibration_id'] == 'a'*32
        assert client.post(url).status_code == 405


REBUILT = datetime(2026,12,18,tzinfo=timezone.utc).timestamp()
PEAK = datetime(2026,12,24,20,tzinfo=timezone.utc).timestamp()


@pytest.fixture
def rebuilt_array(monkeypatch, tmp_path, settings):
    """The array as it is after the rebuild: a provisional input map still
    configured, a dated layout with two polarizations and one calibration
    file for each, and a point source that crosses the beam at ``PEAK``."""
    import csv
    from dataclasses import replace

    import h5py
    from casm_vis_analysis.sources import source_altaz, source_enu

    rng = np.random.default_rng(3)
    # Packet index 66 and above is two lower in the visibility file.
    packets = {(1,0):0,(2,0):2,(3,0):70,(4,0):74,(1,1):1,(2,1):3,(3,1):71,(4,1):75}
    places = {1:(0.,0.,0.),2:(.4,-18.,0.),3:(0.,-55.,.1),4:(.4,-80.,.2)}
    layout = tmp_path/'casm_antenna_layout_2026-12-22_sky.csv'
    with layout.open('w',newline='') as fh:
        writer = csv.writer(fh)
        writer.writerow('antenna x y z snap adc packet_idx pol vis_index functional include_in_beamforming'.split())
        for (ant,pol),packet in packets.items():
            writer.writerow([ant,*places[ant],packet//12,packet%12,packet,pol,packet-2*(packet>65),1,1])
    freq = 484.375-np.arange(3072)*93.75/3072
    gains = {packet:np.exp(1j*rng.uniform(0,2*np.pi,3072)) for packet in packets.values()}
    cals = tmp_path/'cal'
    cals.mkdir()
    for pol in (0,1):
        with h5py.File(cals/f'cal_sun_pol{pol}.h5','w') as h:
            h.attrs['ref_ant_id'] = 1
            h['ant_ids'] = np.arange(1,5)
            h['flags'] = np.ones(3072,bool)
            h['freqs_hz'],h['freqs_mhz'] = freq*1e6,freq
            h['rank1_ratios'] = np.ones(3072)
            h['gains'] = h['weights'] = np.array([gains[packets[ant,pol]].conj() for ant in range(1,5)],np.complex64)
    stamps = PEAK+np.arange(-52,53)*DT_S
    sky = source_enu('sun',stamps)
    ant_of = {packet:ant for (ant,_),packet in packets.items()}

    def series(stream,t0,t1,pairs,**kw):
        keep = (stamps>=t0)&(stamps<=t1)
        z = np.zeros((keep.sum(),len(pairs),3072),np.complex64)
        for k,(a,b) in enumerate(pairs):
            baseline = np.subtract(places[ant_of[b]],places[ant_of[a]])
            z[:,k] = (np.exp(2j*np.pi*np.outer(sky[keep]@baseline,freq*1e6)/C_LIGHT_M_S)
                      * gains[a]*gains[b].conj()*(1 if a%2==0 else .5))
        return z,stamps[keep],freq,sorted(packets.values())

    rows = [dict(id=k,t0=t,t1=t,meta=dict(t=[t],nchan=3072,freq_top_mhz=freq[0],chan_bw_mhz=93.75/3072))
            for k,t in enumerate(stamps)]
    store = SimpleNamespace(series=series,shards=SimpleNamespace(
        list=lambda stream,t0,t1:[r for r in rows if t0<=r['t0']<=t1]))
    for module in (st,science_transit):
        monkeypatch.setattr(module,'VisStore',lambda *a:store)
    monkeypatch.setattr(st,'transit_time',lambda source,day:PEAK+86400*(
        datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()//86400-PEAK//86400))
    item = dict(id='a'*32,**file_identity(cals/'cal_sun_pol0.h5'))
    monkeypatch.setattr(st,'calibration_catalog',lambda s:[item])
    reader = SimpleNamespace(query=lambda *a:[dict(t0=PEAK-7300,t1=PEAK+7300)])
    provisional = tmp_path/'layout_2026-12-19.csv'
    provisional.write_text('antenna,antenna_id,packet_idx\n,9000,0\n')
    return SimpleNamespace(reader=reader,layout=layout,cals=cals,settings=replace(
        settings,snap_layout_csv=layout,snap_provisional_inputs_csv=provisional,snap_provisional_boards_csv=provisional,
        snap_rewired_ts=REBUILT,snap_reindexed_ts=None,cal_readers_use_corr_input=False))


def test_rebuilt_array_lists_its_transits_and_sees_the_source_in_both_pols(rebuilt_array):
    """From the rebuild on Dec 18 until this test the Sun, Cyg A, Cas A and
    Tau A pages listed no transit: they waited for a layout that existed."""
    r = rebuilt_array
    for source in st.SOURCES:
        found = st.catalog(r.settings,r.reader,source)
        assert [t['date'] for t in found['transits']] == ['2026-12-24'] and found['state'] == 'ready'
        assert 'layout_note' not in found
    assert found['calibration']['name'] == 'cal_sun_pol0.h5 and _pol1.h5'
    result,_ = st.snapshot(r.settings,r.reader,'sun','2026-12-24','a'*32)
    json.dumps(jsonable_encoder(result),allow_nan=False)
    assert [p['pol'] for p in result['pols']] == [1,2]
    for beam,flux in zip(result['pols'],(1.,.5)):
        curve = np.array(beam['light_curve']['cross_power'])
        # Four antennas in phase give twice their six baselines; an index two
        # off, or the other pol's gains, would leave noise around zero.
        assert curve[52] == pytest.approx(12*flux,rel=1e-3) and np.argmax(curve) == 52
        assert abs(curve[[0,-1]]).max() < .5*curve[52]
        assert beam['antenna_ids'] == [1,2,3,4] and beam['samples'] == 105
    assert result['details']['layout']['id'] == r.layout.name


def test_rebuilt_array_refuses_other_layouts_and_a_missing_pol(rebuilt_array):
    from dataclasses import replace
    r = rebuilt_array
    old = r.layout.with_name('casm_antenna_layout_2026-08-07.csv')
    old.write_text(r.layout.read_text())
    later = r.layout.with_name('casm_antenna_layout_2026-12-25_sky.csv')
    later.write_text(r.layout.read_text())
    for layout,reason in ((old,'No layout for the rebuilt array yet'),(later,'valid from 2026-12-25')):
        chosen = replace(r.settings,snap_layout_csv=layout)
        found = st.catalog(chosen,r.reader,'sun')
        assert not found['transits'] and reason in found['layout_note'] and '1 transit(s)' in found['layout_note']
        with pytest.raises(HTTPException,match=reason) as error:
            st.snapshot(chosen,r.reader,'sun','2026-12-24','a'*32)
        assert error.value.status_code == 409
    (r.cals/'cal_sun_pol1.h5').unlink()
    with pytest.raises(HTTPException,match='calibration is for pol 1, the array layout has pol 1 and pol 2') as error:
        st.snapshot(r.settings,r.reader,'sun','2026-12-24','a'*32)
    assert error.value.status_code == 409


def test_a_date_without_data_at_its_transit_is_not_listed(rebuilt_array, monkeypatch):
    """The oldest day loses its first hours when the store drops old data."""
    r = rebuilt_array
    whole = st.VisStore().shards.list
    monkeypatch.setattr(st,'VisStore',lambda *a:SimpleNamespace(shards=SimpleNamespace(
        list=lambda *a,**k:[s for s in whole(*a,**k) if s['t0']>PEAK+3*DT_S])))
    assert st.catalog(r.settings,r.reader,'sun')['transits'] == []


def test_a_new_solution_of_either_pol_gives_a_new_figure(rebuilt_array):
    r = rebuilt_array
    before = st.catalog(r.settings,r.reader,'sun')['transits'][0]['cache_key']
    with (r.cals/'cal_sun_pol1.h5').open('ab') as fh:
        fh.write(b'0')
    assert st.catalog(r.settings,r.reader,'sun')['transits'][0]['cache_key'] != before


@pytest.fixture
def transit_job(rebuilt_array, monkeypatch):
    """The scheduled pass and the page of the rebuilt array."""
    from casm_monitor.jobs import render_figures
    r = rebuilt_array
    app = FastAPI()
    app.state.settings,app.state.reader = r.settings,r.reader
    app.include_router(build_router(r.layout.parent))
    r.reader.put_scalar = lambda *a,**k:None
    seen,compute = [],st.snapshot
    def snapshot(*args):
        seen.append(args[2])
        return compute(*args)
    monkeypatch.setattr(st,'snapshot',snapshot)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client,seen=seen,run=lambda:render_figures._render_transits(r.reader,r.settings),**vars(r))


def test_each_transit_is_computed_once_before_anyone_asks(transit_job):
    """The first visitor of a new transit waited 16 to 32 s for its computation."""
    j = transit_job
    url,cal = '/api/sources/transits/sun/2026-12-24',dict(calibration_id='a'*32)
    row, = j.client.get('/api/sources?q=sun').json()['transits']
    assert row['ready'] is False
    early = j.client.get(url,params=cal)
    assert early.status_code == 404 and 'not ready yet' in early.json()['detail'] and not j.seen
    assert j.run()['n_rendered'] == 4 and sorted(j.seen) == sorted(st.SOURCES)
    assert j.client.get('/api/sources?q=sun').json()['transits'][0]['ready'] is True
    beams = j.client.get(url,params=cal).json()['pols']
    assert [b['pol'] for b in beams] == [1,2] and j.client.get(url,params=dict(calibration_id='b'*32)).status_code == 409
    for beam in beams:
        picture = j.client.get(beam['tile']['src'])
        assert picture.headers['content-type'].startswith('image/') and 'immutable' in picture.headers['cache-control']
        values = j.client.get(beam['tile']['hover_url'])
        _,_,values = pictured(gzip.compress(values.content))
        assert values.shape == (105,3072) and np.isfinite(values).all()
        np.testing.assert_allclose(np.median(values,axis=1),beam['light_curve']['cross_power'],rtol=1e-5)
    assert j.run()['n_rendered'] == 0 and len(j.seen) == 4


def test_a_transit_that_cannot_be_computed_gives_its_reason_and_stops_no_other(transit_job, monkeypatch):
    j = transit_job
    compute = st.snapshot
    def snapshot(settings,reader,source,*args):
        if source == 'cyg_a':
            raise HTTPException(409,'Dated layout has missing antenna positions')
        if source == 'cas_a':
            raise ValueError('private detail')
        return compute(settings,reader,source,*args)
    monkeypatch.setattr(st,'snapshot',snapshot)
    done = j.run()
    assert done['n_rendered'] == 2 and set(done['failed']) == {'cyg_a 2026-12-24','cas_a 2026-12-24'}
    def read(source):
        return j.client.get(f'/api/sources/transits/{source}/2026-12-24',params=dict(calibration_id='a'*32))
    assert (read('cyg_a').status_code,read('cyg_a').json()['detail']) == (409,'Dated layout has missing antenna positions')
    assert read('cas_a').status_code == 500 and 'private' not in read('cas_a').text
    assert read('sun').status_code == read('tau_a').status_code == 200
    monkeypatch.setattr(st,'snapshot',compute)
    assert j.run()['n_rendered'] == 2 and read('cyg_a').status_code == read('cas_a').status_code == 200


def test_figures_of_an_old_calibration_are_replaced(transit_job):
    j = transit_job
    j.run()
    root = st.figure_root(j.settings)
    before = {p.name for p in root.iterdir()}
    (root/('.new-'+'0'*64)).mkdir()  # left by a stopped job
    with (j.cals/'cal_sun_pol1.h5').open('ab') as fh:
        fh.write(b'0')
    done = j.run()
    after = {p.name for p in root.iterdir()}
    assert done['n_rendered'] == 4 and done['n_removed'] == 5
    assert len(before) == len(after) == 4 and not before & after


@pytest.mark.parametrize('key,name',[('0'*64,'pol1.webp'),('..','pol1.webp'),('0'*64,'figure.json'),('0'*64,'pol3.webp')])
def test_only_the_files_of_a_figure_are_served(settings, key, name):
    with pytest.raises(HTTPException) as error:
        st.saved_file(settings,key,name)
    assert error.value.status_code == 404
