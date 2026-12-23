from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException

pytest.importorskip("casm_io")

from casm_monitor.web.science import ScienceRequest
from casm_monitor.web.science_recorded import recorded_plan, read_recorded


def fixture(monkeypatch,tmp_path):
    import casm_io.correlator.reader as r
    fmt=SimpleNamespace(nchan=3072,dt_raw_s=137.438953472,ntime_per_file=32,file_duration_s=4398.046511104)
    p=tmp_path/'data.part'; p.write_bytes(b'fixture')
    obs=dict(base_str='fixture',time_start=0,time_end=4398.046511104,fmt=fmt)
    monkeypatch.setattr(r,'discover_observations',lambda *a:[obs])
    monkeypatch.setattr(r,'discover_files',lambda *a:{0:str(p)})
    return fmt


def test_recorded_bounds_before_reader(monkeypatch,tmp_path,settings):
    fixture(monkeypatch,tmp_path)
    req=ScienceRequest(pairs=[(i,i+12) for i in range(6)],t0=0,t1=3601,resolution='recorded')
    with pytest.raises(HTTPException):
        recorded_plan(settings,req,0,3601)


def test_recorded_refuses_current_accumulating_interval(monkeypatch,settings):
    import casm_monitor.web.science_recorded as module
    monkeypatch.setattr(module.time,'time',lambda:1000)
    req=ScienceRequest(pairs=[(8,18)],t0=500,t1=950,resolution='recorded')
    with pytest.raises(HTTPException) as caught:
        recorded_plan(settings,req,500,950)
    assert 'accumulating' in caught.value.detail


@pytest.mark.parametrize('missing', [False, True])
def test_recorded_retains_file_boundaries_and_omits_missing(monkeypatch,tmp_path,settings,missing):
    import casm_io.correlator
    fmt=fixture(monkeypatch,tmp_path)
    req=ScienceRequest(pairs=[(8,18)],t0=0,t1=500,resolution='recorded')
    def read(*args,**kw):
        assert kw['inputs']==[8,18] and kw['workers']==1
        assert kw['data_dir']==str(settings.vis_dir)
        assert 'data_root' not in kw
        z=np.ones((4,3,3),np.complex64)
        z[:,:,1]=2+3j
        if missing:
            z[2]=0
        return SimpleNamespace(vis=z,time_unix=np.arange(4)*fmt.dt_raw_s,freq_mhz=np.array([430,420,410]),metadata={})
    monkeypatch.setattr(casm_io.correlator,'read_visibilities',read)
    z,t,f,ev,omitted=read_recorded(settings,req,0,500)
    assert z.shape==(4-int(missing),1,3) and np.all(z==2+3j)
    np.testing.assert_array_equal(t, np.arange(4)[[0,1,3] if missing else [0,1,2,3]] * fmt.dt_raw_s)
    assert omitted==int(missing) and ev[0]['size']==7


def test_recorded_reads_packet_ids_at_their_file_index(tmp_path, settings, write_vis_file):
    """A real 128-input file where auto k is k: packet ids map through corr_input."""
    import dataclasses
    from datetime import datetime, timezone

    vis_dir = tmp_path / 'vis'
    vis_dir.mkdir()
    write_vis_file(vis_dir / '2026-12-18-12:00:00.dat.0', header=True)
    t0 = datetime(2026, 12, 18, 12, tzinfo=timezone.utc).timestamp()
    local = dataclasses.replace(settings, vis_dir=vis_dir)
    packets = [0, 63, 66, 108]
    req = ScienceRequest(pairs=[(p, p) for p in packets], t0=t0, t1=t0 + 100, fmin=484.0, fmax=484.375,
                         resolution='recorded')
    z, t, f, ev, omitted = read_recorded(local, req, t0, t0 + 100)
    assert z.shape[:2] == (1, 4) and omitted == 0
    np.testing.assert_array_equal(z[0, :, 0].real, [0, 63, 64, 106])  # file index of each packet
    for dropped in (64, 65):
        req = ScienceRequest(pairs=[(63, dropped)], t0=t0, t1=t0 + 100, resolution='recorded')
        with pytest.raises(HTTPException) as refused:
            read_recorded(local, req, t0, t0 + 100)
        assert refused.value.status_code == 409 and f'Input {dropped} is not correlated' in refused.value.detail
