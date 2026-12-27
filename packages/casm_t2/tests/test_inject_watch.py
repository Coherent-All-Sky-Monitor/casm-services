"""Arrival-window reconciliation with temporary files, fake clocks and no I/O services."""
import asyncio
import json
from pathlib import Path

import pytest

from casm_t2 import db, inject_outcome as oc, inject_replay, inject_slack
from casm_t2 import inject_watch as w
from casm_t2.apps import inject_daemon as d

OBS = '2026-07-31-00:00:00'


def append(path, text):
    with path.open('a') as fh:
        fh.write(text)


def trial(beam=200, dm=500, width=4, samp=999999):
    return f'20 {samp} 0 {width} 10 {dm} {beam}\n'


@pytest.fixture
def setup(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("CASM_HELLA_LOG", str(tmp_path / 'missing-evidence-log'))
    conn.execute("INSERT INTO injections (id,inject_utc,stream,beam,dm,amp,sigma_ms,"
                 "file_id,created_utc) VALUES (1,'2026-07-31T00:05:00+00:00',3,200,"
                 "500,5,5,'f','2026-07-31T00:05:00+00:00')")
    conn.commit()
    path, log = tmp_path / 'cands.dat.3', tmp_path / 'hella.log'
    path.write_text(trial())       # A perfect but OLD match must not count.
    log.write_text('')
    clock = [0.0]
    rule = w.MatchRule.from_config(200, 500, 11.775, {})
    watch = w.RecoveryWatch(conn, rule, OBS, path, log, 3, {}, [6], clock=lambda: clock[0])
    return watch, clock, path, log


def add_cluster(conn, cluster_row, **updates):
    db.insert_clusters(conn, [cluster_row(None, beam=200)])
    cid = conn.execute('SELECT max(id) FROM clusters').fetchone()[0]
    values = {'dm': 500, 'width': 4, **updates}
    conn.execute('UPDATE clusters SET '+','.join(f'{k}=?' for k in values)+' WHERE id=?',
                 (*values.values(), cid))
    conn.commit()
    return cid


def outcome(conn):
    return conn.execute('SELECT outcome,gate_t1,gate_t2,n_t1_trials,fail_reason '
                        'FROM injections WHERE id=1').fetchone()


def advance(watch, clock, log, end=180):
    while clock[0] < end:
        clock[0] = min(end, clock[0] + 5)
        append(log, '3 [2026-07-31 00:00:00] [info] processed 8.7 s in read 0.1\n')
        yield


def test_old_file_and_old_cluster_are_not_matches(conn, setup, cluster_row):
    watch, clock, path, log = setup
    cid = add_cluster(conn, cluster_row)
    watch.last_cluster = watch.start_cluster = cid
    watch.poll(conn)
    assert watch.n == 0 and watch.candidate is None


def test_no_miss_before_deadline(conn, setup):
    watch, clock, path, log = setup
    clock[0] = 179
    with pytest.raises(ValueError, match='before its deadline'):
        d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[0] is None


def test_early_cluster_recovery_ignores_guessed_data_time(conn, setup, cluster_row):
    watch, clock, path, log = setup
    clock[0] = 30
    # The fixture event time is 300 s before submission, outside the old window.
    cid = add_cluster(conn, cluster_row)
    watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[:3] == (oc.RECOVERED, 1, 1)
    saved = json.loads(conn.execute('SELECT match_evidence_json FROM injections').fetchone()[0])
    assert saved['t1_seen_s'] == 30 and saved['exact_gulp'] is False
    assert saved['last_cluster'] == cid
    assert len(json.dumps(saved)) < 2048


@pytest.mark.parametrize('changes', [dict(beam=201), dict(dm=600), dict(width=10),
                                      dict(obs_utc_start='2026-07-30-00:00:00')])
def test_wrong_cluster_does_not_match(conn, setup, cluster_row, changes):
    watch, *_ = setup
    cid = add_cluster(conn, cluster_row)
    conn.execute('UPDATE clusters SET '+','.join(f'{k}=?' for k in changes)+' WHERE id=?',
                 (*changes.values(), cid))
    conn.commit()
    watch.poll(conn)
    assert watch.candidate is None


def test_zero_trials_with_live_completed_gulps_is_miss_only_at_deadline(conn, setup):
    watch, clock, path, log = setup
    for _ in advance(watch, clock, log):
        watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[:4] == (oc.MISSED_T1, 0, 0, 0)
    assert 'within 180 s' in outcome(conn)[4]


def test_late_t1_at_179_seconds_counts(conn, setup):
    watch, clock, path, log = setup
    for _ in advance(watch, clock, log, 179):
        watch.poll(conn)
    append(path, trial(width=6))   # 45 ms is within this liberal width band.
    clock[0] = 180
    watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[:4] == (oc.MISSED_T2, 1, 0, 1)
    assert watch.all_veto_width


@pytest.mark.parametrize('failure', ['stalled', 'missing', 'rotated', 'truncated', 'errors_only'])
def test_unavailable_output_is_unconfirmed(conn, setup, failure):
    watch, clock, path, log = setup
    if failure == 'missing':
        path.unlink()
    elif failure == 'rotated':
        path.rename(path.with_suffix('.old'))
        path.write_text(trial())
    elif failure == 'truncated':
        path.write_text('')
    elif failure == 'errors_only':
        append(log, '3 [now] [error] cannot process input\n')
    clock[0] = 180
    watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[:4] == (oc.UNCONFIRMED, None, None, None)
    assert outcome(conn)[4].startswith('unconfirmed:')


def test_outage_then_recovery_does_not_prove_complete_negative_coverage(conn, setup):
    watch, clock, path, log = setup
    clock[0] = 100
    for _ in advance(watch, clock, log):
        watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[0] == oc.UNCONFIRMED


def test_other_stream_liveness_does_not_count(conn, setup):
    watch, clock, path, log = setup
    clock[0] = 180
    append(log, '2 [now] [info] processed 8.7 s in read 0.1\n')
    watch.poll(conn)
    assert watch.absence_note() is not None


def test_short_deadline_still_requires_actual_progress(conn, setup):
    watch, clock, *_ = setup
    watch.wait_s = 17
    clock[0] = 17
    watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[0] == oc.UNCONFIRMED


def test_missing_raw_output_does_not_hide_positive_cluster(conn, setup, cluster_row):
    watch, clock, path, log = setup
    path.unlink()
    add_cluster(conn, cluster_row)
    watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[0] == oc.RECOVERED


def test_incomplete_cluster_scan_cannot_report_miss(conn, setup, cluster_row, monkeypatch):
    watch, clock, path, log = setup
    monkeypatch.setattr(w, 'CLUSTER_ROWS', 1)
    add_cluster(conn, cluster_row, beam=201)
    clock[0] = 180
    watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[0] == oc.UNCONFIRMED


def test_width_is_liberal_and_dm_is_peak_not_envelope():
    rule = w.MatchRule.from_config(200, 500, 18.732, {})
    assert rule.matches(200, 500, 2)  # Recorded narrow-kernel example: ratio 0.168.
    assert rule.matches(200, 509.9, 6)
    assert not rule.matches(200, 511, 4)
    assert not rule.matches(201, 500, 4)
    assert not rule.matches(200, 500, -1)
    assert not rule.matches(200, float('nan'), 4)
    assert not rule.matches(200, 500, 1000000)
    narrow = w.MatchRule.from_config(25, 804, 8.078, {})
    assert not narrow.matches(25, 804, 6)
    assert not rule.matches(200, 600, 4)


@pytest.mark.parametrize('width', [0, 10])
def test_a_detection_far_above_the_estimate_may_have_any_width(width):
    """A bright pulse with a narrow peak is found in a much narrower kernel."""
    rule = w.MatchRule.from_config(200, 500, 18.732, {}, est_snr=20)
    assert not rule.matches(200, 500, width, snr=29.9)
    assert rule.matches(200, 500, width, snr=30)
    assert not rule.matches(201, 500, width, snr=300)
    assert not rule.matches(200, 511, width, snr=300)
    assert not rule.matches(200, 500, -1, snr=300)
    # Without an estimate the width always counts.
    assert not w.MatchRule.from_config(200, 500, 18.732, {}).matches(200, 500, width, snr=300)


@pytest.mark.parametrize('snr, expected', [(97.0, oc.RECOVERED), (22.0, oc.MISSED_T1)])
def test_narrow_cluster_is_a_recovery_only_when_bright(conn, setup, cluster_row, snr, expected):
    watch, clock, path, log = setup
    watch.rule = w.MatchRule.from_config(200, 500, 18.98, {}, est_snr=34.2)
    add_cluster(conn, cluster_row, width=0, snr=snr)
    for _ in advance(watch, clock, log):
        watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[0] == expected


def test_bright_narrow_raw_trial_counts_for_t1(conn, setup):
    watch, clock, path, log = setup
    watch.rule = w.MatchRule.from_config(200, 500, 18.98, {}, est_snr=10)
    append(path, trial(width=0))
    watch.poll(conn)
    assert (watch.n, watch.best_snr) == (1, 20)


NEWER = '2026-07-31-00:04:30'


def test_cluster_of_an_observation_that_just_began_counts(conn, setup, cluster_row):
    """The clusters still name the old observation when the injection goes out."""
    watch, *_ = setup
    add_cluster(conn, cluster_row, obs_utc_start=NEWER)
    watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[0] == oc.RECOVERED


def test_no_match_across_a_new_observation_is_unconfirmed(conn, setup, cluster_row):
    """The watch reads the candidate file of the old observation, so it cannot say missed."""
    watch, clock, path, log = setup
    add_cluster(conn, cluster_row, beam=7, obs_utc_start=NEWER)
    for _ in advance(watch, clock, log):
        watch.poll(conn)
    d.reconcile(conn, 1, {}, watch=watch)
    assert outcome(conn)[0] == oc.UNCONFIRMED
    assert 'new observation' in outcome(conn)[4]


def test_append_reader_partial_lines_and_preexisting_partial(tmp_path):
    path = tmp_path / 'raw'
    path.write_text('old partial')
    reader = w.AppendReader(path)
    append(path, ' completes\nnew pa')
    assert reader.poll() == []
    append(path, 'rtial\n')
    assert reader.poll() == [b'new partial']
    assert reader.poll() == []


def test_append_budget_never_silently_discards_unread_output(tmp_path, monkeypatch):
    path = tmp_path / 'raw'
    path.write_text('')
    reader = w.AppendReader(path)
    monkeypatch.setattr(w, 'READ_BYTES', 4)
    monkeypatch.setattr(w, 'SHOT_BYTES', 8)
    append(path, 'a\nb\nc\nd\ne\n')
    assert reader.poll() == [b'a', b'b'] and not reader.caught_up
    assert reader.poll() == [b'c', b'd'] and not reader.caught_up
    assert reader.poll() == [] and reader.error


def test_repeated_polls_close_file_descriptors(conn, setup):
    watch, *_ = setup
    before = len(list(Path('/proc/self/fd').iterdir()))
    for _ in range(1000):
        watch.poll(conn)
    assert len(list(Path('/proc/self/fd').iterdir())) == before


def test_poll_loop_updates_t1_early_then_recovers(conn, setup, cluster_row):
    watch, clock, path, log = setup
    async def sleep(seconds):
        clock[0] += seconds
        append(log, '3 [now] [info] processed 8.7 s in read 0.1\n')
        if clock[0] == 25:
            append(path, trial())
        if clock[0] == 30:
            assert outcome(conn)[0] is None
            assert outcome(conn)[1] == 1
            add_cluster(conn, cluster_row)
    asyncio.run(d.wait_for_recovery(conn, 1, {}, watch, sleep=sleep))
    assert clock[0] == 30
    assert outcome(conn)[0] == oc.RECOVERED


def test_poll_loop_honors_configured_deadline(conn, setup):
    watch, clock, path, log = setup
    watch.wait_s = 17
    async def sleep(seconds):
        clock[0] += seconds
        append(log, '3 [now] [info] processed 8.7 s in read 0.1\n')
    asyncio.run(d.wait_for_recovery(conn, 1, {}, watch, sleep=sleep))
    assert clock[0] == 17
    assert outcome(conn)[0] == oc.MISSED_T1


def test_unconfirmed_slack_is_neutral_and_keeps_dump():
    row = dict(outcome=oc.UNCONFIRMED, fail_reason='unconfirmed: T1 output stalled', dm=500)
    assert inject_slack.outcome_text(row) == row['fail_reason']
    assert inject_slack.outcome_color(row) == inject_slack.COLOR_NEUTRAL
    assert inject_replay.keep_for_miss({}, oc.UNCONFIRMED)
    summary = inject_slack.summary_text([row], '2026-07-31')
    assert '1 unconfirmed' in summary and 'per DM:' not in summary


def test_daily_report_excludes_early_t1_and_unconfirmed(conn, setup):
    from datetime import datetime, timezone
    from casm_t2.apps.inject_report import report
    conn.execute('UPDATE injections SET inject_utc=?,gate_t1=1',
                 (datetime.now(timezone.utc).isoformat(),))
    assert 'reconciled: 0' in report(conn, 1)
    conn.execute("UPDATE injections SET outcome='unconfirmed',gate_t2=0")
    assert 'reconciled: 0' in report(conn, 1)
    conn.execute("UPDATE injections SET outcome='missed_t2'")
    assert 'reconciled: 1' in report(conn, 1)


def test_migration_adds_only_nullable_evidence_and_is_repeatable(conn):
    db._migrate(conn)
    db._migrate(conn)
    assert conn.execute('SELECT match_evidence_json FROM injections').fetchall() == []


@pytest.mark.parametrize('runtime', [30, 180, 250])
def test_wait_does_not_shift_hourly_cadence(runtime):
    assert runtime + d.cadence_delay(3600, 0, clock=lambda: runtime) == 3600


def test_live_scheduler_uses_watch_during_plot_work(conn, tmp_path, cluster_row, monkeypatch):
    """Drive one fully mocked shot. No FIFO, dump, render, Slack or live DB."""
    add_cluster(conn, cluster_row)
    raw = d.cands_path(OBS, 3, tmp_path)
    raw.write_text('')
    log = tmp_path / 'hella.log'
    log.write_text('')
    dada = tmp_path / 'test.dada'
    dada.write_bytes(b'test')
    monkeypatch.setattr(d.db, 'connect', lambda _: conn)
    monkeypatch.setattr(d, 'make_injection_files', lambda *args: (dada, 20))
    monkeypatch.setattr(d, 'current_sub_incoh', lambda: 1)
    monkeypatch.setattr(d, 'do_replay', lambda *args: None)
    monkeypatch.setattr(d.inject_plot, 'render', lambda *args: None)
    seen = []
    async def fake_thread(fn, *args):
        if getattr(fn, '__self__', None) == Path('/tmp/beaminj.fifo.3'):
            # This is new output after the watch's checkpoint, not data time.
            append(raw, trial())
            add_cluster(conn, cluster_row)
            seen.append('fifo')
            return len(args[0])
        if fn is d.inject_plot.render:
            await asyncio.sleep(0)  # Let the concurrent watcher run first.
            assert conn.execute('SELECT outcome FROM injections').fetchone()[0] == oc.RECOVERED
            seen.append('plot')
            return
        return fn(*args)
    monkeypatch.setattr(d.asyncio, 'to_thread', fake_thread)
    cfg = dict(db='unused', injection=dict(
        scratch_dir=str(tmp_path), plot_dir=str(tmp_path / 'plots'),
        hella_cands_dir=str(tmp_path), hella_log=str(log),
        amp_range=[5, 5], slack=dict(enabled=False), replay=dict(post='never')))
    asyncio.run(d.run(cfg, once=True, force=dict(beam=200, dm=500, fwhm_ms=11.775)))
    assert seen == ['fifo', 'plot']
    saved = json.loads(conn.execute('SELECT match_evidence_json FROM injections').fetchone()[0])
    assert saved['start_cluster'] == 1 and saved['last_cluster'] == 2
    assert saved['t1_trials'] == 1
