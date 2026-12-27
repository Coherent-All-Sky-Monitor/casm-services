"""Visibilities and Kafka rows on the provisional layout of the rebuilt array.

The placeholder input map feeds Visibilities and Kafka row labels; antenna
positions stay unknown, so geometry refuses. Data keyed by packet_idx or file
index start at the input index boundary (the later of ``snap.rewired`` and
``snap.reindexed``) and count after it only when written under it. Fixtures
only: nothing here reads a correlator file or a host.
"""
import csv
import dataclasses
import logging
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException

pytest.importorskip("casm_io")

from casm_monitor.collectors import rowmap
from casm_monitor.collectors import vis as vis_collector
from casm_monitor.collectors.kafka_bp import ROW_MAP_RETRY_S, KafkaBandpassCollector
from casm_monitor.config import load_settings
from casm_monitor.jobs import cal_build
from casm_monitor.web import science, visibility_playback
from casm_monitor.web.calibration_diagnostics import refuse_after_rewire

from tests.rebuild import maps

REWIRED = 1797552000.0  # 2026-12-18T00:00:00Z
REINDEXED = 1797661344.0  # 2026-12-19T06:22:24Z
DROPPED = [64, 65]  # feng 5 ADC 4 and 5: no board on the current ids
F_PACKETS = list(range(72, 84))  # F is feng 6
ROUGH = 'rough ADC order'


@pytest.fixture(scope='module')
def repo_settings():
    return dataclasses.replace(load_settings(maps.config), snap_layout_csv=maps.shared)


@pytest.fixture(autouse=True)
def august_layout(monkeypatch):
    monkeypatch.setattr(rowmap, 'LAYOUT_CSV', maps.shared)


@pytest.fixture
def dated(monkeypatch, tmp_path, repo_settings):
    """One canonical August layout plus the configured provisional one."""
    root = tmp_path / 'layouts'
    root.mkdir()
    (root / 'casm_antenna_layout_2026-08-07.csv').write_text(maps.shared.read_text())
    monkeypatch.setattr(science, 'LAYOUT_ROOT', root)
    monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': None})
    rowmap.configure_array(repo_settings)
    return root


def stamp(t):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(t))


def test_array_layout_is_provisional_only_where_configured(repo_settings, settings):
    assert rowmap.array_layout(repo_settings) == maps.inputs
    assert rowmap.array_layout(settings) == rowmap.LAYOUT_CSV == maps.shared
    # Calibration, deploy and weights keep the shared layout.
    assert repo_settings.layout_csv == maps.shared


def test_index_boundary_is_the_later_of_rewired_and_reindexed(repo_settings, settings):
    assert rowmap.rebuild_ts(repo_settings) == REWIRED
    assert rowmap.index_ts(repo_settings) == REINDEXED and rowmap.reindexed_last(repo_settings)
    assert rowmap.index_ts(settings) is None and rowmap.index_floor(settings) == float('-inf')
    rebuild_only = dataclasses.replace(repo_settings, snap_reindexed_ts=None)
    assert rowmap.index_ts(rebuild_only) == REWIRED and not rowmap.reindexed_last(rebuild_only)
    assert rowmap.epoch_stamp(repo_settings) == {'index_epoch': REINDEXED} and rowmap.epoch_stamp(settings) == {}


def test_wired_inputs_skip_standby_and_keep_layouts_without_state():
    layout = rowmap.read_layout(maps.inputs)
    wired = rowmap.wired_inputs(layout)
    assert len(wired) == 72  # A to F; I and J are standby
    assert wired == list(range(60)) + F_PACKETS
    assert len(rowmap.wired_inputs(rowmap.read_layout(maps.shared))) == 24


def test_vis_cache_reads_seventy_two_inputs_by_their_file_index():
    sets = vis_collector.input_sets(maps.inputs)
    assert len(sets['wired']) == 72 and sets['live'] == []
    corr = vis_collector.input_corr(maps.inputs)
    assert sorted(corr.values()) == sorted({rowmap.corr_input(p) for p in sets['wired']})
    assert corr[11] == 11 and corr[59] == 59 and corr[72] == 70 and corr[83] == 81
    table = {r['packet_idx']: r for r in vis_collector.input_table(maps.inputs)}
    assert len(table) == 72 and [p for p, r in table.items() if r['corr_input'] is None] == []
    a3 = table[3]
    assert a3['station'] == a3['label'] == 'N31E2 P2 · A ADC 3'
    assert a3['provisional'] and a3['antenna'] == 9003 and a3['plank'] == 'N31'
    assert a3['pol'] == 'P2' and a3['map_source'] == ROUGH
    assert table[0]['label'] == 'N31E1 P1 · A ADC 0' and table[83]['label'] == 'N36E6 P2 · F ADC 11'
    assert {r['pol'] for r in table.values()} == {'P1', 'P2'}
    # The shared layout keeps its earlier rows exactly.
    shared = vis_collector.input_table(maps.shared)
    assert all('provisional' not in r and r['corr_input'] == r['packet_idx'] for r in shared)
    assert vis_collector.input_corr(maps.shared) == {p: p for p in vis_collector.input_sets(maps.shared)['wired']}


def test_not_correlated_inputs_stay_out_on_a_synthetic_map():
    """The 64-antenna selection drops packet 64-65; only a map with a board there shows it."""
    sets = vis_collector.input_sets(maps.old_inputs)
    assert len(sets['wired']) == 70
    table = {r['packet_idx']: r for r in vis_collector.input_table(maps.old_inputs)}
    assert [p for p, r in table.items() if r['corr_input'] is None] == DROPPED
    assert table[66]['corr_input'] == 64 and table[108]['corr_input'] == 106


def test_collector_shard_identity_names_file_index_slot_and_adc(repo_settings, settings):
    collector = vis_collector.VisCollector(repo_settings)
    wired = vis_collector.input_sets(maps.inputs)['wired']
    meta = collector._identity(wired)
    assert meta['corr_inputs'] == [rowmap.corr_input(p) for p in wired]
    assert meta['input_map'] == maps.inputs.name
    assert meta['slots'][:12] == ['A'] * 12 and meta['adcs'][:12] == list(range(12))
    assert meta['slots'][-12:] == ['F'] * 12 and meta['corr_inputs'][-12:] == list(range(70, 82))
    shared = vis_collector.VisCollector(settings)
    assert shared._identity(vis_collector.input_sets(maps.shared)['wired']) == {}


def test_kafka_validation_reads_autos_at_file_indices(monkeypatch, repo_settings):
    seen = {}

    def autos(vis_dir, obs, index, inputs):
        seen['inputs'] = list(inputs)
        return np.ones((len(inputs), rowmap.NCHAN)), rowmap.freq_axis_mhz()

    monkeypatch.setattr(rowmap, 'newest_complete_observation', lambda vis_dir: ('obs', 3))
    monkeypatch.setattr(rowmap, 'read_input_autos', autos)
    rows = [rowmap.formula_row(p) for p in (0, 72)]
    assert rows == [0, 13]  # F ADC 0 (file index 70) is signal 6, pol 1
    mapping, source = rowmap.validate_row_map(rows, np.ones((2, rowmap.NCHAN)), '/nonexistent',
                                              layout_path=rowmap.array_layout(repo_settings))
    checked = vis_collector.input_sets(maps.inputs)['wired']
    assert seen['inputs'] == [rowmap.corr_input(p) for p in checked] == list(range(60)) + list(range(70, 82))
    assert source['n_inputs'] == 72 and 'unchecked' not in source
    assert set(mapping) == {0, 13} and mapping[13]['packet_idx'] == 72


def test_kafka_row_rule_is_signal_and_pol_of_the_file_index():
    """Measured on the live stream: file index c is row 2 (c mod 64) + c div 64."""
    for p in range(132):
        c = rowmap.corr_input(p)
        row = rowmap.formula_row(p)
        if c is None:
            assert row is None
            continue
        assert row == 2 * (c % 64) + c // 64 and rowmap.row_packet_idx(row) == p
    assert [rowmap.formula_row(p) for p in (0, 59, 63, 66, 72, 83)] == [0, 118, 126, 1, 13, 35]
    assert rowmap.formula_row(64) is None and rowmap.row_packet_idx(128) is None


def test_kafka_validation_failure_waits_and_logs_once(monkeypatch, repo_settings, settings, caplog):
    store = SimpleNamespace(marks={}, get_watermark=lambda c, k: store.marks.get(k),
                            set_watermark=lambda c, k, v: store.marks.__setitem__(k, v),
                            query=lambda *a, **k: [{'id': 5}])  # an obs_restart event asks again
    ctx = SimpleNamespace(settings=repo_settings, store=store, scalar=lambda *a, **k: None)
    calls = []

    def fail(*args, **kwargs):
        calls.append(kwargs['layout_path'])
        raise RuntimeError('observation x has no file that is both full size and older than 300 s')

    monkeypatch.setattr(rowmap, 'validate_row_map', fail)
    monkeypatch.setattr(rowmap, 'load_row_map', lambda s: {})
    monkeypatch.setattr(rowmap, 'array_mapping', lambda s, settings: {})
    collector = KafkaBandpassCollector(settings)
    collector._latest = SimpleNamespace(subbands_ok=[True], rows=[0], power=np.ones((1, 8)), ts=1.0)
    with caplog.at_level(logging.DEBUG, logger='casm_monitor.collect.kafka_bp'):
        collector._maybe_row_map(ctx)
        collector._maybe_row_map(ctx)  # inside the retry wait: no second read
        collector._row_map_retry = 0.0
        collector._maybe_row_map(ctx)
    assert calls == [maps.inputs, maps.inputs]
    warnings = [r for r in caplog.records if 'validation failed' in r.message]
    assert [r.levelno for r in warnings] == [logging.WARNING, logging.DEBUG]
    assert ROW_MAP_RETRY_S >= 60


def test_layouts_start_at_the_origin_and_earlier_windows_are_refused(dated):
    entries = science.layouts()
    assert [e['date'] for e in entries] == ['2026-12-19']
    current = entries[0]
    assert current['provisional'] and Path(current['path']) == maps.inputs and current['start'] == REINDEXED
    assert science.select_layout(REINDEXED + 3600, REINDEXED + 7200)['provisional']
    assert science.select_layout(REINDEXED, REINDEXED + 600)['provisional']
    # Any explicit window starting before the origin, including one ending
    # exactly at it, gets the one refusal.
    for t0, t1 in ((REWIRED - 7200, REWIRED - 3600), (REWIRED + 3600, REWIRED + 7200),
                   (REWIRED - 3600, REWIRED + 3600), (REINDEXED - 3600, REINDEXED),
                   (REINDEXED - 3600, REINDEXED + 3600), (REWIRED - 3600, REINDEXED + 3600)):
        with pytest.raises(HTTPException) as refused:
            science.select_layout(t0, t1)
        assert refused.value.status_code == 409
        assert refused.value.detail == ('Monitor data start at the F-engine ID change, 2026-12-18 22:22 PST, '
                                        '2026-12-19 06:22 UTC. Choose a later window.')
    with pytest.raises(HTTPException) as unknown:
        science.catalog(None, None, layout_id='casm_antenna_layout_2026-08-07.csv')
    assert unknown.value.status_code == 400
    assert science.rebuild_start() == REINDEXED


def test_a_casman_layout_dated_inside_the_gap_starts_at_the_id_change(dated, repo_settings):
    (dated / 'casm_antenna_layout_2026-12-19.csv').write_text(maps.shared.read_text())
    casman = dataclasses.replace(repo_settings, snap_provisional_boards_csv=None, snap_provisional_inputs_csv=None)
    rowmap.ARRAY.update(layout=None, dated=None)
    rowmap.configure_array(casman)
    entries = {e['id']: e for e in science.layouts()}
    assert entries['casm_antenna_layout_2026-12-19.csv']['start'] == REINDEXED
    assert science.select_layout(REINDEXED, REINDEXED + 600)['id'] == 'casm_antenna_layout_2026-12-19.csv'
    with pytest.raises(HTTPException) as refused:
        science.select_layout(REINDEXED - 7200, REINDEXED - 3600)
    assert refused.value.status_code == 409


def test_geometry_has_no_positions_and_no_baselines(dated):
    inputs, baselines = science.geometry(maps.inputs)
    assert len(inputs) == 72 and baselines == []
    assert all(i['position_enu_m'] is None and i['label'] == i['station'] for i in inputs)
    with pytest.raises(HTTPException) as refused:
        science.require_positions({i['packet_idx']: i['position_enu_m'] for i in inputs}, [0, 1])
    assert refused.value.status_code == 409 and 'Raw' in refused.value.detail
    old, _ = science.geometry(maps.old_inputs)
    assert len(old) == 70 and not {i['packet_idx'] for i in old} & set(DROPPED)


def test_reply_fields_name_the_map_and_both_boundaries(dated, repo_settings):
    provisional = science.select_layout(REINDEXED + 3600, REINDEXED + 7200)
    fields = science.rebuilt_fields(repo_settings, provisional)
    assert fields['provisional']['date'] == '2026-12-19'
    # No configured note: null fields and no fallback text.
    assert fields['provisional']['note'] is None and fields['provisional']['order_note'] is None
    assert 'not_correlated' not in fields  # no up board on a dropped input
    assert fields['rewired']['ts'] == REWIRED and fields['reindexed']['ts'] == REINDEXED
    assert fields['reindexed']['note'] is None and 'frequency_note' not in fields
    noted = dataclasses.replace(repo_settings, snap_provisional_note='Map note.', snap_frequency_note='Clock note.')
    shown = science.rebuilt_fields(noted, provisional)
    assert shown['provisional']['note'] == 'Map note.' and shown['frequency_note'] == 'Clock note.'
    synthetic = science.rebuilt_fields(repo_settings, {'provisional': True, 'path': str(maps.old_inputs)})
    assert [d['label'] for d in synthetic['not_correlated']] == ['N33E? · C ADC 4', 'N33E? · C ADC 5']
    assert synthetic['not_correlated'][0]['note'] == 'not correlated (dropped by the 64-antenna selection)'
    assert science.rebuilt_fields(repo_settings, {'id': 'casm_antenna_layout_2026-08-07.csv'}) == {}


def test_history_warms_the_first_board_above_the_input_limit(dated):
    inputs, _ = science.geometry(maps.inputs)
    wired = science.placed(inputs)
    assert len(wired) == 72 > visibility_playback.MAX_INPUTS
    assert visibility_playback.first_board(inputs, wired) == list(range(12))


def test_antenna_numbered_work_after_the_rebuild_has_no_layout(repo_settings, settings):
    now = time.time()
    after = dataclasses.replace(repo_settings, snap_rewired_ts=now - 10 * 3600, snap_reindexed_ts=None)
    assert rowmap.after_rewire(after, now - 3600)
    assert not rowmap.after_rewire(after, now - 11 * 3600)
    assert not rowmap.after_rewire(settings, now)  # no snap.rewired: unchanged
    with pytest.raises(ValueError, match='No layout for the rebuilt array yet'):
        refuse_after_rewire(after, {'Inspection': [stamp(now - 7200), stamp(now - 3600)]})
    refuse_after_rewire(after, {'Inspection': [stamp(now - 12 * 3600), stamp(now - 11 * 3600)]})
    with pytest.raises(cal_build.ParamError, match='No layout for the rebuilt array yet'):
        cal_build.validate({'source': 'sun', 'tag': 'rebuilt-test',
                            'source_window': [stamp(now - 7200), stamp(now - 3600)]},
                           dataclasses.replace(after, cal_sources_enabled=('sun',)))
    from casm_monitor.figures.observation import render_solar
    with pytest.raises(ValueError, match='No layout for the rebuilt array yet'):
        render_solar(None, after, None, now=now)


def without_map(settings, **extra):
    """The config after the CAsMan switch: no provisional_map, rewired and reindexed kept."""
    return dataclasses.replace(settings, snap_provisional_boards_csv=None,
                               snap_provisional_inputs_csv=None, **extra)


def test_rewired_alone_still_refuses_until_the_readers_apply_the_rule(repo_settings, monkeypatch, tmp_path):
    from casm_monitor.figures.observation import render_solar
    from casm_monitor.web import source_transits

    now = time.time()
    casman = without_map(repo_settings, snap_rewired_ts=now - 10 * 3600, snap_reindexed_ts=None)
    assert rowmap.rebuild_ts(casman) == now - 10 * 3600
    assert rowmap.after_rewire(casman, now - 3600) and rowmap.after_rewire(casman, now - 10 * 3600)
    assert not rowmap.after_rewire(casman, now - 11 * 3600)
    assert rowmap.rewire_refusal(casman) == rowmap.NO_READER_RULE
    with pytest.raises(ValueError, match='readers_use_corr_input'):
        refuse_after_rewire(casman, {'Inspection': [stamp(now - 7200), stamp(now - 3600)]})
    with pytest.raises(cal_build.ParamError, match='readers_use_corr_input'):
        cal_build.validate({'source': 'sun', 'tag': 'rebuilt-test',
                            'source_window': [stamp(now - 7200), stamp(now - 3600)]},
                           dataclasses.replace(casman, cal_sources_enabled=('sun',)))
    with pytest.raises(ValueError, match='readers_use_corr_input'):
        render_solar(None, casman, None, now=now)
    # Transit views on a dated (non-provisional) layout after the rebuild.
    monkeypatch.setattr(source_transits, 'select_layout', lambda t0, t1: {'path': str(maps.shared)})
    monkeypatch.setattr(source_transits, 'calibration_catalog',
                        lambda s: [{'id': 'cal', 'size': 1, 'path': 'x'}])
    monkeypatch.setattr(source_transits, 'transit_time', lambda source, day: now - 3 * 3600)
    with pytest.raises(HTTPException) as refused:
        source_transits.snapshot(casman, None, 'sun', '2026-12-20', 'cal')
    assert refused.value.status_code == 409 and 'readers_use_corr_input' in refused.value.detail
    # With the flag the readers apply the rule: nothing refuses on the rebuild.
    enabled = without_map(repo_settings, snap_rewired_ts=now - 10 * 3600, snap_reindexed_ts=None,
                          cal_readers_use_corr_input=True)
    assert not rowmap.after_rewire(enabled, now - 3600)
    refuse_after_rewire(enabled, {'Inspection': [stamp(now - 7200), stamp(now - 3600)]})
    # A provisional map refuses even with the flag: it has no antenna numbers.
    flagged = dataclasses.replace(repo_settings, snap_rewired_ts=now - 10 * 3600, cal_readers_use_corr_input=True)
    assert rowmap.after_rewire(flagged, now - 3600) and rowmap.rewire_refusal(flagged) == rowmap.NO_LAYOUT


def test_layout_without_corr_column_still_drops_64_and_65(tmp_path):
    """A CAsMan layout need not carry corr_input: it is derived from packet_idx."""
    rows = rowmap.read_layout(maps.old_inputs)
    fields = [k for k in rows[0] if k != 'corr_input']
    plain = tmp_path / 'layout_without_corr.csv'
    with plain.open('w', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    table = {r['packet_idx']: r for r in vis_collector.input_table(plain)}
    assert [p for p, r in table.items() if r['corr_input'] is None] == DROPPED
    assert table[66]['corr_input'] == 64 and table[108]['corr_input'] == 106
    assert len(vis_collector.input_sets(plain)['wired']) == 70
    inputs, _ = science.geometry(plain)
    assert len(inputs) == 70 and not {i['packet_idx'] for i in inputs} & set(DROPPED)


# -- the collector and the index boundary -----------------------------------
@pytest.fixture
def collector_ctx(tmp_path, repo_settings):
    from casm_monitor.collectors.base import CollectorContext
    from casm_monitor.store import ShardWriter, Store

    vis_dir = tmp_path / 'vis'
    vis_dir.mkdir()
    settings = dataclasses.replace(repo_settings, store_root=tmp_path / 'store', vis_dir=vis_dir)
    store = Store(settings.db_path, store_root=settings.store_root)
    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store, settings.shards_root))
    yield ctx
    store.close()


def test_collector_stores_each_input_from_its_file_index(collector_ctx, write_vis_file):
    """A real 128-input file where auto k is k, pushed through _process_run."""
    from casm_monitor.store import ShardReader

    ctx = collector_ctx
    obs = '2026-12-19-12:00:00'
    write_vis_file(ctx.settings.vis_dir / f'{obs}.dat.0')
    collector = vis_collector.VisCollector(ctx.settings)
    wired = vis_collector.input_sets(maps.inputs)['wired']
    t0 = vis_collector.obs_start_unix(obs)
    run = [vis_collector.PendingIntegration(file_idx=0, int_idx=0, ts=t0, first_of_file=True)]
    assert collector._process_run(ctx, obs, run, wired) > 0
    row = ctx.store.query("SELECT id FROM shards WHERE stream = ?", (vis_collector.STREAM_FULL,))[0]
    arr, meta = ShardReader(ctx.store).load(int(row['id']))
    assert meta['inputs'] == wired and meta['corr_inputs'] == [rowmap.corr_input(p) for p in wired]
    assert meta['index_epoch'] == REINDEXED
    autos = arr[vis_collector.auto_indices(len(wired))][:, 0].real
    np.testing.assert_array_equal(autos, [rowmap.corr_input(p) for p in wired])
    stored = dict(zip(wired, autos))
    assert stored[11] == 11 and stored[59] == 59 and stored[72] == 70 and stored[83] == 81
    mirror = vis_collector.read_latest_vis(ctx.settings)
    assert mirror is not None and mirror['index_epoch'] == REINDEXED


@pytest.mark.parametrize('obs', ['2026-12-19-06:06:25', '2026-12-19-01:49:22'])
def test_collector_never_caches_an_observation_started_before_the_id_change(collector_ctx, monkeypatch, caplog, obs):
    """06:06:25 mixes old and new ids; 01:49:22 has the old ids."""
    ctx = collector_ctx
    scalars = {}
    monkeypatch.setattr(ctx, 'scalar', lambda name, value, **k: scalars.__setitem__(name, value))
    monkeypatch.setattr(vis_collector, 'newest_observation', lambda vis_dir: obs)
    monkeypatch.setattr(vis_collector, 'scan_observation_files', lambda vis_dir, o: [])
    monkeypatch.setattr(vis_collector, 'pending_integrations', lambda *a, **k: pytest.fail('read planned'))
    collector = vis_collector.VisCollector(ctx.settings)
    with caplog.at_level(logging.WARNING, logger=vis_collector.log.name):
        collector.collect(ctx)
        collector.collect(ctx)
    assert scalars['vis.ok'] == 0
    assert len([r for r in caplog.records if 'not cached' in r.message]) == 1
    assert ctx.store.query("SELECT COUNT(*) n FROM shards")[0]['n'] == 0


def test_collector_backfill_is_clipped_at_the_id_change(collector_ctx, monkeypatch):
    ctx = collector_ctx
    seen = {}
    monkeypatch.setattr(vis_collector.time, 'time', lambda: REINDEXED + 3600)  # 12 h backfill reaches back
    monkeypatch.setattr(vis_collector, 'newest_observation', lambda vis_dir: '2026-12-19-06:22:24')
    monkeypatch.setattr(vis_collector, 'scan_observation_files', lambda vis_dir, o: [])
    monkeypatch.setattr(vis_collector, 'pending_integrations',
                        lambda *a, **k: seen.update(k) or [])
    vis_collector.VisCollector(ctx.settings).collect(ctx)
    assert seen['oldest_ts'] == REINDEXED
    rebuild_only = dataclasses.replace(ctx.settings, snap_reindexed_ts=None)
    vis_collector.VisCollector(rebuild_only).collect(dataclasses.replace(ctx, settings=rebuild_only))
    assert seen['oldest_ts'] == REINDEXED + 3600 - 12 * 3600


def test_avg8_buffer_is_published_with_identity_only_when_staged_under_the_boundary(collector_ctx):
    ctx = collector_ctx
    obs = '2026-12-19-06:22:24'
    sample = vis_collector.BufferedIntegration(ts=REINDEXED + 60, values=np.ones((3, 4), np.complex64),
                                               file_idx=0, int_idx=1, first_of_file=False)
    vis_collector.write_avg8_staging(ctx.settings, obs, [0, 2], [sample])  # no epoch: old code
    collector = vis_collector.VisCollector(ctx.settings)
    collector._recover_avg8_staging(ctx, obs)
    collector._flush_buffer(ctx, force=True)
    meta = ctx.store.list_shards(vis_collector.STREAM_AVG8)[0]['meta']
    assert 'index_epoch' not in meta and 'corr_inputs' not in meta
    from casm_monitor.web.vis import VisStore
    assert VisStore(ctx.settings, ctx.store).shards.list(vis_collector.STREAM_AVG8) == []
    # The same buffer stamped with the boundary (adopt_index_epoch.py) is published with identity.
    later = dataclasses.replace(sample, ts=REINDEXED + 200, int_idx=2)
    vis_collector.write_avg8_staging(ctx.settings, obs, [0, 2], [later], REINDEXED)
    collector = vis_collector.VisCollector(ctx.settings)
    collector._recover_avg8_staging(ctx, obs)
    collector._flush_buffer(ctx, force=True)
    shown = VisStore(ctx.settings, ctx.store).shards.list(vis_collector.STREAM_AVG8)
    assert len(shown) == 1 and shown[0]['meta']['index_epoch'] == REINDEXED and 'corr_inputs' in shown[0]['meta']


# -- the shard identity rule ---------------------------------------------------
def write_shard(ctx, ts, inputs, epoch=None, stream=vis_collector.STREAM_FULL):
    n = len(inputs)
    meta = {'obs': 'o', 'inputs': inputs, 't': [ts], **({'index_epoch': epoch} if epoch is not None else {})}
    return ctx.shards.write(stream, np.ones((n * (n + 1) // 2, 8), np.complex64), t0=ts, t1=ts, meta=meta)


def test_only_shards_written_under_the_origin_are_shown(collector_ctx):
    """Nothing before the origin and nothing written on another map is
    listed, spanned or used as the latest integration. No shard is deleted."""
    from casm_monitor.web.vis import VisStore

    ctx = collector_ctx
    august = write_shard(ctx, REWIRED - 600, [0, 2])  # before the rebuild
    between = write_shard(ctx, REINDEXED - 600, [0, 2])  # between the rebuild and the origin
    old_code = write_shard(ctx, REINDEXED + 600, [24, 26])  # 24 August ids, written by code without the boundary
    stale = write_shard(ctx, REINDEXED + 1200, [0, 2], epoch=REWIRED)  # another boundary
    current = write_shard(ctx, REINDEXED + 1800, [24, 26], epoch=REINDEXED)
    store = VisStore(ctx.settings, ctx.store)
    listed = [r['id'] for r in store.shards.list(vis_collector.STREAM_FULL)]
    assert listed == [current['id']]
    assert len(ctx.store.list_shards(vis_collector.STREAM_FULL)) == 5  # all still stored
    assert {august['id'], between['id'], old_code['id'], stale['id']}.isdisjoint(listed)
    assert store.at(REWIRED - 600) is None
    assert store.latest()['ts'] == REINDEXED + 1800
    assert store.at(REINDEXED + 600) is None
    # The mirror follows the same rule.
    common = dict(vis=np.ones((3, 8), np.complex64), inputs=[24, 26], freq_mhz=np.arange(8.0), obs='o',
                  file_idx=0, int_idx=0, first_of_file=False)
    vis_collector.write_latest_vis(ctx.settings, ts=REINDEXED + 2400, **common)
    assert vis_collector.read_latest_vis(ctx.settings) is None
    assert store.latest()['ts'] == REINDEXED + 1800  # falls back to the newest usable shard
    vis_collector.write_latest_vis(ctx.settings, ts=REINDEXED + 2400, index_epoch=REINDEXED, **common)
    assert vis_collector.read_latest_vis(ctx.settings)['ts'] == REINDEXED + 2400
    # SQL spans use the same rule.
    clause, args = rowmap.epoch_sql(ctx.settings)
    span = ctx.store.query('SELECT MIN(t0) a, MAX(t1) b, COUNT(*) n FROM shards WHERE stream=?' + clause,
                           (vis_collector.STREAM_FULL, *args))[0]
    assert (span['a'], span['b'], span['n']) == (REINDEXED + 1800, REINDEXED + 1800, 1)


def test_adoption_stamps_only_shards_written_under_the_current_map(collector_ctx, monkeypatch, tmp_path):
    """scripts/adopt_index_epoch.py: per-input identity and observation start decide; dry run changes nothing."""
    import importlib.util
    import io
    spec = importlib.util.spec_from_file_location('adopt', Path(__file__).resolve().parents[1] / 'scripts' / 'adopt_index_epoch.py')
    adopt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adopt)
    ctx = collector_ctx
    good = dict(obs='2026-12-19-06:22:24', inputs=[0, 1, 72], corr_inputs=[0, 1, 70], slots=['A', 'A', 'F'], adcs=[0, 1, 0])

    def write(ts, stream=vis_collector.STREAM_FULL, **meta):
        n = len(meta.get('inputs', [0]))
        return ctx.shards.write(stream, np.ones((n * (n + 1) // 2, 8), np.complex64), t0=ts, t1=ts,
                                meta={'t': [ts], **meta})['id']
    current = write(REINDEXED + 600, **good)
    avg8 = write(REINDEXED + 700, stream=vis_collector.STREAM_AVG8, **good)
    august = write(REINDEXED + 800, obs='2026-12-19-06:22:24', inputs=[0, 2, 6])  # code without the per-input identity
    moved = write(REINDEXED + 900, **dict(good, slots=['A', 'A', 'E']))
    mixed = write(REINDEXED + 1000, **dict(good, obs='2026-12-19-06:06:25'))
    before = write(REINDEXED - 600, **good)
    other = write(REINDEXED + 1050, **dict(good, index_epoch=REWIRED))  # stamped with another boundary
    # Staged vis_avg8 buffers left by a collector without the stamp.
    sample = [vis_collector.BufferedIntegration(ts=REINDEXED + 1100, values=np.ones((6, 8), np.complex64),
                                                file_idx=3, int_idx=0, first_of_file=True)]
    vis_collector.write_avg8_staging(ctx.settings, good['obs'], good['inputs'], sample)
    vis_collector.write_avg8_staging(ctx.settings, '2026-12-19-07:00:00', [0, 1, 72], sample)  # no shard of its own
    staged = lambda obs: vis_collector.read_avg8_staging(ctx.settings, obs)['index_epoch']
    config = tmp_path / 'monitor.yaml'
    config.write_text('{}')
    monkeypatch.setattr(adopt, 'load_settings', lambda path: ctx.settings)
    reader = rowmap.EpochShardReader(ctx.store, ctx.settings)
    shown = lambda: sorted(r['id'] for s in (vis_collector.STREAM_FULL, vis_collector.STREAM_AVG8) for r in reader.list(s))
    assert shown() == []
    out = io.StringIO()
    counts = adopt.run(str(config), apply=False, out=out)
    assert counts['vis_full: adopt'] == 1 and counts['vis_avg8: adopt'] == 1 and shown() == []
    assert counts['vis_full: stamped with another boundary (--restamp to replace)'] == 1
    assert 'Dry run' in out.getvalue() and staged(good['obs']) is None
    assert counts['staged vis_avg8: adopt'] == 1 and 'staged vis_avg8 buffer of 2026-12-19-06:22:24' in out.getvalue()
    adopt.run(str(config), apply=True, out=io.StringIO())
    assert shown() == sorted([current, avg8])
    assert {before, august, moved, mixed, other}.isdisjoint(shown())  # never stamped: before the origin
    assert staged(good['obs']) == REINDEXED and staged('2026-12-19-07:00:00') is None
    again = adopt.run(str(config), apply=True, out=io.StringIO())
    assert again['vis_full: already stamped'] == 1 and 'vis_full: adopt' not in again
    restamped = adopt.run(str(config), apply=True, out=io.StringIO(), restamp=True)
    assert restamped['vis_full: adopt'] == 1 and other in shown()
    # A row whose meta changes between the read and the update is left alone and counted.
    late = write(REINDEXED + 1150, **good)
    real_connect = adopt.sqlite3.connect

    class Racing:
        def __init__(self, con):
            self.con = con

        def __getattr__(self, name):
            return getattr(self.con, name)

        def __enter__(self):
            return self.con.__enter__()

        def __exit__(self, *exc):
            return self.con.__exit__(*exc)

        def execute(self, sql, params=()):
            if sql.startswith('UPDATE'):
                self.con.execute("UPDATE shards SET meta=json_set(meta, '$.touched', 1) WHERE id=?", (params[1],))
            return self.con.execute(sql, params)

    monkeypatch.setattr(adopt.sqlite3, 'connect', lambda *a, **k: Racing(real_connect(*a, **k)))
    raced = adopt.run(str(config), apply=True, out=io.StringIO())
    assert raced['vis_full: changed during the run, not stamped'] == 1 and late not in shown()
    with pytest.raises(SystemExit):
        adopt.run(str(tmp_path / 'missing.yaml'), apply=False)


def test_kafka_rows_after_the_id_change_count_only_when_written_under_it(collector_ctx, monkeypatch):
    """Rows of records stamped after the boundary by code without it (or
    stamped ahead by the producer before the rebuild) are hidden."""
    from casm_monitor.collectors import kafka_bp

    ctx = collector_ctx
    ahead = ctx.shards.write(kafka_bp.STREAM_FULL, np.ones((1, 2, 8), np.float32), t0=REINDEXED + 600,
                             t1=REINDEXED + 600, meta={'rows': [0, 6], 't': [REINDEXED + 600]})
    reader = rowmap.EpochShardReader(ctx.store, ctx.settings)
    assert reader.list(kafka_bp.STREAM_FULL) == []
    stamped = ctx.shards.write(kafka_bp.STREAM_FULL, np.ones((1, 2, 8), np.float32), t0=REINDEXED + 900,
                               t1=REINDEXED + 900, meta={'rows': [0, 6], 't': [REINDEXED + 900],
                                                         **rowmap.epoch_stamp(ctx.settings)})
    assert [r['id'] for r in reader.list(kafka_bp.STREAM_FULL)] == [stamped['id']] != [ahead['id']]
    ctx.store.put_scalars([('kafka_bp.row6.power_db', 1.0, {'row': 6, 'packet_idx': 3})], ts=REINDEXED + 600)
    ctx.store.put_scalars([('kafka_bp.row6.power_db', 2.0, {'row': 6, 'packet_idx': 3,
                                                            **rowmap.epoch_stamp(ctx.settings)})],
                          ts=REINDEXED + 900)
    from casm_monitor.figures.snap_figures import _scalar_series
    t, v = _scalar_series(ctx.store, 'name = ?', ['kafka_bp.row6.power_db'], 3, REINDEXED, REINDEXED + 3600,
                          ctx.settings)
    assert (t, v) == ([REINDEXED + 900], [2.0])
    # The frame mirror: a frame stamped after the boundary needs the stamp too.
    path = kafka_bp.latest_frame_path(ctx.settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(path, ts=np.float64(REINDEXED + 600), written=np.float64(0), rows=np.asarray([0], np.int32),
             subbands_ok=np.ones(6, bool), power_db=np.zeros((1, 8), np.float32))
    assert kafka_bp.read_latest_frame(ctx.settings) is None
    np.savez(path, ts=np.float64(REINDEXED + 600), written=np.float64(0), rows=np.asarray([0], np.int32),
             subbands_ok=np.ones(6, bool), power_db=np.zeros((1, 8), np.float32),
             index_epoch=np.float64(REINDEXED))
    assert kafka_bp.read_latest_frame(ctx.settings)['ts'] == REINDEXED + 600


def test_night_template_windows_stay_after_the_id_change(repo_settings):
    from casm_monitor.web.science_array import refuse_before_index, template_start

    # Templates and fit windows never use data before the origin.
    assert template_start(repo_settings, REWIRED - 86400, REWIRED - 86400, REINDEXED + 86400) == REINDEXED
    assert template_start(repo_settings, REWIRED - 86400, REWIRED - 86400, REWIRED - 3600) == REINDEXED
    for window, end in (((REINDEXED - 7200, REINDEXED - 3600), REINDEXED + 86400),
                        ((REWIRED - 7200, REWIRED - 3600), REWIRED)):
        with pytest.raises(HTTPException) as refused:
            refuse_before_index(repo_settings, window, end)
        assert refused.value.status_code == 409 and 'F-engine ID change' in refused.value.detail
    refuse_before_index(repo_settings, (REINDEXED + 60, REINDEXED + 3600), REINDEXED + 86400)
    refuse_before_index(repo_settings, None, REINDEXED + 86400)


def test_kafka_rows_ignore_checks_before_the_id_change_or_on_another_layout(tmp_path, repo_settings):
    from casm_monitor.store import Store

    store = Store(tmp_path / 'db.sqlite', store_root=tmp_path)
    try:
        old = {rowmap.formula_row(p): {'packet_idx': p, 'corr': 0.9, 'runner_up': 0.1,
                                       'status': 'formula+verified'} for p in (3, 8)}
        rowmap.save_row_map(store, old, {'obs': 'august'}, ts=REWIRED - 86400)
        rowmap.save_row_map(store, {rowmap.formula_row(3): {**old[6], 'status': 'mismatch'}},
                            {'obs': 'old ids'}, ts=REWIRED + 3600)
        current = str(rowmap.array_layout(repo_settings).resolve())
        rowmap.save_row_map(store, {rowmap.formula_row(8): {**old[16], 'status': 'mismatch'}},
                            {'obs': 'current ids', 'layout': current}, ts=REINDEXED + 3600)
        # A check saved after the origin by a collector on the August layout.
        rowmap.save_row_map(store, {rowmap.formula_row(5): {**old[6], 'packet_idx': 5, 'status': 'mismatch'}},
                            {'obs': 'old collector', 'layout': str(maps.shared.resolve())}, ts=REINDEXED + 4800)
        mapping = rowmap.array_mapping(store, repo_settings)
        assert mapping[6]['status'] == 'formula'  # August and old-id checks are ignored
        assert mapping[10]['status'] == 'formula'  # another layout's check is ignored
        assert mapping[16]['status'] == 'mismatch'  # a check of this layout after the origin counts
        assert rowmap.current_mapping(store, rowmap.LAYOUT_CSV)[6]['status'] == 'mismatch'
        for k, p in enumerate(F_PACKETS):
            assert mapping[13 + 2 * k] == {'packet_idx': p, 'corr': None, 'runner_up': None, 'status': 'formula'}
        tagged = rowmap.assignment(mapping)
        assert set(tagged.values()) == set(range(60)) | set(F_PACKETS)
        assert rowmap.kafka_row(59) == 118 and rowmap.kafka_row(72) == 13
    finally:
        store.close()


def test_rebuild_only_boundary_is_the_exact_rewired_instant(monkeypatch, tmp_path, repo_settings):
    instant = REWIRED + 5.5 * 3600  # not a UTC midnight
    settings = dataclasses.replace(repo_settings, snap_rewired_ts=instant, snap_reindexed_ts=None)
    root = tmp_path / 'layouts'
    root.mkdir()
    (root / 'casm_antenna_layout_2026-08-07.csv').write_text(maps.shared.read_text())
    monkeypatch.setattr(science, 'LAYOUT_ROOT', root)
    monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': None})
    rowmap.configure_array(settings)
    assert science.rebuild_start() == instant and science.layouts()[-1]['date'] == '2026-12-18'
    assert [e['date'] for e in science.layouts()] == ['2026-12-18']
    assert science.select_layout(instant, instant + 600)['provisional']
    for t0, t1 in ((instant - 600, instant - 60), (instant - 60, instant + 60)):
        with pytest.raises(HTTPException) as refused:
            science.select_layout(t0, t1)
        assert refused.value.status_code == 409 and refused.value.detail.startswith('Monitor data start at the rebuild')
    assert visibility_playback.datetime_epoch(science.layouts()[-1]) == instant


def test_cache_identities_change_with_the_map(monkeypatch, tmp_path, repo_settings):
    from casm_monitor.observation import file_identity

    monkeypatch.setattr(science, 'LAYOUT_ROOT', tmp_path)
    ids = {}
    for path in (maps.old_inputs, maps.inputs):
        monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': None})
        rowmap.configure_array(dataclasses.replace(repo_settings, snap_provisional_inputs_csv=path))
        entry = science.layouts()[-1]
        labels = tuple(r['station'] for r in vis_collector.input_table(path))
        ids[path.name] = (entry['id'], labels, tuple(sorted(file_identity(entry['path']).items())))
    old, new = ids[maps.old_inputs.name], ids[maps.inputs.name]
    assert old[0] != new[0] and old[1] != new[1] and old[2] != new[2]


@pytest.fixture(params=['provisional', 'casman'])
def vis_web(request, tmp_path, repo_settings, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.store import Store
    from casm_monitor.web import vis as vis_web_module

    base = repo_settings if request.param == 'provisional' else without_map(repo_settings)
    settings = dataclasses.replace(base, store_root=tmp_path / 'store')
    store = Store(settings.db_path, store_root=settings.store_root)
    frames = {'old': REWIRED - 600, 'gap': REINDEXED - 600, 'new': REINDEXED + 600}
    monkeypatch.setattr(vis_web_module.VisStore, 'resolve', lambda self, ts: {
        'ts': frames[ts], 'inputs': [0, 1], 'vis': np.ones((3, 4), complex), 'freq_mhz': np.arange(4.)})
    app = FastAPI()
    app.include_router(vis_web_module.build_router(settings, store))
    with TestClient(app) as client:
        yield client
    store.close()


def test_legacy_vis_routes_stay_after_the_id_change_and_uncalibrated(vis_web):
    for t0, t1, frame in ((REWIRED - 3600, REWIRED + 3600, 'old'), (REINDEXED - 3600, REINDEXED + 3600, 'gap'),
                          (REINDEXED - 3600, REINDEXED, 'gap')):
        window = {'t0': t0, 't1': t1}
        for route, params in (('/api/vis/waterfall', {'i': 0, 'j': 1, **window}),
                              ('/api/vis/coherence', window),
                              ('/api/vis/spectra', {'ts': frame}),
                              ('/api/vis/matrix', {'ts': frame})):
            refused = vis_web.get(route, params=params)
            assert refused.status_code == 409, route
            assert refused.json()['detail'].startswith('Monitor data start at the F-engine ID change'), route
    after = {'t0': REINDEXED + 60, 't1': REINDEXED + 3600}
    for route, params in (('/api/vis/waterfall', {'i': 0, 'j': 1, **after}),
                          ('/api/vis/coherence', after),
                          ('/api/vis/spectra', {'ts': 'new'}),
                          ('/api/vis/matrix', {'ts': 'new'})):
        refused = vis_web.get(route, params={**params, 'ref': 'cal'})
        assert refused.status_code == 409 and 'No calibration for the rebuilt array' in refused.json()['detail']
    # A window after the id change passes the guard (no data here: 404).
    assert vis_web.get('/api/vis/waterfall', params={'i': 0, 'j': 1, **after}).status_code == 404


def test_render_figures_skip_vis_and_keep_snap_labels(monkeypatch, tmp_path, repo_settings, caplog):
    from casm_monitor.figures import snap_figures
    from casm_monitor.jobs import render_figures
    from casm_monitor.store import Store
    from casm_monitor.web.snaps import snap_inventory

    settings = dataclasses.replace(repo_settings, store_root=tmp_path / 'store')
    store = Store(settings.db_path, store_root=settings.store_root)
    try:
        monkeypatch.setattr(render_figures._vf(), 'load_window', lambda *a: pytest.fail('vis window read'))
        with caplog.at_level(logging.INFO, logger='casm_monitor.jobs.render_figures'):
            first = render_figures._render_vis(store, settings)
            second = render_figures._render_vis(store, settings)
        assert first == second == {'skipped': render_figures.VIS_SKIPPED}
        assert len([r for r in caplog.records if 'vis skipped' in r.message]) == 1
        boards = snap_inventory(settings)
        a = next(b for b in boards if b.get('slot') == 'A')
        assert snap_figures._panel_title(a, a['inputs'][3])[0] == 'A · N31E2 P2 · ADC 3  (S0 A3, pkt 3)'
        fig, _ = snap_figures.render_spectra_correlator(store, settings, 'all12', boards)
        texts = {t.get_text() for ax in fig.axes for t in ax.texts}
        titles = {ax.get_title() for ax in fig.axes}
        assert rowmap.NO_KAFKA_ROW not in texts and 'B · N32E1 P1 · ADC 0  (S1 A0, pkt 12)' in titles
        assert 'F · N36E1 P1 · ADC 0  (S6 A0, pkt 72)' in titles
    finally:
        store.close()


UNLISTED = 83  # F ADC 11: correlated, but on no antenna


def write_array_layout(path, exchanged=True):
    """An array layout of the boards of the map. Element k of a plank is not on
    the k-th ADC pair: the sky puts neighbouring pairs the other way round."""
    names = 'antenna x y z snap adc packet_idx pol functional row col snap_ip slot'.split()
    with maps.inputs.open(newline='') as fh:
        inputs = [r for r in csv.DictReader(fh) if r['functional'] == '1' and r['plank']]
    with path.open('w', newline='') as fh:
        writer = csv.DictWriter(fh, names, lineterminator='\n')
        writer.writeheader()
        for r in inputs:
            packet, adc = int(r['packet_idx']), int(r['adc'])
            if packet == UNLISTED:
                continue
            element = (adc // 2 ^ 1 if exchanged else adc // 2) + 1
            south = 36 - int(r['plank'][1:])
            # Within a row, north differs by centimetres.
            writer.writerow(dict(antenna=packet // 2 + 1, x=.4 * (element - 1), y=-.5 * south + .01 * (element % 3), z=0, snap=r['snap'],
                                 adc=adc, packet_idx=packet, pol=adc % 2, functional=1, row=r['plank'], col=f'E{element}',
                                 snap_ip=r['snap_ip'], slot=r['slot']))
    return path


@pytest.fixture
def measured(dated, repo_settings, tmp_path):
    """The provisional map with an array layout made after the rebuild."""
    path = write_array_layout(tmp_path / 'casm_antenna_layout_2026-12-22.csv')
    settings = dataclasses.replace(repo_settings, snap_layout_csv=path)
    rowmap.configure_array(settings)
    return SimpleNamespace(path=path, settings=settings)


def test_every_input_has_the_station_pol_and_position_of_the_array_layout(measured):
    listed = {int(r['packet_idx']): r for r in rowmap.read_layout(measured.path)}
    inputs, _ = science.geometry(maps.inputs)
    assert len(inputs) == 72 and len(listed) == 71
    for a in inputs:
        if a['packet_idx'] == UNLISTED:
            assert a['position_enu_m'] is None and a['element'] is None and a['pol'] is None and a['station'] == 'F ADC 11'
            continue
        r = listed[a['packet_idx']]
        pol = ('P1', 'P2')[int(r['pol'])]
        assert a['station'] == f"{r['row']}{r['col']} {pol} · {r['slot']} ADC {r['adc']}"
        assert (a['element'], a['pol']) == (r['row'] + r['col'], pol)
        assert tuple(a['position_enu_m']) == tuple(float(r[axis]) for axis in 'xyz')
    # The map's own ADC-order names would put the first pair on E1.
    assert next(a for a in inputs if a['packet_idx'] == 0)['element'] == 'N31E2'


def test_the_collector_and_the_spectra_page_use_the_same_stations(measured, monkeypatch):
    from casm_monitor.web import snaps
    pages = {a['packet_idx']: a['station'] for a in science.geometry(maps.inputs)[0]}
    # The collector process reads the settings and configures no array.
    monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': None})
    assert {a['packet_idx']: a['station'] for a in vis_collector.input_table(maps.inputs, measured.settings)} == pages
    rows = {int(r['packet_idx']): r for r in rowmap.read_inputs(maps.inputs, measured.settings)}
    assert rows[0]['input_label'] == 'N31E2 P1' and rows[0]['map_source'] == measured.path.name
    assert snaps.input_wiring(True, None, placed=True) is None
    assert snaps.input_wiring(True, None) == 'Antenna position not assigned'


def test_an_array_layout_from_before_the_rebuild_names_no_input(dated, repo_settings, tmp_path):
    path = write_array_layout(tmp_path / 'casm_antenna_layout_2026-12-17.csv')
    undated = write_array_layout(tmp_path / 'layout.csv')
    for old in (path, undated):
        rowmap.configure_array(dataclasses.replace(repo_settings, snap_layout_csv=old))
        assert rowmap.station_layout() is None
        inputs, _ = science.geometry(maps.inputs)
        assert all(a['position_enu_m'] is None for a in inputs) and inputs[0]['element'] == 'N31E1'


def test_a_corrected_array_layout_takes_effect_without_a_restart(measured, tmp_path):
    from casm_monitor.web.vis import input_positions
    current = tmp_path / 'current'
    current.symlink_to(measured.path)
    rowmap.configure_array(dataclasses.replace(measured.settings, snap_layout_csv=current))
    version, before = rowmap.layout_version(maps.inputs), input_positions(maps.inputs)
    assert before[0][0] == .4
    current.unlink()
    current.symlink_to(write_array_layout(tmp_path / 'casm_antenna_layout_2026-12-23.csv', exchanged=False))
    assert rowmap.layout_version(maps.inputs) != version
    assert input_positions(maps.inputs)[0][0] == 0
    assert next(a for a in science.geometry(maps.inputs)[0] if a['packet_idx'] == 0)['element'] == 'N31E1'


def test_station_order_is_by_row_and_element_with_unplaced_inputs_last(measured):
    order = [a['packet_idx'] for a in science.station_order(science.geometry(maps.inputs)[0])]
    # Rows differ by half a metre, the antennas of one row by centimetres.
    assert order[:11] == [74, 75, 72, 73, 78, 79, 76, 77, 82, 80, 81]  # F, the northern row
    assert order[-13:] == [2, 3, 0, 1, 6, 7, 4, 5, 10, 11, 8, 9, UNLISTED]


def test_baselines_join_inputs_of_one_polarization_at_their_true_distance(measured):
    inputs, baselines = science.geometry(maps.inputs)
    pol = {a['packet_idx']: a['pol'] for a in inputs}
    assert len(baselines) == 36 * 35 // 2 + 35 * 34 // 2
    assert all(pol[b['i']] == pol[b['j']] for b in baselines)
    pair = next(b for b in baselines if (b['i'], b['j']) == (2, 8))  # E1 and E6 of the first row
    assert pair['ew_m'] == pytest.approx(2) and pair['orientation'] == 'EW' and pair['same_plank']


def test_fringe_stopping_needs_a_position_only_for_the_inputs_used(measured):
    positions = {a['packet_idx']: a['position_enu_m'] for a in science.geometry(maps.inputs)[0]}
    science.require_positions(positions, [0, 1, 82])
    with pytest.raises(HTTPException) as refused:
        science.require_positions(positions, [0, UNLISTED])
    assert refused.value.status_code == 409 and 'input(s) 83' in refused.value.detail
    layout = science.select_layout(REINDEXED + 3600, REINDEXED + 7200)
    assert 'positions_note' not in science.rebuilt_fields(measured.settings, layout)
    note = science.rebuilt_fields(measured.settings, layout, 'sun')['positions_note']
    assert note == 'Fringe-stopping leaves out the inputs without an antenna: F ADC 11.'


def test_signal_level_is_against_the_median_antenna_in_each_channel(collector_ctx, measured, monkeypatch):
    from casm_monitor.web import science_array

    ctx = collector_ctx
    settings = dataclasses.replace(measured.settings, store_root=ctx.settings.store_root)
    ids = [a['packet_idx'] for a in science.geometry(maps.inputs)[0]]
    n, first, second = len(ids), np.triu_indices(len(ids))[0], np.triu_indices(len(ids))[1]
    bandpass = np.array([1, 10, 100, 1000, 1000, 100, 10, 1.])
    power = np.tile(bandpass, (n, 1))
    power[ids.index(5)] *= 10 ** .8
    power[ids.index(6), 3] = 1e9  # one channel of interference
    power[ids.index(7)] = 0
    power[ids.index(UNLISTED)] *= 1e-5  # no antenna: far below, and not in the median
    vis = np.ones((len(first), 8), np.complex64)
    vis[first == second] = power
    monkeypatch.setattr(science_array, '_LEVELS', {})
    with pytest.raises(HTTPException) as empty:
        science_array.signal_levels(settings, ctx.store)
    assert empty.value.status_code == 404
    ctx.shards.write(vis_collector.STREAM_FULL, vis, t0=REINDEXED + 3600, t1=REINDEXED + 3600,
                     meta={'obs': 'o', 'inputs': ids, 't': [REINDEXED + 3600], 'index_epoch': REINDEXED})
    reply = science_array.signal_levels(settings, ctx.store)
    assert (reply['t'], reply['limit_db'], len(reply['levels'])) == (REINDEXED + 3600, 3.0, n)
    levels = reply['levels']
    assert (levels['5'], levels['6'], levels['7'], levels[str(UNLISTED)]) == (8.0, 0.0, None, -50.0)
    assert all(v == 0 for p, v in levels.items() if int(p) not in (5, 6, 7, UNLISTED))
    assert science_array.signal_levels(settings, ctx.store) is reply  # held until the next integration


def test_signal_level_without_a_placed_input_is_unknown():
    from casm_monitor.web.science_array import level_offsets
    assert level_offsets(np.ones((2, 4)), np.array([False, False])) == [None, None]
