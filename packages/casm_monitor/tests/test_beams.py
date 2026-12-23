"""Read-only beam previews: native values, cleanup races, cache and API boundaries."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytest.importorskip("casm_io")

from casm_monitor.beams import cache, config, node, view, worker
from casm_monitor.web.beams import build_router

OBS='2026-10-28-16:00:00'


def raw_file(root, beams=(69,79), part=0, ib=False, obs=OBS):
    root.mkdir(parents=True,exist_ok=True)
    name='beam_Incoherent' if ib else 'beam_64-127'
    path=root/f'{name}_{obs}.dat.{part}'
    prefix='INCOH_BEAM_DUMP' if ib else 'BEAM_DUMP'
    nd,nb,nc,ns=3,len(beams),3072,8
    h={'HDR_SIZE':4096,'NCHAN':nc,'NDIM':1,'NBIT':16,'TSAMP':100000,
       'UTC_START':obs,'PICOSECONDS':123000000000,'FREQ_START':484.375,
       'CHANBW':-.030517578125,'FIRST_BEAM':64,'LAST_BEAM':127,
       'BEAM_DUMP_LIST':','.join(map(str,beams)),prefix+'_DOWNSAMP':1,
       prefix+'_SAMPS_PER_DUMP':ns,prefix+'_DUMPS_PER_FILE':nd}
    # Independent labelled dimensions catch beam/channel/time transpose errors.
    data=(np.arange(nd)[:,None,None,None]*8+np.arange(ns)[None,None,None,:]
          +np.arange(nb)[None,:,None,None]*10000+np.arange(nc)[None,None,:,None]*2).astype('<f4')
    data[0,0,0,0]=np.nan
    header=''.join(f'{k} {v}\n' for k,v in h.items()).encode().ljust(4096,b'\0')
    with path.open('wb') as f:f.write(header);data.tofile(f)
    os.utime(path,(time.time()-30,)*2)
    return path,data


def test_reduction_matches_native_converter(tmp_path, monkeypatch):
    from casm_io.filterbank.beam_dump import convert_beam_dump
    from casm_io.filterbank.header import read_sigproc_header
    path,data=raw_file(tmp_path/'raw')
    meta,arr=node.reduce_file(path,read_mbps=500)
    assert meta['beams']==[69,79]
    assert arr['mean'].shape==(2,3,384)
    monkeypatch.chdir(tmp_path)
    for i,fil in enumerate(convert_beam_dump([str(path)],'fil',verbose=False)):
        h,offset=read_sigproc_header(fil)
        native=np.fromfile(fil,dtype='<f4',offset=offset).reshape(-1,3072)
        for j,(lo,hi) in enumerate(((0,10),(10,20),(20,24))):
            cells=native[lo:hi].reshape(hi-lo,384,8)
            np.testing.assert_allclose(arr['mean'][i,j],np.nanmean(cells,axis=(0,2)),rtol=1e-6)
            np.testing.assert_allclose(arr['peak'][i,j],np.nanmax(cells,axis=(0,2)))
            np.testing.assert_array_equal(arr['count'][i,j],np.isfinite(cells).sum(axis=(0,2)))
        assert h['tsamp']==pytest.approx(meta['dt'])
    assert arr['edges'][-1]-arr['edges'][0]==pytest.approx(2.4,abs=1e-6)
    assert arr['freq'][0]==pytest.approx(484.375-3.5*.030517578125)


def test_ib_and_incomplete_changed_symlink(tmp_path):
    path,_=raw_file(tmp_path,beams=(0,),ib=True)
    assert node.metadata(path)['beams']==['IB']
    sig=node.signature(path.stat())
    with pytest.raises(ValueError,match='float32'):node.metadata(path,16)
    link=tmp_path/'link';link.symlink_to(path)
    with pytest.raises(ValueError):node.metadata(link)
    with path.open('ab') as f:f.write(b'bad')
    with pytest.raises(ValueError,match='incomplete or changed'):node.reduce_file(path,sig)


def test_snapshot_dynamic_list_newest_guard_and_no_writers(tmp_path):
    root=tmp_path/'raw';proc=tmp_path/'proc';proc.mkdir()
    path,_=raw_file(root,beams=(69,97,117),part=0)
    latest,_=raw_file(root,beams=(69,97,117),part=1)
    p=proc/'123';p.mkdir();(p/'comm').write_text('casm_beam_dump\n')
    argv=['casm_beam_dump','-c','32','-p',str(path).rsplit('.',1)[0]]
    (p/'cmdline').write_bytes(('\0'.join(argv)+'\0').encode())
    snap=node.snapshot((root,),proc)
    assert not snap['errors']
    assert snap['writers'][0]['header']['beams']==[69,97,117]
    assert [f['path'] for f in snap['writers'][0]['files']]==[str(path)]
    (p/'comm').write_text('other\n')
    assert node.snapshot((root,),proc)['writers']==[]


def test_publish_idempotent_coarse_peak_and_source_survives(tmp_path):
    path,_=raw_file(tmp_path/'raw');meta,arr=node.reduce_file(path,read_mbps=500)
    root=tmp_path/'cache';before=path.read_bytes()
    cache.publish(root,'local','one',meta,arr);cache.publish(root,'local','one',meta,arr)
    with cache.connect(root) as db:rows=db.execute('SELECT * FROM parts').fetchall()
    assert len(rows)==2
    with np.load(root/rows[0]['path']) as z:
        np.testing.assert_allclose(z['peak_60'][0],np.nanmax(arr['peak'][0],axis=0))
    cache.prune(root,1,1,now=meta['t1']+86401)
    with cache.connect(root) as db:assert db.execute('SELECT count(*) FROM parts').fetchone()[0]==0
    assert path.read_bytes()==before


def test_gap_preserved_and_peak_not_averaged(tmp_path):
    path,_=raw_file(tmp_path/'raw',beams=(0,),ib=True)
    meta,arr=node.reduce_file(path,read_mbps=500);root=tmp_path/'cache'
    cache.publish(root,'local','first',meta,arr)
    meta={**meta,'part':2,'t0':meta['t0']+10,'t1':meta['t1']+10}
    arr={**arr,'edges':arr['edges']+10}
    cache.publish(root,'local','second',meta,arr)
    with cache.connect(root) as db:rows=[dict(r) for r in db.execute('SELECT * FROM parts ORDER BY t0')]
    t0=rows[0]['t0'];z,freq,_,_=view.aggregate(rows,root,t0,t0+14,390,485,'peak',width=14)
    assert np.isnan(z[4:9]).all()
    assert np.nanmax(z)==np.nanmax(arr['peak'])


def test_api_idle_unknown_disabled_and_validation(tmp_path,monkeypatch):
    cfg=config.BeamSettings(enabled=True,root=tmp_path)
    monkeypatch.setattr(config,'load',lambda:cfg)
    app=FastAPI();app.include_router(build_router());client=TestClient(app)
    assert client.get('/api/beams').json()['status']=='unknown'
    cache.atomic_json(tmp_path/'status.json',{'checked':time.time(),'hosts':{'local':{'writers':[],'errors':[]}},'series':{}})
    assert client.get('/api/beams').json()['status']=='idle'
    cache.atomic_json(tmp_path/'status.json',{'checked':time.time(),'hosts':{'local':{'writers':[],'errors':['SSH failed']}},'series':{}})
    assert client.get('/api/beams').json()['status']=='unknown'
    assert client.get('/api/beams/plot',params={'series':'../raw','t0':0,'t1':10}).status_code==422
    assert client.get('/api/beams/plot',params={'series':'a'*24,'t0':0,'t1':86400,'time_bin':10}).status_code==200
    assert client.get('/api/beams/plot',params={'series':'a'*24,'t0':0,'t1':31*86400,'time_bin':10}).status_code==422
    assert client.get('/api/beams/plots/not-allowed.bin').status_code==404
    cfg=config.BeamSettings(enabled=False,root=tmp_path)
    assert client.get('/api/beams').json()['status']=='disabled'
    assert client.get('/api/beams/plot',params={'series':'0'*24,'t0':0,'t1':10}).status_code==404


def test_render_only_cache_and_stable_artifacts(tmp_path):
    path,_=raw_file(tmp_path/'raw');meta,arr=node.reduce_file(path,read_mbps=500)
    cfg=config.BeamSettings(enabled=True,root=tmp_path/'cache')
    cache.publish(cfg.root,'local','one',meta,arr);path.unlink()
    series=cache.key('local',OBS,meta['family'],69)
    args=(cfg,series,meta['t0'],meta['t1'],390,485,'mean','relative')
    p=view.render(*args);assert p['status']=='ok'
    assert p['id']==view.render(*args)['id']
    assert (cfg.root/'plots'/(p['id']+'.bin')).stat().st_size==p['width']*p['height']*4
    assert len(p['channel_curves'])==5
    assert p['normalisation']=='none'  # No matching IB: retain raw values.
    assert p['scale']=='raw' and p['normalisation_notice']


def test_signed_cb_reference_hover_curves_and_cache_invalidation(tmp_path):
    from PIL import Image
    path,_=raw_file(tmp_path/'raw',beams=(69,))
    meta,arr=node.reduce_file(path,read_mbps=500)
    cfg=config.BeamSettings(enabled=True,root=tmp_path/'cache')
    arr['mean'][:]=np.array([-2.,0.,2.])[None,:,None]
    arr['mean'][:,:,0]=-4  # Negative mean must remain visible.
    arr['mean'][:,:,1]=0   # Zero mean is valid data too.
    arr['mean'][0,1,10]=np.nan
    arr['count'][:]=100;arr['count'][0,1,10]=0
    arr['peak'][:]=20
    cache.publish(cfg.root,'local','cb',meta,arr)
    series=cache.key('local',OBS,meta['family'],69)
    args=(cfg,series,meta['t0'],meta['t1'],390,485,'mean','relative')
    missing=view.render(*args)
    assert missing['scale']=='raw'
    ibmeta={**meta,'family':'beam_Incoherent','beams':['IB']}
    ibarr={**arr,'mean':np.broadcast_to(np.array([4.,8.,12.])[None,:,None],arr['mean'].shape).copy(),
           'peak':np.full_like(arr['mean'],99),'count':np.full_like(arr['count'],100)}
    # Unrelated host/observation IB data cannot normalize this recording.
    cache.publish(cfg.root,'remote.example','wrong-host',ibmeta,ibarr)
    cache.publish(cfg.root,'local','wrong-observation',{**ibmeta,'observation':'other'},ibarr)
    assert view.render(*args)['id']==missing['id']
    cache.publish(cfg.root,'local','ib',ibmeta,ibarr)
    p=view.render(*args)
    assert p['id']!=missing['id'] and p['scale']=='relative'
    assert p['normalisation']=='matched IB mean' and p['normalisation_notice'] is None
    assert p['curve_label']=='CB / mean IB'
    np.testing.assert_allclose(p['normalisers'],8)
    raw=np.fromfile(cfg.root/'plots'/(p['id']+'.bin'),dtype='<f4').reshape(p['width'],p['height'])
    assert (raw[:,0]<0).all() and (raw[:,1]==0).all()
    assert p['palette']=='RdBu_r' and p['limits'][0]==-p['limits'][1]
    with Image.open(cfg.root/'plots'/(p['id']+'.png')) as image:
        grey=np.all(np.asarray(image.convert('RGB'))==[237,240,243],axis=-1).T
    np.testing.assert_array_equal(grey,~np.isfinite(raw))
    # Curves and browser hover use the same stable positive denominator.
    native=(p['freq'][0]-(484.375-(504+3.5)*.030517578125))/.244140625
    curve=p['channel_curves'][0]
    np.testing.assert_allclose(np.array(curve['values'],float),raw[:,round(native)]/8,equal_nan=True)
    assert any(v<0 for v in curve['values'] if v is not None)
    peak=view.render(cfg,series,meta['t0'],meta['t1'],390,485,'peak','relative')
    np.testing.assert_allclose(peak['normalisers'],8)  # Never divide by IB peak.


def test_ib_reference_clips_to_cb_coverage_and_requires_all_recordings(tmp_path):
    path,_=raw_file(tmp_path/'raw',beams=(0,),ib=True)
    meta,arr=node.reduce_file(path,read_mbps=500)
    arr['mean'][:]=np.array([2.,20.,200.])[None,:,None]
    arr['count'][:]=100
    root=tmp_path/'cache';cache.publish(root,'local','ib',meta,arr)
    with cache.connect(root) as db:
        refs=[dict(r) for r in db.execute('SELECT * FROM parts')]
    ref=refs[0];t=meta['t0']
    # Equal half-bin overlaps; the large final IB value lies outside CB coverage.
    intervals={ref['series']:[(t+.5,t+1.5)]}
    normal=view.ib_reference(root,refs,intervals,arr['freq'])
    np.testing.assert_allclose(normal,11)
    assert view.ib_reference(root,refs,{**intervals,'missing-recording':[(t,t+1)]},arr['freq']) is None
    assert view.ib_reference(root,refs,intervals,arr['freq']+.01) is None


def test_invalid_ib_reference_keeps_cb_data_in_raw_units(tmp_path):
    path,_=raw_file(tmp_path/'raw',beams=(69,))
    meta,arr=node.reduce_file(path,read_mbps=500)
    cfg=config.BeamSettings(enabled=True,root=tmp_path/'cache')
    cache.publish(cfg.root,'local','cb',meta,arr)
    ibarr={**arr,'mean':np.zeros_like(arr['mean'])}
    cache.publish(cfg.root,'local','ib',{**meta,'family':'beam_Incoherent','beams':['IB']},ibarr)
    p=view.render(cfg,cache.key('local',OBS,meta['family'],69),meta['t0'],meta['t1'],390,485,'mean','relative')
    assert p['scale']=='raw' and p['curve_label']=='Power (counts)'
    assert p['normalisation']=='none'
    assert all(v is not None for v in p['channel_curves'][0]['values'])


def test_ib_sampling_mismatch_does_not_supply_reference(tmp_path):
    path,_=raw_file(tmp_path/'raw',beams=(69,))
    meta,arr=node.reduce_file(path,read_mbps=500)
    cfg=config.BeamSettings(enabled=True,root=tmp_path/'cache')
    cache.publish(cfg.root,'local','cb',meta,arr)
    cache.publish(cfg.root,'local','ib',{**meta,'family':'beam_Incoherent','beams':['IB'],'dt':meta['dt']*2},arr)
    p=view.render(cfg,cache.key('local',OBS,meta['family'],69),meta['t0'],meta['t1'],390,485,'mean','relative')
    assert p['scale']=='raw' and p['normalisation']=='none'


def test_cached_render_does_not_wait_for_another_render(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    path,_=raw_file(tmp_path/'raw');meta,arr=node.reduce_file(path,read_mbps=500)
    cfg=config.BeamSettings(enabled=True,root=tmp_path/'cache')
    cache.publish(cfg.root,'local','one',meta,arr)
    args=(cfg,cache.key('local',OBS,meta['family'],69),meta['t0'],meta['t1'],390,485,'mean','relative')
    expected=view.render(*args)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with view.LOCK:
            assert pool.submit(view.render,*args).result(timeout=2)==expected


def test_palette_png_preserves_every_rgba_pixel():
    import io
    from PIL import Image
    from matplotlib import colormaps
    # Include every colour boundary, clipping, and the missing-data colour.
    values=np.r_[np.linspace(-1,2,15001),np.nan,np.inf,-np.inf].astype(np.float32)[:,None]
    expected=colormaps['viridis'](np.clip(values,0,1),bytes=True)
    expected[~np.isfinite(values)]=[237,240,243,255]
    image=view.palette_image(values,0,1)
    assert image.mode=='P'
    buf=io.BytesIO();image.save(buf,format='PNG');buf.seek(0)
    np.testing.assert_array_equal(np.asarray(Image.open(buf).convert('RGBA')),expected.transpose(1,0,2))


@pytest.mark.parametrize('statistic',['mean','peak'])
@pytest.mark.parametrize('width',[3,19,100])
def test_aggregate_matches_overlap_integrals(tmp_path,statistic,width):
    # Independent dense overlap matrix: fractional edges, uneven finite
    # counts, overlapping shards, gaps, NaNs and bins finer than the source.
    root=tmp_path; (root/'arrays').mkdir()
    rng=np.random.default_rng(42);rows=[];samples=[]
    freq=np.array([480.,450.,420.])
    for part,edges in enumerate((np.array([.3,1.1,2.6,3.,4.2]),np.array([3.9,5.3,5.8]),np.array([8.1,9.,10.4]))):
        values=rng.uniform(1,10,(len(edges)-1,3)).astype('f4')
        count=rng.integers(0,30,values.shape);values[0,0]=np.nan
        path=f'arrays/{part}.npz';np.savez(root/path,edges=edges,freq=freq,mean=values,peak=values,count=count)
        rows.append({'path':path});samples.append((edges,values,count))
    start,end=.7,9.7;target=np.linspace(start,end,width+1)
    total=np.zeros((width,3));weight=np.zeros_like(total);peak=np.full_like(total,-np.inf)
    for edges,values,count in samples:
        overlap=np.maximum(0,np.minimum(target[1:,None],edges[None,1:])-np.maximum(target[:-1,None],edges[None,:-1]))
        w=overlap[:,:,None]/np.diff(edges)[None,:,None]*count[None,:,:]
        w=np.where(np.isfinite(values)[None,:,:],w,0)
        total+=(w*np.nan_to_num(values)[None,:,:]).sum(axis=1);weight+=w.sum(axis=1)
        peak=np.maximum(peak,np.max(np.where(w>0,values[None,:,:],-np.inf),axis=1))
    expected=np.divide(total,weight,out=np.full_like(total,np.nan),where=weight>0) if statistic=='mean' else peak
    expected[weight==0]=np.nan
    actual,*_=view.aggregate(rows,root,start,end,400,490,statistic,width=width,fixed_grid=True)
    np.testing.assert_allclose(actual,expected,rtol=1e-6,equal_nan=True)


def test_shared_time_bins_align_across_different_beam_windows(tmp_path):
    path,_=raw_file(tmp_path/'raw');meta,arr=node.reduce_file(path,read_mbps=500)
    cfg=config.BeamSettings(enabled=True,root=tmp_path/'cache')
    cache.publish(cfg.root,'local','one',meta,arr)
    t0,t1=meta['t0'],meta['t1']
    plots=[view.render(cfg,cache.key('local',OBS,meta['family'],beam),a,b,390,485,'mean','raw',time_bin=2)
           for beam,a,b in [(69,t0,t1),(79,t0+.7,t1-.3)]]
    for p in plots:
        assert p['display_dt']==2
        assert p['t0']%2==0 and p['t1']%2==0
        assert p['t0']<=p['view_t0']<p['view_t1']<=p['t1']
    assert plots[0]['view_t0']!=plots[1]['view_t0']
    assert plots[0]['freq']==plots[1]['freq']
    with pytest.raises(ValueError,match='Too many'):
        view.render(cfg,'a'*24,t0,t0+10000,390,485,'mean','raw',time_bin=1)


def test_channel_curves_match_offline_solar_normalization():
    # These are the preview bins containing the offline tool's native defaults.
    # A zero channel and an all-NaN time test undefined values and real gaps.
    from casm_vis_analysis.solar_waterfall import plot_dynamic_spectrum
    import matplotlib.pyplot as plt
    meta={'fch1':484.375,'foff':-.030517578125}
    freq=meta['fch1']+(np.array([504,1200,1496,2000])+3.5)*meta['foff']
    raw=np.array([[2,4,0,8],[4,np.nan,0,16],[np.nan]*4,[12,8,0,32]],dtype=np.float32)
    normal,norm,curves=view.channel_power(raw,freq,meta)
    fig=plot_dynamic_spectrum(raw,[1,2,3,4],freq,chans=[0,1,2,3])
    try:
        for c,line in zip(curves,fig.axes[2].lines):
            np.testing.assert_allclose(np.array(c['values'],dtype=float),line.get_ydata(),rtol=1e-6,equal_nan=True)
    finally:plt.close(fig)
    assert curves[0]['label']=='ch 504–511'
    assert all(c['values'][2] is None for c in curves)
    assert np.isnan(normal[:,2]).all()
    assert norm[0]==pytest.approx(6)
    # A frequency zoom does not substitute another channel for an absent one.
    _,_,selected=view.channel_power(raw[:,:1],freq[:1],meta)
    assert [c['label'] for c in selected]==['ch 504–511','Band mean']


def test_collector_retry_no_duplicate_and_disabled(tmp_path,monkeypatch):
    obs = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime('%Y-%m-%d-%H:%M:%S')
    path,_=raw_file(tmp_path/'raw',obs=obs);meta,arr=node.reduce_file(path,read_mbps=500)
    cfg=config.BeamSettings(enabled=True,root=tmp_path/'cache',hosts=('local',),campaign_root=tmp_path/'plans',registry_root=tmp_path/'registry')
    monkeypatch.setattr(config,'load',lambda:cfg)
    calls=[]
    def call(c,h,r):
        calls.append(r['command'])
        if r['command']=='snapshot':
            return json.dumps({'writers':[{'header':meta,'latest_mtime':time.time(),'files':[{'path':str(path),'signature':meta['signature'],'mtime':time.time()}]}],'errors':[],'checked':time.time()}).encode()
        import io
        buf=io.BytesIO();np.savez_compressed(buf,meta=np.array(json.dumps(meta)),**arr);return buf.getvalue()
    monkeypatch.setattr(worker,'call_node',call)
    worker.collect(cfg);worker.collect(cfg)
    assert calls.count('reduce')==1
    assert path.exists()


def test_pointings_follow_latest_part_epoch_and_preserve_ib(tmp_path,monkeypatch):
    from casm_monitor.beams import order
    from casm_t2.weights_registry import Registry
    cb,_=raw_file(tmp_path/'raw');meta,_=node.reduce_file(cb,read_mbps=500)
    ib,_=raw_file(tmp_path/'ib',beams=(0,),ib=True);ibmeta=node.metadata(ib)
    cfg=config.BeamSettings(root=tmp_path/'cache',campaign_root=tmp_path/'plans',registry_root=tmp_path/'registry')
    product={'product_id':'example','alt_deg':[40.]*512,'az_deg':[150.]*512}
    epochs=[]
    def lookup(self,t):epochs.append(t.timestamp());return product,'ok'
    monkeypatch.setattr(Registry,'product_at',lookup)
    snap={'local':{'writers':[{'header':meta},{'header':ibmeta}]}}
    rows=order.order_series(cfg,snap,meta['t0'])
    assert len(epochs)==1
    assert epochs[0]==pytest.approx(meta['t0'],rel=0,abs=1e-6)
    assert all(r.get('alt_deg')==40 for r in rows.values() if r['beam']!='IB')
    assert all(r.get('alt_deg') is None for r in rows.values() if r['beam']=='IB')
    monkeypatch.setattr(Registry,'product_at',lambda self,t:(None,'partial'))
    assert all(r.get('alt_deg') is None for r in order.order_series(cfg,snap,meta['t0']).values())


def test_cached_pointing_visible_after_recording_stops(tmp_path):
    path,_=raw_file(tmp_path/'raw');meta,arr=node.reduce_file(path,read_mbps=500)
    cfg=config.BeamSettings(enabled=True,root=tmp_path/'cache')
    cache.publish(cfg.root,'local','one',meta,arr)
    ident=cache.key('local',OBS,meta['family'],69)
    cache.atomic_json(cfg.root/'status.json',dict(checked=meta['t1'],series={},
        hosts={'local':{'writers':[],'errors':[]}},
        catalog_series={ident:dict(alt_deg=41.2,az_deg=163.4)}))
    result=view.catalog(cfg,24,now=meta['t1'])
    beam=next(b for b in result['series'] if b['series']==ident)
    assert not beam['active'] and beam['alt_deg']==41.2 and beam['az_deg']==163.4


@pytest.mark.parametrize('day,hours',[('2026-03-08',23),('2026-11-01',25),('2026-10-29',24)])
def test_today_uses_ovro_midnight_including_dst(tmp_path,day,hours):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now=datetime.fromisoformat(day+'T12:00:00').replace(tzinfo=ZoneInfo('America/Los_Angeles')).timestamp()
    today=view.catalog(config.BeamSettings(root=tmp_path),720,now=now)['today']
    assert today['date']==day and today['zone']=='America/Los_Angeles'
    assert today['end']-today['start']==hours*3600
    assert datetime.fromtimestamp(today['start'],ZoneInfo(today['zone'])).hour==0


def test_history_groups_only_compatible_pointings():
    base=dict(series='a'*24,observation=OBS,host='local',family='beam_64-127',beam='69',
              dt=.001048576,frequency=[484.375,390.6555],alt_deg=30.,az_deg=150.,
              pointing_product='weights-A',active=False,parts=2,first=100.,last=200.)
    new={**base,'series':'b'*24,'observation':'2026-10-29-20:59:39','active':True,'parts':0,'first':None,'last':None}
    joined=view.combine_history([base,new]);assert len(joined)==1
    assert joined[0]['active'] and joined[0]['parts']==2
    assert joined[0]['first']==100 and joined[0]['last']==200
    assert len(joined[0]['observations'])==2
    assert joined[0]['display_key']==view.combine_history([base])[0]['display_key']
    for changed in ({'pointing_product':'weights-B'},{'az_deg':160.},{'dt':.002},{'frequency':[500,400]}):
        assert len(view.combine_history([base,{**new,**changed}]))==2
    assert len(view.combine_history([{**base,'pointing_product':None},{**new,'pointing_product':None}]))==2


def test_restart_joins_history_preserves_gap_and_validates_api(tmp_path,monkeypatch):
    path,_=raw_file(tmp_path/'raw',beams=(0,),ib=True)
    meta,arrays=node.reduce_file(path,read_mbps=500)
    cfg=config.BeamSettings(enabled=True,root=tmp_path/'cache')
    new={**meta,'observation':'2026-10-28-16:00:10','t0':meta['t0']+10,'t1':meta['t1']+10}
    cache.publish(cfg.root,'local','old',meta,arrays)
    cache.publish(cfg.root,'local','new',new,{**arrays,'edges':arrays['edges']+10})
    ids=[cache.key('local',m['observation'],m['family'],'IB') for m in (meta,new)]
    def details(m):
        return dict(host='local',family=m['family'],beam='IB',observation=m['observation'],
                    dt=m['dt'],frequency=[m['fch1'],m['fch1']+(m['channels']-1)*m['foff']])
    old_info,new_info=details(meta),details(new)
    state=dict(checked=new['t1'],series={ids[1]:new_info},catalog_series=dict(zip(ids,[old_info,new_info])),
               hosts={'local':{'writers':[{}],'errors':[]}})
    cache.atomic_json(cfg.root/'status.json',state)
    entries=view.catalog(cfg,720,now=new['t1'],combine=True)['series']
    assert len(entries)==1 and entries[0]['parts']==2 and entries[0]['active']
    query=dict(series=entries[0]['series'],t0=meta['t0'],t1=new['t1'],time_bin=1,scale='raw')
    monkeypatch.setattr(config,'load',lambda:cfg)
    app=FastAPI();app.include_router(build_router());client=TestClient(app)
    response=client.get('/api/beams/plot',params=query);assert response.status_code==200,response.text
    plot=response.json();values=np.fromfile(cfg.root/'plots'/(plot['id']+'.bin'),dtype='<f4').reshape(plot['width'],plot['height'])
    times=plot['t0']+(np.arange(plot['width'])+.5)*plot['display_dt']
    assert np.isnan(values[(times>meta['t1']+1)&(times<new['t0']-1)]).all()
    assert np.isfinite(values[times<meta['t1']]).any() and np.isfinite(values[times>new['t0']]).any()
    assert client.get('/api/beams/plot',params={**query,'series':','.join(reversed(ids))}).json()['id']==plot['id']
    assert client.get('/api/beams/plot',params={**query,'series':','.join(['a'*24]*65)}).status_code==422
    state['series'][ids[1]]={**new_info,'dt':1.}
    cache.atomic_json(cfg.root/'status.json',state)
    assert client.get('/api/beams/plot',params=query).status_code==409
    state['series'][ids[1]]=new_info;cache.atomic_json(cfg.root/'status.json',state)
    # A conflicting restart must not average two different recordings together.
    with cache.connect(cfg.root,True) as db:
        db.execute('UPDATE parts SET t0=? WHERE series=?',(meta['t0']+1,ids[1]))
    assert client.get('/api/beams/plot',params=query).status_code==409
