"""Bounded, reproducible scientific views of already-collected visibility data.

The existing native observation reader is reachable only through an explicitly
selected bounded recording mode. No calibration builder or operational command
is reachable. Plotting and transforms belong to the existing CASM scientific
modules. Only immutable local view artifacts are written here.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from datetime import datetime, timezone
from concurrent.futures import Future, TimeoutError as FutureTimeout
from pathlib import Path
from casm_io.site import site_path
from typing import Literal

import numpy as np
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from .. import vis_ops
from ..collectors import rowmap
from ..collectors.vis import DT_S, STREAM_AVG8, STREAM_FULL, input_table
from ..observation import cache_dir, file_identity, read_json, recorded_product
from .vis import VisStore, input_positions, _shard_meta_times
from .visibility_metrics import count, profiled, stage
from .visibility_cache import manifest_identity

LAYOUT_ROOT: Path | None = None
MAX_PAIRS = 6
MAX_CELLS = 12_000_000
MAX_SAMPLES = 4600
# Plot title of each reference (vis_ops.FRINGE_REFERENCES).
REFERENCE_TITLES = {'raw': 'Raw', 'sun': 'Sun fringe-stopped', 'cyg-a': 'Cyg A fringe-stopped', 'cas-a': 'Cas A fringe-stopped'}
PLOT_LOCK = threading.Lock()
_RENDER_LOCK = threading.Lock()
_RENDER_FLIGHTS = {}
VERSION = 1


def code_provenance():
    """Content identities, including editable installed scientific modules."""
    import inspect
    from casm_vis_analysis import fringe_stop, solar_waterfall
    from casm_vis_analysis.plotting import fringe_diag, phase_freq, autocorr
    files = [Path(__file__), Path(__file__).with_name('science_recorded.py'), Path(__file__).with_name('science_transit.py'), Path(__file__).with_name('calibration_reference.py'), Path(__file__).with_name('science_array.py'), Path(__file__).with_name('science_plotting.py')]
    files.extend(Path(inspect.getfile(m)) for m in [vis_ops, fringe_stop, solar_waterfall, fringe_diag, phase_freq, autocorr])
    files.extend(Path(__file__).with_name(name) for name in ('vis.py', 'visibility_cache.py', 'figure_ranges.py'))
    import importlib
    files.extend(Path(inspect.getfile(importlib.import_module(name))) for name in [
        'casm_vis_analysis.beam_power','bf_weights_generator.plot_transit',
        'bf_weights_generator.snap_weights','casm_io.correlator.reader'])
    return [{'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in files]


class ScienceRequest(BaseModel):
    pairs: list[tuple[int, int]] = Field(min_length=1, max_length=MAX_PAIRS)
    t0: float
    t1: float
    fmin: float = 390.0
    fmax: float = 485.0
    kind: Literal['phase_waterfall', 'amplitude_waterfall', 'phase_spectrum', 'amplitude_spectrum', 'real_waterfall', 'imag_waterfall', 'real_spectrum', 'imag_spectrum', 'autos'] = 'phase_waterfall'
    spectrum_statistic: Literal['latest', 'mean'] = 'mean'
    amplitude_normalization: Literal['none', 'channel_mean'] = 'none'
    reference: Literal['raw', 'sun', 'cyg-a', 'cas-a'] = 'sun'
    resolution: Literal['avg8', 'full', 'recorded'] = 'avg8'
    layout_id: str | None = None
    compare_t0: float | None = None
    compare_t1: float | None = None
    calibration_reference_id: str | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')
    time_tz: Literal['America/Los_Angeles', 'UTC'] = 'America/Los_Angeles'

    @field_validator('t0', 't1', 'compare_t0', 'compare_t1', mode='before')
    @classmethod
    def parse_time(cls, value):
        if isinstance(value, str):
            try:
                return float(value)
            except ValueError:
                parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                if parsed.tzinfo is None:
                    raise ValueError('ISO timestamps require an explicit timezone')
                return parsed.timestamp()
        return value


# Refusal for anything that needs antenna positions on a layout without them.
UNKNOWN_POSITIONS = ('Antenna positions are unknown for the rebuilt array. Fringe-stopping, '
                     'delay models and baseline geometry need them; use Raw.')
NO_LAYOUT = rowmap.NO_LAYOUT
NOT_CORRELATED = 'not correlated (dropped by the 64-antenna selection)'
ALL_WIRED = 'No beamforming set for the rebuilt array, showing all wired inputs.'


def positions_note(rows, positions, reference='raw'):
    """What the missing positions of ``rows`` (:func:`input_table`) mean for a
    view with this reference; None when every shown input has what it needs."""
    if not positions:
        return UNKNOWN_POSITIONS
    missing = [r.get('label') or str(r['packet_idx']) for r in rows if r['packet_idx'] not in positions]
    if reference == 'raw' or not missing:
        return None
    return f'Fringe-stopping leaves out the inputs without an antenna: {", ".join(missing)}.'


def rebuilt_fields(settings, layout, reference='raw'):
    """Reply fields of a view drawn from the provisional layout; none for a
    dated CAsMan layout, so those replies keep their shape."""
    if not layout.get('provisional'):
        return {}
    from .snap_history import reindexed, rewired
    rows = input_table(layout['path'])
    dropped = [dict(packet_idx=r['packet_idx'], label=r.get('label'), note=NOT_CORRELATED)
               for r in rows if 'corr_input' in r and r['corr_input'] is None]
    correlated = [r for r in rows if r.get('corr_input', 0) is not None]
    fields = dict(provisional=dict(date=layout.get('date'), id=layout.get('id'),
                                   note=getattr(settings, 'snap_provisional_note', None),
                                   order_note=getattr(settings, 'snap_provisional_order_note', None)),
                  positions_note=positions_note(correlated, input_positions(layout['path']), reference), not_correlated=dropped,
                  rewired=rewired(settings), reindexed=reindexed(settings),
                  frequency_note=getattr(settings, 'snap_frequency_note', None))
    return {k: v for k, v in fields.items() if v}


def layout_start(entry):
    """Start (unix s) of a dated layout: its exact ``start`` when given (the
    provisional layout, at ``snap.rewired``), else 00:00 UTC of its date."""
    if entry.get('start') is not None:
        return float(entry['start'])
    return datetime.fromisoformat(entry['date']).replace(tzinfo=timezone.utc).timestamp()


def rebuild_start():
    """Start (unix s) of the current input indexing (``rowmap.index_ts`` of
    this process), else of the provisional layout; -inf without either.
    History is clipped here; other dated boundaries are still refused."""
    index = rowmap.ARRAY.get('index')
    if index is not None:
        return float(index)
    dated = rowmap.ARRAY.get('dated')
    return layout_start(dated) if dated else float('-inf')


def layouts():
    """Only canonical dated layouts, not experimental inclusion variants, plus
    a configured provisional layout dated at the origin (``rowmap.index_ts``).
    With an origin, only layouts in force from it on are listed, none
    starting before it."""
    out = []
    root = site_path("layout_dir", override=LAYOUT_ROOT)
    for p in sorted(root.glob('casm_antenna_layout_*.csv')):
        match = re.fullmatch(r'casm_antenna_layout_(\d{4}-\d{2}-\d{2})\.csv', p.name)
        if match:
            out.append({'id': p.name, 'date': match[1], 'path': str(p.resolve())})
    if rowmap.ARRAY.get('dated'):
        out.append(dict(rowmap.ARRAY['dated']))
    out.sort(key=layout_start)
    origin = rowmap.ARRAY.get('index')
    if origin is None:
        return out
    ends = [layout_start(e) for e in out[1:]] + [math.inf]
    kept = [e for e, end in zip(out, ends) if end > origin]
    for entry in kept:
        if layout_start(entry) < origin:
            entry['start'] = float(origin)
    return kept


def rolling_start(t0, t1):
    """Start of a rolling window ending at ``t1``: ``t0``, or the newest dated
    layout start inside ``(t0, t1]``. Explicit ranges are not clipped:
    :func:`select_layout` refuses them."""
    inside = [layout_start(e) for e in layouts() if t0 < layout_start(e) <= t1]
    return max(inside) if inside else t0


def rolling_note(asked, start, t1, first=None):
    """Window note for a rolling window clipped at a layout start, else None.
    ``first``: the first saved integration (unix s), named when it is a
    later minute than ``start``."""
    if start <= asked:
        return None
    stamp = rowmap.stamp_pt_utc(start)
    later = first is not None and first > start and rowmap.stamp_pt_utc(first) != stamp
    begin = first if later else start
    span = f'{(t1 - begin) / 3600:.1f} h of {(t1 - asked) / 3600:g} h'
    if start == rowmap.ARRAY.get('index'):
        # The origin note is shown beside it; say where the data begin.
        if later:
            return f'Window starts at the first saved data, {rowmap.stamp_pt_utc(first)}: {span}.'
        return f'Window starts at {rowmap.ARRAY.get("origin")}, {stamp}: {span}.'
    head = f'Window starts at the layout change, {stamp}'
    if later:
        head += f'; the first saved data are at {rowmap.stamp_pt_utc(first)}'
    return f'{head}: {span}. Earlier data are other inputs.'


def placed(inputs):
    """Packet ids usable in views: those with a position; every input of a
    provisional layout, which also lists inputs without an antenna, and of a
    layout that has no positions at all (geometry is then refused)."""
    ids = [i['packet_idx'] for i in inputs if i['position_enu_m'] is not None]
    if not ids or any(i.get('provisional') for i in inputs):
        return [i['packet_idx'] for i in inputs]
    return ids


def require_positions(positions, used):
    """409 unless every used input has a position."""
    missing = sorted(i for i in used if positions.get(i) is None)
    if missing and not any(p is not None for p in positions.values()):
        raise HTTPException(409, UNKNOWN_POSITIONS)
    if missing:
        raise HTTPException(409, f'No antenna position for input(s) {", ".join(map(str, missing))}. '
                                 'Fringe-stopping needs it; use Raw or leave them out.')


def element_row(station):
    """``N21`` of ``N21E2`` or ``N21E2 P1 · A ADC 0``; None without an element."""
    match = re.match(r'([A-Z]+\d+)E(\d+|\?)', station or '')
    return match[1] if match else None


def station_order(inputs):
    """Inputs with rows of antennas north to south, each west to east, then
    pol; inputs without a position last, by slot and ADC. The antennas of a
    row differ by centimetres in north, so the mean of the row orders the rows."""
    north = {}
    for a in inputs:
        if a['position_enu_m'] is not None:
            north.setdefault(element_row(a['station']) or a['packet_idx'], []).append(a['position_enu_m'][1])

    def key(a):
        if a['position_enu_m'] is None:
            return 1, str(a.get('slot') or ''), a.get('adc') or 0, a['packet_idx']
        row = north[element_row(a['station']) or a['packet_idx']]
        return 0, -sum(row) / len(row), a['position_enu_m'][0], a['packet_idx']
    return sorted(inputs, key=key)


def select_layout(t0, t1, layout_id=None):
    """The dated layout of an explicit window. 409 for a window starting
    before the origin; 400 for one crossing a later layout boundary."""
    origin = rowmap.ARRAY.get('index')
    if origin is not None and t0 < origin:
        raise HTTPException(409, rowmap.ARRAY['refusal'])
    entries = layouts()
    eligible = [e for e in entries if layout_start(e) <= t0]
    if not eligible:
        raise HTTPException(400, 'No dated layout covers this interval')
    chosen = eligible[-1]
    if layout_id is not None and layout_id != chosen['id']:
        raise HTTPException(400, 'Layout must match the dated layout epoch of the selected interval')
    if any(t0 < layout_start(e) <= t1 for e in entries):
        raise HTTPException(400, 'Split this selection at the dated layout boundary')
    return chosen


def geometry(path):
    """Every input of a layout that has visibilities, with label, plank and
    position, and the baselines between inputs of the same polarization."""
    from casm_io.correlator.mapping import AntennaMapping
    # Inputs the correlator drops have no visibilities.
    rows = [r for r in input_table(path) if r.get('corr_input', 0) is not None]
    # AntennaMapping cannot read a provisional map: no antenna numbers, unknown pols.
    numbered = any(not row.get('provisional') for row in rows)
    mapping = AntennaMapping.load(str(path)) if numbered else None
    positions = input_positions(path)
    by_input = {}
    for r in rows:
        r = dict(r)
        if not r.get('provisional'):
            r['label'] = f"{mapping.format_antenna(r['antenna'])} · {r['station']}"
            r['plank'] = re.sub(r'E(\d+|\?)$', '', r['station'] or '')
        r['position_enu_m'] = positions.get(r['packet_idx'])
        by_input[r['packet_idx']] = r
    baselines = []
    for i, a in by_input.items():
        for j, b in by_input.items():
            if j <= i or i not in positions or j not in positions or a.get('pol') != b.get('pol'):
                continue
            d = [float(q) - float(p) for p, q in zip(positions[i], positions[j])]
            length = math.hypot(*d)
            orientation = 'NS' if abs(d[0]) <= .1 * max(abs(d[1]), .001) else 'EW' if abs(d[1]) <= .1 * max(abs(d[0]), .001) else 'oblique'
            baselines.append({'i': i, 'j': j, 'label': f"{length:.2f} m {orientation}: {a['label']} × {b['label']}",
                              'length_m': length, 'ns_m': d[1], 'ew_m': d[0],
                              'orientation': orientation, 'planks': [element_row(a['station']), element_row(b['station'])],
                              'same_plank': element_row(a['station']) == element_row(b['station'])})
    baselines.sort(key=lambda b: (b['orientation'] != 'NS', -b['length_m']))
    return list(by_input.values()), baselines


def overview_reference_pair(settings, inputs):
    """Configured input pair the Overview draws on a provisional map, or None
    unless both inputs are in this layout."""
    ref = getattr(settings, 'snap_provisional_reference_pair', None)
    present = {r['packet_idx'] for r in inputs}
    return list(ref) if ref and set(ref) <= present else None


def catalog(settings, reader, layout_id=None):
    from .science_transit import calibration_catalog
    from .science_array import INSPECTION_ANTENNAS
    path = rowmap.array_layout().resolve()
    if layout_id:
        selected = next((e for e in layouts() if e['id'] == layout_id), None)
        if not selected:
            raise HTTPException(400, 'Unknown canonical dated layout')
        path = Path(selected['path'])
    inputs, baselines = geometry(path)
    reference = overview_reference_pair(settings, inputs)
    if any(r.get('provisional') for r in inputs):
        # Baselines are chosen by antenna number, which a provisional map lacks:
        # only that of the reference pair is listed, not more than a thousand.
        baselines = [b for b in baselines if reference and {b['i'], b['j']} == set(reference)]
    clause, args = rowmap.epoch_sql(settings)
    span = reader.query('SELECT stream, MIN(t0) AS t0, MAX(t1) AS t1, COUNT(*) AS shards FROM shards WHERE stream IN (?,?)'
                        + clause + ' GROUP BY stream', (STREAM_AVG8, STREAM_FULL, *args))
    intended = {r['packet_idx'] for r in inputs if r['in_bf']}
    default_inputs = intended
    preset_source = 'Intended participation; no current matching payload inspection available'
    cached = read_json(cache_dir(settings)/'membership.json')
    product = recorded_product(settings,reader.latest_scalars())
    try:
        matched = (cached.get('inspection_state') == 'complete' and cached.get('product_id') == product.get('product_id')
                   and product.get('path') and cached.get('identity') == file_identity(product['path']))
    except OSError:
        matched = False
    if matched and path == rowmap.array_layout().resolve():
        slots = {p['antenna']:p['slot'] for p in cached.get('positions',[])}
        members = set(cached.get('antennas',[]))
        default_inputs = {r['packet_idx'] for r in inputs if r['antenna'] in members and slots.get(r['antenna']) == r['packet_idx']}
        preset_source = 'Recorded inspected payload union, matching packet identities; not a health verdict'
    defaults = [b for b in baselines if b['i'] in default_inputs and b['j'] in default_inputs][:3]
    return {'inputs': inputs, 'baselines': baselines, 'default_pairs': [[b['i'], b['j']] for b in defaults],
            'reference_pair': reference,
            'inspection_inputs': [r['packet_idx'] for r in inputs if r['antenna'] in INSPECTION_ANTENNAS],
            'layouts': layouts(), 'current_layout': file_identity(path), 'availability': [dict(r) for r in span],
            'transit_calibrations': calibration_catalog(settings),
            'preset_source': preset_source,
            'limits': {'max_pairs': MAX_PAIRS, 'max_span_days': 7, 'full_max_hours': 168, 'max_cells': MAX_CELLS},
            'warnings': ['Cache stores packet identities, not a layout snapshot. Dated layout association is inferred, not proven.',
                         'avg8 contains irreversible complex averaging over eight channels before fringe-stopping.']}


def validate_request(req):
    vals = [req.t0, req.t1, req.fmin, req.fmax]
    if not all(np.isfinite(vals)) or not 0 < req.t1 - req.t0 <= 7 * 86400:
        raise HTTPException(400, 'Select a finite positive interval of at most seven days')
    if not 0 < req.fmin < req.fmax < 1000:
        raise HTTPException(400, 'Frequency bounds must be finite, ordered MHz values')
    if req.resolution == 'recorded' and req.t1 - req.t0 > 3600:
        raise HTTPException(400, 'Explicit native recording reads are limited to one hour')
    if len(set(req.pairs)) != len(req.pairs) or any(i > j or i < 0 or j >= 256 for i, j in req.pairs):
        raise HTTPException(400, 'Use distinct ascending packet-index pairs, i <= j')
    if req.kind == 'autos' and any(i != j for i, j in req.pairs):
        raise HTTPException(400, 'Autos require i == j')
    if (req.compare_t0 is None) != (req.compare_t1 is None):
        raise HTTPException(400, 'Provide both comparison bounds')
    if req.compare_t0 is not None:
        if req.kind != 'phase_spectrum' or req.reference != 'sun':
            raise HTTPException(400, 'Day comparison uses Sun fringe-stopped phase spectra')
        if req.spectrum_statistic != 'mean':
            raise HTTPException(400, 'Day comparison requires the window complex mean')
        if not np.isfinite([req.compare_t0, req.compare_t1]).all() or not 0 < req.compare_t1 - req.compare_t0 <= 6 * 3600:
            raise HTTPException(400, 'Comparison interval must be positive and no longer than six hours')


@profiled('manifest')
def bounded_rows(vstore, stream, t0, t1, pairs, *, max_cells=MAX_CELLS):
    rows = vstore.shards.list(stream, t0=t0, t1=t1)
    samples = sum(len(_shard_meta_times(r)) for r in rows)
    channels = {int((r.get('meta') or {}).get('nchan', 0)) for r in rows}
    axes = {((r.get('meta') or {}).get('freq_top_mhz'), (r.get('meta') or {}).get('chan_bw_mhz')) for r in rows}
    if not rows:
        raise HTTPException(404, f'No {stream} cache in selected interval; no raw-data fallback is attempted')
    if len(channels) != 1 or 0 in channels or len(axes) != 1:
        raise HTTPException(409, 'Inconsistent cached frequency axes; split this interval')
    if samples > MAX_SAMPLES or samples * max(channels) * len(pairs) > max_cells:
        raise HTTPException(400, 'Selection exceeds bounded read budget; shorten time range or select fewer baselines')
    return rows


def fit_window(vstore, stream, t0, t1, n_pairs, *, max_cells=MAX_CELLS):
    """Latest start >= ``t0`` whose integrations of ``n_pairs`` fit the read
    budget at native resolution; ``t0`` itself when the whole window fits."""
    rows = vstore.shards.list(stream, t0=t0, t1=t1)
    nchan = max([int((r.get('meta') or {}).get('nchan', 0)) for r in rows] or [0])
    times = sorted((t for r in rows for t in _shard_meta_times(r) if t0 <= t <= t1), reverse=True)
    if not nchan or len(times) * nchan * n_pairs <= max_cells:
        return t0
    keep = max(2, max_cells // (nchan * n_pairs))
    return times[min(keep, len(times)) - 1] if len(times) > keep else t0


@profiled('load_selection')
def load_selection(vstore, req, t0, t1, layout, rows=None):
    if req.resolution == 'recorded':
        from .science_recorded import read_recorded
        z, stamps, freq, evidence, omitted = read_recorded(vstore.settings, req, t0, t1)
    else:
        stream = STREAM_FULL if req.resolution == 'full' else STREAM_AVG8
        if rows is None:
            rows = bounded_rows(vstore, stream, t0, t1, req.pairs)
        z, stamps, freq, _ = vstore.series(stream, t0, t1, req.pairs, allow_full_fallback=False, rows=rows,
                                           parallel_reads=True)
        evidence = [{'id': r.get('id'), 'path': r.get('path'), 't0': r['t0'], 't1': r['t1'], 'obs': (r.get('meta') or {}).get('obs')} for r in rows]
        omitted = 0
    if not len(stamps):
        raise HTTPException(404, 'No integrations in selected interval')
    # File position is not a quality flag. Retain first-of-file samples;
    # actual missing timestamps/nonfinite values remain gaps in the plots.
    mask = (freq >= req.fmin) & (freq <= req.fmax)
    if mask.sum() < 2 or len(stamps) < 2:
        raise HTTPException(404, 'Need at least two integrations and two cached channels')
    if not mask.all():  # A full-band selection keeps the cube without a copy.
        freq, z = freq[mask], z[:, :, mask]
    if not np.isfinite(z).any():
        raise HTTPException(404, 'Selected baselines are absent or wholly invalid in this cache')
    if np.any(np.diff(stamps) <= 0):
        raise HTTPException(409, 'Duplicate/non-monotonic cached integration timestamps')
    if req.reference != 'raw':
        pos = input_positions(layout['path'])
        inputs = sorted({i for p in req.pairs for i in p})
        if layout.get('provisional'):
            require_positions({i: pos.get(i) for i in (*pos, *inputs)}, inputs)
        if any(i not in pos for i in inputs):
            raise HTTPException(400, 'Selected packet has no position in the matching layout')
        ranks = {p: k for k, p in enumerate(inputs)}
        z = vis_ops.fringe_stop_source(req.reference, z, freq, np.asarray([pos[i] for i in inputs]), [(ranks[i], ranks[j]) for i, j in req.pairs], stamps)
    return z, stamps, freq, evidence, omitted


def _gap_phase(cube, stamps):
    """Insert absent raster cells rather than painting across missing integrations."""
    times, arrays = [], []
    for k, stamp in enumerate(stamps):
        if k and stamp - stamps[k - 1] > 1.5 * DT_S:
            gap_times = [0.5*(stamps[k-1]+stamp)] if stamp-stamps[k-1] < 3*DT_S else [stamps[k-1]+DT_S,stamp-DT_S]
            times.extend(gap_times)
            arrays.extend([np.full_like(cube[k],complex(np.nan,np.nan)) for _ in gap_times])
        times.append(stamp)
        arrays.append(cube[k])
    return np.asarray(arrays), np.asarray(times)


def draw_views(req, z, stamps, freq, labels, comparison=None):
    if comparison is None:
        from .science_plotting import draw_visibility_views
        return draw_visibility_views(req, z, stamps, freq, labels)
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from casm_vis_analysis.plotting.fringe_diag import plot_fringe_diagnostic
    from casm_vis_analysis.plotting.phase_freq import plot_phase_vs_freq
    from casm_vis_analysis.plotting.autocorr import plot_autocorr
    from casm_vis_analysis.solar_waterfall import plot_dynamic_spectrum
    if z.shape != (len(stamps),len(labels),len(freq)):
        raise HTTPException(409,'Reference transform returned inconsistent time/baseline/frequency axes')
    if comparison is not None and comparison[0].shape != (len(comparison[1]),len(labels),len(comparison[2])):
        raise HTTPException(409,'Comparison transform returned inconsistent axes')
    cube = np.swapaxes(z, 1, 2)
    figs = []
    if req.kind == 'phase_waterfall':
        plotted, plot_times = _gap_phase(cube, stamps)
        from casm_vis_analysis.plotting import format_time_range
        for k,label in enumerate(labels):
            fig = plot_fringe_diagnostic([(req.reference,plotted[:,:,k:k+1])],plot_times,freq,[''],[0],0,time_tz=req.time_tz)[0]
            fig.set_size_inches(12,3.5)
            for text in list(fig.texts):
                text.remove()
            ax = fig.axes[0]
            ax.set_title('')
            ax.set_title(label + ' · ' + REFERENCE_TITLES[req.reference],loc='left',fontsize=11,pad=12)
            ax.set_ylabel('Frequency (MHz)',fontsize=10)
            from matplotlib.ticker import FuncFormatter
            from zoneinfo import ZoneInfo
            ax.xaxis.set_major_formatter(FuncFormatter(lambda hours, pos: datetime.fromtimestamp(float(stamps[0])+hours*3600,ZoneInfo(req.time_tz)).strftime('%m-%d\n%H:%M')))
            ax.set_xlabel('UTC' if req.time_tz == 'UTC' else 'OVRO local (PDT/PST)',fontsize=10)
            ax.tick_params(labelsize=9)
            cb = fig.colorbar(ax.collections[0],ax=ax,label='Phase (rad)',pad=.02,fraction=.025)
            cb.set_ticks([-np.pi,0,np.pi],labels=['−π','0','π'])
            fig.text(.075,.985,format_time_range(stamps,req.time_tz),ha='left',va='top',fontsize=9,color=plt.rcParams['text.color'])
            fig.subplots_adjust(left=.075,right=.94,bottom=.18,top=.81)
            figs.append(fig)
    elif req.kind == 'phase_spectrum':
        # Feed a NaN-aware COMPLEX mean, never an average of phase angles.
        avg = vis_ops._nanmean(cube, axis=0, dtype=np.complex128)[None]
        panels = [(f'Selected day · {req.reference}', avg)]
        if comparison is not None:
            cz, ct, cf = comparison
            panels.append(('Calibration day · Sun' if req.calibration_reference_id else 'Comparison day · Sun', vis_ops._nanmean(np.swapaxes(cz, 1, 2), axis=0, dtype=np.complex128)[None]))
        figs = plot_phase_vs_freq(panels, freq, labels, unwrap=False, time_unix=stamps, time_tz=req.time_tz)
        for fig in figs:
            fig.set_size_inches(12, max(3,2.5*len(labels)))
            if comparison is not None:
                from casm_vis_analysis.plotting import format_time_range
                for text in list(fig.texts):
                    text.remove()
                fig.text(.075,.995,'Selected: '+format_time_range(stamps,req.time_tz),ha='left',va='top',fontsize=8,color=plt.rcParams['text.color'])
                fig.text(.075,.94,('Calibration day: ' if req.calibration_reference_id else 'Comparison: ')+format_time_range(comparison[1],req.time_tz),ha='left',va='top',fontsize=8,color=plt.rcParams['text.color'])
            for n,ax in enumerate(fig.axes):
                row = n//len(panels)
                ax.set_title('')
                ax.set_ylabel('Phase (rad)')
                ax.set_title(labels[row]+' · '+panels[n%len(panels)][0],loc='left',fontsize=9)
                ax.set_ylim(-np.pi,np.pi)
            fig.tight_layout(rect=[0,0,1,.86 if comparison is not None else .95])
    elif req.kind == 'amplitude_waterfall':
        for k, label in enumerate(labels):
            fig = plot_dynamic_spectrum(np.abs(z[:, k]), stamps, freq, title=label + ' · ' + req.reference,
                                        tz=req.time_tz, quantity='|cached V|', integration_s=DT_S)
            figs.append(fig)
    else:
        # Reuse the scientific spectral plotter with explicit linear magnitude;
        # its time mean is performed here NaN-aware, before rendering.
        avg = vis_ops._nanmean(np.abs(cube), axis=0, dtype=np.float64)
        fig = plot_autocorr(avg, freq, labels, time_avg=False, scale='linear', ncols=min(3, len(labels)), time_unix=stamps, time_tz=req.time_tz)
        fig.supylabel('Autocorrelation power (counts)' if req.kind == 'autos' else 'Mean |cached V| (counts)')
        figs = [fig]
    for fig in figs:
        for text in fig.texts:
            if text.get_color() in ('0.3','0.35'):
                text.set_color(plt.rcParams['text.color'])
    return figs


@profiled('render_product')
def render_product(settings, reader, req):
    validate_request(req)
    calibration_reference = None
    if req.calibration_reference_id:
        from .calibration_reference import references, LOCAL, utc
        day = datetime.fromtimestamp(req.t0, timezone.utc).astimezone(LOCAL).date().isoformat()
        calibration_reference = next((r for r in references(settings, day)['references']
                                      if r['id'] == req.calibration_reference_id), None)
        if calibration_reference is None:
            raise HTTPException(409, 'Calibration reference changed or is unavailable; reload the comparison')
        expected = [utc(t).timestamp() for t in calibration_reference['comparison_window'] + calibration_reference['source_window']]
        if (req.reference != 'sun' or req.kind != 'phase_spectrum' or req.resolution != 'recorded' or
                [req.t0, req.t1, req.compare_t0, req.compare_t1] != expected):
            raise HTTPException(400, 'Comparison must use the verified calibration and selected-day Sun phase windows')
        if not calibration_reference['can_render']:
            raise HTTPException(400, calibration_reference['reason'])
    layout = select_layout(req.t0, req.t1, req.layout_id)
    inputs, baselines = geometry(layout['path'])
    labels_by_input = {r['packet_idx']: r['label'] for r in inputs}
    if any(i not in labels_by_input for p in req.pairs for i in p):
        raise HTTPException(400, 'Selected input is not wired in the matching dated layout')
    hardware_labels = [labels_by_input[i] if i == j else f'{labels_by_input[i]} × {labels_by_input[j]}' for i, j in req.pairs]
    by_packet = {r['packet_idx']:r for r in inputs}
    if calibration_reference and any(by_packet[i]['antenna'] not in calibration_reference['antennas'] for pair in req.pairs for i in pair):
        raise HTTPException(400, 'Baseline is outside the recorded calibration antenna set')
    by_pair = {(b['i'],b['j']):b for b in baselines}
    labels=[]
    for i,j in req.pairs:
        a,b = by_packet[i],by_packet[j]
        def station(r):
            return r.get('station') or f"Input {r['packet_idx']}"
        if i==j:
            labels.append(station(a) if a.get('provisional') else f"{station(a)} · ant {a.get('antenna',i+1)}")
        else:
            pair=by_pair.get((i,j),{})
            prefix=f"{pair['length_m']:.2f} m {pair['orientation']} · " if pair else ''
            labels.append(prefix+station(a)+' × '+station(b))
    vstore = VisStore(settings, reader)
    stream = 'native_recording' if req.resolution == 'recorded' else STREAM_FULL if req.resolution == 'full' else STREAM_AVG8
    def plan(t0, t1):
        if req.resolution == 'recorded':
            from .science_recorded import recorded_plan
            return recorded_plan(settings,req,t0,t1)[1]
        return bounded_rows(vstore,stream,t0,t1,req.pairs)
    rows = plan(req.t0, req.t1)
    primary_rows = rows
    comparison_rows = None
    comparison_layout = None
    if req.compare_t0 is not None:
        comparison_layout = select_layout(req.compare_t0, req.compare_t1)
        if comparison_layout['id'] != layout['id']:
            raise HTTPException(400, 'Cross-layout calibration comparison requires explicit identity reconciliation; not supported')
        comparison_rows = plan(req.compare_t0, req.compare_t1)
        rows = rows + comparison_rows
    selection = req.model_dump()
    code = code_provenance()
    identity = {'version': VERSION, 'code': code, 'selection': selection, 'layout': file_identity(layout['path']),
                'shards': [manifest_identity(r) for r in rows]}
    stations = rowmap.station_layout() if layout.get('provisional') else None
    if stations is not None:  # names and positions of a provisional map
        identity['stations'] = file_identity(stations)
    pid = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:32]
    root = cache_dir(settings) / 'science'
    dest = root / pid
    if dest.is_symlink() or dest.resolve().parent != root.resolve():
        raise HTTPException(400,'Unsafe scientific artifact directory')
    manifest = dest / 'metadata.json'
    if manifest.is_file():
        count('product_hits')
        return json.loads(manifest.read_text())
    with _RENDER_LOCK:
        future = _RENDER_FLIGHTS.get(str(dest))
        owner = future is None
        if owner:
            future = Future()
            _RENDER_FLIGHTS[str(dest)] = future
    if not owner:
        count('coalesced_renders')
        try:
            with stage('render_wait'):
                return future.result(timeout=90)
        except FutureTimeout:
            raise HTTPException(503, 'Scientific view still rendering; retry shortly')
    acquired = False
    try:
        acquired = PLOT_LOCK.acquire(blocking=False)
        if not acquired:
            raise HTTPException(429, 'Another scientific view is rendering; retry shortly')
        if manifest.is_file():
            result = json.loads(manifest.read_text())
            future.set_result(result)
            return result
        z, stamps, freq, evidence, omitted = load_selection(vstore, req, req.t0, req.t1, layout, primary_rows)
        compare = None
        compare_evidence = []
        if comparison_layout:
            cz, ct, cf, compare_evidence, co = load_selection(vstore, req, req.compare_t0, req.compare_t1, comparison_layout, comparison_rows)
            if not np.array_equal(cf, freq):
                raise HTTPException(409, 'Comparison frequency axes differ')
            compare = cz, ct, cf
        dest.mkdir(parents=True, exist_ok=True)
        import matplotlib.pyplot as plt
        with plt.style.context('default'):
            with stage('draw'):
                figs = draw_views(req, z, stamps, freq, labels, compare)
            images = []
            for n, fig in enumerate(figs):
                name = f'plot-{n}.png'
                from .figure_ranges import figure_ranges
                navigation = figure_ranges(fig, time_tz=req.time_tz, time_origin=float(stamps[0]))
                with stage('png_encode_write'):
                    fig.savefig(dest / name, dpi=130, bbox_inches='tight', facecolor='#ffffff')
                plt.close(fig)
                url = f'/api/science/products/{pid}/{name}'
                navigation['plot_url'] = url
                zoom_name = f'plot-{n}.ranges.json'
                (dest / zoom_name).write_text(json.dumps(navigation, separators=(',', ':'), allow_nan=False))
                images.append({'url': url, 'range_url': f'/api/science/products/{pid}/{zoom_name}',
                               'label': labels[n] if len(figs) == len(labels) else req.kind})
        arrays = dict(vis=z, time_unix=stamps, freq_mhz=freq, pairs=np.asarray(req.pairs))
        if compare:
            arrays.update(compare_vis=compare[0], compare_time_unix=compare[1])
        with stage('npz_encode_write'):
            np.savez_compressed(dest / 'data.npz', **arrays)
        warnings = ['Dated layout association is inferred: original cache contains no layout hash.',
                    'Correlator timestamps are nominal; integration midpoint/end interpretation has not been independently verified for this observation.',
                    'Solar variability and changed baseline phase are evidence to investigate, not authority to deploy weights.']
        if req.resolution == 'avg8':
            warnings.append('Eight native channels were complex-averaged before this view. Fringe cancellation is irreversible; use full cached resolution for detailed phase checks.')
        if compare:
            warnings.append('Comparison uses explicitly selected intervals; equal LST/source geometry and analog state must be reviewed before interpreting drift. No calibration is applied or generated.')
        result = {'id': pid, 'images': images, 'metadata_url': f'/api/science/products/{pid}/metadata.json',
                  'data_url': f'/api/science/products/{pid}/data.npz', 'selection': selection,
                  'provenance': {'code': code, 'calibration_reference': calibration_reference, 'baseline_labels':hardware_labels, 'layout': identity['layout'], 'stream': stream, 'source_shards': evidence,
                                 'comparison_shards': compare_evidence, 'samples': len(stamps), 'channels': len(freq),
                                 'actual_t0': float(stamps[0]), 'actual_t1': float(stamps[-1]), 'omitted_known_junk_or_missing': omitted,
                                 'rendered_at': time.time(), 'fringe_sign': -1 if req.reference != 'raw' else None,
                                 'normalization': 'per-channel mean magnitude' if req.kind == 'amplitude_waterfall' and req.amplitude_normalization == 'channel_mean' else 'none',
                                 'spectrum_statistic': req.spectrum_statistic,
                                 'phase_statistic': 'angle of complex mean' if req.kind == 'phase_spectrum' and req.spectrum_statistic == 'mean' else 'angle per cached integration'},
                  'warnings': warnings}
        temporary = dest / 'metadata.tmp'
        temporary.write_text(json.dumps(result, indent=2))
        temporary.replace(manifest)
        future.set_result(result)
        return result
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        if acquired:
            PLOT_LOCK.release()
        with _RENDER_LOCK:
            _RENDER_FLIGHTS.pop(str(dest), None)


def build_router(settings, reader):
    from .science_transit import TransitRequest, render_transit
    from .science_array import register_routes
    router = APIRouter(prefix='/api/science', tags=['science'])
    rowmap.configure_array(settings)
    register_routes(router, settings, reader)
    from .visibility_playback import register_routes as register_playback
    router.playback_store = register_playback(router, settings, reader)
    from .visibility_strips import register_routes as register_strips
    register_strips(router, router.playback_store, router.opening_view)
    from .pair_map import register_routes as register_pair_map
    register_pair_map(router, router.playback_store)
    from .sky_events import register_routes as register_sky
    register_sky(router)

    @router.get('/catalog')
    def get_catalog(layout_id: str | None = None):
        return catalog(settings, reader, layout_id)

    @router.post('/render')
    def render(req: ScienceRequest):
        return render_product(settings, reader, req)

    # Register an explicitly annotated callable: postponed local type annotations
    # are otherwise invisible to FastAPI's module-level namespace resolution.
    def transit(req):
        return render_transit(settings, reader, req)
    transit.__annotations__['req'] = TransitRequest
    router.post('/transit')(transit)

    @router.get('/products/{pid}/{filename}')
    def product(pid: str, filename: str):
        if not re.fullmatch(r'[a-f0-9]{32}', pid) or not re.fullmatch(r'(metadata\.json|data\.npz|plot-[0-5]\.(png|ranges\.json))', filename):
            raise HTTPException(404, 'Unknown artifact')
        root = (cache_dir(settings) / 'science').resolve()
        path = (root / pid / filename).resolve()
        if not path.is_relative_to(root) or not path.is_file() or not (root / pid / 'metadata.json').is_file():
            raise HTTPException(404, 'Artifact unavailable')
        # The product ID includes code, selection, layout and source identities;
        # a completed product is pinned and reused, never refreshed in place.
        return FileResponse(path, filename=filename,
                            headers={'Cache-Control':'private,max-age=31536000,immutable'})

    return router
