"""Standalone receiver shares acquisition/history, never core timing or weights."""
import json
from dataclasses import replace
from datetime import datetime, timezone

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytest.importorskip("casm_io")

from casm_monitor.config import load_settings
from casm_monitor.snapmap import BoardMapError, all_boards
from casm_monitor.jobs.snap_timing import antenna_ips
from casm_monitor.jobs.snap_read import ingest, latest_reads, parse_npz
from casm_monitor.web.snapread import normalise_ips
from tests.test_snap_read import make_npz, snap_settings, snap_store
from tests.test_snap_spectra import fixture, save, NOW, IP, module

OR = '203.0.113.7'


def outrigger_client(store, settings):
    app = FastAPI()
    app.include_router(module.build_router(replace(settings, snap_outrigger_ip=OR, snap_outrigger_poll=True), store))
    return TestClient(app)


def test_opt_in_and_validation(tmp_path):
    path = tmp_path/'config.yaml'
    path.write_text('snap: {}\n')
    assert load_settings(path).snap_outrigger_ip is None
    path.write_text('snap:\n  outrigger: {ip: 203.0.113.7, feng_id: 4, adc: 7}\n')
    s = load_settings(path)
    assert (s.snap_outrigger_ip, s.snap_outrigger_feng_id, s.snap_outrigger_adc) == (OR, 4, 7)
    for value in ('{adc: 7}', '{ip: 5}', '{ip: invalid}', '{ip: 203.0.113.7, adc: 12}', '{ip: 203.0.113.7, feng_id: -1}'):
        path.write_text('snap:\n  outrigger: '+value+'\n')
        with pytest.raises(ValueError):
            load_settings(path)


def test_inventory_shares_reader_but_excludes_core_pps(snap_settings):
    s = replace(snap_settings, snap_outrigger_ip=OR, snap_outrigger_poll=True)
    before = antenna_ips(snap_settings)
    assert antenna_ips(s) == before
    boards = all_boards(s)
    assert [b.ip for b in boards] == before + [OR] + list(s.snap_relay_boards)
    assert normalise_ips({'ips':[OR, before[0], OR]}, s) == [OR, before[0]]
    for bad in (replace(s, snap_outrigger_ip=before[0]), replace(s, snap_outrigger_feng_id=0)):
        with pytest.raises(BoardMapError):
            all_boards(bad)


def test_ingest_stores_outrigger_native_spectra(snap_settings, snap_store):
    s = replace(snap_settings, snap_outrigger_ip=OR, snap_outrigger_poll=True)
    parsed = parse_npz(make_npz(ips=[OR]))
    # The archive fixture models board 0; set the getter evidence to OR ID 4.
    parsed['boards'][OR]['feng_ids_hw'] = [4] * 6
    ingest(snap_store, s, parsed)
    out = latest_reads(snap_store)[OR]
    assert out['role'] == 'outrigger' and out['feng_id_cfg'] == 4
    assert out['shard_id'] is not None


def test_live_outrigger_does_not_change_core_streaming_timing_or_membership(fixture, monkeypatch):
    client, store, shards, settings = fixture
    from tests.test_snap_streaming import seed_vis
    seed_vis(fixture, monkeypatch)
    before = client.get('/api/snap-workspace/health').json()
    members = client.get('/api/snap-workspace/beamforming').json()
    client = outrigger_client(store, settings)
    row = save(shards, ip=OR)
    monkeypatch.setattr(module, 'latest_reads', lambda _: {OR:dict(ts=NOW-10,programmed=True,
        shard_id=row['id'], pps_raw=dict(period_pps=250000000,count_pps=100),
        ethernet=dict(ts=NOW-10,ctrl=0,packet_delta=0,elapsed_s=.25))})
    after = client.get('/api/snap-workspace/health').json()
    for key in ('streaming','pps','timing'):
        assert after[key] == before[key]
    assert after['streaming']['ok'] == before['streaming']['ok'] == 1
    assert after['streaming']['total'] == 1
    assert after['streaming']['state'] == 'ok'
    assert after['boards'][0]['streaming']['state'] == 'ok'
    extra = after['boards'][-1]
    assert extra['pps_status']['alignment'] == 'unknown'
    assert extra['pps_status']['state'] == extra['acquisition_status']['state'] == 'ok'
    assert extra['streaming']['state'] == 'attention'
    assert extra['transmit_status']['label'] == 'TX disabled'
    assert client.get('/api/snap-workspace/beamforming').json() == members
    b = client.get('/api/snap-workspace/spectra').json()['boards'][-1]
    assert b['ip'] == OR and len(b['spectra_db'][7]) == 4096
    assert [i['adc'] for i in b['inputs'] if i['show_by_default']] == [7]
    assert b['inputs'][7]['packet_idx'] == 55 and not b['inputs'][7]['in_bf']
    assert not store.list_jobs()
    monkeypatch.setattr(module, 'latest_reads', lambda _: {OR:dict(ts=NOW-10000,
        pps_raw=dict(period_pps=250000000,count_pps=100))})
    stale = client.get('/api/snap-workspace/health').json()['boards'][-1]
    assert stale['pps_status']['state'] == stale['acquisition_status']['state'] == 'unknown'


def test_five_board_saved_reads_and_sixty_adc_playback(fixture):
    client, store, shards, settings = fixture
    ips = [IP, '192.0.2.9', '192.0.2.4', '192.0.2.6', OR]
    settings.snap_map_csv.write_text('chassis,slot,feng_id,snap_ip\n'+''.join(
        f'1,A,{i},{ip}\n' for i,ip in enumerate(ips[:-1])))
    client = outrigger_client(store, settings)
    ids = [save(shards, ts=NOW-100+i, ip=ip)['id'] for i,ip in enumerate(ips)]
    ids_arg = ','.join(map(str,ids))
    response = client.get('/api/snap-workspace/spectra', params={'ids':ids_arg})
    assert response.status_code == 200
    assert [b['shard_id'] for b in response.json()['boards']] == ids
    day = datetime.fromtimestamp(NOW-100,timezone.utc).strftime('%Y-%m-%d')
    catalog = client.get('/api/snap-workspace/spectra-catalog',params={'day':day}).json()
    assert catalog['snapshots'][0]['boards'] == ips
    response = client.get('/api/snap-workspace/spectra-playback-frames',params={
        'frames':ids_arg, 'inputs':','.join(f'{ip}/{adc}' for ip in ips for adc in range(12))})
    assert response.status_code == 200
    size = int.from_bytes(response.content[:4], 'little')
    header = json.loads(response.content[4:4+size])
    assert header['shape'] == [1,60,4096]
    assert not store.list_jobs()
