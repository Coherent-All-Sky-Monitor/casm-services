"""Write the provisional per-input layout from the provisional board map.

One row per ADC of every board the map lists with a feng_id. Positions stay
unknown (``pos_type`` unknown, x/y/z blank) and ``antenna`` is blank;
``antenna_id`` is a provisional id (9000 + packet_idx) only for tools that
need an integer. On a plank board the element and polarization come from the
rough ADC-order map (ADC 2k is element k+1 P1, ADC 2k+1 is element k+1 P2):
``row`` is the plank, ``col`` the element, ``pol`` P1 or P2 and
``map_source`` says where the names came from. These names are placeholders:
the pages use the array layout instead once it describes the rebuilt array
(``rowmap.read_inputs``). Named inputs of other boards
come from the snap_named_inputs CSV (slot, adc, row, col, pol). ``functional`` is 1 only for a named input (an antenna is
connected). ``state`` copies the board state: Visibilities and the Kafka row
map carry every correlated input of an ``up`` board, named or not, so rerun
this after a state change. Usage, from any directory (the script imports the
package next to it):

    python scripts/make_provisional_layout.py <map_dir>/snap_map_<date>.csv \
        <map_dir>/layout_<date>.csv
"""
import csv
import sys
from pathlib import Path

# The checkout this script belongs to, ahead of any installed copy.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from casm_monitor.collectors.rowmap import corr_input  # noqa: E402
from casm_io.site import site_path

PROVISIONAL_ID = 9000
ROUGH_SOURCE = 'rough ADC order'
NAMED_SOURCE = 'named input map'
FIELDS = ['antenna', 'antenna_id', 'snap', 'snap_ip', 'slot', 'plank', 'state', 'adc', 'packet_idx', 'corr_input',
          'functional', 'include_in_beamforming', 'row', 'col', 'pol', 'input_label', 'map_source', 'pos_type',
          'x', 'y', 'z', 'comments']


def element(plank, adc):
    """(row, col, pol) of a plank input by ADC order."""
    return plank, f'E{adc // 2 + 1}', 'P1' if adc % 2 == 0 else 'P2'


def rows(board, names):
    feng, slot, plank = int(board['feng_id']), board['slot'], board['plank']
    for adc in range(12):
        packet_idx = feng * 12 + adc
        named = names.get((slot, adc))
        name = named or (element(plank, adc) if plank else None)
        row, col, pol = name or ('', '', '')
        corr = corr_input(packet_idx)
        yield dict(antenna='', antenna_id=PROVISIONAL_ID + packet_idx, snap=feng, snap_ip=board['snap_ip'],
                   slot=slot, plank=plank, state=(board.get('state') or 'up').strip(), adc=adc, packet_idx=packet_idx,
                   corr_input='' if corr is None else corr, functional=int(name is not None),
                   include_in_beamforming=0, row=row, col=col, pol=pol,
                   input_label=f'{row}{col} {pol}' if name else '',
                   map_source=(NAMED_SOURCE if named else ROUGH_SOURCE) if name else '',
                   pos_type='unknown', x='', y='', z='',
                   comments=('antenna position not assigned' if name else 'no antenna connected')
                   + ('' if corr is not None else '; not correlated (dropped by the 64-antenna selection)'))


def main(board_map, out):
    with site_path('snap_named_inputs').open(newline='') as fh:
        names = {(r['slot'], int(r['adc'])): (r['row'], r['col'], r['pol']) for r in csv.DictReader(fh)}
    with open(board_map, newline='') as fh:
        boards = [b for b in csv.DictReader(fh) if (b.get('feng_id') or '').strip()]
    with open(out, 'w', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, lineterminator='\n')
        writer.writeheader()
        for board in sorted(boards, key=lambda b: int(b['feng_id'])):
            writer.writerows(rows(board, names))


if __name__ == '__main__':
    main(*sys.argv[1:3])
