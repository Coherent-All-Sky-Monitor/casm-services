import json
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import numpy as np
import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

pytest.importorskip("casm_io")

from casm_monitor import vis_ops
from casm_monitor.collectors.vis import DT_S, STREAM_AVG8
from casm_monitor.web import visibility_playback as movie, science
from casm_monitor.web.science_array import components, preview_values


@pytest.fixture
def saved(monkeypatch, settings, store, shard_writer):
    inputs = [dict(packet_idx=i, antenna=i+1, station=s, position_enu_m=p, snap=k, slot='A', adc=0)
              for k,(i,s,p) in enumerate([(2,'N21E1',[0,0,0]),(8,'N11E1',[0,-5,0]),(18,'N01E1',[0,-10,0])])]
    monkeypatch.setattr(science, 'select_layout', lambda *a: dict(id='fixture',path='unused'))
    monkeypatch.setattr(science, 'geometry', lambda *a: (inputs,[]))
    monkeypatch.setattr(movie, 'beamforming_membership', lambda *a: dict(status='complete',inputs=[8,18]))
    monkeypatch.setattr(movie, 'sidereal_times', lambda t: ['01:02:03']*len(t))
    times=1790000000.+np.arange(72)*DT_S;times[40:]+=DT_S  # actual missing integration
    rng=np.random.default_rng(13)
    z=(rng.normal(size=(72,6,384))+1j*rng.normal(size=(72,6,384))).astype('complex64')
    z[0,1,0]=0;z[1,1,1]=complex(np.nan,np.nan)
    for k in range(0,72,8):
        shard_writer.write(STREAM_AVG8,z[k:k+8],t0=times[k],t1=times[k+7],
                           meta=dict(t=times[k:k+8].tolist(),inputs=[2,8,18],nchan=384,
                                     freq_top_mhz=484.25,chan_bw_mhz=.244140625))
    service=movie.PlaybackStore(settings,store)
    return service,z,times,inputs


def decode(data):
    n=int.from_bytes(data[:4],'little');meta=json.loads(data[4:4+n])
    return meta,np.frombuffer(data[4+n:],dtype='<f4').reshape(meta['shape'])


def spec_of(chunk):
    """Parse a manifest chunk URL exactly as the stateless route does."""
    q=dict(parse_qsl(urlsplit(chunk['url']).query))
    return movie.parse_chunk(bucket=int(q['bucket']),t0=float(q['t0']),t1=float(q['t1']),inputs=q['inputs'],mode=q['mode'],
        reference_input=int(q['reference_input']) if 'reference_input' in q else None,reference=q['reference'],
        resolution=q['resolution'],fmin=float(q['fmin']),fmax=float(q['fmax']),v=q['v'])


def chunks_of(service, m, encoding):
    """(chunk, header, values) for every chunk of a manifest, from its URL alone."""
    for c in m['chunks']:
        meta, values = decode(service.batch(spec_of(c), encoding))
        yield c, meta, values


@pytest.mark.parametrize('budget', [256*1024**2, 4*1024**3])
def test_history_layers_share_one_retention_budget(settings, store, monkeypatch, budget):
    monkeypatch.setenv('CASM_MONITOR_PLAYBACK_CACHE_BYTES', str(budget))
    service = movie.PlaybackStore(settings, store)
    assert service.cache_limit + service.rows.max_bytes + service.encoded_limit + service.manifest_limit <= budget
    assert service.cache_limit == budget//2
    if budget == 4*1024**3:  # deployed partition is unchanged; manifests use the unallocated part
        assert (service.cache_limit, service.rows.max_bytes, service.encoded_limit, service.manifest_limit) == (
            2*1024**3, 1024**3, 512*1024**2, 128*1024**2)


def test_worker_default_is_two_bounded_by_cores(settings, store, monkeypatch):
    monkeypatch.delenv('CASM_MONITOR_PLAYBACK_WORKERS', raising=False)
    monkeypatch.setattr(movie.os, 'cpu_count', lambda: 96)
    assert movie.PlaybackStore(settings, store).workers == 2
    monkeypatch.setattr(movie.os, 'cpu_count', lambda: 1)
    assert movie.PlaybackStore(settings, store).workers == 1
    monkeypatch.setenv('CASM_MONITOR_PLAYBACK_WORKERS', '64')
    assert movie.PlaybackStore(settings, store).workers == 8


def test_manifest_lru_is_byte_bounded_and_keeps_more_than_eight(saved):
    service, *_ = saved
    ids = []
    for hours in (1, 2, 6, 12, 24):
        for inputs in ([2], [8], [18]):
            ids.append(service.manifest(inputs=inputs, window_hours=hours, defer_limits=True)['id'])
    assert len(set(ids)) == 15 and len(service.manifests) == 15
    assert service.manifest_bytes == sum(e['cost'] for e in service.manifests.values())
    service.manifest_limit = 3 * max(e['cost'] for e in service.manifests.values())
    service.manifest(inputs=[2, 8], defer_limits=True)
    assert service.manifest_bytes <= service.manifest_limit and 1 <= len(service.manifests) <= 3
    assert next(reversed(service.manifests)) not in ids  # newest is retained


def test_prepared_movie_does_not_wait_for_another_cold_preparation(saved):
    import threading
    service, *_ = saved
    ready = service.manifest(inputs=[8])
    assert ready['prepared']
    held = threading.Event(); release = threading.Event()
    def cold():
        with service.lock:
            held.set(); release.wait(5)
    worker = threading.Thread(target=cold); worker.start()
    try:
        assert held.wait(5)
        import time
        started = time.monotonic()
        assert service.prepare(ready['id']) is ready
        assert time.monotonic() - started < .5
        with pytest.raises(HTTPException) as exc:
            service.prepare('missing')
        assert exc.value.status_code == 410
    finally:
        release.set(); worker.join()


def test_retention_edge_is_left_out_and_stated(saved, store, monkeypatch):
    import dataclasses, time
    service, z, times, _ = saved
    edge = times[0] + 2000.
    ttl_days = (time.time() + movie.EDGE_MARGIN_S - edge) / 86400
    settings = dataclasses.replace(service.settings, shard_ttl_days={STREAM_AVG8: ttl_days})
    guarded = movie.PlaybackStore(settings, store)
    m = guarded.manifest(inputs=[2], defer_limits=True)
    boundary = (np.floor(edge / movie.GRID_S) + 1) * movie.GRID_S
    assert m['retained_start'] == pytest.approx(boundary, abs=1e-6)
    assert m['times'] == [t for t in times.tolist() if t >= m['retained_start']]
    assert m['native_available_start'] == times[0] and m['first_frame'] == 0
    plain = service.manifest(inputs=[2], defer_limits=True)
    assert plain['times'] == times.tolist() and plain['retained_start'] == times[0]


def _slow_ready_app(service, settings, store, monkeypatch, failure=None):
    import time
    monkeypatch.setattr(movie, 'READY_HEARTBEAT_S', .05)
    original = movie.PlaybackStore.limits
    def slow(self, *args, **kwargs):
        time.sleep(.3)
        if failure is not None:
            raise failure
        return original(self, *args, **kwargs)
    monkeypatch.setattr(movie.PlaybackStore, 'limits', slow)
    router = APIRouter()
    movie.register_routes(router, settings, store)
    app = FastAPI(); app.include_router(router)
    return app


def test_history_metadata_reports_safe_coverage_without_native_reads(saved, settings, store, monkeypatch):
    _, _, times, _ = saved
    monkeypatch.setattr(movie.PlaybackStore, 'retained_start', lambda *a: times[12])
    monkeypatch.setattr(movie.PlaybackStore, 'cube', lambda *a: pytest.fail('Coverage must read metadata only'))
    router = APIRouter()
    movie.register_routes(router, settings, store)
    app = FastAPI(); app.include_router(router)
    with TestClient(app) as client:
        response = client.get('/array/history')
    assert response.status_code == 200
    assert response.json() == dict(start=times[0], end=times[-1], integration_s=DT_S, retained_start=times[12])


@pytest.mark.parametrize('gzip_ok', [True, False])
def test_slow_preparation_streams_heartbeats_then_the_manifest(saved, settings, store, monkeypatch, gzip_ok):
    service, *_ = saved
    app = _slow_ready_app(service, settings, store, monkeypatch)
    headers = {'accept-encoding': 'gzip' if gzip_ok else 'identity'}
    with TestClient(app) as client:
        pending = client.get('/array/playback', params=dict(inputs='8', defer_limits=True)).json()
        r = client.get('/array/playback-ready', params=dict(id=pending['id']), headers=headers)
    assert r.status_code == 200 and r.headers['cache-control'] == 'no-store'
    assert r.headers.get('content-encoding') == ('gzip' if gzip_ok else None)
    assert r.text.startswith(' ') and r.json()['prepared'] is True and r.json()['id'] == pending['id']


def test_streamed_preparation_reports_errors_in_band(saved, settings, store, monkeypatch):
    service, *_ = saved
    app = _slow_ready_app(service, settings, store, monkeypatch, HTTPException(409, 'Saved timestamps changed; reopen history'))
    with TestClient(app) as client:
        pending = client.get('/array/playback', params=dict(inputs='8', defer_limits=True)).json()
        r = client.get('/array/playback-ready', params=dict(id=pending['id']))
    assert r.status_code == 200 and r.json() == dict(detail='Saved timestamps changed; reopen history', status=409)


def test_deferred_metadata_starts_download_before_scales(saved, monkeypatch):
    service, z, times, _ = saved
    original = service.cube
    monkeypatch.setattr(service, 'cube', lambda *a: pytest.fail('Metadata must not read native arrays'))
    pending = service.manifest(inputs=[8], mode='auto', defer_limits=True)
    assert pending['prepared'] is False and pending['limits'] == []
    monkeypatch.setattr(service, 'cube', original)
    c = pending['chunks'][0]
    _, values = decode(service.batch(spec_of(c), 'power'))
    np.testing.assert_equal(values[..., 0], z[:c['count'], 3:4].real)
    ready = service.prepare(pending['id'])
    assert ready['prepared'] is True and ready['id'] == pending['id']
    assert ready['times'] == list(times) and ready['limits']
    assert pending['prepared'] is False  # responses already serializing stay immutable
    assert service.manifest(inputs=[8], mode='auto') is ready


def test_oversize_rejected_before_native_reads(saved, monkeypatch):
    service, *_ = saved
    monkeypatch.setattr(service, 'cube', lambda *a: pytest.fail('Oversized request must not read data'))
    with pytest.raises(HTTPException) as exc:
        service.manifest(inputs=[2,8,18], buffer_bytes=1024, defer_limits=True)
    assert exc.value.status_code == 413
    assert not service.manifests


def test_cancelled_scales_are_resumable(saved, monkeypatch):
    import threading
    service, *_ = saved
    service.workers = 1
    pending = service.manifest(inputs=[2,8], defer_limits=True)
    cancelled = threading.Event()
    original = service.chunk_limits
    calls = []
    def finish_chunk(*args):
        calls.append(1)
        value = original(*args)
        cancelled.set()
        return value
    monkeypatch.setattr(service, 'chunk_limits', finish_chunk)
    with pytest.raises(movie.PreparationCancelled):
        service.prepare(pending['id'], cancelled)
    assert len(calls) == 1
    assert service.manifests[pending['id']]['public']['prepared'] is False
    monkeypatch.setattr(service, 'chunk_limits', original)
    assert service.prepare(pending['id'])['prepared'] is True


def test_ready_route_preserves_http_errors(saved, settings, store):
    router = APIRouter()
    movie.register_routes(router, settings, store)
    app = FastAPI(); app.include_router(router)
    with TestClient(app) as client:
        pending = client.get('/array/playback', params=dict(inputs='8',mode='auto',defer_limits=True)).json()
        assert pending['prepared'] is False
        ready = client.get('/array/playback-ready', params=dict(id=pending['id']))
        assert ready.status_code == 200 and ready.json()['prepared'] is True
        assert client.get('/array/playback-ready?id=missing').status_code == 410


def test_scales_and_download_share_one_cube_read(saved, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    service, *_ = saved
    pending = service.manifest(inputs=[8], defer_limits=True)
    spec = service.manifests[pending['id']]['specs'][1]
    entered, release = threading.Event(), threading.Event()
    original = service._read_cube
    calls = []
    def read(*args):
        calls.append(1); entered.set()
        assert release.wait(3)
        return original(*args)
    monkeypatch.setattr(service, '_read_cube', read)
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(service.cube, spec)
        assert entered.wait(3)
        second = pool.submit(service.cube, spec_of(pending['chunks'][1]))
        release.set()
        assert first.result() is second.result()
    assert len(calls) == 1 and not service.cube_flights


def test_manifest_pins_times_keeps_gaps_and_current_membership(saved):
    service,z,times,inputs=saved
    m=service.manifest(inputs=[2,8,18],mode='cross',reference_input=8)
    assert m['pairs']==[(2,8),(8,8),(18,8)]
    np.testing.assert_equal(m['times'],times)
    assert m['times'][40]-m['times'][39]==pytest.approx(2*DT_S)
    assert len(m['freq_mhz'])==384 and len(m['preview_freq_mhz'])==128
    assert [i['beamforming'] for i in m['inputs']]==[False,True,True]
    assert m['lst']==['01:02:03']*72
    assert service.manifest(inputs=[2,8,18],mode='cross',reference_input=8) is m
    assert len(service.manifests)==1 and service.cache_bytes<=movie.CACHE_BYTES


@pytest.mark.parametrize('ref',[2,8,18])
@pytest.mark.parametrize('encoding',['complex','preview'])
def test_chunks_match_static_quantities_and_reference_conjugation(saved,ref,encoding):
    service,z,times,_=saved
    m=service.manifest(inputs=[2,8,18],mode='cross',reference_input=ref)
    ranks={(2,2):0,(2,8):1,(2,18):2,(8,8):3,(8,18):4,(18,18):5}
    expected=np.stack([z[:,ranks[tuple(sorted(p))]].conj() if p[0]>p[1] else z[:,ranks[tuple(p)]] for p in m['pairs']],axis=1)
    assert [c['count'] for c in m['chunks']]==[4,32,31,5]  # absolute grid, actual gap kept
    for c,meta,actual in chunks_of(service,m,encoding):
        wanted=expected[c['first']:c['first']+c['count']]
        assert meta['times']==times[c['first']:c['first']+c['count']].tolist()
        if encoding=='complex':
            np.testing.assert_allclose(actual[...,0]+1j*actual[...,1],wanted,equal_nan=True)
        else:
            v=preview_values(wanted)
            for k,q in enumerate(('real','imag','amp')):
                np.testing.assert_allclose(actual[...,k],v[q],rtol=1e-6,equal_nan=True)


def test_sun_uses_existing_transform_before_conjugation(saved):
    service,z,times,inputs=saved
    m=service.manifest(inputs=[18],mode='cross',reference_input=2,reference='sun')
    c=m['chunks'][1];_,v=decode(service.batch(spec_of(c),'complex'))
    k=slice(c['first'],c['first']+c['count'])
    expected=vis_ops.fringe_stop_sun(z[k,2:3],np.array(m['freq_mhz']),np.array([inputs[0]['position_enu_m'],inputs[2]['position_enu_m']]),[(0,1)],times[k]).conj()
    np.testing.assert_allclose(v[...,0]+1j*v[...,1],expected,rtol=1e-6,atol=1e-7)


@pytest.mark.parametrize("workers", [1, 4])
def test_matrix_is_upper_triangle_with_full_data_spectral_limits(saved, workers):
    service,z,_,_=saved
    service.workers = workers
    m=service.manifest(inputs=[2,8,18],mode='matrix')
    assert m['pairs']==[(2,2),(2,8),(2,18),(8,8),(8,18),(18,18)]
    for k,limits in enumerate(m['limits']):
        for q,values in components(z[:,k]).items():
            finite=values[np.isfinite(values)];lo,hi=limits['spectrum'][q]
            assert np.min(finite)>=lo and np.max(finite)<=hi
        assert limits['dynamic']['phase']==[-np.pi,np.pi]


def test_power_limits_use_real_auto_not_magnitude_and_db_after_averaging(saved):
    service,z,_,_=saved
    m=service.manifest(inputs=[2,8,18],mode='auto')
    for k,source in enumerate([0,3,5]):
        values=z[:,source].real
        valid=values[np.isfinite(values)]
        spectrum=m['limits'][k]['spectrum']
        assert spectrum['power'][0]<=valid.min()<0<valid.max()<=spectrum['power'][1]
        positive=valid[valid>0]
        assert spectrum['power_log'][0]<positive.min()<=positive.max()<spectrum['power_log'][1]
        preview=preview_values(z[:,source:source+1])['real']
        expected=10*np.log10(preview[preview>0])
        np.testing.assert_allclose(m['limits'][k]['dynamic']['power_db'],np.percentile(expected,[2,98]),rtol=1e-6)


def test_binary_budgets_eviction_and_changed_source(saved,monkeypatch):
    import dataclasses
    service,_,_,_=saved
    service.cache_limit = 800000
    m=service.manifest(inputs=[2,8,18],mode='matrix')
    assert service.cache_bytes<=800000
    for c in m['chunks']+m['chunks'][:1]:
        service.batch(spec_of(c),'complex');assert service.cache_bytes<=800000
    spec=spec_of(m['chunks'][1])
    with pytest.raises(HTTPException) as exc:service.batch(spec,'png')
    assert exc.value.status_code==400
    service.chunks.clear();service.cache_bytes=0
    with pytest.raises(HTTPException) as exc:service.batch(dataclasses.replace(spec,v='0'*24),'complex')
    assert exc.value.status_code==409
    with pytest.raises(HTTPException) as exc:service.batch(dataclasses.replace(spec,t1=spec.t1-1),'complex')
    assert exc.value.status_code==409  # a different range is a different content address


def test_power_movie_preserves_signed_native_values_and_prepared_chunks(saved, monkeypatch):
    service,z,times,_=saved
    service.workers = 4
    m=service.manifest(inputs=[2,8,18],mode='auto',include_context=False)
    assert m['first_frame']==0 and m['selection']['include_context'] is False
    def forbidden(*args, **kwargs):
        pytest.fail('Prepared movie must not reread shards when the browser buffers it')
    monkeypatch.setattr(movie.VisStore, 'series', forbidden)
    for c,meta,values in chunks_of(service,m,'power'):
        expected=z[c['first']:c['first']+c['count']][:,[0,3,5]].real
        assert meta['shape']==[len(expected),3,384,1]
        np.testing.assert_equal(values[...,0],expected)
        assert np.any(values<0)  # Power transport must not take abs or clip.


def test_latest_spectrum_manifest_omits_preceding_context(saved, shard_writer):
    service,z,times,_=saved
    end=times[-1]+86400-1000
    shard_writer.write(STREAM_AVG8,z[-1:],t0=end,t1=end,
                       meta=dict(t=[end],inputs=[2,8,18],nchan=384,freq_top_mhz=484.25,chan_bw_mhz=.244140625))
    full=service.manifest(inputs=[2],mode='auto')
    latest=service.manifest(inputs=[2],mode='auto',include_context=False)
    assert latest['data_first_frame']==latest['first_frame'] and len(latest['times'])<len(full['times'])
    assert latest['times'][latest['first_frame']:]==[t for t in full['times'] if t>=latest['start']]
    # Only the rest of the first grid bucket precedes the period.
    assert latest['times'][0]>=np.floor(latest['start']/movie.GRID_S)*movie.GRID_S


def test_power_encoding_rejects_cross_correlations(saved):
    service,_,_,_=saved
    m=service.manifest(inputs=[2,8],mode='cross',reference_input=8)
    with pytest.raises(HTTPException) as exc:
        service.batch(spec_of(m['chunks'][0]),'power')
    assert exc.value.status_code==400


@pytest.mark.parametrize('change',[dict(inputs=[]),dict(inputs=[2,2]),dict(inputs=[99]),dict(span_days=30),
    dict(window_hours=25),dict(fmin=500),dict(end=float('nan')),dict(mode='bad'),dict(reference='cal')])
def test_invalid_selection_refused_before_array_reads(saved,change,monkeypatch):
    service,_,_,_=saved
    monkeypatch.setattr(service,'cube',lambda *a:pytest.fail('Read arrays for invalid request'))
    with pytest.raises(HTTPException):service.manifest(**(dict(inputs=[2])|change))


def test_pinned_chunks_do_not_pick_up_new_shards(saved,shard_writer):
    service,z,times,_=saved
    m=service.manifest(inputs=[2]);service.chunks.clear();service.cache_bytes=0
    later=times[-1]+DT_S
    shard_writer.write(STREAM_AVG8,z[:1],t0=later,meta=dict(t=[later],inputs=[2,8,18],nchan=384,freq_top_mhz=484.25,chan_bw_mhz=.244140625))
    meta,v=decode(service.batch(spec_of(m['chunks'][-1]),'complex'))
    assert len(v)==5 and meta['times'][-1]==times[-1]  # the URL's t1 excludes the new integration
    renewed=service.manifest(inputs=[2])
    assert renewed['id']!=m['id'] and renewed['times'][-1]==later
    assert [c['url'] for c in renewed['chunks'][:-1]]==[c['url'] for c in m['chunks'][:-1]]


def test_metadata_axis_mismatch_rejected_not_filled(saved,store):
    service,_,_,_=saved
    row=store.query('SELECT id,meta FROM shards LIMIT 1')[0]
    meta=json.loads(row['meta']);meta['t']=meta['t'][:-1]
    store.execute('UPDATE shards SET meta=? WHERE id=?',(json.dumps(meta),row['id']))
    with pytest.raises(HTTPException) as exc:service.manifest(inputs=[2])
    assert exc.value.status_code==409


def test_read_only_api_routes(saved,settings,store):
    service,_,_,_=saved
    app=FastAPI();router=APIRouter(prefix='/api/science');movie.register_routes(router,settings,store);app.include_router(router)
    client=TestClient(app)
    before=store.query('SELECT COUNT(*) AS n FROM shards')[0]['n']
    assert client.get('/api/science/array/history').status_code==200
    r=client.get('/api/science/array/playback',params=dict(inputs='2,8',mode='cross',reference_input=18))
    assert r.status_code==200,r.text
    m=r.json();assert m['chunks'][0]['url'].startswith('/api/science/array/playback-chunk?')
    r=client.get(m['chunks'][0]['url']+'&encoding=preview')
    assert r.status_code==200 and r.headers['content-type']=='application/octet-stream'
    assert r.headers['cache-control']=='private, max-age=604800, immutable' and r.headers['vary']=='Accept-Encoding'
    etag=r.headers['etag'];assert etag.startswith('W/"')
    again=client.get(m['chunks'][0]['url']+'&encoding=preview',headers={'if-none-match':etag})
    assert again.status_code==304 and again.headers['etag']==etag and not again.content
    assert client.get(m['chunks'][0]['url']+'&encoding=complex',headers={'if-none-match':etag}).status_code==200
    assert client.post('/api/science/array/playback',json={}).status_code==405
    assert store.query('SELECT COUNT(*) AS n FROM shards')[0]['n']==before

@pytest.mark.parametrize('span',[1,2,3,4,7])
def test_native_history_keeps_all_channels_and_does_not_fill_from_averaged_cache(saved, shard_writer, span):
    service,_,times,_=saved
    native=np.ones((4,6,3072),dtype='complex64')
    native[:,:,1]=-1+2j  # adjacent channels must not cancel or merge
    for i in range(4):
        shard_writer.write('vis_full',native[i],t0=times[i],t1=times[i],meta=dict(
            t=[times[i]],inputs=[2,8,18],nchan=3072,freq_top_mhz=484.375,chan_bw_mhz=125/4096))
    m=service.manifest(inputs=[2,8,18],mode='cross',reference_input=8,resolution='full',span_days=span)
    assert m['native_resolution'] and m['channel_width_mhz']==125/4096
    assert len(m['freq_mhz'])==len(m['preview_freq_mhz'])==3072
    assert m['times']==times[:4].tolist()  # avg8 extends later; do not borrow it
    values=np.concatenate([v for _,_,v in chunks_of(service,m,'complex')])
    assert values.shape==(4,3,3072,2)
    np.testing.assert_array_equal(values[:,0,0,0],1)
    np.testing.assert_array_equal(values[:,0,1,0],-1)
    preview=np.concatenate([v for _,_,v in chunks_of(service,m,'preview')])
    assert preview.shape==(4,3,3072,3)
    np.testing.assert_allclose(preview[:,0,1,2],np.sqrt(5),rtol=1e-6)


def test_native_live_spectra_waterfalls_and_matrix_tiles(saved, shard_writer, monkeypatch):
    from casm_monitor.web import science_array as array
    import gzip
    service,_,times,_=saved
    monkeypatch.setattr(array,'beamforming_membership',lambda *a:dict(status='complete',inputs=[2,8,18]))
    z=np.ones((4,6,3072),dtype='complex64');z[:,:,1]=3+4j
    for i in range(4):
        shard_writer.write('vis_full',z[i],t0=times[i],t1=times[i],meta=dict(
            t=[times[i]],inputs=[2,8,18],nchan=3072,freq_top_mhz=484.375,chan_bw_mhz=125/4096))
    kw=dict(mode='cross',reference_input=8,resolution='full')
    latest=json.loads(gzip.decompress(array.snapshot(service.settings,service.reader,images='none',statistic='latest',**kw)))
    assert len(latest['freq_mhz'])==3072 and latest['samples']==4
    assert latest['t0']==times[0] and latest['integration_s']==DT_S
    assert latest['panels'][0]['spectra']['real']['latest'][:2]==[1,3]
    dynamic=json.loads(gzip.decompress(array.snapshot(service.settings,service.reader,images='amp',**kw)))
    assert dynamic['panels'][0]['images']['amp']['height']==3072
    matrix=json.loads(gzip.decompress(array.pair_snapshot(service.settings,service.reader,pairs=[(2,8)],t0=times[0],t1=times[3],resolution='full')))
    assert matrix['panels'][0]['tile']['height']==3072


def test_overlapping_period_reuses_raw_rows_and_cached_wire(saved, monkeypatch):
    import gzip
    from casm_monitor.web import vis
    service,_,_,_=saved
    first=service.manifest(inputs=[2,8,18],span_days=1)
    def forbidden(*args, **kwargs):
        pytest.fail('Overlapping period must reuse retained source rows')
    monkeypatch.setattr(vis,'load_baseline_rows',forbidden)
    second=service.manifest(inputs=[2,8],span_days=2)
    assert second['id'] != first['id']
    spec=spec_of(second['chunks'][1])
    wire=service.wire(spec,'power',True)
    assert gzip.decompress(wire)==service.batch(spec,'power',True)
    monkeypatch.setattr(service,'batch',forbidden)
    assert service.wire(spec_of(second['chunks'][1]),'power',True) is wire
    assert service.encoded_bytes<=service.encoded_limit
    service.manifests.clear()  # chunks need no manifest session
    assert service.wire(spec,'power',True) is wire


@pytest.mark.parametrize('include_context', [False, True])
@pytest.mark.parametrize('reference', ['raw', 'sun'])
def test_subset_reuses_parent_chunks_and_recomputes_exact_limits(saved, shard_writer, monkeypatch, include_context, reference):
    service,_,old_times,_=saved
    service.workers=4
    times=old_times[-1]+10*86400+np.arange(96)*3600.
    rng=np.random.default_rng(919)
    data=(rng.normal(size=(96,6,384))+1j*rng.normal(size=(96,6,384))).astype('complex64')
    data[:35]*=100  # Old extrema must disappear when the displayed period narrows.
    data[50,1,3]=complex(np.nan,np.nan)
    for base in range(0,96,8):
        shard_writer.write(STREAM_AVG8,data[base:base+8],t0=times[base],t1=times[base+7],
            meta=dict(t=times[base:base+8].tolist(),inputs=[2,8,18],nchan=384,
                      freq_top_mhz=484.25,chan_bw_mhz=.244140625))
    spec=dict(inputs=[2,8,18],mode='cross',reference_input=8,reference=reference,
              include_context=include_context,end=float(times[-1]))
    parent=service.manifest(**spec,span_days=2)
    expected=service.manifest(**spec,span_days=1)
    before=service.cache_bytes
    def forbidden(*args, **kwargs):
        pytest.fail('A contained period must reuse already prepared parent cubes')
    monkeypatch.setattr(movie.VisStore,'series',forbidden)
    child=service.manifest(**spec,span_days=1,reuse_id=parent['id'])
    assert child['id']==parent['id']!=expected['id']
    assert child['times'] is parent['times']
    assert child['limits']==expected['limits']
    assert child['times'][child['data_first_frame']:]==expected['times'][expected['data_first_frame']:]
    assert child['times'][child['first_frame']:]==expected['times'][expected['first_frame']:]
    assert child['chunks'] is parent['chunks']
    # A fresh shorter manifest addresses the same chunks: no download either way.
    assert {c['url'] for c in expected['chunks']}<={c['url'] for c in parent['chunks']}
    assert child['start']==expected['start'] and child['selection']==expected['selection']
    assert parent['selection']['span_days']==2 and parent['first_frame']<child['first_frame']
    assert service.cache_bytes==before
    assert service.manifest(**spec,span_days=1,reuse_id=parent['id']) is child
    # The wire still uses the parent's indices, timestamps and signed components.
    k=max(i for i,c in enumerate(child['chunks']) if c['first']<=child['first_frame'])
    _,actual=decode(service.batch(spec_of(child['chunks'][k]),'complex'))
    np.testing.assert_equal(actual[...,0]+1j*actual[...,1],service.cube(service.manifests[parent['id']]['specs'][k])[0])


@pytest.mark.parametrize('change', [dict(reference='sun'),dict(reference_input=2),dict(inputs=[2,8]),
    dict(fmin=440.),dict(window_hours=12.),dict(include_context=False),dict(end=None)])
def test_subset_hint_cannot_reuse_different_data_selections(saved, change):
    service,_,times,_=saved
    spec=dict(inputs=[2,8,18],mode='cross',reference_input=8,end=float(times[-1]))
    parent=service.manifest(**spec,span_days=2)
    child=service.manifest(**(spec|change),span_days=1,reuse_id=parent['id'])
    assert child['id']!=parent['id'] and child['times'] is not parent['times']


def test_expired_subset_hint_falls_back_to_fresh_manifest(saved):
    service,_,times,_=saved
    spec=dict(inputs=[2,8,18],end=float(times[-1]))
    parent=service.manifest(**spec,span_days=2)
    service.manifests.pop(parent['id'])
    child=service.manifest(**spec,span_days=1,reuse_id=parent['id'])
    assert child['id']!=parent['id'] and child['times'] is not parent['times']


def _routes(settings, store, prefix='/api/science'):
    app = FastAPI(); router = APIRouter(prefix=prefix)
    service = movie.register_routes(router, settings, store); app.include_router(router)
    return TestClient(app), service


@pytest.fixture
def days(saved, shard_writer):
    """Four days of hourly averaged integrations after the base fixture."""
    service, _, old_times, _ = saved
    times = old_times[-1] + 10*86400 + np.arange(96)*3600.
    data = (np.random.default_rng(5).normal(size=(96, 6, 384)) + 1j).astype('complex64')
    for base in range(0, 96, 8):
        shard_writer.write(STREAM_AVG8, data[base:base+8], t0=times[base], t1=times[base+7],
                           meta=dict(t=times[base:base+8].tolist(), inputs=[2, 8, 18], nchan=384,
                                     freq_top_mhz=484.25, chan_bw_mhz=.244140625))
    return service, times


def test_chunk_urls_survive_a_later_end_except_the_newest_bucket(saved):
    service, _, times, _ = saved
    for k in range(60, 72):
        before = service.manifest(inputs=[2, 8], end=float(times[k-1]), defer_limits=True)
        after = service.manifest(inputs=[2, 8], end=float(times[k]), defer_limits=True)
        old, new = [c['url'] for c in before['chunks']], [c['url'] for c in after['chunks']]
        assert old[:-1] == new[:len(old)-1]  # every complete bucket keeps its address
        assert len(set(new) - set(old)) == 1  # the newest bucket, extended or new
        assert before['id'] != after['id']


@pytest.mark.parametrize('include_context', [False, True])
def test_24_and_48_hour_movies_share_chunk_urls(days, include_context):
    service, times = days
    spec = dict(inputs=[2, 8, 18], mode='cross', reference_input=8, end=float(times[-1]), include_context=include_context)
    m24, m48 = service.manifest(**spec, span_days=1), service.manifest(**spec, span_days=2)
    assert m24['id'] != m48['id'] and len(m24['times']) < len(m48['times'])
    assert {c['url'] for c in m24['chunks']} <= {c['url'] for c in m48['chunks']}
    # Same address, same bytes, served from the shared encoded cache.
    url = m24['chunks'][3]['url']
    assert service.wire(spec_of(m24['chunks'][3]), 'complex', True) is service.wire(
        spec_of(next(c for c in m48['chunks'] if c['url'] == url)), 'complex', True)


def test_fresh_server_serves_chunks_it_never_described(saved, settings, store):
    service, z, times, _ = saved
    m = service.manifest(inputs=[2, 8, 18], mode='cross', reference_input=18, defer_limits=True)
    restarted, _ = _routes(settings, store)
    for c in m['chunks']:
        url = c['url'].replace(movie.CHUNK_PATH, '/api/science/array/playback-chunk')
        r = restarted.get(url + '&encoding=complex&shuffle=false')
        assert r.status_code == 200 and r.headers['content-encoding'] == 'gzip'
        meta, values = decode(r.content)
        assert meta['v'] == c['v'] and meta['times'] == m['times'][c['first']:c['first']+c['count']]
        assert meta['pairs'] == [list(p) for p in m['pairs']]
        k = slice(c['first'], c['first'] + c['count'])
        expected = np.stack([z[k, 2], z[k, 4], z[k, 5]], axis=1)  # (2,18) (8,18) (18,18)
        np.testing.assert_array_equal(values[..., 0] + 1j*values[..., 1], expected)


def test_changed_source_gives_409_and_a_deleted_edge_shortens_the_movie(saved, settings, store):
    service, _, times, _ = saved
    client, fresh = _routes(settings, store)
    m = fresh.manifest(inputs=[2], defer_limits=True)
    urls = [c['url'] + '&encoding=complex' for c in m['chunks']]
    # Retention deletes the oldest shard (8 integrations): the chunks it fed are
    # renewable (409/410); later chunks keep their addresses and stay valid.
    first = store.query('SELECT id FROM shards ORDER BY t0 LIMIT 1')[0]['id']
    store.execute('DELETE FROM shards WHERE id=?', (first,))
    assert client.get(urls[0]).status_code in (409, 410)
    assert client.get(urls[1]).status_code == 409
    assert client.get(urls[2]).status_code == 200
    renewed = fresh.manifest(inputs=[2], defer_limits=True)
    assert renewed['times'] == m['times'][8:]
    assert [c['url'] for c in renewed['chunks'][1:]] == [c['url'] for c in m['chunks'][2:]]
    # Republished metadata changes the shard identity: the old address is refused.
    row = store.query('SELECT id, meta FROM shards ORDER BY t0 DESC LIMIT 1')[0]
    meta = json.loads(row['meta']); meta['flags'] = {'republished': True}
    store.execute('UPDATE shards SET meta=? WHERE id=?', (json.dumps(meta), row['id']))
    r = client.get(urls[-1])
    assert r.status_code == 409 and 'changed' in r.json()['detail']
    tampered = urls[2].replace('v=' + m['chunks'][2]['v'], 'v=' + '0'*24)
    assert client.get(tampered).status_code == 409


def test_chunk_whose_shards_are_all_gone_is_410(saved, settings, store):
    service, _, times, _ = saved
    client, fresh = _routes(settings, store)
    m = fresh.manifest(inputs=[2], defer_limits=True)
    store.execute('DELETE FROM shards WHERE t0 <= ?', (times[3],))
    r = client.get(m['chunks'][0]['url'] + '&encoding=complex')
    assert r.status_code == 410 and 'no longer retained' in r.json()['detail']


def test_cached_chunk_survives_source_deletion(saved, store):
    service, _, times, _ = saved
    m = service.manifest(inputs=[2], defer_limits=True)
    spec = spec_of(m['chunks'][0])
    wire = service.wire(spec, 'complex', True)
    store.execute('DELETE FROM shards WHERE t0 <= ?', (times[3],))
    assert service.wire(spec, 'complex', True) is wire  # same content address, same bytes


def _chunk_params(m, **change):
    q = dict(parse_qsl(urlsplit(m['chunks'][1]['url']).query)); q.update(change)
    return {k: v for k, v in q.items() if v is not None}


@pytest.mark.parametrize('change', [
    dict(inputs=','.join(map(str, range(33)))), dict(inputs='2,2'), dict(inputs='300'), dict(inputs='a'), dict(inputs=''),
    dict(inputs='9'), dict(fmin='500'), dict(fmin='nan'), dict(fmax='2000'), dict(resolution='raw'), dict(mode='bad'),
    dict(reference='cal'), dict(v='xyz'), dict(v=None), dict(bucket='1'), dict(t1='1'), dict(t0='inf'),
    dict(mode='cross'), dict(encoding='png'), dict(encoding='power', mode='cross', reference_input='8'),
    dict(id='abc', base='0')])
def test_chunk_parameters_are_validated_before_reads(saved, settings, store, monkeypatch, change):
    service, *_ = saved
    client, fresh = _routes(settings, store)
    m = fresh.manifest(inputs=[2, 8], defer_limits=True)
    monkeypatch.setattr(movie.VisStore, 'series', lambda *a, **k: pytest.fail('Read arrays for an invalid chunk'))
    r = client.get('/api/science/array/playback-chunk', params=_chunk_params(m, **change))
    assert r.status_code in (400, 409, 422), r.text
    assert r.status_code != 409 or change.get('mode') == 'cross'  # cross needs a reference: then the hash fails


def test_chunk_work_is_bounded(saved, settings, store, monkeypatch):
    service, *_ = saved
    client, fresh = _routes(settings, store)
    m = fresh.manifest(inputs=[2, 8, 18], mode='matrix', defer_limits=True)
    monkeypatch.setattr(movie, 'MAX_PAIR_CHANNELS', 6*384 - 1)
    r = client.get(m['chunks'][1]['url'] + '&encoding=complex')
    assert r.status_code == 413
    with pytest.raises(HTTPException) as exc:
        fresh.manifest(inputs=[2, 8, 18], mode='matrix', window_hours=2, defer_limits=True)
    assert exc.value.status_code == 413
    monkeypatch.setattr(movie, 'MAX_PAIR_CHANNELS', 528*384)
    monkeypatch.setattr(movie, 'MAX_CHUNK_ROWS', 3)
    assert client.get(m['chunks'][1]['url'] + '&encoding=complex').status_code == 409


def test_manifest_chunk_table_and_byte_budget_use_real_counts(saved):
    service, _, times, _ = saved
    m = service.manifest(inputs=[2, 8], mode='cross', reference_input=8, defer_limits=True)
    assert [(c['first'], c['count']) for c in m['chunks']] == [(0, 4), (4, 32), (36, 31), (67, 5)]
    assert all(c['url'].count('v=' + c['v']) == 1 for c in m['chunks'])
    exact = len(times) * 2 * 384 * 2 * 4
    assert service.manifest(inputs=[2, 8], mode='cross', reference_input=8, defer_limits=True,
                            buffer_bytes=exact, encoding='complex')['id'] == m['id']
    with pytest.raises(HTTPException) as exc:
        service.manifest(inputs=[2, 8], mode='cross', reference_input=8, defer_limits=True,
                         buffer_bytes=exact - 1, encoding='complex')
    assert exc.value.status_code == 413


def _native(shard_writer, times, seed=1):
    """One 16-channel native shard per integration, inputs 2, 8 and 18."""
    from casm_monitor.collectors.vis import STREAM_FULL
    rng = np.random.default_rng(seed)
    z = (rng.normal(size=(len(times), 6, 16)) + 1j*rng.normal(size=(len(times), 6, 16))).astype('complex64')
    for k, t in enumerate(times):
        shard_writer.write(STREAM_FULL, z[k:k+1], t0=t, t1=t, meta=dict(t=[float(t)], inputs=[2, 8, 18], nchan=16,
                                                                    freq_top_mhz=484.25, chan_bw_mhz=.244140625*8))
    return z


def _republish(store, offset):
    """Change one shard's metadata, as a re-publication does: its identity changes."""
    row = store.query('SELECT id, meta FROM shards WHERE stream=? ORDER BY t0 DESC LIMIT 1 OFFSET ?',
                      ('vis_full', offset))[0]
    meta = json.loads(row['meta']); meta['flags'] = {'republished': True}
    store.execute('UPDATE shards SET meta=? WHERE id=?', (json.dumps(meta), row['id']))


def test_stale_parent_hint_falls_back_to_a_fresh_manifest(saved, settings, store, shard_writer):
    service, *_ = saved
    times = 1790000000. + np.arange(760)*DT_S  # about 29 hours
    _native(shard_writer, times)
    client, fresh = _routes(settings, store)
    sel = dict(inputs=[2, 8], resolution='full', end=float(times[-1]), window_hours=1.)
    parent = fresh.manifest(**sel, span_days=3)
    fresh.manifest(**sel, span_days=2, reuse_id=parent['id'])
    assert (parent['id'], 2) in fresh.views
    _republish(store, 100)  # inside the last 24 hours
    fresh.chunks.clear(); fresh.encoded.clear(); fresh.cache_bytes = fresh.encoded_bytes = 0
    for _ in range(2):  # a stale parent hint is never trusted again
        view = fresh.manifest(**sel, span_days=1, reuse_id=parent['id'], defer_limits=True)
        assert view['id'] != parent['id']
        assert {client.get(c['url'] + '&encoding=complex').status_code for c in view['chunks']} == {200}
    assert parent['id'] not in fresh.manifests and not [k for k in fresh.views if k[0] == parent['id']]


def test_subset_view_reduction_runs_once_for_concurrent_requests(saved, monkeypatch):
    import threading, time
    service, _, times, _ = saved
    end = float(times[-1])
    parent = service.manifest(inputs=[2, 8], span_days=2, end=end)
    calls = []
    original = movie.PlaybackStore.limits
    def slow(self, *args, **kwargs):
        calls.append(1); time.sleep(.3)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(movie.PlaybackStore, 'limits', slow)
    views = []
    def child():
        views.append(service.manifest(inputs=[2, 8], span_days=1, end=end, reuse_id=parent['id']))
    threads = [threading.Thread(target=child) for _ in range(4)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert len(calls) == 1 and len(views) == 4 and all(v is views[0] for v in views)
    assert views[0]['id'] == parent['id'] and views[0]['selection']['span_days'] == 1


def test_concurrent_requests_for_one_cold_chunk_share_one_encode(saved, settings, store, monkeypatch):
    import threading, time
    service, *_ = saved
    client, fresh = _routes(settings, store)
    m = fresh.manifest(inputs=[2, 8, 18], mode='matrix', defer_limits=True)
    encodes, reads, active = [], [], [0, 0]
    lock = threading.Lock()
    original_encode, original_read = movie.encode_chunk, fresh._read_cube
    def encode(*args, **kwargs):
        with lock:
            encodes.append(1); active[0] += 1; active[1] = max(active)
        time.sleep(.2)
        with lock:
            active[0] -= 1
        return original_encode(*args, **kwargs)
    def read(spec):
        reads.append(spec.bucket); return original_read(spec)
    monkeypatch.setattr(movie, 'encode_chunk', encode)
    monkeypatch.setattr(fresh, '_read_cube', read)
    url = m['chunks'][1]['url'] + '&encoding=complex&shuffle=true'
    replies = [None]*12
    def get(k):
        replies[k] = client.get(url)
    threads = [threading.Thread(target=get, args=(k,)) for k in range(12)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert {r.status_code for r in replies} == {200} and len({r.content for r in replies}) == 1
    assert len(encodes) == 1 and len(reads) == 1
    # Different chunks overlap their reads but never exceed the encode slots.
    encodes.clear(); fresh.encoded.clear(); fresh.encoded_bytes = 0
    threads = [threading.Thread(target=client.get, args=(c['url'] + '&encoding=preview',)) for c in m['chunks']]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert len(encodes) == len(m['chunks']) > movie.ENCODE_SLOTS and active[1] <= movie.ENCODE_SLOTS


def test_old_page_manifest_request_is_told_to_reload(saved, settings, store):
    client, _ = _routes(settings, store)
    params = dict(inputs='2,8', defer_limits='true', buffer_bytes=str(768*1024**2), encoding='complex')
    r = client.get('/api/science/array/playback', params=params)
    # The earlier bundle shows `detail` from any refused manifest request.
    assert r.status_code == 400 and r.json()['detail'] == movie.OUTDATED and 'Reload' in movie.OUTDATED
    r = client.get('/api/science/array/playback', params=dict(params, version=str(movie.FORMAT)))
    assert r.status_code == 200 and r.json()['version'] == movie.FORMAT
    assert client.get('/api/science/array/playback', params=dict(inputs='2,8')).status_code == 200  # API clients


def test_revalidation_follows_the_full_reply_rules(saved, settings, store):
    service, _, times, _ = saved
    client, fresh = _routes(settings, store)
    m = fresh.manifest(inputs=[2, 8], mode='cross', reference_input=8, defer_limits=True)
    url = m['chunks'][-1]['url'] + '&encoding=complex'
    r = client.get(url); etag = r.headers['etag']
    assert client.get(url, headers={'if-none-match': etag}).status_code == 304
    # An invalid encoding is refused before any validator check.
    assert client.get(url.replace('encoding=complex', 'encoding=power'), headers={'if-none-match': '*'}).status_code == 400
    row = store.query('SELECT id, meta FROM shards ORDER BY t0 DESC LIMIT 1')[0]
    meta = json.loads(row['meta']); meta['flags'] = {'republished': True}
    store.execute('UPDATE shards SET meta=? WHERE id=?', (json.dumps(meta), row['id']))
    assert client.get(url, headers={'if-none-match': etag}).status_code == 304  # content still held
    fresh.chunks.clear(); fresh.encoded.clear(); fresh.cache_bytes = fresh.encoded_bytes = 0
    r = client.get(url, headers={'if-none-match': etag})
    assert r.status_code == 409 and 'changed' in r.json()['detail']


def test_vary_names_accept_encoding_once_under_text_compression(saved, settings, store):
    from casm_monitor.web.compression import TextCompression
    service, *_ = saved
    app = FastAPI(); router = APIRouter(prefix='/api/science')
    fresh = movie.register_routes(router, settings, store); app.include_router(router)
    app.add_middleware(TextCompression)
    client = TestClient(app)
    m = fresh.manifest(inputs=[2, 8], defer_limits=True)
    url = m['chunks'][1]['url'] + '&encoding=complex'
    for encoding in ('identity', 'gzip'):
        for r in (client.get(url, headers={'accept-encoding': encoding}),
                  client.get('/api/science/array/playback-ready', params=dict(id=m['id']), headers={'accept-encoding': encoding})):
            assert r.status_code == 200 and r.headers['vary'].lower().count('accept-encoding') == 1, r.headers


def test_sun_validator_follows_used_antenna_positions(saved, settings, store, monkeypatch):
    service, z, times, inputs = saved
    client, fresh = _routes(settings, store)
    sun = dict(inputs=[2, 8], mode='cross', reference_input=18, reference='sun', defer_limits=True)
    raw = dict(sun, reference='raw')
    before, before_raw = fresh.manifest(**sun), fresh.manifest(**raw)
    auto = fresh.manifest(inputs=[2], reference='sun', defer_limits=True)
    url = before['chunks'][1]['url'] + '&encoding=complex'
    assert client.get(url).status_code == 200
    moved = [dict(a) for a in inputs]; moved[2] = dict(moved[2], position_enu_m=[.5, -10, 0])  # input 18
    monkeypatch.setattr(science, 'geometry', lambda *a: ([dict(a) for a in moved], []))
    after = fresh.manifest(**sun)
    assert [c['v'] for c in after['chunks']] != [c['v'] for c in before['chunks']]
    assert [c['v'] for c in fresh.manifest(**raw)['chunks']] == [c['v'] for c in before_raw['chunks']]
    # Input 2's auto Sun values do not use 18's position.
    assert [c['v'] for c in fresh.manifest(inputs=[2], reference='sun', defer_limits=True)['chunks']] == [c['v'] for c in auto['chunks']]
    fresh.chunks.clear(); fresh.encoded.clear(); fresh.cache_bytes = fresh.encoded_bytes = 0
    assert client.get(url).status_code == 409


def test_chunks_never_cross_a_dated_layout_epoch(monkeypatch, settings, store, shard_writer):
    """Real select_layout over two dated layouts; only the layout list and geometry are fixtures."""
    epoch = 20718*86400.  # 2026-09-22 00:00 UTC
    inputs = [dict(packet_idx=i, antenna=i+1, station=s, position_enu_m=p, snap=k, slot='A', adc=0)
              for k, (i, s, p) in enumerate([(2, 'N21E1', [0, 0, 0]), (8, 'N11E1', [3, -5, 0]), (18, 'N01E1', [7, -10, 0])])]
    monkeypatch.setattr(science, 'layouts', lambda: [dict(id='a', date='2026-01-01', path='a'), dict(id='b', date='2026-09-22', path='b')])
    def geometry(path):
        moved = [dict(a) for a in inputs]
        if path == 'a':
            moved[2] = dict(moved[2], position_enu_m=[50, -10, 0])
        return moved, []
    monkeypatch.setattr(science, 'geometry', geometry)
    monkeypatch.setattr(movie, 'beamforming_membership', lambda *a: dict(status='complete', inputs=[8, 18]))
    monkeypatch.setattr(movie, 'sidereal_times', lambda t: ['01:02:03']*len(t))
    times = epoch - 20.5*DT_S + np.arange(760)*DT_S  # the epoch falls inside a bucket
    _native(shard_writer, times)
    client, service = _routes(settings, store)
    # A span that reaches back over the boundary starts at it and says so.
    clipped = service.manifest(inputs=[2, 8], mode='cross', reference_input=18, resolution='full', end=float(times[650]),
                               window_hours=.1, defer_limits=True)
    assert clipped['layout_start'] == epoch and clipped['times'][0] >= epoch and clipped['layout']['id'] == 'b'
    assert 'layout change' in clipped['window_note']
    for k in (657, 692, 720, 755):
        for reference in ('raw', 'sun'):
            m = service.manifest(inputs=[2, 8], mode='cross', reference_input=18, reference=reference, resolution='full',
                                 end=float(times[k]), window_hours=.1, defer_limits=True)
            assert m['times'][0] >= epoch and m['layout']['id'] == 'b'
            assert {client.get(c['url'] + '&encoding=complex').status_code for c in m['chunks'][:2]} == {200}


def test_history_clips_at_the_rebuild_instead_of_refusing(monkeypatch, settings, store, shard_writer):
    """A provisional layout's date clips the window; the manifest says where."""
    from casm_monitor.collectors import rowmap
    epoch = 20718*86400.  # 2026-09-22 00:00 UTC
    rebuilt = dict(id='b', date='2026-09-22', path='b', provisional=True)
    inputs = [dict(packet_idx=i, antenna=i+1, station=s, position_enu_m=None, snap=k, slot='A', adc=0)
              for k, (i, s) in enumerate([(2, 'N21E?'), (8, 'N21E?'), (18, 'N20E?')])]
    monkeypatch.setattr(science, 'layouts', lambda: [dict(id='a', date='2026-01-01', path='a'), rebuilt])
    monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': rebuilt})
    monkeypatch.setattr(science, 'geometry', lambda path: ([dict(a) for a in inputs], []))
    monkeypatch.setattr(science, 'rebuilt_fields', lambda s, layout, reference='raw': {'provisional': {'id': layout['id']}} if layout.get('provisional') else {})
    monkeypatch.setattr(movie, 'beamforming_membership', lambda *a: dict(status='complete', inputs=[]))
    monkeypatch.setattr(movie, 'sidereal_times', lambda t: ['01:02:03']*len(t))
    times = epoch - 20.5*DT_S + np.arange(760)*DT_S
    _native(shard_writer, times)
    client, service = _routes(settings, store)
    m = service.manifest(inputs=[2, 8], mode='cross', reference_input=18, resolution='full', end=float(times[650]),
                         window_hours=.1, defer_limits=True)
    assert m['layout']['id'] == 'b' and m['layout_start'] == epoch and m['times'][0] >= epoch
    assert m['provisional'] == {'id': 'b'}
    with pytest.raises(HTTPException) as refused:
        service.manifest(inputs=[2, 8], mode='cross', reference_input=18, reference='sun', resolution='full',
                         end=float(times[650]), window_hours=.1)
    assert refused.value.status_code == 409


def test_every_chunk_holds_its_own_rows_at_grid_edges_gaps_and_restarts(saved, shard_writer):
    service, *_ = saved
    b0 = (int(1790000000 // movie.GRID_S) + 1) * movie.GRID_S
    # Stamps exactly on grid boundaries, a gap, then a restart with offset stamps.
    times = np.r_[b0 + np.arange(70)*DT_S, b0 + 75*DT_S + 3.7 + np.arange(60)*DT_S]
    z = _native(shard_writer, times)
    seen = {}
    for end_k in (40, 63, 64, 65, 95, 96, 97, 129):
        for window in (.1, 1., 2.):
            for context in (True, False):
                m = service.manifest(inputs=[2, 8, 18], mode='cross', reference_input=8, resolution='full',
                                     end=float(times[end_k]), window_hours=window, include_context=context, defer_limits=True)
                t = np.asarray(m['times'])
                assert m['first_frame'] == np.searchsorted(t, m['start']) and t[-1] == times[end_k]
                assert sum(c['count'] for c in m['chunks']) == len(t)
                for c in m['chunks']:
                    meta, values = decode(service.batch(spec_of(c), 'complex'))
                    assert meta['times'] == m['times'][c['first']:c['first']+c['count']]
                    assert movie.bucket_of(meta['times'][0]) == meta['bucket'] == movie.bucket_of(meta['times'][-1])
                    k = np.searchsorted(times, meta['times'])
                    expected = np.stack([z[k, 1], z[k, 3], z[k, 4].conj()], axis=1)  # (2,8) (8,8) (18,8)
                    np.testing.assert_array_equal(values[..., 0] + 1j*values[..., 1], expected)
                    assert seen.setdefault(c['url'], values.tobytes()) == values.tobytes()


def test_rolling_windows_start_at_a_layout_change_two_hours_back(monkeypatch, settings, store, shard_writer):
    """Default 24 h views clip at a layout start 2 h before the newest shard
    and say so; an explicit range across it is still refused."""
    import gzip
    from casm_monitor.collectors import rowmap
    from casm_monitor.web import science_array, visibility_strips
    epoch = 20718*86400.  # 2026-09-22 00:00 UTC
    rebuilt = dict(id='b', date='2026-09-22', path='b', provisional=True, start=epoch)
    inputs = [dict(packet_idx=i, antenna=9000+i, station=f'N21E{k+1} P1 · A ADC {i}', position_enu_m=None, snap=0,
                   slot='A', adc=i) for k, i in enumerate([2, 8, 18])]
    monkeypatch.setattr(science, 'layouts', lambda: [dict(id='a', date='2026-01-01', path='a'), rebuilt])
    monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': rebuilt})
    monkeypatch.setattr(science, 'geometry', lambda path: ([dict(a) for a in inputs], []))
    monkeypatch.setattr(science, 'rebuilt_fields', lambda s, layout, reference='raw': {})
    monkeypatch.setattr(science_array, 'beamforming_membership', lambda *a: dict(status='unavailable', inputs=[]))
    monkeypatch.setattr(movie, 'beamforming_membership', lambda *a: dict(status='unavailable', inputs=[]))
    monkeypatch.setattr(movie, 'sidereal_times', lambda t: ['01:02:03']*len(t))
    times = epoch + 7200 - np.arange(400)[::-1]*DT_S  # 13 h before to 2 h after the layout start
    _native(shard_writer, times)
    science_array._CACHE.clear()
    body = json.loads(gzip.decompress(science_array.snapshot(settings, store, hours=24, reference_input=8,
                                                             resolution='full', images='none')))
    assert body['t0'] >= epoch and 'layout change' in body['window_note'] and '2.0 h of 24 h' in body['window_note']
    # Strips and playback over the same default window.
    app = FastAPI(); router = APIRouter(prefix='/api/science')
    service = movie.register_routes(router, settings, store)
    visibility_strips.register_routes(router, service); app.include_router(router)
    client = TestClient(app)
    table = client.get('/api/science/array/strips', params=dict(inputs='2,8', mode='cross', reference_input=8))
    assert table.status_code == 200, table.text
    assert table.json()['layout_start'] == epoch and 'layout change' in table.json()['window_note']
    m = service.manifest(inputs=[2, 8], mode='cross', reference_input=8, resolution='full', defer_limits=True)
    assert m['layout_start'] == epoch and m['times'][0] >= epoch
    # An explicit range across the change is refused.
    with pytest.raises(HTTPException) as refused:
        science_array.pair_snapshot(settings, store, pairs=[(2, 8)], t0=epoch - 3600, t1=epoch + 3600, resolution='full')
    assert refused.value.status_code == 400 and 'layout boundary' in refused.value.detail


def test_latest_spectrum_is_not_cut_by_the_window_read_budget(monkeypatch, settings, store, shard_writer):
    """A window that exceeds the read budget is shortened for the mean view;
    the latest spectrum reads two integrations and keeps the whole window."""
    import gzip
    from casm_monitor.collectors import rowmap
    from casm_monitor.web import science_array
    epoch = 20718*86400.
    rebuilt = dict(id='b', date='2026-09-22', path='b', provisional=True, start=epoch)
    inputs = [dict(packet_idx=i, antenna=9000+i, station=f'N21E{k+1} P1 · A ADC {i}', position_enu_m=None, snap=0,
                   slot='A', adc=i) for k, i in enumerate([2, 8, 18])]
    monkeypatch.setattr(science, 'layouts', lambda: [rebuilt])
    monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': rebuilt})
    monkeypatch.setattr(science, 'geometry', lambda path: ([dict(a) for a in inputs], []))
    monkeypatch.setattr(science, 'rebuilt_fields', lambda s, layout, reference='raw': {})
    monkeypatch.setattr(science_array, 'beamforming_membership', lambda *a: dict(status='unavailable', inputs=[]))
    # 50 integrations of 3 autos at 16 channels fit; 200 are saved.
    monkeypatch.setattr(science_array, 'SNAPSHOT_CELLS', 50*3*16)
    times = epoch + 60 + np.arange(200)*DT_S
    _native(shard_writer, times)
    def view(statistic):
        science_array._CACHE.clear()
        return json.loads(gzip.decompress(science_array.snapshot(
            settings, store, hours=24, reference_input=8, resolution='full', images='none', statistic=statistic)))
    mean = view('mean')
    assert 'Window shortened' in mean['window_note']
    latest = view('latest')
    assert 'Window shortened' not in latest.get('window_note', '')
    assert latest['t0'] < mean['t0'] and latest['t1'] == mean['t1'] == times[-1]


def test_rolling_windows_at_the_origin_name_the_first_saved_data(monkeypatch, settings, store, shard_writer):
    """A window reaching back past the origin says where the saved data
    begin; an explicit end at or before the origin is refused."""
    import gzip
    from casm_monitor.collectors import rowmap
    from casm_monitor.web import science_array
    origin = 20718*86400.
    rebuilt = dict(id='b', date='2026-09-22', path='b', provisional=True, start=origin)
    inputs = [dict(packet_idx=i, antenna=9000+i, station=f'N21E{k+1} P1 · A ADC {i}', position_enu_m=None, snap=0,
                   slot='A', adc=i) for k, i in enumerate([2, 8, 18])]
    monkeypatch.setattr(science, 'layouts', lambda: [rebuilt])
    monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': rebuilt, 'index': origin,
                                          'origin': 'the F-engine ID change', 'refusal': 'Monitor data start ...'})
    monkeypatch.setattr(science, 'geometry', lambda path: ([dict(a) for a in inputs], []))
    monkeypatch.setattr(science, 'rebuilt_fields', lambda s, layout, reference='raw': {})
    monkeypatch.setattr(science_array, 'beamforming_membership', lambda *a: dict(status='unavailable', inputs=[]))
    monkeypatch.setattr(movie, 'beamforming_membership', lambda *a: dict(status='unavailable', inputs=[]))
    monkeypatch.setattr(movie, 'sidereal_times', lambda t: ['01:02:03']*len(t))
    times = origin + 3600 + np.arange(30)*DT_S  # saved data begin an hour after the origin
    _native(shard_writer, times)
    science_array._CACHE.clear()
    body = json.loads(gzip.decompress(science_array.snapshot(settings, store, hours=24, reference_input=8,
                                                             resolution='full', images='none')))
    first = rowmap.stamp_pt_utc(times[0])
    assert body['window_note'] == f'Window starts at the first saved data, {first}: {(times[-1] - times[0]) / 3600:.1f} h of 24 h.'
    app = FastAPI(); router = APIRouter(prefix='/api/science')
    service = movie.register_routes(router, settings, store)
    m = service.manifest(inputs=[2, 8], mode='cross', reference_input=8, resolution='full', defer_limits=True)
    assert m['layout_start'] == origin and m['window_note'].startswith(f'Window starts at the first saved data, {first}')
    with pytest.raises(HTTPException) as refused:
        service.manifest(inputs=[2, 8], mode='cross', reference_input=8, resolution='full', end=origin)
    assert refused.value.status_code == 409
