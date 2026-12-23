"""Offline fixtures only. No injection commands, live DB, or real log scans."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

import pytest

from casm_t2 import inject_evidence as e

STAMP = datetime(2026, 10, 21, 12, tzinfo=timezone.utc)


def row(**kw):
    return dict(dict(id=1, inject_utc=STAMP.isoformat(), stream=2, dm=800,
                     outcome='missed_t1', n_t1_trials=0, fail_reason='lost at T1: no matching trial'), **kw)


def make_ledger(path):
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE injections (id INTEGER PRIMARY KEY, inject_utc TEXT, stream INTEGER, '
                 'dm REAL, outcome TEXT, n_t1_trials INTEGER, fail_reason TEXT)')
    r = row()
    conn.execute('INSERT INTO injections VALUES (?,?,?,?,?,?,?)', tuple(r.values()))
    conn.commit()
    return conn


def saved(conn):
    cur = conn.execute('SELECT * FROM injections WHERE id=1')
    return dict(zip([c[0] for c in cur.description], cur.fetchone()))


@pytest.mark.parametrize('message,code', [
    ('width-vetoed','t2_width_veto'), ('skipped incomplete (3/8 jobs)','t2_incomplete'),
    ('dropped by the storm cap (20001 trials > max)','t2_storm_drop'),
    ('shed 100 of 300 trials','t2_storm_shed'), ('no gulp_stats row','t2_no_gulp'),
    ('could not be identified','t2_gulp_unknown'),
    ('intact but no cluster (unexpected, investigate)','t2_no_cluster'),
    ('future reason','t2_unclassified'),
])
def test_t2_categories_from_saved_reason(message, code):
    assert e.classify(row(outcome='missed_t2', n_t1_trials=3,
                          fail_reason='lost at T2: gulp 4 '+message))[0] == code


def test_t1_overlapping_checks_do_not_double_count_or_claim_causality():
    cap = dict(count=2, exact_gulp=False)
    assert e.classify(row(), cap)[0] == 't1_cap_and_window'
    assert e.classify(row(dm=200), cap)[0] == 't1_cap_nearby'
    assert e.classify(row())[0] == 't1_window_model'
    assert e.classify(row(dm=200))[0] == 't1_unclassified'
    assert e.classify(row(n_t1_trials=None), cap)[0] == 't1_evidence_unavailable'
    assert e.classify(row(outcome='recovered'), cap)[0] is None
    assert e.payload_window(820.67)['low_channel_centre_s'] == pytest.approx(12.093, abs=.002)
    assert e.payload_window(200)['overflow'] is False
    for value in (None, -1, 1001, float('nan')):
        assert e.payload_window(value)['overflow'] is None


def test_log_window_same_stream_utc_bounds_and_bounded_excerpts(tmp_path):
    log = tmp_path/'hella.log'
    cap = 'Only processed 25/64 beams - detected 10000 peaks'
    log.write_text('2 [2026-10-21 04:59:59.000] [info] processed\n'
                   f'1 [2026-10-21 05:00:05.000] [warning] {cap}\n'
                   + ''.join(f'2 [2026-10-21 05:00:0{i}.000] [warning] {cap}\n' for i in range(5))
                   + f'2 [2026-10-21 05:01:31.000] [warning] {cap}\n'
                   + f'2 [2026-10-21 05:00:09.000] [warning] {cap}')  # incomplete line ignored
    ev = e.cap_evidence(STAMP, 2, log)
    assert ev['status']=='covered' and ev['count']==5 and len(ev['matches'])==3
    assert ev['matches'][0]['peaks']==10000 and not ev['exact_gulp']
    assert ev['matches'][0]['utc']=='2026-10-21T12:00:00+00:00'
    bounded = e.cap_evidence(STAMP, 2, log, tail_bytes=100)
    assert bounded['bytes_read']==100 and bounded['status']!='covered'
    assert e.cap_evidence(STAMP, 3, log)['status']=='unavailable'
    assert e.cap_evidence(STAMP, 2, tmp_path/'missing')['status']=='unavailable'


def test_ambiguous_dst_hour_not_attributed(tmp_path):
    log=tmp_path/'dst.log'
    log.write_text('2 [2026-11-01 01:00:05.000] [warning] Only processed 25/64 beams - detected 10000 peaks\n')
    assert e.cap_evidence(datetime(2026,11,1,8,tzinfo=timezone.utc),2,log)['count']==0


def test_additive_migration_one_row_idempotence_and_changed_source(tmp_path, monkeypatch):
    path=tmp_path/'t2.sqlite'
    with closing(make_ledger(path)) as conn:
        before=saved(conn)
        with conn:
            e.ensure_columns(conn)
            e.ensure_columns(conn)
        assert e.enrich(conn,1,log_path=tmp_path/'absent')=='t1_window_model'
        after=saved(conn)
        assert all(after[k]==v for k,v in before.items())
        assert conn.execute('SELECT count(*) FROM injections').fetchone()[0]==1
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()==[('injections',)]
        assert len(after['miss_evidence_json'])<8192
        assert e.saved_reason(after)['code']=='t1_window_model'
        monkeypatch.setattr(e,'read_cap_tail',lambda *a,**k: pytest.fail('Existing evidence must not rescan'))
        assert e.enrich(conn,1)=='t1_window_model'
        conn.execute("UPDATE injections SET outcome='missed_t2', n_t1_trials=2, fail_reason='lost at T2: gulp 4 width-vetoed'")
        conn.commit()
        assert e.saved_reason(saved(conn))['code']=='not_recorded'
        assert e.enrich(conn,1)=='t2_width_veto'
        assert e.saved_reason(saved(conn))['code']=='t2_width_veto'


def test_dry_run_no_schema_or_data_changes_and_no_fd_leak(tmp_path):
    path=tmp_path/'t2.sqlite'
    make_ledger(path).close()
    before=path.read_bytes()
    fds=len(list(Path('/proc/self/fd').iterdir()))
    for _ in range(30):
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as conn:
            conn.execute('PRAGMA query_only=ON')
            assert e.enrich(conn,1,log_path=tmp_path/'missing',write=False)=='t1_window_model'
    assert path.read_bytes()==before
    assert len(list(Path('/proc/self/fd').iterdir()))<=fds+1


def test_corrupt_or_future_evidence_is_not_trusted():
    for raw in ('{bad', '[]', '"text"', '{}', 'x'*8193):
        assert e.saved_reason(row(miss_evidence_json=raw,miss_reason_version=1,
                                  miss_reason_code='t1_cap_nearby'))['code']=='not_recorded'
    code, evidence=e.classify(row())
    r=row(miss_evidence_json=json.dumps(evidence),miss_reason_code=code,miss_reason_version=2)
    assert e.saved_reason(r)['code']=='not_recorded'
