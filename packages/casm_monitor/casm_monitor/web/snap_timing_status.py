"""Display-only PPS policy; raw evidence and the saved baseline stay unchanged."""
import math

# Accepted range around each board's accepted offset, ticks.
TOLERANCE = 2
INCONSISTENT = 'Inconsistent cross-board TT delta; alignment unverified'
NO_EXACT_PEER = 'PPS advancing; no peer alignment verified'


def offset_pair(raw):
    values = raw.get('delta_ticks_before'), raw.get('delta_ticks')
    try:
        if all(isinstance(v, str) and str(int(v)) == v for v in values):
            return tuple(int(v) for v in values)
    except ValueError:
        pass
    return None


def ticks(value):
    """``0``, ``+2``, ``−3``."""
    return '0' if value == 0 else f'+{value}' if value > 0 else f'−{-value}'


def valid_baseline(baseline, boards, reference_ip):
    """An accepted baseline covers exactly the boards read, against the
    reference the reader uses; anything else needs a new explicit accept."""
    if not isinstance(baseline, dict) or baseline.get('version') != 1:
        return False
    offsets = baseline.get('offsets')
    accepted = baseline.get('accepted_at')
    if (not isinstance(offsets, dict) or set(offsets) != {b['ip'] for b in boards}
            or baseline.get('reference_ip') not in offsets or baseline.get('reference_ip') != reference_ip
            or not isinstance(accepted, (int, float)) or not math.isfinite(accepted)):
        return False
    try:
        return (all(isinstance(v, str) and str(int(v)) == v for v in offsets.values())
                and offsets[baseline['reference_ip']] == '0')
    except ValueError:
        return False


def apply_baseline(boards, baseline, reference_ip=None):
    """Grade each read board against its accepted offset ± :data:`TOLERANCE`.
    ``reference_ip``: the board the reader compares against (default: the
    first board). Never learns: a changed board set or reference shows the
    reference as unavailable until an operator accepts a new baseline."""
    if reference_ip is None and boards:
        reference_ip = boards[0]['ip']
    valid = valid_baseline(baseline, boards, reference_ip)
    for board in boards:
        raw = board['pps_status']
        status = dict(raw)
        board['timing_status'] = status
        if not valid:
            status.update(state='unknown',detail='PPS timing reference unavailable')
            continue
        expected = baseline['offsets'][board['ip']]
        status.update(baseline_delta_ticks=expected, baseline_accepted_at=baseline['accepted_at'])
        if not raw.get('fresh'):
            status.update(state='unknown')
            continue
        if raw.get('state') not in {'ok', 'attention', 'unknown'}:
            status.update(state='unknown',detail='PPS read state unavailable')
            continue
        pair = offset_pair(raw)
        # This exact reader result is emitted only after the liveness and
        # period gates. Other Unknown results (including later read failures)
        # must never be promoted by the display tolerance.
        inconsistent = (raw.get('state') == 'unknown' and raw.get('detail') == INCONSISTENT
                        and pair is not None and pair[0] != pair[1])
        if raw.get('state') == 'unknown' and not inconsistent:
            status.update(state='unknown')
            continue
        if raw.get('reference_ip') != baseline['reference_ip']:
            status.update(state='attention',detail='PPS reference board changed')
            continue
        if raw.get('state') == 'attention' and not raw.get('detail','').startswith('TT offset '):
            continue  # Stopped PPS, abnormal TT progress or another hard fault.
        if raw.get('period_ok') is False:
            status.update(state='attention',detail='PPS period outside tolerance')
            continue
        if raw.get('period_ok') is not True:
            status.update(state='unknown',detail='PPS period evidence unavailable')
            continue
        if pair is None:
            status.update(state='unknown',detail='Two PPS offset readings unavailable')
            continue

        centre = int(expected)
        accepted = set(range(centre - TOLERANCE, centre + TOLERANCE + 1))
        status.update(accepted_offsets=[str(v) for v in sorted(accepted)],
                      review_offsets=[])
        measured = str(pair[1]) if pair[0] == pair[1] else f'{pair[0]} → {pair[1]}'
        allowed = f'{ticks(centre - TOLERANCE)} to {ticks(centre + TOLERANCE)}'
        if set(pair) <= accepted:
            status.update(state='ok',label='Within tolerance',
                          detail=f'PPS advancing · {measured} ticks · accepted {allowed} ticks')
        else:
            status.update(state='attention',label='Needs attention',
                          detail=f'PPS offset outside accepted range: {measured} ticks; accepted {allowed} ticks')

    # The strict reader requires an exactly matching peer for the reference.
    # Apply the same tolerance after grading peers, without promoting
    # missing/failed evidence or combining different reads.
    reference = next((b for b in boards if b['ip'] == reference_ip), None)
    if not valid or reference is None:
        return
    raw = reference['pps_status']
    ts = raw.get('ts')
    if not (raw.get('state') == 'unknown' and raw.get('detail') == NO_EXACT_PEER
            and raw.get('fresh') and raw.get('period_ok') is True
            and raw.get('reference_ip') == reference_ip and offset_pair(raw) == (0, 0)
            and isinstance(ts, (int, float)) and math.isfinite(ts)):
        return
    peers = [b for b in boards if b['ip'] != reference_ip
             and b['timing_status']['state'] == 'ok'
             and b['pps_status'].get('reference_ip') == reference_ip
             and b['pps_status'].get('ts') == ts]
    if peers:
        span = [str(v) for v in range(-TOLERANCE, TOLERANCE + 1)]
        reference['timing_status'].update(state='ok', label='Within tolerance',
            accepted_offsets=span, review_offsets=[],
            detail=f'PPS advancing · 0 ticks · {len(peers)} peer(s) within accepted '
                   f'{ticks(-TOLERANCE)} to {ticks(TOLERANCE)} ticks')
