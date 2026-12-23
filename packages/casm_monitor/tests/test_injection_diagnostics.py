from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from casm_monitor.web.injection_diagnostics import build_diagnostics, bin_index, interval, FWHM
from casm_monitor.web.injection_overview import build_router
from test_injection_overview import ledger

NOW = datetime(2026, 10, 14, 3, tzinfo=timezone.utc)


def test_saved_miss_categories_only_no_request_time_log_analysis(tmp_path, monkeypatch):
    import json
    import sqlite3
    from contextlib import closing
    from casm_t2 import inject_evidence as evidence
    settings=ledger(tmp_path,[dict(outcome='missed_t1',dm=800,n_t1_trials=0),
                              dict(outcome='missed_t2',n_t1_trials=3,fail_reason='lost at T2: gulp 1 width-vetoed'),
                              dict(outcome='missed_t1',dm=200,n_t1_trials=0)])
    with closing(sqlite3.connect(settings.t2_db)) as conn:
        conn.row_factory=sqlite3.Row
        conn.execute('ALTER TABLE injections ADD COLUMN stream INTEGER')
        evidence.ensure_columns(conn)
        for row in conn.execute('SELECT * FROM injections LIMIT 2').fetchall():
            code, ev=evidence.classify(dict(row))
            conn.execute('UPDATE injections SET miss_reason_code=?,miss_evidence_json=?,miss_reason_version=1 WHERE id=?',
                         (code,json.dumps(ev),row['id']))
        conn.commit()
    before=settings.t2_db.read_bytes()
    monkeypatch.setattr(evidence,'read_cap_tail',lambda *a,**k:pytest.fail('Web must not read logs'))
    monkeypatch.setattr(evidence,'classify',lambda *a,**k:pytest.fail('Web must not classify injections'))
    d=build_diagnostics(settings,start_date='2026-09-13',end_date='2026-09-13',now=NOW)
    assert d['miss_reasons']['t1']['total']==2 and d['miss_reasons']['t1']['recorded']==1
    assert d['miss_reasons']['t2']['recorded']==1
    for stage in ('t1','t2'):
        group=d['miss_reasons'][stage]
        assert sum(r['count'] for r in group['categories'])==d['counts']['missed_'+stage]
    assert settings.t2_db.read_bytes()==before


def test_snr_bins_start_at_injection_floor_and_preserve_old_faint_values():
    from casm_monitor.web.injection_diagnostics import edges_for
    for values, prefix in (([8.94,9.40,12,36.7],[8,10,15]), ([6.9,8,15],[0,8,10]), ([],[8,10,15])):
        edges=edges_for([{'inject_snr':v} for v in values],'inject_snr')
        assert edges[:3]==prefix
        assert all(a<b for a,b in zip(edges,edges[1:]))
        assert all(bin_index(v,edges) is not None for v in values)


def test_unconfirmed_is_retained_but_excluded_from_misses_and_recovery(tmp_path):
    settings = ledger(tmp_path, [dict(outcome='unconfirmed', n_t1_trials=None,
        fail_reason='unconfirmed: historical T1 matches were in another beam'),
        dict(outcome='recovered')])
    data = build_diagnostics(settings, start_date='2026-09-13', end_date='2026-09-13', now=NOW)
    assert data['counts']['unconfirmed'] == 1 and data['counts']['completed_fired'] == 1
    assert data['counts']['fraction'] == 1
    trial = next(r for r in data['trials'] if r['outcome'] == 'unconfirmed')
    assert not trial['eligible'] and trial['miss_reason'] is None
    for stage in ('t1', 't2'):
        assert data['miss_reasons'][stage]['total'] == 0
        assert data['miss_reasons'][stage]['categories']  # Keep the empty graph.
        assert all(c['count'] == 0 for c in data['miss_reasons'][stage]['categories'])


@pytest.mark.parametrize('hours', [24, 48, 168, 720])
def test_t1_display_has_three_exclusive_groups_and_preserves_saved_evidence(tmp_path, monkeypatch, hours):
    import json
    import sqlite3
    from contextlib import closing
    from casm_t2 import inject_evidence as evidence

    # Combined, cap-only, window-only, unavailable, unknown, legacy, stale.
    rows = [dict(outcome='missed_t1', dm=dm, n_t1_trials=trials)
            for dm, trials in ((800, 0), (200, 0), (800, 0), (200, None),
                               (200, 0), (200, 0), (800, 0))]
    rows += [dict(outcome='missed_t2', n_t1_trials=3, fail_reason='gulp 1 width-vetoed'),
             dict(outcome='missed_t2'), dict(outcome='recovered')]
    for row in rows:
        row['inject_utc'] = (NOW-timedelta(hours=1)).isoformat()
    settings = ledger(tmp_path, rows)
    originals = {}
    with closing(sqlite3.connect(settings.t2_db)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('ALTER TABLE injections ADD COLUMN stream INTEGER')
        evidence.ensure_columns(conn)
        for row in conn.execute('SELECT * FROM injections').fetchall():
            if row['id'] in (5, 8, 9):
                continue
            cap = dict(status='ok', count=1, matches=[], exact_gulp=False) if row['id'] < 2 else None
            code, ev = evidence.classify(dict(row), cap=cap)
            originals[row['id']] = (code, ev)
            conn.execute('UPDATE injections SET miss_reason_code=?,miss_evidence_json=?,miss_reason_version=1 WHERE id=?',
                         (code, json.dumps(ev), row['id']))
        conn.execute('UPDATE injections SET dm=300 WHERE id=6')  # Saved source is now stale.
        conn.commit()
    before = settings.t2_db.read_bytes()
    monkeypatch.setattr(evidence, 'read_cap_tail', lambda *a, **k: pytest.fail('Web must not read logs'))
    monkeypatch.setattr(evidence, 'classify', lambda *a, **k: pytest.fail('Web must not classify injections'))
    data = build_diagnostics(settings, hours=hours, now=NOW)
    t1, t2 = (data['miss_reasons'][stage] for stage in ('t1', 't2'))
    assert [(r['code'], r['label'], r['count']) for r in t1['categories']] == [
        ('t1_cap_nearby', 'Candidate-cap warning', 2),
        ('t1_window_model', 'Pulse exceeds one gulp', 1),
        ('t1_unclassified', 'Unclassified', 4)]
    assert t1['recorded'] == 5 and t1['total'] == 7
    assert t2['recorded'] == 1 and t2['total'] == 2
    assert [r['code'] for r in t2['categories']] == [
        c for c in evidence.REASONS if c.startswith('t2_') or c == 'not_recorded']
    trials = {r['id']: r for r in data['trials']}
    assert [trials[i]['miss_reason']['code'] for i in range(7)] == [
        't1_cap_nearby', 't1_cap_nearby', 't1_window_model', *['t1_unclassified']*4]
    for i in range(5):
        reason = trials[i]['miss_reason']
        code, ev = originals[i]
        assert reason['saved_code'] == trials[i]['miss_reason_code'] == code
        assert reason['evidence'] == ev and reason['detail'] == evidence.REASONS[code][1]
    assert originals[0][0] == 't1_cap_and_window'
    assert trials[0]['miss_reason']['evidence']['cap']['count'] == 1
    assert trials[0]['miss_reason']['evidence']['payload_window']['overflow']
    for i in (5, 6):
        assert trials[i]['miss_reason']['saved_code'] == 'not_recorded'
        assert trials[i]['miss_reason']['evidence'] is None
    assert trials[7]['miss_reason']['code'] == 't2_width_veto'
    assert trials[8]['miss_reason']['code'] == 'not_recorded'
    for stage in ('t1', 't2'):
        group = data['miss_reasons'][stage]
        for category in group['categories']:
            # The browser uses this exact stage/code pair for bar selection.
            assert category['count'] == sum(r['outcome'] == 'missed_'+stage and
                r['miss_reason']['code'] == category['code'] for r in data['trials'])
        assert sum(c['count'] for c in group['categories']) == data['counts']['missed_'+stage]
    assert data['counts']['completed_fired'] == 10 and data['counts']['fraction'] == .1
    assert settings.t2_db.read_bytes() == before


def test_counts_bins_maps_and_snr_misses_are_consistent_read_only(tmp_path):
    rows = [dict(outcome=o, dm=200, sigma_ms=2, inject_snr=15, rec_snr=18 if o=='recovered' else None,
                 inject_utc='2026-10-13T12:00:00+00:00')
            for o in ('recovered', 'recovered', 'missed_t1', 'missed_t2', 'fire_failed', None, 'legacy')]
    settings = ledger(tmp_path, rows)
    before = settings.t2_db.read_bytes()
    d = build_diagnostics(settings, now=NOW)
    c = d['counts']
    assert c['completed_fired'] == 4 and c['recovered'] == 2 and c['fraction'] == .5
    assert c['fire_failed'] == c['pending'] == c['unknown'] == 1
    assert d['window']['end_date'] == '2026-10-13' and len(d['daily']) == 30
    assert d['daily'][-1]['ongoing']
    assert d['daily'][-2]['fraction'] is None
    for curve in d['curves'].values():
        assert sum(b['completed_fired'] for b in curve['bins']) == 4
        assert sum(b['recovered'] for b in curve['bins']) == 2
    assert sum(c['completed_fired'] for row in d['map']['cells'] for c in row) == 4
    assert d['trials'][0]['injected_fwhm_ms'] == pytest.approx(2*FWHM)
    assert d['trials'][0]['target_snr'] is None  # legacy schema, not invented from injected S/N
    assert all(t['rec_snr'] is None for t in d['trials'] if t['outcome']=='missed_t1')
    assert settings.t2_db.read_bytes() == before


def test_local_calendar_and_dst_days_use_actual_midnight_boundaries(tmp_path):
    settings=ledger(tmp_path,[dict(outcome='recovered', inject_utc='2026-11-02T07:30:00+00:00')])
    now=datetime(2026,11,3,tzinfo=timezone.utc)
    fall=build_diagnostics(settings,start_date='2026-11-01',end_date='2026-11-01',now=now)
    assert fall['window']['start_utc']=='2026-11-01T07:00:00+00:00'
    assert fall['window']['end_utc']=='2026-11-02T08:00:00+00:00'
    assert fall['counts']['recovered']==1 and fall['daily'][0]['date']=='2026-11-01'
    utc=build_diagnostics(settings,start_date='2026-11-01',end_date='2026-11-01',time_tz='UTC',now=now)
    assert utc['counts']['recovered']==0
    spring=build_diagnostics(settings,start_date='2026-03-08',end_date='2026-03-08',now=now)
    start=datetime.fromisoformat(spring['window']['start_utc'])
    end=datetime.fromisoformat(spring['window']['end_utc'])
    assert (end-start).total_seconds()==23*3600


def test_half_open_dates_and_full_band_bin_edges_include_maxima(tmp_path):
    settings=ledger(tmp_path,[dict(outcome='recovered',dm=2500,sigma_ms=128,inject_snr=140,inject_utc=t)
        for t in ('2026-10-13T07:00:00+00:00','2026-10-14T07:00:00+00:00')])
    d=build_diagnostics(settings,start_date='2026-10-13',end_date='2026-10-13',now=datetime(2026,10,15,tzinfo=timezone.utc))
    assert d['counts']['completed_fired']==1
    for curve in d['curves'].values():
        assert curve['omitted']==0 and sum(b['recovered'] for b in curve['bins'])==1
    assert bin_index(20,[0,10,20])==1 and bin_index(10,[0,10,20])==1
    assert bin_index(None,[0,10,20]) is None and bin_index(21,[0,10,20]) is None


def test_wilson_extremes_missing_coordinates_and_no_trials(tmp_path):
    assert interval(0,0)['fraction'] is None
    assert interval(0,24)['high']>0 and interval(24,24)['low']<1
    assert interval(12,24)['low']==pytest.approx(1-interval(12,24)['high'])
    settings=ledger(tmp_path,[dict(outcome='missed_t1',dm=None,inject_snr=None,sigma_ms=None,inject_utc='2026-10-13T12:00:00+00:00')])
    d=build_diagnostics(settings,now=NOW)
    assert d['counts']['completed_fired']==1
    assert d['curves']['dm']['omitted']==1 and d['map']['omitted']==1


def test_bounded_rows_unavailable_database_and_bad_requests(tmp_path,monkeypatch):
    from casm_monitor.web import injection_diagnostics as diagnostics
    settings=ledger(tmp_path,[dict(outcome='recovered',inject_utc='2026-10-13T12:00:00+00:00')]*3)
    monkeypatch.setattr(diagnostics,'MAX_ROWS',2)
    d=build_diagnostics(settings,now=NOW)
    assert d['status']=='partial' and not d['counts_complete'] and len(d['trials'])==2
    for args in [dict(days=4),dict(time_tz='wrong'),dict(start_date='bad'),dict(start_date='2025-01-01'),dict(end_date='2099-01-01')]:
        with pytest.raises(HTTPException):build_diagnostics(settings,now=NOW,**args)
    settings=replace(settings,t2_db=tmp_path/'missing.sqlite')
    assert build_diagnostics(settings,now=NOW)['status']=='unavailable'
    assert not settings.t2_db.exists()


def test_http_route_is_read_only_and_gzip_decodable(tmp_path):
    settings=ledger(tmp_path,[dict(outcome='recovered')])
    app=FastAPI();app.include_router(build_router(settings))
    with TestClient(app) as client:
        r=client.get('/api/observation/injections/diagnostics?start_date=2026-09-13&end_date=2026-09-13&time_tz=UTC')
        assert r.status_code==200 and r.json()['counts']['recovered']==1
        assert r.headers['content-encoding']=='gzip'
        assert client.post('/api/observation/injections/diagnostics').status_code==405


@pytest.mark.parametrize('now', [datetime(2026, 11, 2, 12, tzinfo=timezone.utc),
                                 datetime(2026, 3, 9, 12, tzinfo=timezone.utc)])
def test_rolling_window_is_24_hours_across_dst_and_advances(tmp_path, now):
    lo = now-timedelta(hours=24)
    settings = ledger(tmp_path, [dict(outcome='recovered', dm=300, sigma_ms=4, inject_snr=16,
                                    inject_utc=stamp.isoformat())
                                for stamp in (lo-timedelta(seconds=1), lo, now-timedelta(seconds=1), now)])
    data = build_diagnostics(settings, hours=24, now=now)
    assert data['window']['hours'] == 24
    assert datetime.fromisoformat(data['window']['end_utc'])-datetime.fromisoformat(data['window']['start_utc']) == timedelta(hours=24)
    assert data['counts']['recovered'] == 2
    assert {t['inject_snr'] for t in data['trials']} == {16}  # Never censor the old S/N band.
    moved = build_diagnostics(settings, hours=24, now=now+timedelta(seconds=2))
    assert {t['inject_utc'] for t in moved['trials']} == {(now-timedelta(seconds=1)).isoformat(), now.isoformat()}
    for args in (dict(hours=23), dict(hours=24, start_date='2026-10-20')):
        with pytest.raises(HTTPException):
            build_diagnostics(settings, now=now, **args)


def test_width_predictions_and_recovered_width_are_separate_and_bounded(tmp_path):
    from casm_monitor.web.injection_width import expected_width, kernel_fwhm_ms
    settings = ledger(tmp_path, [dict(outcome='recovered', dm=300, sigma_ms=4, rec_width=3,
                                    inject_utc='2026-10-21T01:00:00+00:00'),
                               dict(outcome='missed_t1', dm=2000, sigma_ms=4,
                                    inject_utc='2026-10-21T02:00:00+00:00')])
    data = build_diagnostics(settings, hours=24, now=datetime(2026,10,21,12,tzinfo=timezone.utc))
    missed, recovered = data['trials']
    assert recovered['expected_width_ms'] == expected_width(300,4)['expected_width_ms']
    assert recovered['recovered_width_ms'] == kernel_fwhm_ms(3)
    assert missed['expected_width_ms'] is None and missed['recovered_width_ms'] is None
    assert data['width_model']['omitted'] == 1


def test_width_reference_grid_matches_recorded_live_dm_indices():
    from casm_monitor.web.injection_width import dm_grid, expected_width, MODEL
    grid = dm_grid()
    for index, value in ((207,108.134), (298,157.049), (785,456.977), (1096,709.540)):
        assert grid[index] == pytest.approx(value, abs=.00051)
    assert all(a < b for a,b in zip(grid, grid[1:]))
    assert grid[-2] < 1000 <= grid[-1]
    for dm, sigma in ((0, .1), (300, 2), (900, 10), (1000, 100)):
        prediction = expected_width(dm, sigma)
        assert prediction['expected_width_ms'] in MODEL['kernel_fwhm_ms']
        assert abs(prediction['dm_mismatch']) < 1
    for dm, sigma in ((-1,4), (1001,4), (300,0), (300,float('nan')), (300,101)):
        assert expected_width(dm,sigma) is None
    assert expected_width(300, 10)['expected_width_ms'] > expected_width(300, .5)['expected_width_ms']
    assert expected_width.cache_info().maxsize == 1024


@pytest.mark.parametrize('hours', [24,48,168,720])
def test_rolling_presets_have_exact_duration(tmp_path, hours):
    settings=ledger(tmp_path, [])
    data=build_diagnostics(settings,hours=hours,now=NOW)
    assert data['window']['hours']==hours
    assert datetime.fromisoformat(data['window']['end_utc'])-datetime.fromisoformat(data['window']['start_utc'])==timedelta(hours=hours)
