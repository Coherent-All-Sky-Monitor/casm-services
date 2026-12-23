"""Read-only, bounded summaries of recorded injection outcomes. No replay jobs."""
from __future__ import annotations

import math
import sqlite3
from bisect import bisect_right
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from .injection_overview import FIELDS, _counts

MAX_ROWS = 10000
FWHM = 2.354820045
ELIGIBLE = {'recovered', 'missed_t1', 'missed_t2'}
T1_REASONS = {
    't1_cap_nearby': ('Candidate-cap warning',
        'Nearby same-stream cap warning. Takes priority when pulse overflow is also recorded; neither proves the cause.'),
    't1_window_model': ('Pulse exceeds one gulp',
        'Modelled one-gulp overflow, with no saved cap warning. A possible contributor, not a proven cause.'),
    't1_unclassified': ('Unclassified',
        'No specific cause established, or evidence is unavailable, missing or out of date.'),
}


def t1_display_reason(saved):
    """Group validated saved reasons without changing their evidence or storage."""
    code = saved['code']
    if code == 't1_cap_and_window':
        code = 't1_cap_nearby'
    elif code not in T1_REASONS:
        code = 't1_unclassified'
    return {**saved, 'saved_code': saved['code'], 'code': code,
            'label': T1_REASONS[code][0]}


def interval(recovered, total):
    """95% Wilson binomial interval; no trials is no measurement."""
    if not total:
        return dict(fraction=None, low=None, high=None)
    p, z = recovered / total, 1.959963984540054
    den = 1 + z*z/total
    mid = (p + z*z/(2*total))/den
    half = z * math.sqrt(p*(1-p)/total + z*z/(4*total*total))/den
    return dict(fraction=p, low=max(0., mid-half), high=min(1., mid+half))


def summary(rows):
    counts = _counts(rows)
    return {**counts, **interval(counts['recovered'], counts['completed_fired'])}


def edges_for(rows, field):
    values = [r[field] for r in rows if r[field] is not None and r[field] >= 0]
    if field == 'injected_fwhm_ms':
        positive = [v for v in values if v > 0]
        lo = min(0, math.floor(math.log2(min(positive)))) if positive else 0
        hi = max(5, math.ceil(math.log2(max(positive)))) if positive else 5
        return [2.**v for v in range(lo, hi+1)]
    maximum = max(values, default=0)
    if field == 'inject_snr':
        # Live injections draw from 8, whereas HELLA thresholds its own S/N at
        # 10. Keep faint historical shots visible; never censor by threshold.
        step = 5.
        while maximum / step > 18:
            step *= 2
        end = max(40., math.ceil(maximum / step) * step)
        prefix = [0., 8.] if any(v < 8 for v in values) else [8.]
        return prefix + [10.] + [i * step for i in range(1, round(end/step)+1) if i*step > 10]
    step = 100. if field == 'dm' else 5.
    while maximum / step > 12:
        step *= 2
    end = max(1000. if field == 'dm' else 40., math.ceil(maximum/step)*step)
    return [i*step for i in range(round(end/step)+1)]


def bin_index(value, edges):
    if value is None or not math.isfinite(value) or value < edges[0] or value > edges[-1]:
        return None
    return min(len(edges)-2, bisect_right(edges, value)-1)


def binned(rows, field, edges):
    groups = [[] for _ in edges[:-1]]
    omitted = 0
    for row in rows:
        index = bin_index(row[field], edges)
        if index is None:
            omitted += 1
        else:
            groups[index].append(row)
    return dict(field=field, edges=edges, omitted=omitted,
                bins=[dict(lo=a, hi=b, **summary(group)) for a, b, group in zip(edges, edges[1:], groups)])


def build_diagnostics(settings, *, days=30, hours=None, start_date=None, end_date=None,
                      time_tz='America/Los_Angeles', now=None):
    now = now or datetime.now(timezone.utc)
    if time_tz not in ('UTC', 'America/Los_Angeles') or days not in (7, 30, 90):
        raise HTTPException(400, 'Choose 7, 30 or 90 days and OVRO local or UTC')
    zone = ZoneInfo(time_tz)
    today = now.astimezone(zone).date()
    if hours is not None and (hours not in (24, 48, 168, 720) or start_date or end_date):
        raise HTTPException(400, 'Choose hours=24, 48, 168 or 720 without calendar dates')
    try:
        end = date.fromisoformat(end_date) if end_date else today
        start = date.fromisoformat(start_date) if start_date else end-timedelta(days=days-1)
        length = (end-start).days+1
        if not 1 <= length <= 90 or end > today:
            raise ValueError()
        lo = datetime.combine(start, time(), zone).astimezone(timezone.utc)
        hi = min(now, datetime.combine(end+timedelta(days=1), time(), zone).astimezone(timezone.utc))
        if hours is not None:
            lo, hi = now-timedelta(hours=hours), now
            start, end = lo.astimezone(zone).date(), hi.astimezone(zone).date()
            length = (end-start).days+1
    except (ValueError, OverflowError):
        raise HTTPException(400, 'Choose an inclusive date range of 1–90 days ending no later than today')
    result = dict(status='unavailable', counts_complete=False, as_of_utc=now.isoformat(),
                  window=dict(start_date=start.isoformat(), end_date=end.isoformat(),
                              start_utc=lo.isoformat(), end_utc=hi.isoformat(), days=length,
                              time_tz=time_tz, today=today.isoformat(), hours=hours),
                  counts=None, daily=[], curves={}, map=None, trials=[])
    try:
        with closing(sqlite3.connect(settings.t2_db.resolve().as_uri()+'?mode=ro', uri=True, timeout=1)) as conn:
            conn.execute('PRAGMA query_only=ON')
            conn.row_factory = sqlite3.Row
            # Never initialize the production DB through the T2 convenience API.
            # Legacy ledgers may lack target_snr; do not substitute true S/N.
            columns = {r[1] for r in conn.execute('PRAGMA table_info(injections)')}
            fields = FIELDS.replace(',replay_png', '')
            fields += ',target_snr' if 'target_snr' in columns else ',NULL AS target_snr'
            for name in ('stream', 'miss_reason_code', 'miss_evidence_json',
                         'miss_reason_version', 'miss_checked_utc'):
                fields += ',' + (name if name in columns else 'NULL AS '+name)
            rows = [dict(r) for r in conn.execute(
                f'SELECT {fields} FROM injections WHERE inject_utc >= ? AND inject_utc < ? '
                'ORDER BY inject_utc DESC LIMIT ?', (lo.isoformat(), hi.isoformat(), MAX_ROWS+1))]
    except (OSError, sqlite3.Error):
        result['reason'] = 'Injection ledger unavailable. No recovery measurement can be made.'
        return result
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    bad_dates = 0
    trials = []
    from casm_t2.inject_evidence import REASONS, saved_reason
    from .injection_width import MODEL, expected_width, kernel_fwhm_ms
    result['width_model'] = {**MODEL, 'omitted': 0}
    for row in rows:
        for key, value in row.items():
            if isinstance(value, float) and not math.isfinite(value):
                row[key] = None
        try:
            stamp = datetime.fromisoformat(row['inject_utc'])
            if stamp.tzinfo is None:
                raise ValueError()
            if not lo <= stamp < hi:
                continue
            row['date'] = stamp.astimezone(zone).date().isoformat()
        except (ValueError, TypeError):
            bad_dates += 1
            continue
        sigma = row['sigma_ms']
        row['injected_fwhm_ms'] = sigma*FWHM if sigma is not None and sigma > 0 else None
        row['eligible'] = row['outcome'] in ELIGIBLE
        row['miss_reason'] = saved_reason(row) if row['outcome'] in ('missed_t1', 'missed_t2') else None
        if row['outcome'] == 'missed_t1':
            row['miss_reason'] = t1_display_reason(row['miss_reason'])
        row.pop('miss_evidence_json', None)
        row.update(expected_width_ms=None, expected_ibox=None, reference_dm=None,
                   dm_mismatch=None, recovered_width_ms=None)
        ibox = row.get('rec_width')
        if row['outcome'] == 'recovered' and isinstance(ibox, (int, float)) and ibox in range(7):
            row['recovered_width_ms'] = kernel_fwhm_ms(int(ibox))
        # Reference applies to the recent configuration, not unknown historical runs.
        if hours is not None and row['eligible'] and len(trials) < 1024 and stamp >= datetime(2026, 10, 14, 18, 47, 30, tzinfo=timezone.utc):
            dm = row.get('dm')
            if isinstance(dm, (int, float)) and isinstance(sigma, (int, float)):
                model = expected_width(dm, sigma)
                if model:
                    row.update(model)
        if row['eligible'] and row['expected_width_ms'] is None:
            result['width_model']['omitted'] += 1
        trials.append(row)
    eligible = [r for r in trials if r['eligible']]
    result.update(status='partial' if truncated or bad_dates else 'ok',
                  counts_complete=not (truncated or bad_dates), counts=summary(trials), trials=trials)
    result['miss_reasons'] = {}
    for stage in ('t1', 't2'):
        missed = [r for r in trials if r['outcome'] == 'missed_'+stage]
        reasons = T1_REASONS if stage == 't1' else REASONS
        categories = [dict(code=code, label=label, detail=detail,
                           count=sum(r['miss_reason']['code'] == code for r in missed))
                      for code, (label, detail) in reasons.items()
                      if code.startswith(stage+'_') or code == 'not_recorded']
        result['miss_reasons'][stage] = dict(total=len(missed), categories=categories,
            recorded=sum(r['miss_reason'].get('saved_code', r['miss_reason']['code']) != 'not_recorded'
                         for r in missed))
    if truncated or bad_dates:
        result['reason'] = f'Incomplete interval: row limit {MAX_ROWS}; {bad_dates} unreadable timestamps. Counts describe only retained records.'
    result['daily'] = [dict(date=(day := start+timedelta(days=i)).isoformat(),
                            ongoing=day == today,
                            **summary([r for r in trials if r['date'] == day.isoformat()])) for i in range(length)]
    for field in ('dm', 'injected_fwhm_ms', 'inject_snr'):
        result['curves'][field] = binned(eligible, field, edges_for(eligible, field))
    dx = result['curves']['dm']['edges']
    sy = result['curves']['inject_snr']['edges']
    groups = [[[] for _ in dx[:-1]] for _ in sy[:-1]]
    omitted = 0
    for row in eligible:
        x, y = bin_index(row['dm'], dx), bin_index(row['inject_snr'], sy)
        if x is None or y is None:
            omitted += 1
        else:
            groups[y][x].append(row)
    result['map'] = dict(dm_edges=dx, snr_edges=sy, omitted=omitted,
                        cells=[[summary(g) for g in line] for line in groups])
    return result
