"""``spectra_only`` boards: read for spectra like ``up``, never timed, streamed or correlated.

Board J on the test map (TX off, outside the common telescope-time frame) is
the case; the repo map is in test_snap_board_grading. Fixtures and mocks only:
nothing here contacts a board or the SNAP gateway.
"""
import dataclasses
import importlib.util
import json
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from casm_monitor import snapmap
from casm_monitor.collectors import rowmap
from casm_monitor.collectors import vis as vis_collector
from tests.rebuild import maps
from casm_monitor.config import load_settings
from casm_monitor.jobs import snap_read, snap_timing
from casm_monitor.jobs.snap_read import ingest, parse_npz, ssh_command
from casm_monitor.jobs.snap_timing import accept_baseline, antenna_ips
from casm_monitor.store import ShardWriter, Store
from casm_monitor.web import snap_spectra as module
from casm_monitor.web.snapread import normalise_ips
from casm_monitor.web.snaps import configured_board_table, snap_inventory
from tests.test_snap_read import make_npz
from tests.test_snap_rebuild_map import (FENG, NOW, REINDEXED, SLOTS,
                                         flipped_map, rows)

REPO = Path(__file__).resolve().parents[1]
UP6 = [SLOTS[s] for s in 'ABCDEF']
J = SLOTS['J']
J_PACKETS = set(range(12 * FENG['J'], 12 * FENG['J'] + 12))


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, REPO / 'scripts' / f'{name}.py')
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


@pytest.fixture(autouse=True)
def august_layout(monkeypatch):
    monkeypatch.setattr(rowmap, 'LAYOUT_CSV', maps.shared)


@pytest.fixture
def settings(tmp_path):
    """The test config with J spectra_only (I standby, G H K not up)."""
    base = dataclasses.replace(load_settings(maps.config), snap_layout_csv=maps.shared,
                               store_root=tmp_path / 'store', registry_dir=tmp_path / 'registry',
                               observation_cache_root=tmp_path / 'preview')
    return dataclasses.replace(base, snap_provisional_boards_csv=flipped_map(tmp_path, {'J': 'spectra_only'}))


# -- 1. board map ----------------------------------------------------------
def test_map_accepts_spectra_only_and_still_needs_an_up_board(settings, tmp_path):
    boards = {b.slot: b for b in snapmap.provisional_boards(settings)}
    j = boards['J']
    assert (j.state, j.role, j.polled, j.feng_id) == ('spectra_only', 'antenna', True, FENG['J'])
    assert snapmap.STATES == ('up', 'tx_off', 'spectra_only', 'standby', 'not_up')
    text = maps.boards.read_text()
    only = 'chassis,slot,feng_id,snap_ip,state\n1,J,9,192.0.2.10,spectra_only\n'
    bad = {'lists no board in state up': only,
           "state 'Spectra_only'": text.replace(',J,9,192.0.2.10,,test-J,standby,', ',J,9,192.0.2.10,,test-J,Spectra_only,'),
           "feng_id ''": text.replace(',J,9,192.0.2.10,,test-J,standby,', ',J,,192.0.2.10,,test-J,spectra_only,')}
    for message, content in bad.items():
        assert content != text
        path = tmp_path / 'bad_map.csv'
        path.write_text(content)
        broken = dataclasses.replace(settings, snap_provisional_boards_csv=path)
        with pytest.raises(snapmap.BoardMapError, match=message):
            snapmap.all_boards(broken)
    # The shared map (no provisional block) reads the state the same way.
    shared = tmp_path / 'casm_snap_map.csv'
    shared.write_text('chassis,slot,feng_id,snap_ip,state\n1,A,0,192.0.2.1,up\n'
                      '1,J,9,192.0.2.10,spectra_only\n1,I,10,192.0.2.9,standby\n')
    plain = [(b.ip, b.state, b.polled) for b in snapmap.read_snap_map(shared)]
    assert plain == [('192.0.2.1', 'up', True), ('192.0.2.10', 'spectra_only', True)]


# -- 2. reading ------------------------------------------------------------
def test_reader_contacts_j_like_an_up_board(settings, monkeypatch):
    assert snapmap.board_ips(settings) == UP6 + [J]
    command = ssh_command(settings, snapmap.board_ips(settings))
    assert command[-7:] == UP6 + [J] and f'--budget={settings.snap_per_board_timeout_s:g}' in command
    assert normalise_ips({'ips': [J]}, settings) == [J]  # manual read of J alone
    read, timed = [], []
    monkeypatch.setattr(snap_read, 'load_settings', lambda _config: settings)
    monkeypatch.setattr(snap_read, 'read_boards_remote',
                        lambda s, ips, lease_renew=None: read.append(list(ips)) or {'boards': {}, 'meta': {}})
    monkeypatch.setattr(snap_timing, 'read_remote', lambda s, ips, renew: timed.append(list(ips)) or dict(
        version=1, ts=time.time(), reference_ip=ips[0], boards={ip: dict(state='ok') for ip in ips}))
    out = snap_read.run({'reason': 'scheduled'})
    assert out['status'] == 'ok' and read == [UP6 + [J]]
    assert timed == [UP6]  # the PPS comparison leaves J out
    store = Store(settings.db_path, store_root=settings.store_root)
    try:
        assert set(store.get_watermark('snap_read', 'pps_timing')['boards']) == set(UP6)
    finally:
        store.close()


# -- 3. PPS timing, baseline, events ----------------------------------------
def test_pps_timing_list_and_baseline_exclude_j(settings, monkeypatch):
    assert antenna_ips(settings) == UP6
    store = Store(settings.db_path, store_root=settings.store_root)
    try:
        report = dict(version=1, ts=time.time(), reference_ip=UP6[0],
                      boards={ip: dict(state='ok', delta_ticks='0') for ip in UP6})
        store.set_watermark('snap_read', 'pps_timing', report)
        baseline = accept_baseline(settings, store)
        assert set(baseline['offsets']) == set(UP6) and baseline['reference_ip'] == UP6[0]
        # A report that carried J would not match the timed set.
        store.set_watermark('snap_read', 'pps_timing', dict(report, boards={**report['boards'], J: dict(state='ok', delta_ticks='0')}))
        with pytest.raises(ValueError, match='fresh complete PPS read'):
            accept_baseline(settings, store)
    finally:
        store.close()


def j_read(feng_ids):
    """A parsed J read from the real remote script on a fake board: no PPS
    counted, TX off, and the given F-engine id register."""
    parsed = parse_npz(make_npz(ips=[J]))
    board = parsed['boards'][J]
    board.update(feng_ids_hw=feng_ids, ts=NOW - 30,
                 pps=dict(board.get('pps') or {}, count_pps=0, period_pps=0),
                 ethernet=dict(ts=NOW - 30, ctrl=0, packet_delta=0, elapsed_s=0.25))
    return parsed


@pytest.mark.parametrize('state, mismatch_events', [('spectra_only', 0), ('up', 1)])
def test_no_feng_id_mismatch_event_for_a_board_that_sends_nothing(settings, tmp_path, state, mismatch_events):
    settings = dataclasses.replace(settings, snap_provisional_boards_csv=flipped_map(tmp_path, {'J': state}))
    store = Store(settings.db_path, store_root=settings.store_root)
    try:
        ingest(store, settings, j_read([0]), shards=ShardWriter(store, settings.shards_root))
        kinds = [e['kind'] for e in store.events(limit=100)]
        assert kinds.count('feng_id_mismatch') == mismatch_events
        summary = json.loads(store.query('SELECT summary FROM snap_read_latest WHERE ip = ?', (J,))[0]['summary'])
        assert summary['shard_id'] is not None and summary['feng_id_cfg'] == FENG['J']
    finally:
        store.close()


# -- 4. web: health totals and the spectra view ------------------------------
@pytest.fixture
def web(settings, monkeypatch):
    store = Store(settings.db_path, store_root=settings.store_root)
    shards = ShardWriter(store)
    monkeypatch.setattr(module.time, 'time', lambda: NOW)
    monkeypatch.setattr(module, 'latest_reads', lambda _: {})
    monkeypatch.setattr(module, 'read_latest_vis', lambda _: None)
    readonly = Store(settings.db_path, store_root=settings.store_root, read_only=True)
    app = FastAPI()
    app.include_router(module.build_router(settings, readonly))
    with TestClient(app) as client:
        yield client, store, shards, settings
    readonly.close()
    store.close()


def healthy_core(store, monkeypatch, j_summary):
    """A to F stream, count PPS and match an accepted baseline; J as given."""
    monkeypatch.setattr(module, 'delivery', lambda board, vis, progress, now: (
        dict(state='ok', label='Receiving', ts=NOW - 100, detail='stub', reason='changing'), {}))
    sending = dict(ts=NOW - 10, ctrl=2, packet_delta=1000, elapsed_s=0.25)
    latest = {ip: dict(ts=NOW - 10, programmed=True, shard_id=1, errors={}, ethernet=sending,
                       pps_raw=dict(period_pps=250_000_000, count_pps=100)) for ip in UP6}
    latest[J] = j_summary
    monkeypatch.setattr(module, 'latest_reads', lambda _: latest)
    store.set_watermark('snap_read', 'pps_timing', dict(
        version=1, ts=NOW - 60, reference_ip=UP6[0],
        boards={ip: dict(state='ok', delta_ticks='0', tt_before=1000, period_ticks=250_000_000,
                         detail='TT offset 0 ticks') for ip in UP6}))
    store.set_watermark('snap_read', 'pps_baseline', dict(
        version=1, accepted_at=NOW - 3600, measured_at=NOW - 3700, reference_ip=UP6[0],
        offsets={ip: '0' for ip in UP6}))


NO_PPS_TX_OFF = dict(ts=NOW - 10, programmed=True, shard_id=2, errors={},
                     ethernet=dict(ts=NOW - 10, ctrl=0, packet_delta=0, elapsed_s=0.25),
                     pps_raw=dict(period_pps=0, count_pps=0))


def test_health_totals_stay_over_up_boards_and_j_is_neutral(web, monkeypatch):
    client, store, _, _ = web
    healthy_core(store, monkeypatch, NO_PPS_TX_OFF)
    out = client.get('/api/snap-workspace/health').json()
    for key in ('streaming', 'pps', 'timing'):
        assert out[key] == dict(state='ok', ok=6, total=6), key
    boards = {b['ip']: b for b in out['boards']}
    assert list(boards) == UP6 + [J]
    j = boards[J]
    assert j['state'] == 'spectra_only' and j['slot'] == 'J'
    for key in ('streaming', 'transmit_status', 'pps_status', 'timing_status'):
        assert (j[key]['state'], j[key]['label']) == ('not_graded', 'Spectra only'), key
    assert j['acquisition_status']['state'] == 'ok' and j['control_status'] == 'ok'
    # The same no-PPS, TX-off read on an up board would need attention.
    assert boards[UP6[0]]['timing_status']['state'] == 'ok'


def test_j_read_errors_still_show(web, monkeypatch):
    client, store, _, _ = web
    healthy_core(store, monkeypatch, dict(ts=NOW - 10, programmed=None, shard_id=None,
                                          errors={'connect': 'timed out after 60 s'}))
    out = client.get('/api/snap-workspace/health').json()
    j = next(b for b in out['boards'] if b['ip'] == J)
    assert j['control_status'] == 'unavailable' and j['acquisition_status']['state'] == 'unknown'
    assert out['streaming']['total'] == out['pps']['total'] == out['timing']['total'] == 6
    view = client.get('/api/snap-workspace/spectra').json()
    card = next(b for b in view['boards'] if b['ip'] == J)
    assert card['latest_errors'] == {'connect': 'timed out after 60 s'} and card['control_status'] == 'unavailable'


def save(shards, ip, ts):
    return shards.write('snap_read', np.full((12, 4096), 1e-6, dtype='float32'), t0=ts,
                        meta={'ip': ip, 'eq_epoch': 'e1', 'fft_shift': 3})


def test_spectra_api_lists_j_after_f_with_state_and_inputs(web, monkeypatch):
    client, store, shards, settings = web
    for k, ip in enumerate(UP6):  # one pass, one t0 per board (a repeated t0 is a replay)
        save(shards, ip, NOW - 160 + 10 * k)
    first = save(shards, J, REINDEXED + 600)
    save(shards, J, NOW - 100)
    healthy_core(store, monkeypatch, NO_PPS_TX_OFF)
    out = client.get('/api/snap-workspace/spectra').json()
    assert [b['slot'] for b in out['boards']] == list('ABCDEFJ')
    assert all(b['spectra_db'] is not None for b in out['boards'])
    j = out['boards'][-1]
    assert j['state'] == 'spectra_only' and j['ts'] == NOW - 100
    assert len(j['inputs']) == 12 and [i['adc'] for i in j['inputs']] == list(range(12))
    assert [j['inputs'][a]['label'] for a in (3, 8, 9)] == [
        'J · C01E1 P2 · ADC 3', 'J · S02E1 P1 · ADC 8', 'J · S02E1 P2 · ADC 9']
    assert j['inputs'][0]['wiring'] == 'No antenna connected'
    assert (j['pps_status']['state'], j['streaming']['state']) == ('not_graded', 'not_graded')
    assert J not in {b['ip'] for b in out['not_read']}
    # History starts at J's first read.
    trend = client.get('/api/snap-workspace/spectra-trend', params={'ip': J, 'adc': 3}).json()
    assert [p['ts'] for p in trend['points']] == [REINDEXED + 600, NOW - 100]
    catalog = client.get('/api/snap-workspace/spectra-catalog', params={'day': '2026-12-20'}).json()
    assert any(J in group['boards'] for group in catalog['snapshots'])
    snapshot = client.get('/api/snap-workspace/spectra', params={'ids': str(first['id'])}).json()
    assert [b['ip'] for b in snapshot['boards'] if b['ts'] is not None] == [J]
    # The legacy inventory route lists J as a read board with its state.
    card = next(b for b in configured_board_table(settings) if b['ip'] == J)
    assert card['state'] == 'spectra_only' and 'polled' not in card and len(card['inputs']) == 12


def test_figures_draw_j(settings):
    from casm_monitor.figures.snap_figures import _boards_inputs

    picked = _boards_inputs(snap_inventory(settings), 'all12')
    assert [b['slot'] for b, _ in picked] == list('ABCDEFJ')


# -- 5. visibilities and Kafka unchanged -----------------------------------
def identity(layout, settings):
    """Everything a visibility shard records about its inputs under ``layout``."""
    settings = dataclasses.replace(settings, snap_provisional_inputs_csv=layout)
    wired = vis_collector.input_sets(layout)['wired']
    shard = vis_collector.VisCollector._identity(SimpleNamespace(settings=settings), wired)
    adopt = load_script('adopt_index_epoch').expected_identity(settings)
    kafka = rowmap.formula_mapping(rowmap.read_layout(layout))
    return wired, shard, adopt, kafka


def test_vis_and_kafka_identity_do_not_change(settings, tmp_path):
    """J spectra_only and J standby give the same 72-input shard identity,
    so adopt_index_epoch.py and the index_epoch rule keep matching."""
    make = load_script('make_provisional_layout')
    layouts = {}
    for state in ('spectra_only', 'standby'):
        board_map = tmp_path / f'{state}_map.csv'
        board_map.write_text(maps.synced_boards.read_text().replace(',test-J,up,', f',test-J,{state},'))
        layout = tmp_path / state / maps.synced_inputs.name  # same file name: input_map is part of the identity
        layout.parent.mkdir()
        make.main(board_map, layout)
        layouts[state] = layout
    j_rows = [r for r in rows(layouts['spectra_only']) if r['slot'] == 'J']
    assert {r['state'] for r in j_rows} == {'spectra_only'} and len(j_rows) == 12
    now, before = identity(layouts['spectra_only'], settings), identity(layouts['standby'], settings)
    assert now == before
    wired, shard, adopt, kafka = now
    assert len(wired) == 72 and not J_PACKETS & set(wired)
    assert len(shard['corr_inputs']) == 72 and None not in shard['corr_inputs']
    assert sorted(set(shard['slots'])) == list('ABCDEF') and len(shard['adcs']) == 72
    assert set(adopt) == set(wired) and not J_PACKETS & {m['packet_idx'] for m in kafka.values()}
    assert not J_PACKETS & {r['packet_idx'] for r in vis_collector.input_table(layouts['spectra_only'])}
