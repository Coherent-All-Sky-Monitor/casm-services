"""Provisional SNAP map: read list, labels, packet_idx and history identity.

The SNAP reader and SNAPs page use ``snap.provisional_map``; every other
consumer keeps the shared layout. Fixtures only: nothing here contacts a host.
"""
import csv
import dataclasses
import json
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from casm_monitor import snapmap
from casm_monitor.collectors.rowmap import corr_input
from casm_monitor.config import Settings, load_settings
from casm_monitor.jobs.snap_read import ingest, ssh_command
from casm_monitor.jobs.snap_timing import antenna_ips
from casm_monitor.store import ShardWriter, Store
from casm_monitor.web import snap_spectra as module
from casm_monitor.web.snaps import board_table, configured_board_table, snap_inventory

from tests.rebuild import FENG, PLANK, SLOTS, maps

OUTRIGGER = '203.0.113.7'
REWIRED = 1797552000.0  # 2026-12-18T00:00:00Z
REINDEXED = 1797661344.0  # 2026-12-19T06:22:24Z
NOW = REWIRED + 3 * 86400
ROUGH = 'rough ADC order'


def element(slot, adc):
    """Rough ADC-order name of a plank input: ADC 2k and 2k+1 are element k+1, P1 and P2."""
    return f"{PLANK[slot]}E{adc // 2 + 1} {'P1' if adc % 2 == 0 else 'P2'}"


@pytest.fixture(scope='module')
def repo_settings():
    return dataclasses.replace(load_settings(maps.config), snap_layout_csv=maps.shared)


@pytest.fixture(autouse=True)
def august_layout(monkeypatch):
    from casm_monitor.collectors import rowmap
    monkeypatch.setattr(rowmap, 'LAYOUT_CSV', maps.shared)


def rows(path):
    with Path(path).open(newline='') as fh:
        return list(csv.DictReader(fh))


def flipped_map(tmp_path, states):
    """Copy of the provisional map with some slots set to another state."""
    out = tmp_path / 'snap_map.csv'
    table = rows(maps.boards)
    for row in table:
        row['state'] = states.get(row['slot'], row['state'])
    with out.open('w', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)
    return out


# -- map files and read list ------------------------------------------------
def test_map_files_match_the_bring_up():
    table = {r['slot']: r for r in rows(maps.boards)}
    assert {s: r['snap_ip'] for s, r in table.items()} == SLOTS
    assert {s: r['state'] for s, r in table.items()} == {
        **{s: 'up' for s in 'ABCDEF'}, 'G': 'not_up', 'H': 'not_up', 'K': 'not_up',
        'I': 'standby', 'J': 'standby'}
    assert {s: int(r['feng_id']) for s, r in table.items() if r['feng_id']} == FENG
    assert {s: r['plank'] for s, r in table.items() if r['plank']} == PLANK
    inputs = rows(maps.inputs)
    assert len(inputs) == 8 * 12
    for row in inputs:
        assert row['antenna'] == ''  # never an invented antenna number
        assert int(row['antenna_id']) == 9000 + int(row['packet_idx'])  # provisional id only
        assert int(row['packet_idx']) == int(row['snap']) * 12 + int(row['adc'])
        corr = corr_input(int(row['packet_idx']))
        assert row['corr_input'] == ('' if corr is None else str(corr))
        assert row['include_in_beamforming'] == '0' and row['pos_type'] == 'unknown'
        assert row['x'] == row['y'] == row['z'] == ''
        if row['plank']:
            adc = int(row['adc'])
            assert (row['row'], row['col'], row['pol'], row['functional']) == (
                row['plank'], f'E{adc // 2 + 1}', 'P1' if adc % 2 == 0 else 'P2', '1')
            assert row['input_label'] == element(row['slot'], adc) and row['map_source'] == ROUGH
    j = {int(r['adc']): r for r in inputs if r['snap_ip'] == SLOTS['J']}
    assert {a: r['input_label'] for a, r in j.items() if r['input_label']} == {
        3: 'C01E1 P2', 8: 'S02E1 P1', 9: 'S02E1 P2'}
    assert {r['map_source'] for r in j.values() if r['input_label']} == {'named input map'}
    assert [a for a, r in j.items() if r['functional'] == '1'] == [3, 8, 9]
    assert all(r['functional'] == '0' for r in inputs if r['snap_ip'] == SLOTS['I'])


def test_read_list_is_exactly_core_boards_a_to_f(repo_settings):
    boards = snapmap.all_boards(repo_settings)
    assert sorted(b.slot for b in boards) == list('ABCDEF')
    assert all(b.role == 'antenna' and b.polled for b in boards)
    assert {b.ip: b.feng_id for b in boards} == {SLOTS[s]: FENG[s] for s in 'ABCDEF'}
    ips = snapmap.board_ips(repo_settings)
    command = ' '.join(ssh_command(repo_settings, ips))
    for slot in 'GHIJK':
        assert SLOTS[slot] not in command
    assert OUTRIGGER not in command
    assert sorted(antenna_ips(repo_settings)) == sorted(SLOTS[s] for s in 'ABCDEF')
    assert antenna_ips(repo_settings)[0] == SLOTS['A']  # PPS reference is feng 0


def test_unread_boards_are_listed_with_their_state(repo_settings):
    unread = {b.ip: b for b in snapmap.unread_boards(repo_settings)}
    assert {ip: b.state for ip, b in unread.items()} == {
        SLOTS['I']: 'standby', SLOTS['J']: 'standby', SLOTS['G']: 'not_up',
        SLOTS['H']: 'not_up', SLOTS['K']: 'not_up', OUTRIGGER: 'not_polled'}
    assert unread[OUTRIGGER].note == 'Not polled'
    assert unread[OUTRIGGER].feng_id is None  # its configured 4 is board E now
    assert snapmap.relay_boards(repo_settings) == []


def test_flipping_i_and_j_to_up_reads_eight_boards(repo_settings, tmp_path):
    settings = dataclasses.replace(
        repo_settings, snap_provisional_boards_csv=flipped_map(tmp_path, {'I': 'up', 'J': 'up'}))
    assert sorted(b.slot for b in snapmap.all_boards(settings)) == list('ABCDEFIJ')
    inventory = {b['slot']: b for b in snap_inventory(settings) if b['role'] == 'antenna'}
    assert all(b.get('polled', True) for b in inventory.values())
    j = inventory['J']['inputs']
    assert [j[a]['label'] for a in (3, 8, 9)] == [
        'J · C01E1 P2 · ADC 3', 'J · S02E1 P1 · ADC 8', 'J · S02E1 P2 · ADC 9']
    assert [j[a]['wiring'] for a in (3, 8, 9)] == ['Antenna position not assigned'] * 3
    others = [i for i in j if i['adc'] not in (3, 8, 9)] + inventory['I']['inputs']
    assert len(others) == 21
    assert {i['wiring'] for i in others} == {'No antenna connected'}
    assert all(i['antenna'] is None for b in inventory.values() for i in b['inputs'])
    # Station is the rough ADC-order element of the plank, or a named element.
    stations = {i['station'] for b in inventory.values() for i in b['inputs']}
    assert stations == {None, 'C01E1', 'S02E1'} | {f'{PLANK[s]}E{k}' for s in 'ABCDEF' for k in range(1, 7)}


# -- labels ---------------------------------------------------------------
def test_inventory_labels_slot_plank_adc(repo_settings):
    inventory = snap_inventory(repo_settings)
    order = [b['slot'] for b in inventory if b['role'] == 'antenna']
    assert order == list('ABCDEFIJ')
    a = next(b for b in inventory if b['slot'] == 'A')
    assert [i['label'] for i in a['inputs']] == [f'A · {element("A", k)} · ADC {k}' for k in range(12)]
    assert a['inputs'][0]['label'] == 'A · N31E1 P1 · ADC 0' and a['inputs'][11]['label'] == 'A · N31E6 P2 · ADC 11'
    assert [i['packet_idx'] for i in a['inputs']] == list(range(12))
    b = next(b for b in inventory if b['slot'] == 'B')
    assert [i['packet_idx'] for i in b['inputs']] == list(range(12, 24))
    f = next(b for b in inventory if b['slot'] == 'F')
    assert [i['packet_idx'] for i in f['inputs']] == list(range(72, 84))
    assert b['plank'] == 'N32' and b['serial'] == 'test-B' and b['state'] == 'up'
    standby = [b for b in inventory if b.get('state') == 'standby']
    assert [(b['slot'], b['polled']) for b in standby] == [('I', False), ('J', False)]
    not_up = [b for b in inventory if b['role'] == 'not_up']
    assert [b['slot'] for b in not_up] == ['G', 'H', 'K']
    assert all('inputs' not in b for b in not_up)
    outrigger = next(b for b in inventory if b['role'] == 'outrigger')
    assert outrigger['polled'] is False and outrigger['note'].startswith('Not polled')
    assert outrigger['feng_id'] is None and {i['packet_idx'] for i in outrigger['inputs']} == {None}
    assert not [b for b in inventory if b['role'] == 'relay']


def test_shared_map_output_is_unchanged_without_provisional_map(tmp_path):
    layout = tmp_path / 'layout.csv'
    layout.write_text('antenna,snap,adc,packet_idx,functional,row,col,include_in_beamforming\n'
                      '19,0,6,6,1,N11,E2,1\n')
    mapping = tmp_path / 'map.csv'
    mapping.write_text('chassis,slot,feng_id,snap_ip\n1,A,0,192.0.2.1\n')
    board = board_table(layout, mapping, relays=[])[0]
    assert set(board) == {'ip', 'feng_id', 'slot', 'role', 'inputs'}
    assert set(board['inputs'][6]) == {'adc', 'packet_idx', 'antenna', 'station', 'in_bf', 'functional'}
    settings = Settings(snap_map_csv=mapping, snap_layout_csv=layout)
    assert not settings.snap_map_provisional
    assert settings.snap_boards_csv == mapping and settings.snap_inputs_csv == layout


# -- packet_idx from feng ids ---------------------------------------------
def test_ingest_tags_packet_idx_from_the_provisional_map(repo_settings, tmp_path):
    settings = dataclasses.replace(repo_settings, store_root=tmp_path / 'store')
    store = Store(settings.db_path, store_root=settings.store_root)
    try:
        spectra = np.ones((12, 4096), dtype=np.float32)
        parsed = {'boards': {SLOTS['B']: dict(ts=NOW, spectra=spectra, adc_rms=np.arange(12.0) + 1,
                                              feng_ids_hw=[1], programmed=True)}, 'meta': {}}
        ingest(store, settings, parsed, shards=ShardWriter(store, settings.shards_root))
        tags = [json.loads(r['tags']) for r in store.query(
            'SELECT tags FROM scalars WHERE name = ?', (f"snap.{SLOTS['B']}.adc_rms",))]
        assert sorted(t['packet_idx'] for t in tags) == list(range(12, 24))
        assert {t['mapping'] for t in tags} == {'layout'} and {t['antenna'] for t in tags} == {None}
        summary = json.loads(store.query('SELECT summary FROM snap_read_latest')[0]['summary'])
        assert summary['feng_id_cfg'] == 1 and summary['slot'] == 'B'
        assert summary['input_map'] == 'layout_2026-12-19.csv'
        assert store.query("SELECT COUNT(*) n FROM shards WHERE stream='snap_read'")[0]['n'] == 1
    finally:
        store.close()


# -- every non-SNAP consumer keeps the shared layout ------------------------
def test_non_snap_consumers_keep_the_shared_layout(repo_settings):
    from casm_monitor.collectors import rowmap

    assert load_settings(maps.config).layout_csv == maps.current  # the provisional block does not move it
    assert repo_settings.layout_csv == maps.shared == repo_settings.snap_layout_csv
    assert repo_settings.snap_inputs_csv == maps.inputs
    assert repo_settings.snap_boards_csv == maps.boards
    # Calibration and commissioning swap a snapshot into snap_layout_csv;
    # that never moves the SNAP map, and the SNAP map never moves it.
    snapshot = dataclasses.replace(repo_settings, snap_layout_csv=Path('/x/snapshot.csv'))
    assert snapshot.layout_csv == Path('/x/snapshot.csv') and snapshot.snap_inputs_csv == maps.inputs


# -- config parsing ---------------------------------------------------------
def test_config_parses_rewired_and_relative_paths(repo_settings, tmp_path):
    import shutil

    assert repo_settings.snap_rewired_ts == REWIRED and repo_settings.snap_reindexed_ts == REINDEXED
    # The page notes are optional keys, none set in the deployed config.
    assert (repo_settings.snap_provisional_note, repo_settings.snap_provisional_order_note,
            repo_settings.snap_reindexed_note, repo_settings.snap_frequency_note) == (None, None, None, None)
    assert repo_settings.snap_outrigger_poll is False
    assert repo_settings.cal_readers_use_corr_input is False
    shutil.copytree(maps.root / 'provisional', tmp_path / 'provisional')
    text = maps.config.read_text()
    bad = tmp_path / 'bad.yaml'
    block = ('  provisional_map:\n    boards_csv: provisional/snap_map_2026-12-19.csv\n'
             '    inputs_csv: provisional/layout_2026-12-19.csv\n')
    assert block in text
    broken = {
        'boards_csv and inputs_csv': [text.replace(block, '  provisional_map:\n'),            # null
                                      text.replace(block, '  provisional_map: {}\n')],
        'inputs_csv must be a file path': [text.replace('    inputs_csv: provisional/layout_2026-12-19.csv\n', '')],
        'not a readable file': [text.replace('provisional/layout_2026-12-19.csv', 'provisional/nope.csv')],
        'mis-indented': [text.replace(block, '  provisional_map:\n  boards_csv: provisional/snap_map_2026-12-19.csv\n'
                                             '  inputs_csv: provisional/layout_2026-12-19.csv\n'),
                         text.replace(block, '') + '\nprovisional_map:\n  boards_csv: x\n',
                         text.replace(block, '') + '\nreindexed:\n  utc: "2026-12-19T06:22:24Z"\n'],
        'needs snap.rewired.utc': [text[:text.index('  rewired:')] + text[text.index('  read_interval_s:'):]],
        'snap.rewired needs utc': [text.replace('  rewired:\n    utc: "2026-12-18T00:00:00Z"\n', '  rewired:\n')],
        'snap.reindexed needs utc': [text.replace('  reindexed:\n    utc: "2026-12-19T06:22:24Z"\n', '  reindexed:\n')],
        'reindexed.utc is before': [text.replace('utc: "2026-12-19T06:22:24Z"', 'utc: "2026-12-17T06:22:24Z"')],
        'ISO-8601': [text.replace('utc: "2026-12-18T00:00:00Z"', 'utc: "yesterday"'),
                     text.replace('utc: "2026-12-19T06:22:24Z"', 'utc: "today"')],
        'poll': [text.replace('    poll: false\n', '    poll: "no"\n')],
        'readers_use_corr_input': [text.replace('  readers_use_corr_input: false\n',
                                                '  readers_use_corr_input: "yes"\n')],
    }
    for message, variants in broken.items():
        for variant in variants:
            assert variant != text, message
            bad.write_text(variant)
            with pytest.raises(ValueError, match=message):
                load_settings(bad)
    bad.write_text(text.replace('  readers_use_corr_input: false\n', '  readers_use_corr_input: true\n'))
    assert load_settings(bad).cal_readers_use_corr_input is True
    # A config that still sets the notes loads them unchanged.
    noted = text.replace(block, block + '    note: Map note.\n    plank_order_note: Order note.\n').replace(
        '    utc: "2026-12-19T06:22:24Z"\n', '    utc: "2026-12-19T06:22:24Z"\n    note: Origin note.\n'
        '  frequency_note: Frequency note.\n')
    bad.write_text(noted)
    settings = load_settings(bad)
    assert (settings.snap_provisional_note, settings.snap_provisional_order_note, settings.snap_reindexed_note,
            settings.snap_frequency_note) == ('Map note.', 'Order note.', 'Origin note.', 'Frequency note.')
    plain = tmp_path / 'plain.yaml'
    start = text.index('  provisional_map:')
    plain.write_text(text[:start] + text[text.index('  read_interval_s:'):])
    settings = load_settings(plain)
    assert not settings.snap_map_provisional and settings.snap_rewired_ts is None
    assert settings.snap_reindexed_ts is None
    assert settings.snap_boards_csv == settings.snap_map_csv


def test_relays_and_outrigger_are_off_unless_written(tmp_path):
    """Defaults never contact a board: no relays, outrigger only with poll: true."""
    bare = tmp_path / 'bare.yaml'
    bare.write_text('snap:\n  outrigger: {ip: 203.0.113.7, feng_id: 4, adc: 7}\n')
    settings = load_settings(bare)
    assert settings.snap_relay_boards == () and settings.snap_outrigger_poll is False
    assert Settings().snap_relay_boards == () and Settings().snap_outrigger_poll is False
    bare.write_text('snap:\n  outrigger: {ip: 203.0.113.7, feng_id: 4, adc: 7, poll: true}\n'
                    '  relay_boards: [192.0.2.5]\n')
    settings = load_settings(bare)
    assert settings.snap_outrigger_poll is True and settings.snap_relay_boards == ('192.0.2.5',)


# -- web: history identity across the rebuild -------------------------------
@pytest.fixture
def web(tmp_path, monkeypatch, repo_settings):
    settings = dataclasses.replace(
        repo_settings, store_root=tmp_path / 'store', registry_dir=tmp_path / 'registry',
        observation_cache_root=tmp_path / 'preview')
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


def save(shards, ip, ts, value=1e-6, epoch='e1'):
    data = np.full((12, 4096), value, dtype='float32')
    return shards.write('snap_read', data, t0=ts, meta={'ip': ip, 'eq_epoch': epoch, 'fft_shift': 3})


def test_live_view_starts_at_the_rebuild_and_lists_unread_boards(web):
    client, store, shards, _ = web
    save(shards, SLOTS['A'], REWIRED - 9 * 86400)
    save(shards, SLOTS['A'], NOW - 100)
    save(shards, SLOTS['I'], NOW - 200)  # standby board: saved, not current
    save(shards, OUTRIGGER, REWIRED - 40 * 86400)
    out = client.get('/api/snap-workspace/spectra').json()
    shown = [b['slot'] for b in out['boards']]
    assert shown == list('ABCDEF')  # standby and unpolled boards stay out of the live view
    a = out['boards'][0]
    assert a['ts'] == NOW - 100 and not a.get('before_rewire')
    assert a['inputs'][3]['label'] == 'A · N31E2 P2 · ADC 3'
    assert a['inputs'][3]['wiring'] == 'Antenna position not assigned'
    assert all(b['spectra_db'] is None for b in out['boards'][1:])
    assert out['provisional']['date'] == '2026-12-19'
    # No configured note: null fields and no fallback text.
    assert out['provisional']['note'] is None and out['provisional']['order_note'] is None
    assert out['rewired']['ts'] == REWIRED
    assert out['reindexed'] == {'ts': REINDEXED, 'note': None}
    assert 'frequency_note' not in out
    assert {b['ip']: b['state'] for b in out['not_read']} == {
        SLOTS['I']: 'standby', SLOTS['J']: 'standby', SLOTS['G']: 'not_up',
        SLOTS['H']: 'not_up', SLOTS['K']: 'not_up', OUTRIGGER: 'not_polled'}
    assert store.query('SELECT COUNT(*) n FROM jobs')[0]['n'] == 0


def test_reads_before_the_origin_are_never_shown(web):
    """Monitor data start at the F-engine ID change: earlier reads are not
    listed, browsed or trended, archive and explicit ids included."""
    client, _, shards, _ = web
    old = save(shards, SLOTS['A'], REWIRED - 9 * 86400)
    between = save(shards, SLOTS['B'], REINDEXED - 3600)  # after the rebuild, before the id change
    for row in (old, between):
        refused = client.get('/api/snap-workspace/spectra', params={'ids': str(row['id'])})
        assert refused.status_code == 409
        assert refused.json()['detail'] == ('Monitor data start at the F-engine ID change, 2026-12-18 22:22 PST, '
                                            '2026-12-19 06:22 UTC. This read is earlier. Choose a later read.')
    # Explicit times and dates before the origin get the same refusal.
    for route, params in (('/api/snap-workspace/spectra', {'at': REINDEXED - 3000, 'archive': True}),
                          ('/api/snap-workspace/spectra-trend', {'ip': SLOTS['B'], 'adc': 0, 'at': REINDEXED - 1}),
                          ('/api/snap-workspace/spectra-catalog', {'day': '2026-12-18'}),
                          ('/api/snap-workspace/spectra-playback', {'day': '2026-12-17'})):
        refused = client.get(route, params=params)
        assert refused.status_code == 409, route
        assert refused.json()['detail'].startswith('Monitor data start at the F-engine ID change'), route
    catalog = client.get('/api/snap-workspace/spectra-catalog', params={'day': '2026-12-19'}).json()
    assert catalog['snapshots'] == [] and catalog['start'] == REINDEXED
    assert client.get('/api/snap-workspace/spectra-days').json()['days'] == []
    trend = client.get('/api/snap-workspace/spectra-trend',
                       params={'ip': SLOTS['B'], 'adc': 0, 'archive': True, 'days': 60}).json()
    assert trend['points'] == [] and trend['start'] == REINDEXED and 'rewired' not in trend


def test_outrigger_reads_follow_the_same_origin(web):
    client, _, shards, _ = web
    old = save(shards, OUTRIGGER, REWIRED - 40 * 86400)
    new = save(shards, OUTRIGGER, NOW - 300)
    assert client.get('/api/snap-workspace/spectra', params={'ids': str(old['id'])}).status_code == 409
    out = client.get('/api/snap-workspace/spectra', params={'ids': str(new['id'])}).json()
    card = next(b for b in out['boards'] if b['ip'] == OUTRIGGER)
    assert card['ts'] == NOW - 300 and card['spectra_db'] is not None and not card.get('before_rewire')
    trend = client.get('/api/snap-workspace/spectra-trend',
                       params={'ip': OUTRIGGER, 'adc': 7, 'archive': True, 'days': 60}).json()
    assert [p['ts'] for p in trend['points']] == [NOW - 300] and 'rewired' not in trend


def test_snap_history_starts_at_the_id_change_with_current_labels(web):
    client, _, shards, _ = web
    save(shards, SLOTS['B'], REINDEXED - 3600)
    first = save(shards, SLOTS['B'], REINDEXED + 60)
    save(shards, SLOTS['B'], NOW - 100)
    trend = client.get('/api/snap-workspace/spectra-trend', params={'ip': SLOTS['B'], 'adc': 0}).json()
    assert [p['ts'] for p in trend['points']] == [REINDEXED + 60, NOW - 100]
    assert trend['history_start'] == REINDEXED and 'rewired' not in trend
    out = client.get('/api/snap-workspace/spectra', params={'ids': str(first['id'])}).json()
    b = next(b for b in out['boards'] if b['ip'] == SLOTS['B'])
    assert not b.get('before_rewire') and b['inputs'][0]['label'] == 'B · N32E1 P1 · ADC 0'
    assert out['reindexed'] == {'ts': REINDEXED, 'note': None}


def test_changes_never_use_reads_before_the_origin(web, monkeypatch):
    client, _, shards, _ = web
    # 20 earlier reads 30 dB hotter, then 4 after the origin: joined, they
    # would read as a power drop; kept apart, the new series is too short.
    pre = [save(shards, SLOTS['A'], REINDEXED - (20 - k) * 900, value=1e-3)['id'] for k in range(20)]
    post = [save(shards, SLOTS['A'], REINDEXED + (k + 1) * 900)['id'] for k in range(4)]
    monkeypatch.setattr(module.time, 'time', lambda: REINDEXED + 4 * 900 + 100)
    out = client.get('/api/snap-workspace/changes').json()
    a = [i for i in out['inputs'] if i['ip'] == SLOTS['A']]
    assert len(a) == 12
    assert {(i['state'], i['label']) for i in a} == {('unknown', 'Not enough history')}
    assert all(i['sample_ids'] == post for i in a)
    assert a[3]['input_label'] == 'A · N31E2 P2 · ADC 3'
    assert {i['ip'] for i in out['inputs']} == {SLOTS[s] for s in 'ABCDEF'}
    straddle = ','.join(str(i) for i in pre[-2:] + post[:2])
    response = client.get('/api/snap-workspace/change-detail', params={'ids': straddle, 'adc': 0})
    assert response.status_code == 409 and response.json()['detail'].startswith('Monitor data start')


def test_beamforming_is_unavailable_on_a_provisional_map(web):
    client, _, _, _ = web
    out = client.get('/api/snap-workspace/beamforming').json()
    assert out['status'] == 'unavailable' and 'Provisional map' in out['note']
    assert len(out['inputs']) == 8 * 12
    assert all(i['beamforming'] is None and i['antenna'] is None for i in out['inputs'])


def test_health_lists_only_boards_that_are_read(web):
    client, _, _, _ = web
    out = client.get('/api/snap-workspace/health').json()
    ips = [b['ip'] for b in out['boards']]
    assert sorted(ips) == sorted(SLOTS[s] for s in 'ABCDEF')


def test_figure_sets_follow_the_snap_inventory(repo_settings):
    from casm_monitor.figures.snap_figures import _boards_inputs

    boards = configured_board_table(repo_settings)
    picked = _boards_inputs(boards, 'all12')
    assert [b['slot'] for b, _ in picked] == list('ABCDEF')
    assert sum(len(items) for _, items in picked) == 72
    assert _boards_inputs(boards, 'beamforming') == []


# -- SNAP input -> visibility-file input ------------------------------------
def corr_by_slot(path):
    by_slot = {}
    for row in rows(path):
        if row['slot'] in 'ABCDEF' and row['corr_input']:
            by_slot.setdefault(row['slot'], []).append(int(row['corr_input']))
    return by_slot


def test_corr_input_rule_is_the_measured_one():
    assert [corr_input(p) for p in range(64)] == list(range(64))
    assert corr_input(64) is None and corr_input(65) is None  # feng 5 ADC 4 and 5
    assert [corr_input(p) for p in range(66, 130)] == list(range(64, 128))
    assert corr_input(130) is None and corr_input(131) is None
    # Current ids: A to E are file inputs 0-59, F (feng 6) is 70-81; none dropped.
    assert corr_by_slot(maps.inputs) == {'A': list(range(0, 12)), 'B': list(range(12, 24)), 'C': list(range(24, 36)),
                                    'D': list(range(36, 48)), 'E': list(range(48, 60)), 'F': list(range(70, 82))}
    # The earlier ids put an up board on feng 5: two of its inputs are dropped.
    old = corr_by_slot(maps.old_inputs)
    assert old['C'] == [60, 61, 62, 63, *range(64, 70)] and sum(len(v) for v in old.values()) == 70


# -- a broken provisional map reads nothing ---------------------------------
def drop_state_column(text):
    lines = [line.split(',') for line in text.splitlines()]
    k = lines[0].index('state')
    return '\n'.join(','.join(c for i, c in enumerate(line) if i != k) for line in lines) + '\n'


G_ROW = '1,G,,192.0.2.7,,test-G,not_up,'
BROKEN_MAPS = {
    'missing': None,
    'empty': lambda text: '',
    'standby-only': lambda text: 'chassis,slot,feng_id,snap_ip,state\n1,I,1,192.0.2.9,standby\n',
    'blank-state-on-G': lambda text: text.replace(G_ROW, '1,G,,192.0.2.7,,test-G,,'),
    'padded-Up-on-G': lambda text: text.replace(G_ROW, '1,G,,192.0.2.7,,test-G, Up ,'),
    'no-state-column': drop_state_column,
    'State-header': lambda text: text.replace(',state,', ',State,', 1),
    'second-up-row-for-G': lambda text: text + '1,G,7,192.0.2.7,,test-G,up,\n',
    'second-up-row-for-A': lambda text: text + '1,A,7,192.0.2.1,N31,test-A,up,\n',
    'duplicate-feng-id': lambda text: text + '1,L,0,192.0.2.99,,x,up,\n',
    'shell-in-snap-ip': lambda text: text.replace('192.0.2.2', '192.0.2.2; rm x'),
    'unknown-state': lambda text: text.replace('1,C,2,192.0.2.3,N33,test-C,up,',
                                               '1,C,2,192.0.2.3,N33,test-C,broken,'),
    'outrigger-in-map': lambda text: text + '1,L,,203.0.113.7,,x,not_up,\n',
}


@pytest.fixture(params=list(BROKEN_MAPS))
def broken_map(request, repo_settings, tmp_path):
    path = tmp_path / 'snap_map.csv'
    edit = BROKEN_MAPS[request.param]
    if edit is not None:
        edited = edit(maps.boards.read_text())
        assert edited != maps.boards.read_text()
        path.write_text(edited)
    return dataclasses.replace(repo_settings, snap_provisional_boards_csv=path,
                               store_root=tmp_path / 'store')


def test_unusable_provisional_map_contacts_no_board(broken_map, monkeypatch):
    from casm_monitor.jobs import snap_read

    settings = broken_map
    for listing in (snapmap.all_boards, snapmap.board_ips, snapmap.relay_boards, snapmap.unread_boards,
                    snapmap.antenna_boards, snapmap.provisional_boards, snap_inventory):
        with pytest.raises(snapmap.BoardMapError, match='no board is read'):
            listing(settings)
    contacted = []
    monkeypatch.setattr(snap_read, 'load_settings', lambda _config: settings)
    monkeypatch.setattr(snap_read, 'read_boards_remote', lambda *a, **k: contacted.append(a))
    with pytest.raises(snapmap.BoardMapError):
        snap_read.run({'reason': 'scheduled'})
    assert contacted == []


def test_unusable_map_skips_snap_figures_and_answers_503(broken_map, monkeypatch):
    from casm_monitor.jobs import render_figures
    from casm_monitor.web.app import create_app

    settings = broken_map
    store = Store(settings.db_path, store_root=settings.store_root)
    try:
        result = render_figures._render_snaps(store, settings)
    finally:
        store.close()
    assert result['skipped'].startswith('board map unusable') and 'no board is read' in result['skipped']
    from casm_monitor.collectors import rowmap

    monkeypatch.delenv('CASM_MONITOR_WORKSPACE', raising=False)
    # create_app sets this process's array layout; keep it to this test.
    monkeypatch.setattr(rowmap, 'ARRAY', {'layout': None, 'dated': None})
    with TestClient(create_app(settings)) as client:
        for route in ('/api/snaps/boards', '/api/snap-workspace/spectra'):
            reply = client.get(route)
            assert reply.status_code == 503, (route, reply.status_code, reply.text[:200])
            assert 'no board is read' in reply.json()['detail']


def test_ssh_lines_take_plain_ipv4_only(repo_settings, tmp_path, monkeypatch):
    from casm_monitor.jobs import snap_read, snap_timing

    assert ssh_command(repo_settings, [SLOTS['A']])[-1] == SLOTS['A']
    started = []
    monkeypatch.setattr(snap_timing.subprocess, 'Popen', lambda *a, **k: started.append(a))
    for bad in ('192.0.2.2; rm x', ' 192.0.2.2', '192.0.2.001', '$(id)', 'gateway.example', 1):
        with pytest.raises(snapmap.BoardMapError):
            ssh_command(repo_settings, [SLOTS['A'], bad])
        with pytest.raises(snapmap.BoardMapError):
            snap_timing.read_remote(repo_settings, [SLOTS['A'], bad], lambda: True)
    assert started == []
    # Without a provisional map the shared-style map is read leniently; a bad
    # cell still stops the read before any contact.
    shared = tmp_path / 'casm_snap_map.csv'
    shared.write_text('chassis,slot,feng_id,snap_ip\n1,A,0,192.0.2.1\n1,B,9,192.0.2.2; rm x\n')
    settings = dataclasses.replace(repo_settings, snap_provisional_boards_csv=None,
                                   snap_provisional_inputs_csv=None, snap_map_csv=shared,
                                   store_root=tmp_path / 'store')
    contacted = []
    monkeypatch.setattr(snap_read, 'load_settings', lambda _config: settings)
    monkeypatch.setattr(snap_read, 'read_boards_remote', lambda *a, **k: contacted.append(a))
    with pytest.raises(snapmap.BoardMapError, match='not plain IPv4'):
        snap_read.run({'reason': 'scheduled'})
    assert contacted == []


def test_mapped_boards_never_come_back_as_relays_or_outrigger(repo_settings):
    relays = (SLOTS['E'], SLOTS['G'], SLOTS['H'], SLOTS['I'], '192.0.2.200')
    settings = dataclasses.replace(repo_settings, snap_relay_boards=relays)
    assert [b.ip for b in snapmap.relay_boards(settings)] == ['192.0.2.200']
    ips = snapmap.board_ips(settings)
    assert set(relays[1:4]).isdisjoint(ips) and ips.count(SLOTS['E']) == 1  # E is read once, as board E
    for ip in (SLOTS['G'], SLOTS['J']):  # not up, standby
        polled = dataclasses.replace(repo_settings, snap_outrigger_ip=ip, snap_outrigger_poll=True)
        with pytest.raises(snapmap.BoardMapError):
            snapmap.all_boards(polled)


def test_outrigger_feng_id_clash_raises_only_when_polled(repo_settings):
    """The outrigger keeps feng_id 4 in the config; board E is feng 4 now."""
    assert repo_settings.snap_outrigger_feng_id == FENG['E'] == 4
    card = snapmap.outrigger_board(repo_settings)
    assert card.feng_id is None and card.polled is False and card.state == 'not_polled'
    assert sorted(snapmap.board_ips(repo_settings)) == sorted(SLOTS[s] for s in 'ABCDEF')
    polled = dataclasses.replace(repo_settings, snap_outrigger_poll=True)
    for listing in (snapmap.all_boards, snapmap.board_ips, snapmap.unread_boards):
        with pytest.raises(snapmap.BoardMapError, match='feng_id 4 is also a core board.s: no board is read'):
            listing(polled)
    free = dataclasses.replace(polled, snap_outrigger_feng_id=7)
    assert snapmap.outrigger_board(free).feng_id == 7 and OUTRIGGER in snapmap.board_ips(free)


def test_repo_relay_list_has_no_dead_board():
    import yaml

    snap = yaml.safe_load((maps.synced_config).read_text())['snap']
    assert not {SLOTS['G'], SLOTS['H']} & set(snap['relay_boards'])  # each would cost a read timeout


# -- legacy SNAP history routes stay after the rebuild ----------------------
@pytest.fixture
def snaps_web(tmp_path, repo_settings, monkeypatch):
    from casm_monitor.web import snaps

    settings = dataclasses.replace(repo_settings, store_root=tmp_path / 'store')
    store = Store(settings.db_path, store_root=settings.store_root)
    readonly = Store(settings.db_path, store_root=settings.store_root, read_only=True)
    monkeypatch.setattr(snaps.time, 'time', lambda: NOW)
    app = FastAPI()
    app.include_router(snaps.build_router(settings, readonly))
    with TestClient(app) as client:
        yield client
    readonly.close()
    store.close()


def test_snap_history_and_trend_refuse_windows_before_the_id_change(snaps_web):
    for route in ('/api/snaps/history', '/api/snaps/trend'):
        for t0, t1 in ((REWIRED - 3600, REWIRED + 3600), (REINDEXED - 3600, REINDEXED + 3600),
                       (REINDEXED - 3600, REINDEXED)):
            refused = snaps_web.get(route, params={'packet_idx': 3, 't0': t0, 't1': t1})
            assert refused.status_code == 409
            assert refused.json()['detail'].startswith('Monitor data start at the F-engine ID change')
            assert '2026-12-18 22:22 PST, 2026-12-19 06:22 UTC' in refused.json()['detail']
    trend = snaps_web.get('/api/snaps/trend', params={'packet_idx': 3})  # default 30 d starts at the change
    assert trend.status_code == 200
    history = snaps_web.get('/api/snaps/history', params={'packet_idx': 72, 't0': REINDEXED + 60})
    assert history.status_code == 200 and history.json()['row'] == 13 and history.json()['t'] == []
