"""Full-band, stored SNAP spectra. GETs never acquire data or submit jobs.

Board/ADC identities are stable; station labels describe today's wiring, and
core reads before ``snap.rewired`` carry board/ADC labels only. Arrays
remain the native 12 x 4096 linear-power shards. No Kafka spectra, normalization,
frequency averaging or synthetic gap filling enters these views.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request
from . import json_parts, spectrum_codes
from .movie_transport import accepts_gzip, movie_response, pack
from .snap_read_index import SnapReadIndex

from ..collectors.snapread import snap_read_interval_s
from ..collectors.vis import read_latest_vis
from ..jobs.snap_read import FS_HZ, PPS_PERIOD_TOL, latest_reads
from ..observation import inspected_deployment
from ..snapmap import UP, timed, unread_boards
from ..snapmap import streaming as streaming_state
from ..store import ShardReader
from ..store.shards import ensure_contained
from .snapread import freq_mhz
from .snaps import snap_inventory
from .snap_history import before_rewire, history_start, origin, reindexed, rewired
from .snap_streaming import RecentAutos, delivery, transmission
from .visibility_strips import frame as step_frame, strip_gzip

MAX_RECORDS = 20000
READ_BUDGET = 512 * 1024**2
PLAYBACK_READ_BUDGET = 2 * 1024**3
# A week of twelve boards, one read per 15 minutes.
PLAYBACK_MAX_READS = 8192
# Smallest and largest power of the 12 inputs of a saved read: two numbers each.
LIMITS_CACHE_READS = 20000
# Encoded 12 x 4096 spectra per saved read, charged as twice their text: 131 KB in
# steps (the pages) or 437 KB as dB numbers. 16 MiB admits 63 board reads of the
# pages: six snapshots of ten boards (live, a comparison and history steps).
SPECTRA_CACHE_BYTES = 16 * 1024**2
# One change assessment per board key; 12 small result dicts each.
CHANGE_CACHE_ENTRIES = 16
ROW_FIELDS = ("SELECT id, t0, path, shape, dtype, json_extract(meta,'$.ip') ip, "
              "json_extract(meta,'$.eq_epoch') eq_epoch, json_extract(meta,'$.fft_shift') fft_shift, "
              "json_extract(meta,'$.acc_len') acc_len, json_extract(meta,'$.fs_hz') fs_hz "
              "FROM shards WHERE stream='snap_read' AND id IN ({})")
# Without the read's meta JSON (46 KB, mostly EQ coefficients): 30 times faster.
LIST_FIELDS = "SELECT id, t0, path, shape, dtype FROM shards WHERE stream='snap_read' AND id IN ({})"


@lru_cache(maxsize=2048)
def saved_lst(ts):
    """Display-only mean OVRO LST at a saved time, using the Overview clock."""
    if ts is None:
        return None
    try:
        from .observation import clock_and_location
        return clock_and_location(ts)[0]['lst']
    except Exception:
        return None


def power_db(values):
    """10 log10(native power); nonpositive/nonfinite channels remain missing."""
    a = np.asarray(values, dtype=float)
    out = np.full(a.shape, np.nan)
    np.log10(a, out=out, where=np.isfinite(a) & (a > 0))
    return out * 10


def json_values(values):
    return [round(float(v), 4) if np.isfinite(v) else None for v in values]


def spectra_json(db):
    """``dumps([json_values(row) for row in db])``, vectorized, same text.

    rint(v*1e4)/1e4 equals round(v, 4) unless v*1e4 lies near a half step,
    where the product's rounding error (< 1e-9 for |v| < 1e6) could pick
    the other neighbour. Those values, and huge ones, use round() itself.
    """
    db = np.asarray(db, dtype=float)
    finite = np.isfinite(db)
    scaled = np.where(finite, db, 0.0) * 1e4
    rows = (np.rint(scaled) / 1e4).tolist()
    exact = finite & ((np.abs(db) >= 1e6) | (np.abs(scaled - np.floor(scaled) - .5) < 1e-5))
    for r, c in zip(*np.nonzero(~finite | exact)):
        rows[r][c] = round(float(db[r, c]), 4) if finite[r, c] else None
    return json_parts.dumps(rows)


_FREQ = []


def freq_fragment():
    """The constant 4096-channel axis, encoded once per process."""
    if not _FREQ:
        _FREQ.append(json_parts.Fragment(json_parts.dumps(freq_mhz()).encode()))
    return _FREQ[0]


def integration_seconds(row):
    """Saved accumulator spectra × 8192 real ADC samples / saved ADC rate."""
    if not row:
        return None
    length, rate = row.get('acc_len'), row.get('fs_hz')
    if not isinstance(length, (int, float)) or not isinstance(rate, (int, float)):
        return None
    return float(length)*8192/float(rate) if math.isfinite(length) and math.isfinite(rate) and length > 0 and rate > 0 else None


def control_status(summary):
    """Interpret legacy failures conservatively without rewriting stored evidence."""
    errors = summary.get('errors') or {}
    if 'firmware_register_map' in errors or 'connect' in errors:
        return 'unavailable'
    # The old driver conflated a failed management-clock read with unprogrammed.
    if summary.get('programmed') is False and any(k != 'autocorr' for k in errors):
        return 'unavailable'
    if summary.get('programmed') is False:
        return 'firmware_unverified'
    return 'partial' if errors else 'ok' if summary.get('ts') else 'unknown'


# Statuses a board's map state takes out of grading: shown, never counted.
# Streaming, TX, PPS and timing of a spectra_only board:
NOT_GRADED = dict(state='not_graded', label='Spectra only',
                  detail='Outside the common telescope-time frame: not graded')
# Streaming and TX of a tx_off board (its PPS is graded):
TX_OFF_STATUS = dict(state='not_graded', label='TX off', detail='TX off by the board map: streaming not graded')


def map_state(board):
    """Map state of a board card; a card without one (a map with no ``state``
    column, the config override) is ``up``."""
    return board.get('state') or UP


def grading(board):
    """``{streaming, pps}``: whether a board counts in those totals. Core
    boards only (the outrigger has its own PPS grade); PPS for the common
    telescope-time frame (``up``, ``tx_off``), streaming for ``up``. Any
    other state counts in neither."""
    core = board.get('role') != 'outrigger'
    return dict(streaming=core and streaming_state(map_state(board)), pps=core and timed(map_state(board)))


def board_health(board, summary, vis, now, interval, progress=None):
    """Independent data-delivery and timing evidence, never inferred from each other."""
    raw, ts = summary.get('pps_raw') or {}, summary.get('ts')
    fresh = ts is not None and -60 <= now-ts <= interval*1.5
    graded = grading(board)
    out = dict(ip=board['ip'], feng_id=board['feng_id'], slot=board['slot'],
               role=board.get('role', 'antenna'), label=board.get('label'),
               acquisition_status=dict(state='ok' if fresh and summary.get('shard_id') else 'unknown',
                   ts=ts, detail='Latest diagnostic read saved spectra' if summary.get('shard_id')
                   else 'No spectra from the latest diagnostic read'),
               control_status=control_status(summary), latest_attempt=ts, graded=graded)
    if board.get('role') != 'outrigger':
        out['state'] = map_state(board)
    if board.get('role') != 'outrigger' and not graded['pps']:
        # spectra_only (or any state outside the timed frame). Read errors
        # still show through acquisition and control status.
        return dict(out, streaming=dict(NOT_GRADED, ts=None),
                    transmit_status=dict(NOT_GRADED, ts=None),
                    pps_status=dict(NOT_GRADED, ts=None, fresh=fresh, alignment='unknown', period_ok=None),
                    timing_status=dict(NOT_GRADED, ts=None), production_evidence={})
    if board.get('role') == 'outrigger' or graded['streaming']:
        streaming, production = delivery(board, vis, progress or {}, now)
        tx = transmission(summary, now, interval)
        if tx['state'] == 'attention' and (board.get('role') == 'outrigger' or not vis or tx['ts'] >= vis['ts']):
            streaming = dict(tx, label='Not streaming', detail=tx['detail'] + ' · saved TX check')
    else:
        # tx_off: TX is off by design, so neither delivery nor TX is graded.
        streaming, tx, production = dict(TX_OFF_STATUS, ts=None), dict(TX_OFF_STATUS, ts=None), {}
    period, count = raw.get('period_pps'), raw.get('count_pps')
    clock = summary.get('fs_hz') or FS_HZ
    readable = (period is not None and count is not None
                and not {'period_pps', 'count_pps'}.intersection(summary.get('errors') or {}))
    period_ok = bool(count and abs(period-clock) <= PPS_PERIOD_TOL*clock) if readable else None
    # A single cached count/rate is not even proof that pulses still advance,
    # and equal nominal rates do NOT establish cross-board sample alignment.
    detail = ('PPS registers unavailable' if period_ok is None else
              'PPS period outside tolerance or no pulses counted' if not period_ok else
              'Last PPS period within tolerance; cross-board alignment not measured')
    if ts and not fresh:
        detail += ' · stale check'
    pps = dict(state='attention' if period_ok is False and fresh else 'unknown',
               alignment='unknown', period_ok=period_ok, period_ticks=period,
               fresh=fresh, ts=ts, detail=detail)
    if board.get('role') == 'outrigger':
        pps.update(state=('ok' if period_ok else 'attention') if readable and fresh else 'unknown',
                   label='Period OK' if period_ok and fresh else None,
                   detail=('Independent GPS reference · last PPS period within tolerance' if period_ok
                           else detail) + ' · no core alignment comparison' + ('' if fresh else ' · stale check'))
    return dict(out, streaming=streaming, transmit_status=tx, pps_status=pps, production_evidence=production)


def aggregate_health(boards, field):
    states = [b[field]['state'] for b in boards]
    state = ('attention' if 'attention' in states else
             'unknown' if not states or any(s not in {'ok', 'warning'} for s in states) else
             'warning' if 'warning' in states else 'ok')
    return dict(state=state, ok=sum(s == 'ok' for s in states), total=len(states))


def timing_evidence(settings, reader=None):
    """Newest saved hourly/CLI attempt, including failures; GET never probes."""
    reports = []
    if reader is not None:
        reports.append(reader.get_watermark('snap_read', 'pps_timing'))
    if settings.observation_cache_root is not None:
        path = settings.observation_cache_root / 'snap_timing' / 'latest.json'
        try:
            if path.stat().st_size <= 65536:
                reports.append(json.loads(path.read_text()))
        except (OSError, ValueError, TypeError):
            pass
    valid = [r for r in reports if isinstance(r,dict) and r.get('version') == 1
             and isinstance(r.get('boards'),dict) and isinstance(r.get('ts'),(int,float))
             and math.isfinite(r['ts'])]
    return max(valid, key=lambda r:r['ts']) if valid else None


def apply_timing(items, evidence, now):
    if not evidence:
        return
    ts = evidence.get('ts')
    if not isinstance(ts, (int, float)) or not math.isfinite(ts):
        return
    ref = evidence.get('reference_ip')
    if ref not in {b['ip'] for b in items}:
        return
    fresh = -60 <= now-ts <= 5400
    for b in items:
        if (b.get('graded') or {}).get('pps') is False:
            continue
        measured = evidence['boards'].get(b['ip'])
        if not isinstance(measured, dict) or measured.get('state') not in {'ok','attention','unknown'}:
            continue
        # A later board attempt with an actual PPS read failure supersedes an
        # older successful standalone check, rather than retaining a green box.
        superseded = bool(b['latest_attempt'] and b['latest_attempt'] > ts
                          and b['pps_status']['period_ok'] is not True)
        state = measured['state'] if fresh and not superseded else 'unknown'
        period = measured.get('period_ticks')
        period_ok = abs(period-FS_HZ) <= PPS_PERIOD_TOL*FS_HZ if isinstance(period,(int,float)) else None
        # Keep both measured offsets. Showing only the last hides why a
        # two-frame check is inconsistent, e.g. -2 followed by accepted -1.
        before = None
        reference = evidence['boards'].get(ref, {})
        try:
            before = str(int(measured['tt_before']) - int(reference['tt_before']))
        except (KeyError, ValueError, TypeError):
            pass
        b['pps_status'].update(state=state, alignment='aligned' if state=='ok' else 'unknown',
            fresh=fresh, ts=ts, reference_ip=ref, delta_ticks=measured.get('delta_ticks'),
            delta_ticks_before=before,
            period_ticks=period, period_ok=period_ok,
            detail=str(measured.get('detail','Alignment unknown')) +
                   (' · stale check' if not fresh else ' · newer PPS read failed' if superseded else ''))


def provisional_map(settings):
    """``{note, order_note, date, boards_csv, inputs_csv}`` while a provisional
    map is configured; ``note`` and ``order_note`` are None unless set."""
    if not settings.snap_map_provisional:
        return None
    name = settings.snap_boards_csv.name
    found = re.search(r'\d{4}-\d{2}-\d{2}', name)
    return dict(note=settings.snap_provisional_note,
                order_note=settings.snap_provisional_order_note,
                date=found.group(0) if found else None, boards_csv=name,
                inputs_csv=settings.snap_inputs_csv.name)


def not_read(settings):
    """Boards listed in the inventory that no read contacts: ``state`` is
    ``standby``, ``not_up`` or ``not_polled`` (outrigger). ``tx_off`` and
    ``spectra_only`` boards are read, so they are in ``boards``, not here."""
    return [dict(ip=b.ip, role=b.role, state=b.state, slot=b.slot, feng_id=b.feng_id,
                 serial=b.serial, note=b.note, label='Outrigger' if b.role == 'outrigger' else None)
            for b in unread_boards(settings)]


def rebuild_fields(settings):
    """Reply fields for a provisional map or a wiring change; none without
    them, so such a reply keeps its earlier shape."""
    fields = dict(provisional=provisional_map(settings), frequency_note=settings.snap_frequency_note,
                  rewired=rewired(settings), reindexed=reindexed(settings), not_read=not_read(settings))
    return {k: v for k, v in fields.items() if v}


def origin_refusal(settings, what='read'):
    """409 text for an explicit ``what`` (read, date, time) before the origin."""
    from ..collectors.rowmap import origin_text
    return f'{origin_text(settings)} This {what} is earlier. Choose a later {what}.'


def rewire_labels(board):
    """Card fields for a read taken before the wiring change: board and ADC only."""
    return dict(before_rewire=True, slot=None, plank=None,
                inputs=[dict(i, label=f"{board['ip']} · ADC {i['adc']}", antenna=None,
                             station=None, in_bf=False) for i in board['inputs']])


def build_router(settings, reader):
    router = APIRouter(prefix='/api/snap-workspace', tags=['snap-spectra'])
    shards = ShardReader(reader)
    recent_autos = RecentAutos(settings, reader)
    index = SnapReadIndex(reader.db_path)
    spectra_parts = OrderedDict()
    spectra_bytes = 0
    spectra_lock = threading.Lock()
    cache = OrderedDict()
    change_cache = OrderedDict()
    playback_cache = OrderedDict()
    limits_cache = OrderedDict()
    limits_lock = threading.Lock()
    prepared = OrderedDict()
    prepared_bytes = 0
    prepared_lock = threading.Lock()
    playback_lock = threading.Lock()
    lock = threading.Lock()

    def boards():
        return [b for b in snap_inventory(settings) if b['role'] in {'antenna', 'outrigger'}]

    def polled(board):
        return board.get('polled', True)

    def rewire_applies(board, ts):
        # The outrigger is a separate receiver; a core rewire does not relabel it.
        return board['role'] == 'antenna' and before_rewire(settings, ts)

    @router.get('/beamforming')
    def beamforming():
        """Current recorded CB payload union, mapped to today's board/ADC wiring."""
        deployment = inspected_deployment(settings, reader.latest_scalars())
        if settings.snap_map_provisional:
            inputs = [dict(ip=b['ip'], adc=i['adc'], antenna=None, packet_idx=i['packet_idx'], beamforming=None)
                      for b in boards() if b['role'] == 'antenna' for i in b['inputs']]
            return dict(status='unavailable', product_id=deployment.get('product_id'), path=deployment.get('path'),
                        live_event_utc=deployment.get('live_event_utc'), inspected_at=deployment.get('inspected_at'),
                        evidence=deployment.get('evidence'), inputs=inputs,
                        beam_count=len(deployment.get('beams', [])), unresolved_slots=[],
                        note='Provisional map: inputs have no antenna numbers, so deployed weights are not matched to them.')
        known = deployment.get('inspection_state') == 'complete'
        positions = {p['slot']: p['antenna'] for p in deployment.get('positions', [])} if known else {}
        inputs, unresolved = [], []
        for board in boards():
            if board['role'] == 'outrigger':
                continue  # Diagnostic membership must not assert deployed weights.
            for inp in board['inputs']:
                slot, antenna = inp['packet_idx'], inp['antenna']
                member = None if not known else False
                if known and slot in positions:
                    member = True if inp['functional'] and antenna == positions[slot] else None
                    if member is None:
                        unresolved.append(slot)
                inputs.append(dict(ip=board['ip'], adc=inp['adc'], antenna=antenna,
                                   packet_idx=slot, beamforming=member))
        mapped = {i['packet_idx'] for i in inputs if i['beamforming'] is True}
        unresolved = sorted(set(unresolved) | (set(positions) - mapped))
        return dict(status='complete' if known and not unresolved else 'unknown',
                    product_id=deployment.get('product_id'), path=deployment.get('path'),
                    live_event_utc=deployment.get('live_event_utc'),
                    inspected_at=deployment.get('inspected_at'),
                    evidence=deployment.get('evidence'), inputs=inputs,
                    beam_count=len(deployment.get('beams', [])), unresolved_slots=unresolved,
                    note='Union of nonzero coherent-beam weights across all beams/channels/polarizations. '
                         'Latest recorded deployment, not a new runtime readback. Current wiring, including in history.')

    @router.get('/health')
    def health():
        """Small live-status response from saved evidence; no hardware contact."""
        now, interval = time.time(), snap_read_interval_s(settings)
        latest, vis = latest_reads(reader), read_latest_vis(settings)
        progress = recent_autos.read(vis)
        items = [board_health(b, latest.get(b['ip'], {}), vis, now, interval, progress) for b in boards() if polled(b)]
        # Listed boards outside a total are shown, not counted.
        timed_core = [b for b in items if b['graded']['pps']]
        streaming_core = [b for b in items if b['graded']['streaming']]
        apply_timing(timed_core, timing_evidence(settings, reader), now)
        from .snap_timing_status import apply_baseline
        from ..jobs.snap_timing import antenna_ips
        try:
            reference = antenna_ips(settings)[0]  # the board the PPS reader compares against
        except (ValueError, IndexError):
            reference = None
        apply_baseline(timed_core, reader.get_watermark('snap_read','pps_baseline'), reference)
        return dict(boards=items, checked_at=now, streaming=aggregate_health(streaming_core, 'streaming'),
                    pps=aggregate_health(timed_core, 'pps_status'),
                    timing=aggregate_health(timed_core, 'timing_status'), streaming_max_age_s=900,
                    configured_interval_s=interval)

    def rows_by_id(ids, fields=ROW_FIELDS):
        found = {}
        for k in range(0, len(ids), 500):
            chunk = ids[k:k+500]
            for r in reader.query(fields.format(','.join('?' for _ in chunk)), chunk):
                found[r['id']] = dict(r)
        return found

    def records(ip=None, start=None, end=None, *, last=False, snapshot=None, settings_too=True):
        """Manifest rows by board and time, ``ORDER BY t0, id``.

        Without ``settings_too`` they hold ID, time, array and board IP only.

        The index chooses rows without parsing every row's meta; only the
        chosen rows are read. A row the index lists but SQL no longer has,
        or whose IP or time differ, forces one full index rebuild.
        """
        # Nothing before the monitor origin is listed.
        floor = origin(settings)
        if floor is not None:
            start = floor if start is None else max(start, floor)
        for attempt in range(2):
            if attempt or snapshot is None:
                snapshot = index.snapshot(force=attempt > 0)
            chosen = snapshot.select(ip, start, end, last=last, limit=MAX_RECORDS + 1)
            if len(chosen) > MAX_RECORDS:
                raise HTTPException(400, 'Too many saved reads; select fewer days')
            ids = [i for i, _ in chosen]
            found = rows_by_id(ids, ROW_FIELDS if settings_too else LIST_FIELDS)
            if not settings_too:
                for key, board_ip in zip(ids, snapshot.board_ips(ids)):
                    if key in found:
                        found[key]['ip'] = board_ip
            rows = [found[i] for i in ids if i in found]
            if len(rows) == len(chosen) and all(r['t0'] == t0 and (ip is None or r['ip'] == ip)
                                                for r, (_, t0) in zip(rows, chosen)):
                return rows
        return [r for r in rows if ip is None or r['ip'] == ip]

    def preflight(row):
        try:
            shape, dtype = json.loads(row['shape']), np.dtype(row['dtype'])
            if shape != [12, 4096] or dtype.kind not in 'fiu' or dtype.itemsize > 8:
                raise ValueError('expected numeric 12 x 4096 spectrum')
            ensure_contained(row['path'], settings.store_root)
            return math.prod(shape) * dtype.itemsize
        except (ValueError, TypeError) as exc:
            raise HTTPException(409, f'Invalid saved SNAP shard {row["id"]}: {exc}') from exc

    def load(row):
        preflight(row)
        from .local_array import local_rows
        data = local_rows(row)
        if data is None:
            data, _ = shards.load(row['id'])
        if data.shape != (12, 4096):
            raise ValueError('Saved spectrum is not 12 x 4096')
        return np.asarray(data, dtype=float)

    def prepared_power(row):
        nonlocal prepared_bytes
        preflight(row)
        root = Path(row['path']) / 'data'
        metadata = root / 'zarr.json'
        if not metadata.is_file():
            metadata = root / '.zarray'
        stat = metadata.stat()
        key = (row['id'], row['path'], row['shape'], row['dtype'], stat.st_ino, stat.st_mtime_ns, stat.st_size)
        with prepared_lock:
            found = prepared.get(key)
            if found is not None:
                prepared.move_to_end(key)
                return found[0]
        raw = load(row)
        db = power_db(raw)
        db.flags.writeable = False
        value = (db, np.sum(raw == 0, axis=1), np.sum(~np.isfinite(raw) | (raw < 0), axis=1))
        cost = db.nbytes + 1024
        with prepared_lock:
            old = prepared.pop(key, None)
            prepared_bytes -= old[1] if old is not None else 0
            prepared[key] = (value, cost)
            prepared_bytes += cost
            while prepared_bytes > 512*1024**2:
                prepared_bytes -= prepared.popitem(last=False)[1][1]
        return value

    def read_limits(row):
        """``[smallest, largest]`` positive power of each input of one saved read, NaN without any."""
        key = (row['id'], row['path'])
        with limits_lock:
            found = limits_cache.get(key)
            if found is not None:
                limits_cache.move_to_end(key)
                return found
        data = load(row)
        good = np.isfinite(data) & (data > 0)
        found = np.stack([np.where(good, data, np.inf).min(axis=1), np.where(good, data, -np.inf).max(axis=1)], axis=1)
        found[~good.any(axis=1)] = np.nan
        with limits_lock:
            limits_cache[key] = found
            while len(limits_cache) > LIMITS_CACHE_READS:
                limits_cache.popitem(last=False)
        return found

    def shard_key(row):
        root = Path(row['path']) / 'data'
        metadata = root / 'zarr.json'
        if not metadata.is_file():
            metadata = root / '.zarray'
        stat = metadata.stat()
        return (row['id'], row['path'], row['shape'], row['dtype'], stat.st_ino, stat.st_mtime_ns, stat.st_size)

    def spectra_part(row, coded=False):
        """Encoded spectra and channel counts of one saved read, cached by shard identity.

        Errors are those of ``load``: the stat-keyed lookup never replaces them.
        """
        nonlocal spectra_bytes
        try:
            preflight(row)
            key = (*shard_key(row), coded)
        except (OSError, HTTPException):
            key = None
        if key is not None:
            with spectra_lock:
                found = spectra_parts.get(key)
                if found is not None:
                    spectra_parts.move_to_end(key)
                    return found
            with prepared_lock:
                ready = prepared.get(key[:-1])
        else:
            ready = None
        if ready is not None:
            db, zeros, invalid = ready[0]
        else:
            data = load(row)
            db = power_db(data)
            zeros, invalid = np.sum(data == 0, axis=1), np.sum(~np.isfinite(data) | (data < 0), axis=1)
        body = json_parts.dumps(spectrum_codes.db_text(db)) if coded else spectra_json(db)
        part = json_parts.Fragment(body.encode(), (zeros.tolist(), invalid.tolist()))
        if key is not None and part.nbytes <= SPECTRA_CACHE_BYTES:
            with spectra_lock:
                old = spectra_parts.pop(key, None)
                spectra_bytes -= old.nbytes if old is not None else 0
                spectra_parts[key] = part
                spectra_bytes += part.nbytes
                while spectra_bytes > SPECTRA_CACHE_BYTES:
                    spectra_bytes -= spectra_parts.popitem(last=False)[1].nbytes
        return part

    @router.get('/spectra')
    def spectra(request: Request, at: float | None = None, archive: bool = False, ids: str | None = None,
                codes: bool = False):
        """Newest or selected saved spectra. ``codes`` sends them in 0.01 dB steps
        (spectrum_codes, every channel) as ``spectra_codes`` instead of ``spectra_db``."""
        if at is not None and not math.isfinite(at):
            raise HTTPException(400, 'Select a finite acquisition time')
        if at is not None and before_rewire(settings, at):
            raise HTTPException(409, origin_refusal(settings, 'time'))
        selected = None
        if ids is not None:
            try:
                keys = [int(v) for v in ids.split(',')]
                if not 1 <= len(keys) <= len(boards()) or len(set(keys)) != len(keys) or min(keys) < 1:
                    raise ValueError()
            except ValueError as exc:
                raise HTTPException(400, 'Select at most one saved read per configured board') from exc
            selected = {}
            for key in keys:
                matches = reader.query("SELECT id,t0,path,shape,dtype,json_extract(meta,'$.ip') ip, "
                    "json_extract(meta,'$.eq_epoch') eq_epoch,json_extract(meta,'$.fft_shift') fft_shift "
                    "FROM shards WHERE stream='snap_read' AND id=?", (key,))
                if not matches or matches[0]['ip'] not in {b['ip'] for b in boards()}:
                    raise HTTPException(404, 'Saved SNAP read not found')
                row = dict(matches[0])
                if before_rewire(settings, row['t0']):
                    raise HTTPException(409, origin_refusal(settings))
                if row['ip'] in selected:
                    raise HTTPException(400, 'Only one saved read per board may be selected')
                selected[row['ip']] = row
        now, interval = time.time(), snap_read_interval_s(settings)
        latest = latest_reads(reader)
        # Independent, already-stored production evidence. Never a replacement
        # for board spectra and never proof of sample-exact PPS alignment.
        vis = read_latest_vis(settings)
        result, fragments = [], []
        field = 'spectra_codes' if codes else 'spectra_db'
        snapshot = index.snapshot() if selected is None else None
        for board in boards():
            ip = board['ip']
            if not polled(board) and selected is None and at is None:
                continue  # Live view: never polled, nothing current to show.
            rows = ([selected[ip]] if ip in selected else []) if selected is not None else records(ip, start=None if archive else history_start(settings), end=at, last=True, snapshot=snapshot)
            row = rows[0] if rows else None
            # An historical selection is a bounded snapshot, not last-value fill.
            if selected is None and row and at is not None and at - row['t0'] > interval * 1.5:
                row = None
            if not polled(board) and row is None:
                continue
            item = dict(board, ts=row['t0'] if row else None,
                        lst=saved_lst(row['t0']) if row else None,
                        shard_id=row['id'] if row else None,
                        eq_epoch=row['eq_epoch'] if row else None,
                        fft_shift=row['fft_shift'] if row else None,
                        stale=bool(selected is None and at is None and row and now-row['t0'] > interval*1.5),
                        historical=selected is not None or at is not None,
                        latest_attempt=latest.get(ip, {}).get('ts'),
                        latest_errors=latest.get(ip, {}).get('errors', {}),
                        control_status=control_status(latest.get(ip, {})),
                        integration_s=integration_seconds(row), error=None, zero_channels=None)
            item[field] = None
            item.update(board_health(board, latest.get(ip, {}), vis, now, interval))
            if row and rewire_applies(board, row['t0']):
                item.update(rewire_labels(board))
            if row:
                try:
                    part = spectra_part(row, codes)
                    item[field] = json_parts.placeholder(len(fragments))
                    fragments.append(part)
                    item['zero_channels'], item['invalid_channels'] = (list(v) for v in part.extra)
                except Exception as exc:
                    item['error'] = f'Saved spectrum unavailable: {exc}'
            result.append(item)
        apply_timing(result, timing_evidence(settings), now)
        at=max((b['ts'] for b in result if b['ts'] is not None),default=None)
        # Status fields are rebuilt above on every request; only spectra are reused.
        content = dict(boards=result, at=at, lst=saved_lst(at), freq_mhz=json_parts.placeholder(len(fragments)),
                       channels=4096, units='dB re 1 native power unit (not dBm)',
                       configured_interval_s=interval, selected_at=at, selected_ids=ids,
                       **({'spectrum_step_db': spectrum_codes.STEP_DB} if codes else {}),
                       **rebuild_fields(settings))
        return json_parts.response(request, json_parts.body_parts(content, fragments + [freq_fragment()]))

    @router.get('/spectra-days')
    def saved_days():
        """Retained UTC dates with reads at or after the origin; metadata only."""
        ips = [b['ip'] for b in boards()]
        if not ips:
            return dict(days=[])
        # Grouped once per manifest generation; equals GROUP BY date(t0,'unixepoch').
        days = index.snapshot().saved_days(ips)
        floor = origin(settings)
        if floor is not None:
            days = [d for d in days if d['last'] is not None and d['last'] >= floor]
        return dict(days=days, timezone='UTC')

    def snapshot_groups(rows):
        ips = {b['ip'] for b in boards()}
        groups = []
        for row in rows:
            if row['ip'] not in ips:
                continue
            # Match the dated catalogue when a multi-day movie crosses midnight.
            if (not groups or row['t0'] - groups[-1]['start'] > 600
                    or row['ip'] in groups[-1]['boards']
                    or int(row['t0']//86400) != int(groups[-1]['start']//86400)):
                groups.append(dict(start=row['t0'], at=row['t0'], boards=[], ids=[]))
            groups[-1]['at'] = row['t0']
            groups[-1]['ids'].append(row['id'])
            groups[-1]['boards'].append(row['ip'])
        return groups

    @router.get('/spectra-catalog')
    def catalog(days: int = Query(30, ge=1, le=365), archive: bool = False, day: str | None = None):
        end = time.time()
        epoch = history_start(settings)
        start = max(end-days*86400, epoch or 0) if not archive else end-days*86400
        if day is not None:
            try:
                parsed = date.fromisoformat(day)
                if parsed.isoformat() != day:
                    raise ValueError()
                start = datetime.combine(parsed, datetime.min.time(), tzinfo=timezone.utc).timestamp()
                end = start + 86400 - .000001
            except ValueError as exc:
                raise HTTPException(400, 'Select a UTC date: YYYY-MM-DD') from exc
            # Explicit dates can retrieve any retained day, without a 365-day ceiling.
            archive = True
            if origin(settings) is not None and end < origin(settings):
                raise HTTPException(409, origin_refusal(settings, 'date'))
        start = max(start, origin(settings) or start)
        rows = records(start=start, end=end, settings_too=False)
        groups = snapshot_groups(rows)
        return dict(days=days, day=day, start=start, end=end, snapshots=groups, history_start=epoch, archive=archive,
                    reads=sum(len(g['boards']) for g in groups))

    @router.get('/spectra-playback')
    def playback(day: str, span_days: int = Query(1, ge=1, le=7), limits: bool = True):
        """Pin up to a week's reads and per-input extrema for fixed movie axes.

        No resampling, normalization, disk products or acquisition. The small
        manifest is cached; native frame arrays are fetched separately by ID.
        With ``limits=false`` the reply comes without the extrema, which need every
        array of the interval (``/spectra-playback-limits``), and with the channel axis.
        """
        if span_days not in (1, 2, 3, 4, 7):
            raise HTTPException(400, 'Choose 24, 48, 72, 96 hours or a week')
        timeline = catalog(day=day, days=1, archive=True)
        if span_days > 1:
            # Rolling now for today; historical selections end at that UTC
            # day's end. The explicit returned endpoints are part of the UI.
            timeline['end'] = min(timeline['end'], time.time())
            timeline['start'] = timeline['end'] - span_days*86400
            timeline['snapshots'] = snapshot_groups(records(start=timeline['start'], end=timeline['end'], settings_too=False))
        ids = {key for group in timeline['snapshots'] for key in group['ids']}
        if len(ids) > PLAYBACK_MAX_READS:
            raise HTTPException(400, f'Playback exceeds {PLAYBACK_MAX_READS} board reads; select a shorter interval')
        if not limits:
            return playback_reply(timeline, day, span_days, freq_mhz=freq_mhz())
        rows = [r for r in records(start=timeline['start'], end=timeline['end'], settings_too=False) if r['id'] in ids]
        if sum(preflight(row) for row in rows) > PLAYBACK_READ_BUDGET:
            raise HTTPException(400, 'Playback exceeds the 2 GiB sequential read budget; select a shorter interval')
        key = tuple(sorted(ids))
        # A cached movie must not wait for unrelated change/trend diagnostics.
        with playback_lock:
            if key in playback_cache:
                summary = playback_cache.pop(key)
            else:
                extremes, unavailable = {}, []
                for row in rows:
                    try:
                        data, _, _ = prepared_power(row)
                    except Exception:
                        unavailable.append(row['id'])
                        continue
                    for adc, line in enumerate(data):
                        finite = line[np.isfinite(line)]
                        if not len(finite):
                            continue
                        ident = f"{row['ip']}/{adc}"
                        lo, hi = extremes.get(ident, [math.inf, -math.inf])
                        extremes[ident] = [min(lo, float(finite.min())), max(hi, float(finite.max()))]
                summary = dict(limits_db=extremes, unavailable_ids=unavailable)
            playback_cache[key] = summary
            while len(playback_cache) > 4:
                playback_cache.popitem(last=False)
        return playback_reply(timeline, day, span_days, **summary)

    def playback_reply(timeline, day, span_days, **more):
        from .visibility_playback import sidereal_times
        clocks = sidereal_times([s['at'] for s in timeline['snapshots']]) if timeline['snapshots'] else []
        snapshots=[dict(s,lst=lst) for s,lst in zip(timeline['snapshots'], clocks)]
        return dict(day=day, span_days=span_days, start=timeline['start'], end=timeline['end'], snapshots=snapshots, **more,
                    configured_interval_s=snap_read_interval_s(settings),
                    units='dB re 1 native power unit (not dBm)',
                    note='Pinned saved reads; per-input extrema cover every finite native channel of this interval.',
                    **({'rewired': rewired(settings)} if rewired(settings) else {}))

    @router.get('/spectra-playback-limits')
    def playback_limits(start: float, end: float):
        """Extremes of every input over the saved reads of an interval, for fixed axes.

        They cover every finite native channel. Each read is loaded once and its
        extremes kept, so the next interval costs only the reads it adds.
        """
        if not math.isfinite(start) or not math.isfinite(end) or end < start:
            raise HTTPException(400, 'Select a finite interval')
        configured = {b['ip'] for b in boards()}
        rows = [r for r in records(start=start, end=end, settings_too=False) if r['ip'] in configured]
        if len(rows) > PLAYBACK_MAX_READS:
            raise HTTPException(400, f'Playback exceeds {PLAYBACK_MAX_READS} board reads; select a shorter interval')
        extremes, unavailable = {}, []
        for row in rows:
            try:
                found = read_limits(row)
            except Exception:
                unavailable.append(row['id'])
                continue
            held = extremes.setdefault(row['ip'], np.full((12, 2), np.nan))
            np.fmin(held[:, 0], found[:, 0], out=held[:, 0])
            np.fmax(held[:, 1], found[:, 1], out=held[:, 1])
        return dict(start=start, end=end, unavailable_ids=unavailable,
                    limits_db={f'{ip}/{adc}': [10*math.log10(lo), 10*math.log10(hi)]
                               for ip, held in extremes.items() for adc, (lo, hi) in enumerate(held.tolist()) if lo == lo})

    @router.get('/spectra-playback-frames')
    def playback_frames(request: Request, frames: str, inputs: str, shuffle: bool = False, steps: bool = False):
        """Up to twelve pinned frames, requested ADCs only, packed float32 dB.

        ``steps`` sends every channel in ``spectrum_codes.PLAYBACK_STEP_DB`` steps
        instead (``spectrum_codes.step_bytes``), about a quarter of the bytes.

        Four-byte little-endian JSON-header length, padded UTF-8 JSON header,
        then C-order little-endian float32 [frame,input,4096]. NaN is missing
        or nonpositive power, not an invented floor. No current status reads.
        """
        configured = {b['ip']: b for b in boards()}
        try:
            groups = [[int(v) for v in group.split(',')] for group in frames.split(';')]
            requested = [tuple(v.rsplit('/', 1)) for v in inputs.split(',')]
            requested = [(ip, int(adc)) for ip, adc in requested]
            if (not 1 <= len(groups) <= 12 or any(not 1 <= len(g) <= len(configured) or len(set(g)) != len(g) or min(g)<1 for g in groups)
                    or not 1 <= len(requested) <= 12 * len(configured) or len(set(requested)) != len(requested)
                    or any(ip not in configured or not 0 <= adc < 12 for ip, adc in requested)):
                raise ValueError()
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, 'Select up to 12 frames and distinct configured ADCs') from exc
        keys = sorted({key for group in groups for key in group})
        rows = {r['id']:dict(r) for r in reader.query("SELECT id,t0,path,shape,dtype,"
            "json_extract(meta,'$.ip') ip,json_extract(meta,'$.eq_epoch') eq_epoch,"
            "json_extract(meta,'$.fft_shift') fft_shift,json_extract(meta,'$.acc_len') acc_len,"
            "json_extract(meta,'$.fs_hz') fs_hz FROM shards WHERE stream='snap_read' AND id IN ("
            + ','.join('?' for _ in keys) + ')', keys)}
        if len(rows) != len(keys) or any(r['ip'] not in configured for r in rows.values()):
            raise HTTPException(404, 'A pinned SNAP read is no longer available')
        for group in groups:
            if len({rows[key]['ip'] for key in group}) != len(group):
                raise HTTPException(400, 'Select only one read per board in each frame')
        if sum(preflight(row) for row in rows.values()) > 64*1024**2:
            raise HTTPException(400, 'Playback batch exceeds its read budget')
        array = np.full((len(groups),len(requested),4096), np.nan, dtype='<f4')
        metadata = []
        from .visibility_playback import sidereal_times
        stamps = sorted({row['t0'] for row in rows.values()})
        clocks = dict(zip(stamps, sidereal_times(stamps)))
        # Reuse exact powers already prepared for the fixed plot scales.
        for frame_index, group in enumerate(groups):
            by_ip = {rows[key]['ip']:rows[key] for key in group}
            frame_boards = []
            for ip in dict.fromkeys(ip for ip, _ in requested):
                row = by_ip.get(ip)
                item = dict(ip=ip, feng_id=configured[ip]['feng_id'], ts=row['t0'] if row else None, shard_id=row['id'] if row else None,
                            lst=clocks[row['t0']] if row else None,
                            eq_epoch=row['eq_epoch'] if row else None, fft_shift=row['fft_shift'] if row else None,
                            integration_s=integration_seconds(row), error=None, zero_channels={}, invalid_channels={})
                if row and rewire_applies(configured[ip], row['t0']):
                    item['before_rewire'] = True
                if row:
                    try:
                        data, zeros, invalid = prepared_power(row)
                        for input_index,(wanted,adc) in enumerate(requested):
                            if wanted != ip:
                                continue
                            array[frame_index,input_index]=data[adc]
                            item['zero_channels'][adc]=int(zeros[adc])
                            item['invalid_channels'][adc]=int(invalid[adc])
                    except Exception:
                        item['error']='Saved spectrum unavailable'
                frame_boards.append(item)
            metadata.append(dict(ids=group,boards=frame_boards))
        if steps:
            for item in (b for f in metadata for b in f['boards']):
                for field in ('zero_channels', 'invalid_channels'):
                    item[field] = {adc: n for adc, n in item[field].items() if n}
            escapes, body = spectrum_codes.step_bytes(array.reshape(-1, 4096))
            body = step_frame(dict(version=2, encoding='steps8', step_db=spectrum_codes.PLAYBACK_STEP_DB, escapes=escapes,
                                   shape=list(array.shape), inputs=[f'{ip}/{adc}' for ip, adc in requested], frames=metadata), body)
            small = accepts_gzip(request)
            return movie_response(strip_gzip(body) if small else body, request, compressed=small)
        meta = dict(version=1, encoding='f32le', shape=list(array.shape), inputs=[f'{ip}/{adc}' for ip,adc in requested], frames=metadata, freq_mhz=freq_mhz())
        return movie_response(pack(meta, array, shuffle), request)

    @router.get('/spectra-trend')
    def trend(ip: str, adc: int = Query(..., ge=0, le=11), days: int = Query(30, ge=1, le=365), archive: bool = False, at: float | None = None):
        board = next((b for b in boards() if b['ip'] == ip), None)
        if board is None:
            raise HTTPException(404, 'Unknown antenna SNAP')
        if at is not None and not math.isfinite(at):
            raise HTTPException(400, 'Select a finite acquisition time')
        if at is not None and origin(settings) is not None and at < origin(settings):
            raise HTTPException(409, origin_refusal(settings, 'time'))
        end = time.time() if at is None else at
        epoch = history_start(settings)
        start = max(end-days*86400, epoch or 0) if not archive else end-days*86400
        start = max(start, origin(settings) or start)
        rows = records(ip, start=start, end=end)
        if sum(preflight(row) for row in rows) > READ_BUDGET:
            raise HTTPException(400, 'History exceeds 512 MiB read budget; select fewer days')
        key = (ip, adc, tuple(row['id'] for row in rows))
        # Bounded memory cache, no disk artifacts. Serialize cold history reads.
        with lock:
            if key in cache:
                points = cache.pop(key)
                cache[key] = points
            else:
                points = []
                for row in rows:
                    point = dict(ts=row['t0'], shard_id=row['id'], power_db=None, zero_channels=None,
                                 eq_epoch=row['eq_epoch'], error=None)
                    try:
                        values = load(row)[adc]
                        point['zero_channels'] = int(np.sum(values == 0))
                        # Fixed full band: missing channels invalidate the mean,
                        # but genuine zero-power channels contribute zero power.
                        if np.isfinite(values).all() and (values >= 0).all():
                            mean = float(np.mean(values))
                            point['power_db'] = round(10 * math.log10(mean), 4) if mean > 0 else None
                        else:
                            point['error'] = 'Incomplete 4096-channel spectrum'
                    except Exception as exc:
                        point['error'] = str(exc)
                    points.append(point)
                cache[key] = points
                while len(cache) > 8:
                    cache.popitem(last=False)
        return dict(ip=ip, adc=adc, days=days, start=start, end=end, history_start=epoch, archive=archive,
                    points=points, gap_s=snap_read_interval_s(settings)*1.5,
                    units='dB re 1 native power unit', channels=4096,
                    **({'rewired': rewired(settings)} if board['role'] == 'antenna' and rewired(settings)
                       and start <= rewired(settings)['ts'] else {}))

    @router.get('/changes')
    def changes():
        """Bounded saved-spectrum change checks; no acquisition or new DB writes."""
        from .snap_changes import METHOD, assess
        now, interval = time.time(), snap_read_interval_s(settings)
        attempts = latest_reads(reader)
        snapshot = index.snapshot()
        output = []
        with lock:
            for board in boards():
                if not polled(board):
                    continue
                # 128 board reads is <26 MiB on disk. Do not scan the archive.
                # A check never compares across the wiring change.
                start = now-28*3600
                start = max(start, origin(settings) or start)
                chosen = snapshot.select(board['ip'], start, now, limit=MAX_RECORDS + 1)
                if len(chosen) > MAX_RECORDS:
                    raise HTTPException(400, 'Too many saved reads; select fewer days')
                limited = len(chosen) > 128
                chosen = chosen[-128:]
                key = (board['ip'], interval, tuple(i for i, _ in chosen))
                entry = change_cache.get(key)
                # Saved reads are immutable: a key keeps its result until it
                # leaves the window. A read that failed to load is retried.
                if entry and (not entry[2] or time.monotonic()-entry[0] < 120):
                    change_cache.move_to_end(key)
                    assessed = entry[1]
                else:
                    samples = []
                    for row in records_by_choice(chosen):
                        try:
                            samples.append({**row, 'data':load(row)})
                        except Exception:
                            samples.append({**row, 'data':None})
                    assessed = [assess(samples, adc, interval=interval) for adc in range(12)]
                    failed = len(samples) != len(chosen) or any(s['data'] is None for s in samples)
                    change_cache[key] = (time.monotonic(), assessed, failed)
                    while len(change_cache) > CHANGE_CACHE_ENTRIES:
                        change_cache.popitem(last=False)
                newest = chosen[-1][1] if chosen else None
                for inp, result in zip(board['inputs'], assessed):
                    item = {**result, 'ip':board['ip'], 'snap':board['feng_id'],
                            'station':inp['station'], 'functional':inp['functional']}
                    if 'label' in inp:
                        item['input_label'] = inp['label']
                    attempt = attempts.get(board['ip'], {})
                    if newest is None or now-newest > interval*1.5:
                        item.update(state='unknown', label='Missing / overdue spectrum')
                    elif attempt.get('ts',0) > newest and attempt.get('errors'):
                        item.update(state='unknown', label='Latest read failed')
                    elif limited:
                        item.update(state='unknown', label='Too many reads for bounded change check')
                    output.append(item)
        return dict(checked_at=now, method=METHOD, inputs=output,
                    note='Live saved-data checks, independent of the selected historical view. Current wiring labels.')

    def records_by_choice(chosen):
        found = rows_by_id([i for i, _ in chosen])
        return [found[i] for i, _ in chosen if i in found]

    @router.get('/change-detail')
    def change_detail(ids: str, adc: int = Query(..., ge=0, le=11)):
        """Reproduce a check from its pinned IDs, with its exact median reference."""
        from .snap_changes import METHOD, assess
        try:
            keys = [int(k) for k in ids.split(',')]
            if not 1 <= len(keys) <= 128 or len(set(keys)) != len(keys) or min(keys) < 1:
                raise ValueError()
        except ValueError as exc:
            raise HTTPException(400, 'Select at most 128 distinct saved SNAP reads') from exc
        rows = [dict(r) for r in reader.query("SELECT id,t0,path,shape,dtype,"
            "json_extract(meta,'$.ip') ip,json_extract(meta,'$.eq_epoch') eq_epoch,"
            "json_extract(meta,'$.fft_shift') fft_shift FROM shards WHERE stream='snap_read' AND id IN ("
            + ','.join('?' for _ in keys) + ') ORDER BY t0,id', keys)]
        if len(rows) != len(keys):
            raise HTTPException(404, 'Saved SNAP check inputs are unavailable')
        ips = {r['ip'] for r in rows}
        if len(ips) != 1 or not ips.issubset({b['ip'] for b in boards()}) or rows[-1]['t0']-rows[0]['t0'] > 28*3600:
            raise HTTPException(400, 'A check must cover one configured SNAP within 28 hours')
        board = next(b for b in boards() if b['ip'] in ips)
        if before_rewire(settings, rows[0]['t0']):
            raise HTTPException(409, origin_refusal(settings))
        with lock:
            samples=[]
            for row in rows:
                try:
                    samples.append({**row, 'data':load(row)})
                except Exception as exc:
                    raise HTTPException(409, 'A saved check spectrum is unavailable') from exc
            result=assess(samples, adc, interval=snap_read_interval_s(settings), details=True)
        for key in ('reference_spectra_db','current_spectra_db','difference_db'):
            if key in result:
                result[key]=json_values(result[key])
        return dict(result, ip=rows[-1]['ip'], freq_mhz=freq_mhz(), method=METHOD)

    def prewarm():
        """Fill the live-view caches once, with the reads a first visit makes.

        Also loads the offline sidereal-time tables used by every saved clock.
        """
        snapshot = index.snapshot()
        start = history_start(settings)
        for board in boards():
            if not polled(board):
                continue
            for row in records(board['ip'], start=start, last=True, snapshot=snapshot):
                saved_lst(row['t0'])
                try:
                    spectra_part(row, coded=True).deflated
                except Exception:
                    pass  # The request reports this read's error itself.
        changes()

    router.prewarm = prewarm
    router.spectra_cache = lambda: (list(spectra_parts), spectra_bytes)  # keys and charged bytes

    def prepare_history():
        now = time.time()
        playback_limits(now - 2*86400, now)

    router.prepare_history = prepare_history
    return router
