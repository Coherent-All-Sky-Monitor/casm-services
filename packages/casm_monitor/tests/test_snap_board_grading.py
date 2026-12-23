"""Board grading after the common sync of A to J, and visibility history
across the growth of the wired set.

``up`` boards (A to F and J) are read, PPS timed, graded on streaming and
correlated; ``tx_off`` boards (G, H, I) are read and PPS timed only;
``spectra_only`` boards are read only. Fixtures and mocks only: nothing here
contacts a board or reads a correlator file outside ``tmp_path``.
"""
import csv
import dataclasses
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytest.importorskip("casm_io")

from casm_monitor import snapmap
from casm_monitor.collectors import rowmap
from casm_monitor.collectors import vis as vis_collector
from tests.rebuild import maps
from casm_monitor.config import load_settings
from casm_monitor.jobs import snap_read, snap_timing
from casm_monitor.jobs.snap_read import ingest
from casm_monitor.jobs.snap_timing import accept_baseline, antenna_ips
from casm_monitor.store import ShardWriter, Store
from casm_monitor.web import science
from casm_monitor.web import snap_spectra as module
from casm_monitor.web.snap_streaming import MAX_SHARD_BYTES
from tests.test_snap_rebuild_map import NOW, SLOTS, rows
from tests.test_snap_spectra_only import identity, j_read, load_script

REPO = Path(__file__).resolve().parents[1]
REINDEXED = 1797661344.0  # 2026-12-19T06:22:24Z
UP = [SLOTS[s] for s in 'ABCDEFJ']
TX_OFF = [SLOTS[s] for s in 'GHI']
# F-engine order, reference first: A B C D E F H(7) G(8) J(9) I(10).
TIMED = [SLOTS[s] for s in 'ABCDEFHGJI']
A_TO_F = list(range(60)) + list(range(72, 84))  # packet_idx of the 72 inputs before the sync
J_PACKETS = list(range(108, 120))  # J ADC 0 to 11; ADC 3, 8 and 9 have antennas
E5 = '2026-12-21-18:13:26'  # last observation before the sync
E6 = '2026-12-22-00:30:00'  # an observation after it


@pytest.fixture(autouse=True)
def august_layout(monkeypatch):
    monkeypatch.setattr(rowmap, 'LAYOUT_CSV', maps.shared)


@pytest.fixture
def settings(tmp_path):
    """The synthetic config and map on a scratch store."""
    return dataclasses.replace(load_settings(maps.synced_config), snap_layout_csv=maps.shared,
                               store_root=tmp_path / 'store', registry_dir=tmp_path / 'registry',
                               observation_cache_root=tmp_path / 'preview', vis_dir=tmp_path / 'vis')


def write_rows(path, table):
    with Path(path).open('w', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=list(table[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(table)
    return path


def presync_map(tmp_path):
    """The map before the common sync: G to J read for spectra only."""
    table = rows(maps.synced_boards)
    for row in table:
        if row['slot'] in 'GHIJ':
            row['state'] = 'spectra_only'
    return write_rows(tmp_path / 'presync_map.csv', table)


def layout_from(tmp_path, board_map, name):
    """Layout generated from ``board_map`` under the deployed file name (the
    file name is part of the shard identity)."""
    out = tmp_path / name / maps.synced_inputs.name
    out.parent.mkdir()
    load_script('make_provisional_layout').main(board_map, out)
    return out


# -- 1. states -----------------------------------------------------------
@pytest.mark.parametrize('state, read, timed, streaming', [
    ('up', True, True, True), ('tx_off', True, True, False), ('spectra_only', True, False, False),
    ('standby', False, False, False), ('not_up', False, False, False), ('tx-off', False, False, False)])
def test_each_state_sets_reads_pps_and_streaming(state, read, timed, streaming):
    assert (state in snapmap.READ_STATES, snapmap.timed(state), snapmap.streaming(state)) == (read, timed, streaming)


def test_unknown_states_fail_closed(settings, tmp_path):
    assert snapmap.STATES == ('up', 'tx_off', 'spectra_only', 'standby', 'not_up')
    for bad in ('tx-off', 'TX_off', 'txoff'):
        path = tmp_path / 'bad_map.csv'
        path.write_text(maps.synced_boards.read_text().replace(',test-G,tx_off,', f',test-G,{bad},'))
        with pytest.raises(snapmap.BoardMapError, match=f"state '{bad}'"):
            snapmap.all_boards(dataclasses.replace(settings, snap_provisional_boards_csv=path))


def test_repo_map_after_the_common_sync(settings):
    states = {r['slot']: r['state'] for r in rows(maps.synced_boards)}
    assert states == {**dict.fromkeys('ABCDEFJ', 'up'), **dict.fromkeys('GHI', 'tx_off'), 'K': 'not_up'}
    boards = snapmap.all_boards(settings)
    assert [(b.slot, b.state) for b in boards] == [
        *[(s, 'up') for s in 'ABCDEF'], ('H', 'tx_off'), ('G', 'tx_off'), ('J', 'up'), ('I', 'tx_off')]
    assert snapmap.board_ips(settings) == TIMED
    assert not set(TIMED) & {b.ip for b in snapmap.unread_boards(settings)}
    assert antenna_ips(settings) == TIMED


# -- 2. reading and PPS timing ----------------------------------------------
def test_reader_reads_and_times_a_to_j(settings, monkeypatch):
    read, timed = [], []
    monkeypatch.setattr(snap_read, 'load_settings', lambda _config: settings)
    monkeypatch.setattr(snap_read, 'read_boards_remote',
                        lambda s, ips, lease_renew=None: read.append(list(ips)) or {'boards': {}, 'meta': {}})
    monkeypatch.setattr(snap_timing, 'read_remote', lambda s, ips, renew: timed.append(list(ips)) or dict(
        version=1, ts=time.time(), reference_ip=ips[0], boards={ip: dict(state='ok') for ip in ips}))
    out = snap_read.run({'reason': 'scheduled'})
    assert out['status'] == 'ok' and read == [TIMED] and timed == [TIMED]


def test_baseline_is_accepted_over_the_ten_timed_boards(settings):
    store = Store(settings.db_path, store_root=settings.store_root)
    try:
        report = dict(version=1, ts=time.time(), reference_ip=TIMED[0],
                      boards={ip: dict(state='ok', delta_ticks='0') for ip in TIMED})
        store.set_watermark('snap_read', 'pps_timing', report)
        baseline = accept_baseline(settings, store)
        assert set(baseline['offsets']) == set(TIMED) and baseline['reference_ip'] == TIMED[0]
        # A report over the six boards timed before the sync is not accepted.
        six = {ip: report['boards'][ip] for ip in TIMED[:6]}
        store.set_watermark('snap_read', 'pps_timing', dict(report, boards=six))
        with pytest.raises(ValueError, match='fresh complete PPS read'):
            accept_baseline(settings, store)
    finally:
        store.close()


@pytest.mark.parametrize('state, mismatch_events', [('tx_off', 0), ('up', 1)])
def test_feng_id_mismatch_only_for_a_board_that_sends(settings, tmp_path, state, mismatch_events):
    path = tmp_path / 'map.csv'
    path.write_text(maps.synced_boards.read_text().replace(',test-J,up,', f',test-J,{state},'))
    settings = dataclasses.replace(settings, snap_provisional_boards_csv=path)
    store = Store(settings.db_path, store_root=settings.store_root)
    try:
        ingest(store, settings, j_read([0]), shards=ShardWriter(store, settings.shards_root))
        kinds = [e['kind'] for e in store.events(limit=100)]
        assert kinds.count('feng_id_mismatch') == mismatch_events
    finally:
        store.close()


# -- 3. health -----------------------------------------------------------
@pytest.fixture
def web(settings, monkeypatch):
    store = Store(settings.db_path, store_root=settings.store_root)
    monkeypatch.setattr(module.time, 'time', lambda: NOW)
    monkeypatch.setattr(module, 'read_latest_vis', lambda _: None)
    monkeypatch.setattr(module, 'delivery', lambda board, vis, progress, now: (
        dict(state='ok', label='Receiving', ts=NOW - 100, detail='stub', reason='changing'), {}))
    readonly = Store(settings.db_path, store_root=settings.store_root, read_only=True)
    app = FastAPI()
    app.include_router(module.build_router(settings, readonly))
    with TestClient(app) as client:
        yield client, store
    readonly.close()
    store.close()


def saved_reads(monkeypatch, store, pps=None, baseline=TIMED):
    """Fresh reads of A to J: up boards send, tx_off boards do not; all count PPS."""
    sending = dict(ts=NOW - 10, ctrl=2, packet_delta=1000, elapsed_s=0.25)
    silent = dict(ts=NOW - 10, ctrl=0, packet_delta=0, elapsed_s=0.25)
    latest = {ip: dict(ts=NOW - 10, programmed=True, shard_id=1, errors={},
                       ethernet=silent if ip in TX_OFF else sending,
                       pps_raw=dict(period_pps=250_000_000, count_pps=100)) for ip in TIMED}
    monkeypatch.setattr(module, 'latest_reads', lambda _: latest)
    store.set_watermark('snap_read', 'pps_timing', dict(
        version=1, ts=NOW - 60, reference_ip=TIMED[0],
        boards={ip: {**dict(state='ok', delta_ticks='0', tt_before=1000, period_ticks=250_000_000,
                            detail='TT offset 0 ticks'), **(pps or {}).get(ip, {})} for ip in TIMED}))
    store.set_watermark('snap_read', 'pps_baseline', dict(
        version=1, accepted_at=NOW - 3600, measured_at=NOW - 3700, reference_ip=TIMED[0],
        offsets={ip: '0' for ip in baseline}))


def test_health_grades_streaming_over_up_and_pps_over_a_to_j(web, monkeypatch):
    client, store = web
    saved_reads(monkeypatch, store)
    out = client.get('/api/snap-workspace/health').json()
    assert out['streaming'] == dict(state='ok', ok=7, total=7)
    assert out['pps'] == dict(state='ok', ok=10, total=10)
    assert out['timing'] == dict(state='ok', ok=10, total=10)
    boards = {b['ip']: b for b in out['boards']}
    assert set(boards) == set(TIMED)
    for ip in UP:
        assert boards[ip]['graded'] == dict(streaming=True, pps=True) and boards[ip]['state'] == 'up'
        assert boards[ip]['streaming']['state'] == 'ok'
    for ip in TX_OFF:
        g = boards[ip]
        assert g['state'] == 'tx_off' and g['graded'] == dict(streaming=False, pps=True)
        for key in ('streaming', 'transmit_status'):
            assert (g[key]['state'], g[key]['label']) == ('not_graded', 'TX off'), key
        assert g['timing_status']['state'] == 'ok' and g['production_evidence'] == {}


def test_tx_off_pps_counts_and_a_six_board_baseline_does_not(web, monkeypatch):
    client, store = web
    g = SLOTS['G']
    saved_reads(monkeypatch, store, pps={g: dict(state='attention', delta_ticks='5', detail='TT offset 5 ticks')})
    out = client.get('/api/snap-workspace/health').json()
    assert out['timing']['state'] == 'attention' and (out['timing']['ok'], out['timing']['total']) == (9, 10)
    assert out['streaming'] == dict(state='ok', ok=7, total=7)
    # The baseline accepted before the sync covers six boards: no board is graded OK until a new accept.
    saved_reads(monkeypatch, store, baseline=TIMED[:6])
    out = client.get('/api/snap-workspace/health').json()
    assert out['timing']['ok'] == 0 and out['timing']['total'] == 10
    assert {b['timing_status']['detail'] for b in out['boards']} == {'PPS timing reference unavailable'}


def test_spectra_only_board_stays_out_of_every_total(web, monkeypatch, settings, tmp_path):
    client, store = web
    path = tmp_path / 'map.csv'
    path.write_text(maps.synced_boards.read_text().replace(',test-G,tx_off,', ',test-G,spectra_only,'))
    app = FastAPI()
    moved = dataclasses.replace(settings, snap_provisional_boards_csv=path)
    readonly = Store(settings.db_path, store_root=settings.store_root, read_only=True)
    app.include_router(module.build_router(moved, readonly))
    timed = [ip for ip in TIMED if ip != SLOTS['G']]
    saved_reads(monkeypatch, store, baseline=timed)
    try:
        with TestClient(app) as other:
            out = other.get('/api/snap-workspace/health').json()
    finally:
        readonly.close()
    assert out['pps']['total'] == out['timing']['total'] == 9 and out['timing']['ok'] == 9
    assert out['streaming']['total'] == 7
    g = next(b for b in out['boards'] if b['ip'] == SLOTS['G'])
    assert g['graded'] == dict(streaming=False, pps=False)
    for key in ('streaming', 'transmit_status', 'pps_status', 'timing_status'):
        assert (g[key]['state'], g[key]['label']) == ('not_graded', 'Spectra only'), key


def test_streaming_shard_limit_fits_every_input_count():
    for n in (72, 75, 84, 128):
        assert n * (n + 1) // 2 * vis_collector.NCHAN * 8 <= MAX_SHARD_BYTES, n


# -- 4. layout, shard identity, Kafka rows ------------------------------------
def test_layout_adds_every_j_input_and_keeps_a_to_f_identity(settings, tmp_path):
    regenerated = tmp_path / 'layout_repo.csv'
    load_script('make_provisional_layout').main(maps.synced_boards, regenerated)
    assert regenerated.read_text() == maps.synced_inputs.read_text()
    states = {(r['slot'], r['state']) for r in rows(maps.synced_inputs)}
    assert {s for s, state in states if state == 'tx_off'} == set('GHI')
    before = layout_from(tmp_path, presync_map(tmp_path), 'before')
    wired_b, shard_b, adopt_b, kafka_b = identity(before, settings)
    wired, shard, adopt, kafka = identity(maps.synced_inputs, settings)
    # Every input of an up board is cached, antenna or not; functional stays wiring truth.
    assert wired_b == A_TO_F and wired == A_TO_F + J_PACKETS and len(wired) == 84
    assert {int(r['packet_idx']) for r in rows(maps.synced_inputs) if r['slot'] == 'J' and r['functional'] == '1'} == {111, 116, 117}
    assert shard['corr_inputs'][-12:] == list(range(106, 118)) and shard['slots'][-12:] == ['J'] * 12
    assert shard['adcs'][-12:] == list(range(12)) and shard['input_map'] == shard_b['input_map']
    # A to F keep their per-input identity: old shards still match the map.
    assert {p: adopt[p] for p in adopt_b} == adopt_b
    verdict = load_script('adopt_index_epoch').verdict
    old = dict(shard_b, obs=E5, inputs=wired_b)
    assert verdict(old, REINDEXED, adopt) == 'adopt'
    # Kafka: row 2*(c mod 64) + (c div 64) of file index c; J rows are pol-1 rows.
    assert {r: kafka[r] for r in kafka_b} == kafka_b
    assert {r: kafka[r]['packet_idx'] for r in set(kafka) - set(kafka_b)} == {
        2 * (c % 64) + c // 64: p for c, p in zip(range(106, 118), J_PACKETS)}
    assert sorted(set(kafka) - set(kafka_b)) == list(range(85, 108, 2))
    labels = {r['packet_idx']: r['label'] for r in vis_collector.input_table(maps.synced_inputs)}
    assert [labels[p] for p in (108, 111, 116, 117, 118)] == [
        'J ADC 0', 'C01E1 P2 · J ADC 3', 'S02E1 P1 · J ADC 8', 'S02E1 P2 · J ADC 9', 'J ADC 10']
    # The CAsMan layout (no state column) keeps functional = 1.
    assert len(vis_collector.input_sets(maps.shared)['wired']) == 24


def test_kafka_rows_revalidate_when_the_checked_inputs_change(settings, tmp_path):
    from casm_monitor.collectors.base import CollectorContext
    from casm_monitor.collectors.kafka_bp import KafkaBandpassCollector

    store = Store(settings.db_path, store_root=settings.store_root)
    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store, settings.shards_root))
    layout = str(maps.synced_inputs.resolve())
    item = {'packet_idx': 0, 'corr': 0.9, 'runner_up': 0.1, 'status': 'formula+verified'}
    try:
        assert len(rowmap.checked_pairs(rowmap.read_layout(maps.synced_inputs))) == 84
        rowmap.save_row_map(store, {0: item}, {'obs': E5, 'layout': layout, 'n_inputs': 72}, ts=NOW - 600)
        assert KafkaBandpassCollector._row_map_layout_changed(ctx)
        rowmap.save_row_map(store, {0: item}, {'obs': E6, 'layout': layout, 'n_inputs': 84}, ts=NOW)
        assert not KafkaBandpassCollector._row_map_layout_changed(ctx)
        rowmap.save_row_map(store, {0: item}, {'obs': E6, 'layout': str(maps.shared)}, ts=NOW + 60)
        assert KafkaBandpassCollector._row_map_layout_changed(ctx)
    finally:
        store.close()


# -- 5. visibility history across the growth ----------------------------------
def test_history_before_the_sync_stays_visible(settings, tmp_path, monkeypatch, write_vis_file):
    """Shards cached with 72 inputs (before) and 84 inputs (after) are all
    shown under the new map; J is NaN before and data after."""
    from casm_monitor.collectors.base import CollectorContext
    from casm_monitor.web.vis import VisStore

    before = layout_from(tmp_path, presync_map(tmp_path), 'before')
    after = layout_from(tmp_path, maps.synced_boards, 'after')
    j_inputs = J_PACKETS
    settings.vis_dir.mkdir()
    store = Store(settings.db_path, store_root=settings.store_root)
    shards = ShardWriter(store, settings.shards_root)
    stamps = {}
    try:
        for obs, layout in ((E5, before), (E6, after)):
            s = dataclasses.replace(settings, snap_provisional_inputs_csv=layout)
            write_vis_file(s.vis_dir / f'{obs}.dat.0')
            wired = vis_collector.input_sets(layout)['wired']
            t0 = vis_collector.obs_start_unix(obs)
            run = [vis_collector.PendingIntegration(file_idx=0, int_idx=0, ts=t0, first_of_file=True)]
            ctx = CollectorContext(settings=s, store=store, shards=shards)
            assert vis_collector.VisCollector(s)._process_run(ctx, obs, run, wired) > 0
            stamps[obs] = t0
        now = dataclasses.replace(settings, snap_provisional_inputs_csv=after)
        view = VisStore(now, store)
        listed = view.shards.list(vis_collector.STREAM_FULL)
        assert [len(r['meta']['inputs']) for r in listed] == [72, 72 + len(j_inputs)]
        assert {r['meta']['index_epoch'] for r in listed} == {REINDEXED}
        t0, t1 = stamps[E5] - 60, stamps[E6] + 600
        pairs = [(0, 0), (83, 83), (0, 2)] + [(p, p) for p in j_inputs] + [(0, j_inputs[0])]
        values, times, *_ = view.series(vis_collector.STREAM_FULL, t0, t1, pairs)
        assert list(times) == [stamps[E5], stamps[E6]]
        autos = np.real(values[:, :, 0])  # auto of file input k is k in the fixture file
        corr = vis_collector.input_corr(after)
        np.testing.assert_array_equal(autos[:, :2], [[0, 81], [0, 81]])
        assert np.isnan(autos[0, 3:]).all()  # J: not cached before the sync
        np.testing.assert_array_equal(autos[1, 3:3 + len(j_inputs)], [corr[p] for p in j_inputs])
        # One dated layout from the origin: no split, no clipped window.
        root = tmp_path / 'layouts'
        root.mkdir()
        monkeypatch.setattr(science, 'LAYOUT_ROOT', root)
        monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': None})
        rowmap.configure_array(now)
        assert [e['id'] for e in science.layouts()] == [maps.synced_inputs.name]
        assert science.select_layout(t0, t1)['provisional']
        assert science.select_layout(REINDEXED, t1)['provisional']
        assert science.rolling_start(t0, t1) == t0
        assert science.rebuild_start() == REINDEXED
        # The newest integration carries J; the one before does not.
        latest = view.latest()
        assert latest['ts'] == stamps[E6] and set(j_inputs) <= set(latest['inputs'])
        assert not set(j_inputs) & set(view.at(stamps[E5])['inputs'])
    finally:
        store.close()
