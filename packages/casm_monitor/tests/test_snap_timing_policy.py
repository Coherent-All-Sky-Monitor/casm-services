"""Board-specific display policy; no hardware, SSH or monitoring DB writes."""
from copy import deepcopy
from itertools import product

import pytest

from casm_monitor.web.snap_spectra import aggregate_health, apply_timing
from casm_monitor.web.snap_timing_status import apply_baseline, INCONSISTENT, NO_EXACT_PEER

IPS = ['192.0.2.1', '192.0.2.9', '192.0.2.4', '192.0.2.6']
TT = 447876382618012342


def evidence(before=-1, after=-1, target=1):
    baseline = dict(version=1, accepted_at=50, reference_ip=IPS[0],
                    offsets=dict(zip(IPS, ['0', '-1', '0', '-1'])))
    report = dict(version=1, ts=100, reference_ip=IPS[0], boards={})
    boards = []
    for n, ip in enumerate(IPS):
        a, b = (before, after) if n == target else ((-1, -1) if n in (1, 3) else (0, 0))
        state, detail = ('unknown', INCONSISTENT) if a != b else (
            ('attention', f'TT offset {b} ticks versus {IPS[0]}') if b else ('ok', 'PPS advancing'))
        report['boards'][ip] = dict(state=state, detail=detail, period_ticks=250000000+b-a,
                                   tt_before=str(TT+a), tt_after=str(TT+250000000+b),
                                   delta_ticks=str(b), count_before=100+n, count_after=101+n)
        boards.append(dict(ip=ip, feng_id=n, latest_attempt=90, pps_status=dict(period_ok=True)))
    apply_timing(boards, report, 101)
    return boards, baseline, report


@pytest.mark.parametrize('target', [1, 2, 3])
@pytest.mark.parametrize('before,after', product(range(-3, 4), repeat=2))
def test_both_frames_use_two_ticks_around_the_accepted_offset_without_mutating_evidence(target, before, after):
    boards, baseline, _ = evidence(before, after, target)
    raw = deepcopy([b['pps_status'] for b in boards]); accepted = deepcopy(baseline)
    apply_baseline(boards, baseline)
    centre = int(baseline['offsets'][IPS[target]])
    window = set(range(centre - 2, centre + 3))
    expected = 'ok' if {before, after} <= window else 'attention'
    status = boards[target]['timing_status']
    assert status['state'] == expected
    assert status['label'] == {'ok': 'Within tolerance', 'attention': 'Needs attention'}[expected]
    assert status['delta_ticks_before'] == str(before) and status['delta_ticks'] == str(after)
    assert status['accepted_offsets'] == [str(v) for v in sorted(window)] and status['review_offsets'] == []
    assert [b['pps_status'] for b in boards] == raw and baseline == accepted


def test_all_boards_green_for_zero_and_reference_remains_zero():
    boards, baseline, _ = evidence(0, 0)
    apply_baseline(boards, baseline)
    assert all(b['timing_status']['state'] == 'ok' for b in boards)
    assert boards[0]['timing_status']['delta_ticks'] == '0'


def reference_without_exact_peer():
    boards, baseline, report = evidence()
    report['boards'][IPS[0]].update(state='unknown', detail=NO_EXACT_PEER)
    for ip in IPS[1:]:
        report['boards'][ip].update(state='attention', detail=f'TT offset 1 ticks versus {IPS[0]}',
            tt_before=str(TT+1), tt_after=str(TT+250000001), delta_ticks='1', period_ticks=250000000)
    apply_timing(boards, report, 101)
    return boards, baseline


def test_reference_uses_same_read_peers_within_existing_tolerance():
    boards, baseline = reference_without_exact_peer()
    raw = deepcopy([b['pps_status'] for b in boards]); accepted = deepcopy(baseline)
    apply_baseline(boards, baseline)
    assert aggregate_health(boards, 'timing_status') == dict(state='ok', ok=4, total=4)
    assert boards[0]['pps_status']['state'] == 'unknown'
    assert [b['pps_status'] for b in boards] == raw and baseline == accepted


@pytest.mark.parametrize('change', [
    {'fresh': False}, {'period_ok': False}, {'period_ok': None},
    {'detail': 'Control read unavailable'}, {'detail': 'Reference PPS progress unverified'},
    {'delta_ticks_before': None}, {'reference_ip': IPS[2]},
    {'ts': None}, {'ts': 99},
])
def test_reference_tolerance_requires_fresh_successful_same_read_evidence(change):
    boards, baseline = reference_without_exact_peer()
    boards[0]['pps_status'].update(change)
    apply_baseline(boards, baseline)
    assert boards[0]['timing_status']['state'] != 'ok'


@pytest.mark.parametrize('change', [
    {'fresh': False}, {'detail': 'PPS period or TT progress outside tolerance'},
    {'delta_ticks_before': '3', 'delta_ticks': '3'}, {'ts': 99},
    {'state': 'unknown', 'detail': 'Control read unavailable'},
])
def test_reference_without_a_usable_peer_stays_unknown(change):
    boards, baseline = reference_without_exact_peer()
    for board in boards[1:]:
        board['pps_status'].update(change)
    apply_baseline(boards, baseline)
    assert boards[0]['timing_status']['state'] == 'unknown'


def test_reference_tolerance_does_not_follow_a_changed_reference():
    for change_map in (True, False):
        boards, baseline = reference_without_exact_peer()
        if change_map:
            apply_baseline(boards, baseline, reference_ip=IPS[2])  # the map now names another reference
        else:
            baseline['reference_ip'] = IPS[2]
            apply_baseline(boards, baseline)
        assert boards[0]['timing_status']['state'] != 'ok'
        assert all(b['timing_status']['detail'] == 'PPS timing reference unavailable' for b in boards)


@pytest.mark.parametrize('change,expected', [
    ({'fresh': False}, 'unknown'),
    ({'state': 'unknown', 'detail': 'Control read unavailable'}, 'unknown'),
    ({'state': 'unknown', 'detail': 'Reference PPS progress unverified'}, 'unknown'),
    ({'state': 'unknown', 'detail': INCONSISTENT+' · newer PPS read failed'}, 'unknown'),
    ({'state': 'attention', 'detail': 'PPS / telescope time did not advance normally'}, 'attention'),
    ({'state': 'attention', 'detail': 'PPS period or TT progress outside tolerance'}, 'attention'),
    ({'period_ok': False}, 'attention'),
    ({'period_ok': None}, 'unknown'),
    ({'reference_ip': IPS[2]}, 'attention'),
    ({'delta_ticks_before': None}, 'unknown'),
    ({'delta_ticks': '0.0'}, 'unknown'),
    ({'delta_ticks': False}, 'unknown'),
    ({'state': 'invalid'}, 'unknown'),
])
def test_tolerance_never_overrides_freshness_liveness_reference_or_parse_failures(change, expected):
    boards, baseline, _ = evidence(-1, 0)
    boards[1]['pps_status'].update(change)
    apply_baseline(boards, baseline)
    assert boards[1]['timing_status']['state'] == expected


def test_equal_pair_with_inconsistent_reader_state_stays_unknown():
    boards, baseline, _ = evidence(-1, -1)
    boards[1]['pps_status'].update(state='unknown', detail=INCONSISTENT)
    apply_baseline(boards, baseline)
    assert boards[1]['timing_status']['state'] == 'unknown'


def test_accepted_offset_moves_the_window_not_the_board_identity():
    boards, baseline, _ = evidence(-2, -2)
    boards[1]['feng_id'] = 9  # an F-engine id change keeps the board's PPS chain position
    apply_baseline(boards, baseline)
    assert boards[1]['timing_status']['state'] == 'ok'
    boards, baseline, _ = evidence(-3, -3)
    baseline['offsets'][IPS[1]] = '0'
    apply_baseline(boards, baseline)
    assert boards[1]['timing_status']['state'] == 'attention'
    assert 'accepted −2 to +2 ticks' in boards[1]['timing_status']['detail']


SIX = ['192.0.2.1', '192.0.2.2', '192.0.2.3', '192.0.2.4', '192.0.2.5', '192.0.2.6']


def six_boards(offsets):
    """Slots A to F, all at 0 ticks against A when accepted; ``offsets`` measured now."""
    boards = []
    for n, (ip, d) in enumerate(zip(SIX, offsets)):
        state, detail = ('attention', f'TT offset {d} ticks versus {SIX[0]}') if d else ('ok', 'PPS advancing')
        boards.append(dict(ip=ip, feng_id=[0, 1, 2, 3, 4, 6][n], pps_status=dict(
            state=state, detail=detail, fresh=True, period_ok=True, ts=100, reference_ip=SIX[0],
            delta_ticks_before=str(d), delta_ticks=str(d))))
    baseline = dict(version=1, accepted_at=50, reference_ip=SIX[0], offsets={ip: '0' for ip in SIX})
    return boards, baseline


def test_six_boards_share_one_two_tick_window_against_the_map_reference():
    boards, baseline = six_boards([0, 1, -1, 0, 1, -2])  # one- and two-tick wobble
    apply_baseline(boards, baseline, reference_ip=SIX[0])
    assert aggregate_health(boards, 'timing_status') == dict(state='ok', ok=6, total=6)
    assert all(b['timing_status']['accepted_offsets'] == ['-2', '-1', '0', '1', '2'] for b in boards)
    boards, baseline = six_boards([0, 0, 0, 3, 0, 0])  # three ticks off: attention
    apply_baseline(boards, baseline, reference_ip=SIX[0])
    assert boards[3]['timing_status']['state'] == 'attention'
    assert boards[3]['timing_status']['detail'] == ('PPS offset outside accepted range: 3 ticks; '
                                                    'accepted −2 to +2 ticks')
    assert [b['timing_status']['state'] for b in boards].count('ok') == 5


def test_a_changed_board_set_needs_a_new_accept():
    boards, baseline = six_boards([0] * 6)
    boards.append(dict(ip='192.0.2.10', feng_id=9, pps_status=dict(
        state='ok', detail='PPS advancing', fresh=True, period_ok=True, ts=100, reference_ip=SIX[0],
        delta_ticks_before='0', delta_ticks='0')))  # J switched on
    apply_baseline(boards, baseline, reference_ip=SIX[0])
    assert {b['timing_status']['state'] for b in boards} == {'unknown'}
    assert baseline['offsets'] == {ip: '0' for ip in SIX}  # never learned


def test_real_large_integer_pair_expiry_and_new_failure():
    boards, baseline, report = evidence(-2, -1)
    apply_baseline(boards, baseline)
    assert boards[1]['timing_status']['state'] == 'ok'
    assert boards[1]['timing_status']['delta_ticks_before'] == '-2'
    assert boards[1]['pps_status']['state'] == 'unknown'
    apply_timing(boards, report, 5501)
    apply_baseline(boards, baseline)
    assert boards[1]['timing_status']['state'] == 'unknown'
    boards[1].update(latest_attempt=102, pps_status=dict(period_ok=None))
    apply_timing(boards, report, 103)
    apply_baseline(boards, baseline)
    assert boards[1]['timing_status']['state'] == 'unknown'


@pytest.mark.parametrize('states,expected', [
    (['ok']*4, 'ok'), (['ok', 'warning', 'ok', 'warning'], 'warning'),
    (['ok', 'warning', 'unknown', 'ok'], 'unknown'),
    (['attention', 'warning', 'unknown', 'ok'], 'attention'), ([], 'unknown'),
])
def test_summary_does_not_count_yellow_as_green_or_hide_failed_reads(states, expected):
    result = aggregate_health([dict(timing_status=dict(state=s)) for s in states], 'timing_status')
    assert result == dict(state=expected, ok=states.count('ok'), total=len(states))
