"""Synthetic board sets before and after a wiring change."""
import csv
from types import SimpleNamespace

from scripts import make_provisional_layout

maps = SimpleNamespace()
SLOTS = {slot: f'192.0.2.{n}' for n, slot in enumerate('ABCDEFGHIJK', 1)}
FENG = dict(zip('ABCDEFIJ', [0, 1, 2, 3, 4, 6, 10, 9]))
PLANK = {slot: f'N{n}' for n, slot in enumerate('ABCDEF', 31)}


def board_map(path, ids, synced=False):
    with path.open('w', newline='') as fh:
        writer = csv.writer(fh, lineterminator='\n')
        writer.writerow('chassis slot feng_id snap_ip plank serial state note'.split())
        for slot, ip in SLOTS.items():
            state = 'up' if slot in PLANK else 'standby'
            if synced:
                state = 'tx_off' if slot in 'GHI' else 'up'
            if slot not in ids:
                state = 'not_up'
            writer.writerow([1, slot, ids.get(slot), ip, PLANK.get(slot), f'test-{slot}', state, ''])
    make_provisional_layout.main(path, path.with_name(path.name.replace('snap_map', 'layout')))


def build(root):
    (root / 'snap_named_inputs').write_text(
        'slot,adc,row,col,pol\nJ,3,C01,E1,P2\nJ,8,S02,E1,P1\nJ,9,S02,E1,P2\n')
    maps.root = root
    maps.shared = root / 'casm_antenna_layout_2026-08-07.csv'
    with maps.shared.open('w', newline='') as fh:
        writer = csv.writer(fh)
        writer.writerow('antenna x y z snap adc packet_idx functional pos_type include_in_beamforming row col snap_ip slot'.split())
        for packet in range(24):
            snap, adc = divmod(packet, 12)
            slot = 'AB'[snap]
            writer.writerow([packet+1, adc, snap, 0, snap, adc, packet, 1, 'antenna', 1,
                             f'N{snap+1:02}', f'E{adc+1}', SLOTS[slot], slot])
    maps.current = root / 'current'
    maps.current.symlink_to(maps.shared)
    for directory, synced in ((root, False), (root / 'synced', True)):
        folder = directory / 'provisional'
        folder.mkdir(parents=True)
        ids = dict(FENG, G=8, H=7) if synced else FENG
        board_map(folder / 'snap_map_2026-12-19.csv', ids, synced)
        pair = '    reference_pair: [2, 8]\n' if synced else ''
        (directory / 'monitor.yaml').write_text(f'''snap:
  layout_csv: {maps.current}
  relay_boards: []
  outrigger:
    ip: 203.0.113.7
    feng_id: 4
    adc: 7
    poll: false
    note: Not polled
  provisional_map:
    boards_csv: provisional/snap_map_2026-12-19.csv
    inputs_csv: provisional/layout_2026-12-19.csv
{pair}  rewired:
    utc: "2026-12-18T00:00:00Z"
  reindexed:
    utc: "2026-12-19T06:22:24Z"
  read_interval_s: 900
cal:
  readers_use_corr_input: false
''')
    maps.config = root / 'monitor.yaml'
    maps.boards = root / 'provisional/snap_map_2026-12-19.csv'
    maps.inputs = root / 'provisional/layout_2026-12-19.csv'
    maps.synced_config = root / 'synced/monitor.yaml'
    maps.synced_boards = root / 'synced' / maps.boards.relative_to(root)
    maps.synced_inputs = root / 'synced' / maps.inputs.relative_to(root)
    maps.old_inputs = root / 'provisional/layout_2026-12-18.csv'
    # Put a board across the two dropped correlator inputs.
    board_map(root / 'provisional/snap_map_2026-12-18.csv', dict(zip('ABCDEFIJ', [0, 9, 5, 2, 8, 3, 1, 6])))

    # Earlier maps recorded unknown element numbers and omitted polarization.
    with maps.old_inputs.open(newline='') as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        if row['plank']:
            row.update(col='E?', pol='', input_label='', map_source='')
    with maps.old_inputs.open('w', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
