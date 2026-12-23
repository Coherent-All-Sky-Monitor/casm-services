"""Bounded evidence on existing injection rows, never a raw T1 event store.

Run at reconciliation, not on a web request. A cap warning on the same stream
near the FIFO write is an association, not an identified data-clock gulp.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import math
from functools import cache
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from casm_io.site import site_path

VERSION = 1
TAIL_BYTES = 16 * 1024 * 1024
COLUMNS = {'miss_reason_code': 'TEXT', 'miss_evidence_json': 'TEXT',
           'miss_reason_version': 'INTEGER', 'miss_checked_utc': 'TEXT'}
# Each miss belongs to exactly one category; overlapping checks are explicit.
REASONS = {
    't1_cap_and_window': ('Cap warning + pulse overflow', 'Nearby same-stream cap warning and modelled one-gulp overflow; neither proves the cause.'),
    't1_cap_nearby': ('Candidate-cap warning', 'The same stream logged a candidate cap within 90 s after the FIFO write. The injection gulp is not identified.'),
    't1_window_model': ('Pulse exceeds one gulp', 'The reference pulse centre in the lowest channel exceeds the one-gulp payload. This is a possible contributor, not a proven cause.'),
    't1_evidence_unavailable': ('T1 evidence unavailable', 'The saved reconciliation could not read the matching T1 candidate file.'),
    't1_unclassified': ('Unclassified', 'No specific cause established. Missing or partial log coverage does not exclude a cap hit.'),
    't2_width_veto': ('Width veto', 'The injection reconciler recorded matching trials rejected by the width veto.'),
    't2_incomplete': ('Incomplete gulp', 'The recorded T2 gulp was skipped because some jobs were missing.'),
    't2_storm_drop': ('Storm cap: gulp dropped', 'The recorded T2 gulp was dropped by the storm cap.'),
    't2_storm_shed': ('Storm cap: trials shed', 'T2 shed trials in the matching gulp; this does not identify which individual trials were removed.'),
    't2_no_gulp': ('No T2 gulp record', 'No gulp_stats record was found during reconciliation.'),
    't2_gulp_unknown': ('Gulp not identified', 'Reconciliation could not identify the matching gulp.'),
    't2_no_cluster': ('No cluster formed', 'The recorded gulp was intact but no matching cluster was found.'),
    't2_unclassified': ('Unclassified', 'No recognised T2 reason was saved.'),
    'not_recorded': ('Not yet classified', 'No current structured reason is stored for this injection.'),
}
_LINE = re.compile(r'^(\d+) \[([^]]+)\]')
_CAP = re.compile(r'Only processed (\d+)/(\d+) beams - detected (\d+) peaks')
_ZONE = ZoneInfo('America/Los_Angeles')
_SOURCE_FIELDS = ('outcome', 'fail_reason', 'n_t1_trials', 'inject_utc', 'stream', 'dm')


def ensure_columns(conn):
    """Add only the four nullable evidence columns; create no tables."""
    cols = {r[1] for r in conn.execute('PRAGMA table_info(injections)')}
    if not cols:
        raise ValueError('Existing injections table required')
    for name, declaration in COLUMNS.items():
        if name not in cols:
            conn.execute(f'ALTER TABLE injections ADD COLUMN {name} {declaration}')


def read_cap_tail(path=None, *, tail_bytes=TAIL_BYTES):
    """Read at most 16 MiB once; retain cap lines in memory for this batch.

    Times are logger wall clock, not sample times. Rotation/old shots can lack
    coverage. A read failure never means that no cap occurred. No open handles
    survive this call and no per-gulp data are persisted.
    """
    path = site_path("hella_log", override=path)
    result = dict(source=str(path), streams={}, bytes_read=0)
    try:
        with open(path, 'rb') as fh:
            size = fh.seek(0, 2)
            start = max(0, size - tail_bytes)
            fh.seek(start)
            raw = fh.read(tail_bytes)
        result['bytes_read'] = len(raw)
        # Discard both possibly incomplete boundary lines.
        lines = raw.split(b'\n')[1 if start else 0:-1]
        for raw_line in lines:
            line = raw_line.decode('utf-8', errors='replace')
            match = _LINE.match(line)
            if not match:
                continue
            try:
                local = datetime.fromisoformat(match[2])
            except ValueError:
                continue
            # A repeated local clock hour has two possible UTC times. Do not
            # attribute warnings during that hour without an offset in the log.
            a, b = local.replace(tzinfo=_ZONE, fold=0), local.replace(tzinfo=_ZONE, fold=1)
            if a.utcoffset() != b.utcoffset():
                continue
            at = a.astimezone(timezone.utc)
            info = result['streams'].setdefault(int(match[1]), dict(first=at, last=at, caps=[]))
            info['first'], info['last'] = min(info['first'], at), max(info['last'], at)
            cap = _CAP.search(line)
            if cap:
                info['caps'].append((at, dict(utc=at.isoformat(), line=line[:500],
                    beams_processed=int(cap[1]), beams_total=int(cap[2]), peaks=int(cap[3]))))
    except (OSError, ValueError) as exc:
        result['error'] = type(exc).__name__
    return result


def cap_evidence(stamp, stream, path=None, *, tail_bytes=TAIL_BYTES, snapshot=None):
    """Select at most three warnings for this injection from a bounded log tail."""
    if callable(snapshot):
        snapshot = snapshot()
    tail = snapshot if snapshot is not None else read_cap_tail(path, tail_bytes=tail_bytes)
    end = stamp + timedelta(seconds=90)
    result = dict(status='unavailable', source=tail['source'], stream=stream,
                  start_utc=stamp.isoformat(), end_utc=end.isoformat(),
                  count=0, matches=[], bytes_read=tail['bytes_read'], exact_gulp=False)
    info = tail['streams'].get(stream)
    if info:
        first, last = info['first'], info['last']
        result['status'] = ('covered' if first <= stamp and last >= end
                            else 'partial' if last >= stamp and first <= end
                            else 'outside_retained_tail')
        matches = [entry for at, entry in info['caps'] if stamp <= at <= end]
        result.update(count=len(matches), matches=matches[:3])
    if 'error' in tail:
        result['error'] = tail['error']
    return result


def payload_window(dm):
    """Cheap reference calculation, not a recovered-S/N or causal prediction.

    Matches make_injection_files' current 8192-sample recipe. Older payloads
    are not asserted to have used this recipe; the saved result says model.
    """
    if not isinstance(dm, (int, float)) or not math.isfinite(dm) or not 0 <= dm <= 1000:
        return dict(status='unavailable', overflow=None)
    high, low, dt_ms, nsamp = 484.375, 484.375 - 3071 * .03051757812, 1.048576, 8192
    delay = round(4.148808 * round(dm, 3) * ((low / 1000)**-2 - (high / 1000)**-2) / dt_ms)
    centre = nsamp // 2 + delay
    return dict(status='model', model='one-gulp-centre-v1', overflow=centre >= nsamp,
                duration_s=nsamp * dt_ms / 1000, low_channel_centre_s=centre * dt_ms / 1000,
                note='Current generator reference, not a payload measurement. Gaussian tails and masks are not included; recovered pulses can also overflow.')


def classify(row, cap=None):
    outcome, reason = row.get('outcome'), row.get('fail_reason') or ''
    evidence = dict(version=VERSION, source={k: row.get(k) for k in _SOURCE_FIELDS})
    if outcome == 'missed_t2':
        code = next((code for text, code in (
            ('width-vetoed', 't2_width_veto'), ('skipped incomplete', 't2_incomplete'),
            ('dropped by the storm cap', 't2_storm_drop'), (' shed ', 't2_storm_shed'),
            ('no gulp_stats row', 't2_no_gulp'), ('could not be identified', 't2_gulp_unknown'),
            ('intact but no cluster', 't2_no_cluster')) if text in reason), 't2_unclassified')
    elif outcome == 'missed_t1':
        cap = cap or dict(status='unavailable', count=0, matches=[], exact_gulp=False)
        window = payload_window(row.get('dm'))
        evidence.update(cap=cap, payload_window=window)
        if row.get('n_t1_trials') is None or 'T1 file unavailable' in reason:
            code = 't1_evidence_unavailable'
        elif cap['count'] and window['overflow']:
            code = 't1_cap_and_window'
        elif cap['count']:
            code = 't1_cap_nearby'
        elif window['overflow']:
            code = 't1_window_model'
        else:
            code = 't1_unclassified'
    else:
        code = None
    return code, evidence


def saved_reason(row):
    """Validate/read a saved category for the monitor. No log access or analysis."""
    code = row.get('miss_reason_code')
    try:
        raw = row.get('miss_evidence_json') or ''
        evidence = json.loads(raw) if len(raw) <= 8192 else None
        valid = (row.get('miss_reason_version') == VERSION and isinstance(evidence, dict)
                 and evidence.get('version') == VERSION and isinstance(evidence.get('source'), dict)
                 and all(evidence['source'].get(k) == row.get(k) for k in _SOURCE_FIELDS))
    except (ValueError, TypeError):
        evidence, valid = None, False
    stage = {'missed_t1': 't1', 'missed_t2': 't2'}.get(row.get('outcome'))
    code = code if valid and code in REASONS and stage and code.startswith(stage+'_') else 'not_recorded'
    return dict(code=code, label=REASONS[code][0], detail=REASONS[code][1],
                checked_utc=row.get('miss_checked_utc') if valid else None,
                evidence=evidence if valid else None)


def enrich(conn, inj_id, *, log_path=None, write=True, now=None, snapshot=None):
    """Enrich one existing row, preserving gates, outcome and original reason.

    Compare source fields on UPDATE so reconciliation cannot be overwritten by
    a concurrent backfill. Existing valid evidence is not re-scanned or erased
    when its source log later expires.
    """
    cur = conn.execute('SELECT * FROM injections WHERE id=?', (inj_id,))
    values = cur.fetchone()
    if values is None:
        return None
    row = dict(zip([c[0] for c in cur.description], values))
    if row.get('outcome') not in ('missed_t1', 'missed_t2'):
        return None
    saved = saved_reason(row)
    if saved['code'] != 'not_recorded':
        return saved['code']
    cap = None
    if row['outcome'] == 'missed_t1':
        try:
            stamp = datetime.fromisoformat(row['inject_utc'])
            if stamp.tzinfo is not None and isinstance(row.get('stream'), int):
                cap = cap_evidence(stamp, row['stream'], log_path, snapshot=snapshot)
        except (ValueError, TypeError):
            pass
    code, evidence = classify(row, cap)
    if write:
        packed = json.dumps(evidence, separators=(',', ':'), allow_nan=False)
        if len(packed) > 8192:
            raise ValueError('Injection evidence exceeds 8 KiB budget')
        checked = (now or datetime.now(timezone.utc)).isoformat()
        with conn:
            conn.execute('UPDATE injections SET miss_reason_code=?,miss_evidence_json=?, '
                         'miss_reason_version=?,miss_checked_utc=? WHERE id=? AND ' +
                         ' AND '.join(f'{k} IS ?' for k in _SOURCE_FIELDS),
                         (code, packed, VERSION, checked, inj_id, *[row.get(k) for k in _SOURCE_FIELDS]))
    return code


def main():
    """Explicit bounded backfill. Defaults read-only; never fires an injection."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', required=True, type=Path)
    p.add_argument('--hours', type=int, choices=(24, 48, 168, 720), default=24)
    p.add_argument('--log', type=Path)
    p.add_argument('--apply', action='store_true', help='Add columns and enrich existing rows; default is read-only')
    args = p.parse_args()
    mode = 'rw' if args.apply else 'ro'
    with closing(sqlite3.connect(args.db.resolve().as_uri()+'?mode='+mode, uri=True, timeout=2)) as conn:
        if args.apply:
            with conn:
                ensure_columns(conn)
        else:
            conn.execute('PRAGMA query_only=ON')
        now = datetime.now(timezone.utc)
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM injections WHERE inject_utc>=? AND inject_utc<? "
            "AND outcome IN ('missed_t1','missed_t2') ORDER BY inject_utc DESC LIMIT 1001",
            ((now-timedelta(hours=args.hours)).isoformat(), now.isoformat()))]
        if len(ids) > 1000:
            raise SystemExit('More than 1000 misses; use a shorter interval')
        # Load lazily and only once; T2-only/already-enriched batches read no log.
        snapshot = cache(lambda: read_cap_tail(args.log))
        counts = Counter(enrich(conn, i, log_path=args.log, write=args.apply, snapshot=snapshot) for i in ids)
        print(json.dumps(dict(mode='apply' if args.apply else 'dry-run', records=len(ids), categories=counts)))


if __name__ == '__main__':
    main()
