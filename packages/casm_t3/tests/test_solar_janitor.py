"""Synthetic sparse fixtures only. No production paths or services used."""
import copy
import hashlib
import json
import os
from datetime import datetime,timezone
from pathlib import Path

import pytest

pytest.importorskip("casm_io")

from casm_t3 import solar_janitor as sj
from casm_io.filterbank.header import write_sigproc_header

TAG='2026-10-27-19:00:00'
BASE=sj.utc(TAG)


@pytest.fixture(autouse=True)
def no_slack(monkeypatch):
    """The janitor never posts to Slack: any call fails the test."""
    from casm_t3 import alerts
    def forbidden(*a,**k):raise AssertionError('solar janitor must not post to Slack')
    monkeypatch.setattr(alerts,'post_text',forbidden)
    monkeypatch.setattr(alerts,'post_candidate',forbidden)


@pytest.fixture
def setup(tmp_path,monkeypatch):
    roots={k:tmp_path/name for k,name in [('CB','beam_dumps'),('IB','incoh_beam_dumps')]}
    for p in roots.values():p.mkdir()
    output=tmp_path/'solar_filterbanks';output.mkdir()
    monkeypatch.setenv('CASM_SOLAR_FILTERBANKS', str(output))
    monkeypatch.setenv('CASM_BEAM_DIR', str(roots['CB']))
    monkeypatch.setenv('CASM_INCOH_BEAM_DIR', str(roots['IB']))
    state=tmp_path/'state';state.mkdir(mode=0o700);(state/'receipts').mkdir()
    p={'schema':1,'kind':'solar_raw_janitor','dump_beams':[69,79,181],
       'weights_product':'test-product','valid_from_utc':'2026-10-27T07:00:00Z',
       'valid_until_utc':'2026-10-28T07:00:00Z',
       'bind_utc_start_range':['2026-10-27T18:00:00Z','2026-10-28T00:00:00Z'],
       'filterbank_root':str(output),'jobs':[{'id':'daily_ib','beam':'IB','local_date':'2026-10-27',
       'keep_start_utc':'2026-10-27T20:00:00Z','keep_end_utc':'2026-10-27T23:00:00Z'},
       {'id':'later_cb','beam':69,'local_date':'2026-10-27','keep_start_utc':'2026-10-27T22:00:00Z',
        'keep_end_utc':'2026-10-27T23:00:00Z'}]}
    plan_path=tmp_path/'plan.json';plan_path.write_text(json.dumps(p))
    plan=sj.load_plan(plan_path)
    binding={'schema':1,'plan_sha256':plan['_sha256'],'utc_start':TAG,'weights_product':'test-product',
             'writers':{f:{'pid':123,'start_ticks':'1','argv':[]} for f in sj.families(plan)},
             'origins':{f:BASE for f in sj.families(plan)},
             'source_directories':{k:{'dev':r.stat().st_dev,'ino':r.stat().st_ino} for k,r in roots.items()}}
    sj.atomic_json(state/'binding.json',binding)
    return plan,binding,state,roots,output


def part(setup,family='beam_64-127',number=0,*,tag=TAG,changes=None,size_delta=0):
    plan,binding,state,roots,output=setup
    prefix='INCOH_BEAM_DUMP' if family=='beam_Incoherent' else 'BEAM_DUMP'
    first,last=(512,512) if family=='beam_Incoherent' else map(int,family.split('_')[1].split('-'))
    t=sj.utc(tag)+number*sj.PART_SECONDS
    sec=int(t);ps=round((t-sec)*1e12)
    h={prefix+'_DOWNSAMP':1,prefix+'_SAMPS_PER_DUMP':512,prefix+'_DUMPS_PER_FILE':512,
       'BEAM_DUMP_LIST':','.join(map(str,plan['dump_beams'])),'FIRST_BEAM':first,'LAST_BEAM':last,
       'NCHAN':3072,'HDR_SIZE':4096,'TSAMP':1048.576,'FREQ_START':484.375,
       'CHANBW':-.030517578125,'NBIT':16,'NDIM':1,
       'UTC_START':datetime.fromtimestamp(sec,timezone.utc).strftime('%Y-%m-%d-%H:%M:%S'),'PICOSECONDS':ps}
    h.update(changes or {})
    raw=('\n'.join(f'{k} {v}' for k,v in h.items())+'\n').encode().ljust(4096,b'\0')
    root=roots['IB' if family=='beam_Incoherent' else 'CB']
    path=root/f'{family}_{tag}.dat.{number}'
    with path.open('wb') as f:
        f.write(raw);f.truncate(4096+512*512*3072*len(sj.families(plan)[family])*4+size_delta)
    os.utime(path,(BASE-100,BASE-100))
    return path


def engine(setup):
    p,b,s,r,o=setup
    return sj.Janitor(p,b,s,roots=r)


def prime(j,now=BASE+8*sj.PART_SECONDS):
    j.sweep(now=now,check_processes=False)
    return now+61


def test_header_time_advances_not_filename(setup):
    p=part(setup,number=4)
    info=sj.inspect_part(p,setup[0],TAG,BASE)
    assert abs(info.start-(BASE+4*sj.PART_SECONDS))<1e-6


@pytest.mark.parametrize('changes',[{'NCHAN':1},{'TSAMP':2000},{'BEAM_DUMP_DOWNSAMP':4096},
    {'BEAM_DUMP_LIST':'79,69,181'},{'FIRST_BEAM':0},{'PICOSECONDS':10**12},
    {'UTC_START':TAG},{'FREQ_START':468.75},{'NBIT':32}])
def test_bad_header_is_refused(setup,changes):
    p=part(setup,number=4,changes=changes)
    with pytest.raises(sj.Refusal):sj.inspect_part(p,setup[0],TAG,BASE)


@pytest.mark.parametrize('delta',[-1,1,-4096])
def test_partial_or_oversized_parts_refused(setup,delta):
    with pytest.raises(sj.Refusal):sj.inspect_part(part(setup,size_delta=delta),setup[0],TAG)


def test_symlink_and_hardlink_refused(setup):
    p=part(setup);target=p.with_name('retained_original');p.rename(target);p.symlink_to(target)
    with pytest.raises(sj.Refusal):sj.inspect_part(p,setup[0],TAG)
    p.unlink();os.link(target,p)
    with pytest.raises(sj.Refusal):sj.inspect_part(p,setup[0],TAG)


def test_dry_run_stability_newest_and_actual_apply(setup):
    paths=[part(setup,number=i) for i in range(6)]
    j=engine(setup);t=prime(j)
    report=j.sweep(now=t,check_processes=False)
    assert report['counts']['outside_keep_windows']==3
    assert all(p.exists() for p in paths)
    report=j.sweep(now=t,check_processes=False,apply=True)
    assert report['deleted_bytes']==sum(4096+512*512*3072*2*4 for _ in range(3))
    assert all(not p.exists() for p in paths[:3])
    assert all(p.exists() for p in paths[3:])


def test_open_source_protected(setup):
    paths=[part(setup,number=i) for i in range(5)]
    j=engine(setup);t=prime(j)
    with paths[0].open('rb'):
        j.sweep(now=t,check_processes=False,apply=True)
        assert paths[0].exists()
    assert not paths[1].exists()


def test_shared_block_union_and_ib_daytime_protected(setup):
    p,b,s,r,o=setup
    p['jobs'].append({'id':'cb79','beam':79,'_start':BASE+20,'_end':BASE+40})
    p['jobs'][0]['_start']=BASE+20;p['jobs'][0]['_end']=BASE+40
    paths=[part(setup,number=i) for i in range(5)]
    ib=[part(setup,family='beam_Incoherent',number=i) for i in range(5)]
    j=engine(setup);t=prime(j);j.sweep(now=t,check_processes=False,apply=True)
    assert paths[0].exists() and ib[0].exists()
    assert not paths[1].exists() and not ib[1].exists()


def test_older_obs_and_visibility_never_touched(setup):
    paths=[part(setup,number=i) for i in range(5)]
    old=part(setup,number=0,tag='2026-10-26-19:00:00')
    vis=setup[2].parent/'visibilities_64ant';vis.mkdir()
    sentinel=vis/'keep.dat.0';sentinel.write_bytes(b'do not touch')
    before=sentinel.stat()
    j=engine(setup);t=prime(j);j.sweep(now=t,check_processes=False,apply=True)
    assert old.exists() and sentinel.read_bytes()==b'do not touch'
    assert sentinel.stat().st_mtime_ns==before.st_mtime_ns


def test_newer_obs_aborts_all_deletion(setup):
    paths=[part(setup,number=i) for i in range(5)]
    j=engine(setup);t=prime(j)
    part(setup,family='beam_Incoherent',tag='2026-10-27-19:20:00')
    with pytest.raises(sj.Refusal):j.sweep(now=t,check_processes=False,apply=True)
    assert all(p.exists() for p in paths)


def test_changed_plan_or_expiry_aborts(setup):
    j=engine(setup)
    with pytest.raises(sj.Refusal):j.sweep(now=sj.utc('2026-10-29T00:00:00Z'),check_processes=False)
    Path(setup[0]['_path']).write_text('{}')
    with pytest.raises(sj.Refusal):j.sweep(now=BASE+1000,check_processes=False)


def test_atomic_metadata_does_not_overwrite(setup):
    path=setup[2]/'example.json';sj.atomic_json(path,{'a':1})
    with pytest.raises(FileExistsError):sj.atomic_json(path,{'a':2})
    assert json.loads(path.read_text())=={'a':1}


def test_process_identity_and_writer_argv(setup):
    mine=sj.process_identity(os.getpid());assert mine['pid']==os.getpid()
    argv=['/opt/bin/casm_beam_dump','-p',str(setup[3]['CB']/f'beam_64-127_{TAG}.dat'),
          '-c','32','-d','1','-m','512','-n','512','-f','3072','-l','5,15']
    assert sj.writer_matches({'argv':argv},'beam_64-127',TAG,setup[0])
    argv[argv.index('-d')+1]='4096'
    assert not sj.writer_matches({'argv':argv},'beam_64-127',TAG,setup[0])


def test_receipt_requires_complete_verified_native_output(setup):
    plan,binding,state,roots,out=setup
    path=part(setup);info=sj.inspect_part(path,plan,TAG,BASE)
    job={'id':'cb69','beam':69,'_start':BASE,'_end':BASE+2*sj.DT}
    # Avoid roundoff changing ceil at a sample boundary in the fixture.
    job['_end']-=1e-6
    fil=out/'CB69.fil'
    with fil.open('wb') as f:
        write_sigproc_header(f,{'nchans':3072,'nbits':32,'nifs':1,'nbeams':1,'ibeam':69,
            'tsamp':sj.DT,'fch1':484.375,'foff':-.030517578125,'tstart':BASE/86400+40587})
        f.write(b'\0'*(2*3072*4))
    receipt={'schema':1,'plan_sha256':plan['_sha256'],'utc_start':TAG,'weights_product':'test-product','job_id':'cb69',
      'sources':[{**info.fingerprint,'name':info.path.name,'family':info.family,'header_sha256':info.header_sha256}],
      'output':{'path':str(fil),'size':fil.stat().st_size,'sha256':hashlib.sha256(fil.read_bytes()).hexdigest()},
      'sample_intervals':[[0,2]]}
    assert not sj.verify_receipt(receipt,job,info,plan,binding,out,{})
    assert sj.verify_receipt(receipt,job,info,plan,binding,out,{},full_readback=True)
    receipt['certifier']='solar-janitor-v1';receipt['output']['verified_fingerprint']=sj.signature(fil.stat())
    cache={}
    assert sj.verify_receipt(receipt,job,info,plan,binding,out,cache)
    with fil.open('ab') as f:f.write(b'broken')
    assert not sj.verify_receipt(receipt,job,info,plan,binding,out,cache)


def make_receipt(setup,job,path):
    plan,binding,state,roots,out=setup
    info=sj.inspect_part(path,plan,TAG,BASE)
    fil=out/(job['id']+'.fil')
    with fil.open('wb') as f:
        write_sigproc_header(f,{'nchans':3072,'nbits':32,'nifs':1,'nbeams':1,'ibeam':job['beam'],
            'tsamp':sj.DT,'fch1':484.375,'foff':-.030517578125,'tstart':BASE/86400+40587})
        f.write(b'\0'*(2*3072*4))
    receipt={'schema':1,'plan_sha256':plan['_sha256'],'utc_start':TAG,'weights_product':'test-product','job_id':job['id'],
      'sources':[{**info.fingerprint,'name':info.path.name,'family':info.family,'header_sha256':info.header_sha256}],
      'output':{'path':str(fil),'size':fil.stat().st_size,'sha256':hashlib.sha256(fil.read_bytes()).hexdigest()},
      'sample_intervals':[[0,2]]}
    assert sj.verify_receipt(receipt,job,info,plan,binding,out,{},full_readback=True)
    sj.atomic_json(state/'receipts'/f"{job['id']}.json",receipt)
    return receipt


def test_shared_block_requires_every_conversion_receipt(setup):
    p,b,s,r,o=setup
    jobs=[{'id':f'cb{beam}','beam':beam,'_start':BASE,'_end':BASE+2*sj.DT-1e-6} for beam in [69,79]]
    p['jobs'].extend(jobs)
    paths=[part(setup,number=i) for i in range(5)]
    make_receipt(setup,jobs[0],paths[0])
    j=engine(setup);t=prime(j)
    j.sweep(now=t,check_processes=False,apply=True,allow_converted=True)
    assert paths[0].exists()
    make_receipt(setup,jobs[1],paths[0])
    j.sweep(now=t+1,check_processes=False,apply=True)  # separately gated
    assert paths[0].exists()
    j.sweep(now=t+2,check_processes=False,apply=True,allow_converted=True)
    assert not paths[0].exists()


def test_changed_part_restarts_stability_period(setup):
    paths=[part(setup,number=i) for i in range(5)]
    j=engine(setup);t=prime(j)
    os.utime(paths[0],(BASE-90,BASE-90))
    result=j.sweep(now=t,check_processes=False,apply=True)
    assert paths[0].exists() and result['counts']['awaiting_stability']==1


def test_plan_change_at_delete_cancels_it(setup):
    paths=[part(setup,number=i) for i in range(5)]
    j=engine(setup);t=prime(j);calls=[]
    def authorization():
        calls.append(1)
        if len(calls)==2:Path(setup[0]['_path']).write_text('{}')
    with pytest.raises(sj.Refusal):j.sweep(now=t,check_processes=False,apply=True,authorize=authorization)
    assert all(p.exists() for p in paths)


def test_replaced_source_directory_refused(setup):
    j=engine(setup);r=setup[3]['CB'];r.rename(r.with_name('old_raw'));r.mkdir()
    with pytest.raises(sj.Refusal):j.sweep(now=BASE+1000,check_processes=False)


def test_low_space_does_not_override_science_protection(setup,monkeypatch):
    p,b,s,r,o=setup
    p['jobs'].append({'id':'cb69','beam':69,'_start':BASE,'_end':BASE+50})
    paths=[part(setup,number=i) for i in range(5)]
    j=engine(setup);t=prime(j)
    class FS:f_bavail=1;f_frsize=4096
    monkeypatch.setattr(sj.os,'statvfs',lambda root:FS())
    result=j.sweep(now=t,check_processes=False,apply=True)
    assert result['low_space'] and paths[0].exists()
    assert 'LOW_SPACE_OPERATOR_ACTION_REQUIRED' in j.log_path.read_text()


def test_missing_receipt_and_output_never_release_science(setup):
    p,b,s,r,o=setup
    job={'id':'cb69','beam':69,'_start':BASE,'_end':BASE+2*sj.DT-1e-6}
    p['jobs'].append(job)
    paths=[part(setup,number=i) for i in range(5)]
    j=engine(setup);t=prime(j)
    j.sweep(now=t,check_processes=False,apply=True,allow_converted=True)
    assert paths[0].exists()
    receipt=make_receipt(setup,job,paths[0]);Path(receipt['output']['path']).unlink()
    j.sweep(now=t+1,check_processes=False,apply=True,allow_converted=True)
    assert paths[0].exists()


def test_untrusted_receipt_cannot_use_cached_validation(setup):
    p,b,s,r,o=setup
    job={'id':'cb69','beam':69,'_start':BASE,'_end':BASE+2*sj.DT-1e-6}
    path=part(setup);info=sj.inspect_part(path,p,TAG,BASE)
    receipt=make_receipt(setup,job,path);cache={}
    assert sj.verify_receipt(receipt,job,info,p,b,o,cache)
    bad=copy.deepcopy(receipt);bad['sample_intervals']=[[0,1],[2,3]]
    assert not sj.verify_receipt(bad,job,info,p,b,o,cache)
    bad=copy.deepcopy(receipt);bad['sources'][0]['name']=f'beam_64-127_{TAG}.dat.3'
    assert not sj.verify_receipt(bad,job,info,p,b,o,cache)


@pytest.mark.parametrize('change',[{'filterbank_root':'/invalid/visibilities'},
    {'protect_newest':2},{'settle_seconds':0},{'dump_beams':[256]},{'dump_beams':[79,69]},
    {'valid_until_utc':'2026-10-29T07:00:00Z'}])
def test_unsafe_plan_is_rejected(setup,change):
    path=Path(setup[0]['_path']);p=json.loads(path.read_text());p.update(change);path.write_text(json.dumps(p))
    with pytest.raises(sj.Refusal):sj.load_plan(path)


def test_apply_requires_explicit_arm_record(setup,monkeypatch,capsys):
    from casm_t3.apps import solar_janitor as cli
    p,b,s,r,o=setup
    (s/'receipts').chmod(0o700)
    monkeypatch.setattr(sj,'validate_binding',lambda *a,**k:None)
    assert cli.main(['--plan',p['_path'],'--state',str(s),'sweep','--apply','--once'])==2
    assert 'armed.json' in capsys.readouterr().err


def test_metadata_only_check_does_not_scan_sources(setup,monkeypatch):
    from casm_t3.apps import solar_janitor as cli
    def forbidden(*a,**k):raise AssertionError('Unexpected source scan')
    monkeypatch.setattr(sj,'own_processes',forbidden)
    assert cli.main(['--plan',setup[0]['_path'],'check-plan'])==0


def hide(monkeypatch,hidden_pid):
    """Add a same-user process whose descriptors are hidden, like systemd --user on the primary correlator."""
    real_own,real_fd=sj.own_processes,sj.fd_targets
    monkeypatch.setattr(sj,'own_processes',lambda:real_own()+[hidden_pid])
    def fd_targets(pid):
        if pid==hidden_pid:raise PermissionError(13,'Permission denied')
        return real_fd(pid)
    monkeypatch.setattr(sj,'fd_targets',fd_targets)


def test_hidden_same_user_process_is_skipped(setup,monkeypatch):
    hide(monkeypatch,4194000)
    paths=[part(setup,number=i) for i in range(6)]
    j=engine(setup);t=prime(j)
    report=j.sweep(now=t,check_processes=False,apply=True)
    assert 4194000 in report['hidden_processes']
    assert all(not p.exists() for p in paths[:3]) and all(p.exists() for p in paths[3:])
    assert 'skipped_hidden_processes' in j.log_path.read_text()


def test_hidden_bound_writer_fails_closed(setup,monkeypatch):
    hide(monkeypatch,4194000)
    with pytest.raises(sj.Refusal,match='bound writer'):
        sj.open_source_inodes(list(setup[3].values()),{4194000})


def test_low_space_alarm_scales_with_write_rate(setup,monkeypatch):
    plan=setup[0]
    rate=sj.write_rate(plan)
    assert rate==(len(plan['dump_beams'])+1)*3072*4/sj.DT
    big=dict(plan,dump_beams=list(range(40)))
    floor=sj.ALARM_HOURS*3600*sj.write_rate(big)
    assert floor>750e9                     # 41 streams: three hours of writing exceeds 750 GB
    paths=[part(setup,number=i) for i in range(5)]
    j=engine(setup);t=prime(j)
    class FS:f_bavail=int(700e9/4096);f_frsize=4096
    monkeypatch.setattr(sj.os,'statvfs',lambda root:FS())
    report=j.sweep(now=t,check_processes=False)
    assert report['low_space'] and abs(report['hours_to_full_if_halted']-700e9/rate/3600)<0.01


def test_halted_sweep_raises_operator_alarm(setup,monkeypatch,capsys):
    from casm_t3.apps import solar_janitor as cli
    p,b,s,r,o=setup
    (s/'receipts').chmod(0o700)
    monkeypatch.setattr(sj,'validate_binding',lambda *a,**k:None)
    def halt(self,**k):raise sj.Refusal('Newer observation found; explicit rebind required')
    monkeypatch.setattr(sj.Janitor,'sweep',halt)
    assert cli.main(['--plan',p['_path'],'--state',str(s),'sweep','--once'])==2
    err=capsys.readouterr().err
    assert '"alarm": "halt"' in err and 'HALTED' in err and 'BEAM_DUMP_ENABLED' in err
    assert '"ALARM"' in (s/'janitor.jsonl').read_text()



def test_keep_deleting_after_plan_end(setup):
    after=[part(setup,number=i) for i in range(160,166)]        # all past the plan's end (BASE + 12 h)
    window=part(setup,number=40)                                  # inside beam 69's keep window, no receipt
    j=engine(setup);late=BASE+170*sj.PART_SECONDS
    with pytest.raises(sj.Refusal):j.sweep(now=late,check_processes=False)   # default: halt at the end
    j.sweep(now=late,check_processes=False,keep_deleting_after_end=True)       # stability pass
    report=j.sweep(now=late+61,check_processes=False,apply=True,keep_deleting_after_end=True)
    assert report['counts']['after_plan_end']==3 and report['counts']['protected_newest']==3
    assert all(not p.exists() for p in after[:3]) and all(p.exists() for p in after[3:])
    assert window.exists()


def test_keep_rule_never_opens_before_plan_start(setup):
    p,b,s,r,o=setup
    with pytest.raises(sj.Refusal):
        sj.validate_binding(p,b,p['_start']-10,check_processes=False,after_end=True)


def test_keep_deleting_needs_matching_arming(setup):
    from casm_t3.apps import solar_janitor as app
    p,b,s,r,o=setup
    assert not app.keep_deleting(s,p,b)
    arm={'schema':1,'plan_sha256':p['_sha256'],'utc_start':b['utc_start'],'outside_windows':True,
         'allow_converted':True,'keep_deleting_after_plan_ends':True}
    sj.atomic_json(s/'armed.json',arm)
    assert app.keep_deleting(s,p,b)
    assert not app.keep_deleting(s,p,{**b,'utc_start':'2026-10-27-20:00:00'})


@pytest.mark.parametrize("extra,expect",[([],True),(['--halt-at-plan-end'],False)])
def test_arming_keeps_deleting_by_default(setup,monkeypatch,capsys,extra,expect):
    from casm_t3.apps import solar_janitor as app
    p,b,s,r,o=setup
    writer=next(iter(b['writers'].values()));(s/'receipts').chmod(0o700)
    monkeypatch.setattr(app.time,'time',lambda:BASE+1000)
    monkeypatch.setattr(sj,'process_identity',lambda pid:writer)
    monkeypatch.setattr(sj,'writer_matches',lambda *a,**k:True)
    rc=app.main(['--plan',p['_path'],'--state',str(s),'arm','--confirm-observation',b['utc_start'],
              '--confirm-plan-sha256',p['_sha256'],'--allow-converted',*extra])
    assert rc==0, capsys.readouterr()
    assert json.loads((s/'armed.json').read_text())['keep_deleting_after_plan_ends'] is expect


def test_transient_units_get_the_callers_site_settings(tmp_path,monkeypatch):
    from casm_t3.apps import solar_janitor as app
    site=tmp_path/'site.toml'
    monkeypatch.setenv('CASM_SITE_CONFIG',str(site))
    monkeypatch.setenv('CASM_VOLTAGE_MOUNT',str(tmp_path/'raw'))
    options=app.site_env()
    assert f'--setenv=CASM_SITE_CONFIG={site}' in options
    assert '--setenv=CASM_VOLTAGE_MOUNT' in options
    assert all(o.startswith('--setenv=CASM_') for o in options)
