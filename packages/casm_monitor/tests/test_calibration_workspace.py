import dataclasses
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

pytest.importorskip("bf_weights_generator")
pytest.importorskip("casm_io")

from casm_monitor.config import Settings
from casm_monitor.store import Store
from casm_monitor.jobs.calibration_workspace import notebook_executed
from casm_monitor.web import calibration_workspace as workspace


@pytest.fixture
def setup(tmp_path, monkeypatch):
    layout = tmp_path / 'layout.csv'
    layout.write_text('antenna,x,y,z,functional,include_in_beamforming\n9,0,0,0,1,1\n10,0,10,0,1,0\n11,0,20,0,0,0\n')
    settings = workspace.workspace_settings(Settings(store_root=tmp_path / 'production', observation_cache_root=tmp_path / 'preview', snap_layout_csv=layout))
    store = Store(settings.db_path, store_root=settings.store_root)
    monkeypatch.setattr(workspace, 'deployed_product', lambda settings: {})
    def validate(body, selected):
        assert workspace.layout_info(selected.layout_csv)['antennas'] == [9, 10]
        return dict(source='sun', tag=body['tag'], source_window=body['source_window'], static_window=body.get('static_window'),
                    antennas=body['antennas'], ref_ant=9, prev_cal_path=None)
    monkeypatch.setattr(workspace, 'validate', validate)
    # Coverage algorithms and rejection paths are exercised separately below.
    monkeypatch.setattr(workspace, 'require_coverage', lambda *args: {'available': True, 'windows': []})
    from casm_monitor.web import calibration_diagnostics
    monkeypatch.setattr(calibration_diagnostics, 'diagnostic_coverage', lambda *args, **kwargs: {'available': True, 'windows': []})
    app = FastAPI()
    app.include_router(workspace.build_router(settings, store))
    day = (datetime.now(timezone.utc) - timedelta(days=2)).strftime('%Y-%m-%d')
    body = dict(tag='test_revision', source='sun', reviewed=True, antennas=[9, 10], ref_ant=9,
                source_window=[day + ' 19:00:00', day + ' 20:00:00'])
    with TestClient(app) as client:
        yield settings, store, client, body
    store.close()


def test_create_is_durable_isolated_and_immutable(setup):
    settings, store, client, body = setup
    original = settings.layout_csv.read_bytes()
    response = client.post('/api/calibration/builds', json=body)
    assert response.status_code == 200, response.text
    job = store.get_job(response.json()['job_id'])
    assert job['kind'] == 'calibration_workspace' and job['state'] == 'queued'
    assert job['params']['request_sha256']
    assert settings.layout_csv.read_bytes() == original
    assert client.post('/api/calibration/builds', json=body).status_code == 409
    detail = client.get('/api/calibration/builds/test_revision').json()
    assert detail['request']['params']['antennas'] == [9, 10]
    assert not detail['summary']
    assert client.post('/api/calibration/builds/test_revision/actions', json={'action': 'grid', 'replace_custom_cells': True}).status_code == 400
    assert client.post(f'/api/calibration/jobs/{job["id"]}/cancel', json={}).status_code == 200
    assert store.get_job(job['id'])['state'] == 'cancelled'


def test_job_lists_leave_out_results(setup):
    """An export's result lists every written file; the page never reads it here."""
    settings, store, client, body = setup
    job = client.post('/api/calibration/builds', json=body).json()['job_id']
    store.execute('UPDATE jobs SET result=? WHERE id=?', (json.dumps({'files': ['x' * 1000]}), job))
    for url in ('/api/calibration', '/api/calibration/builds/test_revision'):
        listed = client.get(url).json()['jobs']
        assert [j['id'] for j in listed] == [job]
        assert listed[0]['state'] == 'queued' and listed[0]['params']['tag'] == 'test_revision'
        assert 'result' not in listed[0]
    assert store.get_job(job)['result']['files']


def test_four_hour_windows_are_accepted(setup):
    _, _, client, body = setup
    day = body['source_window'][0][:10]
    body.update(source_window=[day + ' 15:00:00', day + ' 19:00:00'],
                static_window=[day + ' 03:00:00', day + ' 07:00:00'])
    response = client.post('/api/calibration/builds', json=body)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize('key', ['source_window', 'static_window'])
def test_windows_over_four_hours_are_rejected(setup, key):
    _, _, client, body = setup
    day = body['source_window'][0][:10]
    body[key] = [day + ' 03:00:00', day + ' 07:00:01']
    response = client.post('/api/calibration/builds', json=body)
    assert response.status_code == 400
    assert 'limited to four hours' in response.json()['detail']


@pytest.mark.parametrize('explicit', [False, True])
def test_four_hour_phase_and_worker_revalidation(setup, explicit):
    _, _, _, body = setup
    day = body['source_window'][0][:10]
    body['source_window'] = [day + ' 15:00:00', day + ' 19:00:00']
    record = {'params': body}
    request = {'action': 'phase'}
    if explicit:
        request['window'] = body['source_window']
    selected = workspace.action_params(request, record)
    assert selected['window'] == body['source_window']
    assert workspace.action_params(selected, record) == selected
    with pytest.raises(ValueError, match='four hours'):
        workspace.action_params({**request, 'window': [day + ' 15:00:00', day + ' 19:00:01']}, record)


def test_history_inherits_solve_duration_and_worker_revalidation(setup):
    _, _, _, body = setup
    day = body['source_window'][0][:10]
    body['source_window'] = [day + ' 15:00:00', day + ' 19:00:00']
    record = {'params': body}
    selected = workspace.action_params({'action': 'history'}, record)
    assert selected['minutes'] == 240
    assert workspace.action_params(selected, record) == selected
    for minutes in (241, 0, float('nan')):
        with pytest.raises(ValueError, match='four hours'):
            workspace.action_params({'action': 'history', 'minutes': minutes}, record)


def test_phase_worker_reads_full_source_and_static_windows(setup, monkeypatch, tmp_path):
    import numpy as np
    import bf_weights_generator
    from types import SimpleNamespace
    from casm_monitor.jobs import calibration_workspace as worker
    from casm_vis_analysis import calibration_checks

    settings, _, _, body = setup
    day = body['source_window'][0][:10]
    body.update(source_window=[day + ' 15:00:00', day + ' 19:00:00'],
                static_window=[day + ' 03:00:00', day + ' 07:00:00'])
    record = {'params': body}
    selection = workspace.action_params({'action': 'phase'}, record)
    calls = []

    def read_selected(data_dir, layout, antennas, window):
        calls.append(window)
        return {'freq_mhz': np.array([500., 400.]), 'vis': np.ones((3, 2, 1))}, None, {}

    monkeypatch.setattr(worker, 'read_json', lambda path: {'paths': {'cal_h5': 'test.h5'}})
    monkeypatch.setattr(bf_weights_generator, 'load_calibration_weights', lambda path:
                        SimpleNamespace(flags=np.zeros(2, dtype=bool), frequencies_hz=np.array([500e6, 400e6])))
    monkeypatch.setattr(calibration_checks, 'read_selected', read_selected)
    monkeypatch.setattr(calibration_checks, 'render_phase', lambda *args: {})
    result = worker.diagnose(settings, tmp_path, tmp_path, record, 'phase', selection)
    assert calls == [body['source_window'], body['static_window']]
    assert result['static_used']


def test_membership_and_review_gate(setup):
    settings, _, client, body = setup
    for change in ({'reviewed': False}, {'antennas': [9, 11]}, {'antennas': [9, 9]}, {'antennas': [True, 10]}):
        assert client.post('/api/calibration/builds', json={**body, **change}).status_code == 400
    with pytest.raises(HTTPException):
        workspace.review_gate(settings, body['tag'])


def test_antenna_trial_preserves_parent_and_frozen_layout(setup):
    settings, store, client, body = setup
    result = client.post('/api/calibration/builds', json=body)
    assert result.status_code == 200
    parent_root = workspace.build_dir(settings, body['tag'])
    original = (parent_root / 'request.json').read_bytes()
    assert client.post(f'/api/calibration/jobs/{result.json()["job_id"]}/cancel', json={}).status_code == 200
    # The trial must not read changed live layout coordinates.
    settings.layout_csv.write_text(settings.layout_csv.read_text().replace('10,0,10,0', '10,0,999,0'))
    trial = client.post('/api/calibration/builds/test_revision/trial', json={
        'tag': 'child_revision', 'antennas': [9,10], 'ref_ant': 9, 'reviewed': True})
    assert trial.status_code == 200, trial.text
    child = client.get('/api/calibration/builds/child_revision').json()
    assert child['request']['parent_tag'] == 'test_revision'
    assert '999' not in (workspace.build_dir(settings,'child_revision')/'layout_snapshot.csv').read_text()
    assert (parent_root/'request.json').read_bytes() == original
    assert child['review'] == {}


def test_subtraction_versions_keep_frozen_recipe_and_night_for_noise(setup):
    settings, store, client, body = setup
    day = body['source_window'][0][:10]
    body['static_window'] = [day+' 03:00:00', day+' 03:30:00']
    created = client.post('/api/calibration/builds', json=body).json()
    root = workspace.build_dir(settings, body['tag'])
    original = (root/'request.json').read_bytes()
    store.cancel_job(created['job_id'])
    response = client.post('/api/calibration/builds/test_revision/subtraction', json={'static':False,'reviewed':True})
    assert response.status_code == 200, response.text
    other = response.json()
    child = client.get(f'/api/calibration/builds/{other["tag"]}').json()
    assert child['request']['params']['static_window'] is None
    assert child['request']['night_window'] == body['static_window']
    assert child['request']['comparison_root_tag'] == 'test_revision'
    assert child['request']['selected_layout_sha256'] == json.loads(original)['selected_layout_sha256']
    assert (root/'request.json').read_bytes() == original
    versions = client.get(f'/api/calibration/builds/{other["tag"]}/subtraction').json()
    assert versions['selected'] == 'regular' and set(versions['versions']) == {'regular','static'}
    assert versions['versions']['regular']['pending']
    count = len(list(settings.cal_builds_root.iterdir()))
    assert client.post('/api/calibration/builds/test_revision/subtraction', json={'static':False,'reviewed':True}).status_code == 409
    assert len(list(settings.cal_builds_root.iterdir())) == count
    store.cancel_job(other['job_id'])
    retry = client.post('/api/calibration/builds/test_revision/subtraction', json={'static':False,'reviewed':True})
    assert retry.status_code == 200 and retry.json()['tag'] == other['tag']


def test_no_subtraction_initial_solve_can_keep_a_reviewed_night_window(setup):
    settings, _, client, body = setup
    day = body['source_window'][0][:10]
    body.update(static_window=None, night_window=[day+' 03:00:00',day+' 03:30:00'], use_night_window=True)
    assert client.post('/api/calibration/builds',json=body).status_code == 200
    record = workspace.request_record(settings,body['tag'])
    assert record['night_window'] == body['night_window']
    assert record['params']['static_window'] is None
    assert client.get('/api/calibration/builds/test_revision/subtraction').json()['can_prepare']


def test_inspection_cannot_mix_subtraction_with_another_solve():
    day = (datetime.now(timezone.utc) - timedelta(days=2)).strftime('%Y-%m-%d')
    record={'params':{'source_window':[day + ' 19:00:00', day + ' 20:00:00'],
                      'static_window':None}}
    assert not workspace.action_params({'action':'inspect'},record)['static']
    with pytest.raises(ValueError,match='comparison solve'):
        workspace.action_params({'action':'inspect','static':True},record)


def test_regular_inspection_reads_night_for_noise_without_subtracting(setup, monkeypatch, tmp_path):
    import numpy as np
    import bf_weights_generator
    from casm_monitor.jobs import calibration_workspace as worker
    from casm_monitor.web import science
    from casm_vis_analysis import calibration_checks, calibration_inspection
    settings, _, _, body = setup
    day=body['source_window'][0][:10]
    night=[day+' 03:00:00',day+' 03:30:00']
    record={'params':{**body,'static_window':None},'night_window':night,'use_night_window':True}
    calls=[]
    def read(*args):
        calls.append(args[-1]);return {'freq_mhz':np.array([480.,400.])},None,{}
    def save(data,mapping,cal,path,**kwargs):
        assert kwargs['background'] is not None
        assert kwargs['subtract_static'] is False
        path.mkdir();return {'static_used':False}
    monkeypatch.setattr(worker,'read_json',lambda path:{'paths':{'cal_h5':'fixture.h5'}})
    monkeypatch.setattr(bf_weights_generator,'load_calibration_weights',lambda path:object())
    monkeypatch.setattr(calibration_checks,'read_selected',read)
    monkeypatch.setattr(calibration_inspection,'save_inspection',save)
    monkeypatch.setattr(science,'geometry',lambda path:([],None))
    result=worker.diagnose(settings,tmp_path,tmp_path,record,'inspect',workspace.action_params({'action':'inspect'},record))
    assert calls==[body['source_window'],night] and not result['static_used']


@pytest.mark.parametrize('flag', [None, False])
def test_no_night_inspection_ignores_old_implicit_window(setup, monkeypatch, tmp_path, flag):
    import bf_weights_generator
    from casm_monitor.jobs import calibration_workspace as worker
    from casm_monitor.web import science
    from casm_vis_analysis import calibration_checks, calibration_inspection
    settings, _, _, body = setup
    record = {'params': {**body, 'static_window': None}, 'night_window': ['unreadable', 'unreadable']}
    if flag is not None:
        record['use_night_window'] = flag
    calls = []
    def read(*args):
        calls.append(args[-1])
        assert args[-1] == body['source_window']
        return {}, None, {}
    def save(data, mapping, cal, path, **kwargs):
        assert kwargs['background'] is None and not kwargs['subtract_static']
        path.mkdir()
        return {'static_used': False}
    monkeypatch.setattr(worker, 'read_json', lambda path: {'paths': {'cal_h5': 'fixture.h5'}})
    monkeypatch.setattr(bf_weights_generator, 'load_calibration_weights', lambda path: object())
    monkeypatch.setattr(calibration_checks, 'read_selected', read)
    monkeypatch.setattr(calibration_inspection, 'save_inspection', save)
    monkeypatch.setattr(science, 'geometry', lambda path: ([], None))
    worker.diagnose(settings, tmp_path, tmp_path, record, 'inspect', workspace.action_params({'action': 'inspect'}, record))
    assert calls == [body['source_window']]


def test_disabled_night_is_not_validated_or_saved(setup, monkeypatch):
    settings, _, client, body = setup
    checked = []
    monkeypatch.setattr(workspace, 'require_coverage', lambda directory, windows: checked.append(windows))
    response = client.post('/api/calibration/builds', json={**body, 'static_window': None,
        'night_window': ['bad', 'bad'], 'use_night_window': False})
    assert response.status_code == 200, response.text
    assert list(checked[0]) == ['Solve']
    record = workspace.request_record(settings, body['tag'])
    assert record['night_window'] is None and not record['use_night_window']


def test_missing_coverage_rejects_before_creating_candidate(setup, monkeypatch):
    settings, store, client, body = setup
    def missing(*args):
        raise ValueError('Night data unavailable: empty visibility file. Choose another window.')
    monkeypatch.setattr(workspace, 'require_coverage', missing)
    response = client.post('/api/calibration/builds', json=body)
    assert response.status_code == 400
    assert 'Night data unavailable' in response.json()['detail']
    assert not workspace.build_dir(settings, body['tag']).exists()
    assert store.list_jobs() == []


def test_coverage_endpoint_is_read_only_and_bounds_windows(setup, monkeypatch, tmp_path):
    from casm_monitor.web.calibration_coverage import coverage
    _, store, client, body = setup
    monkeypatch.setattr(workspace, 'coverage', lambda directory, windows: coverage(tmp_path, windows))
    query = dict(source_start=body['source_window'][0], source_end=body['source_window'][1])
    result = client.get('/api/calibration/coverage', params=query)
    assert result.status_code == 200, result.text
    assert not result.json()['available']
    assert result.json()['windows'][0]['issues'][0]['reason'] == 'No visibility recording'
    bad = client.get('/api/calibration/coverage', params={**query, 'night_start': query['source_start']})
    assert bad.status_code == 400
    assert store.list_jobs() == []


def test_rank1_uses_current_ledger_and_full_band_original_data(setup, monkeypatch, tmp_path):
    import h5py
    import numpy as np
    from casm_monitor.web import calibration_variants as variants
    settings, _, client, body = setup
    client.post('/api/calibration/builds',json=body)
    root=workspace.build_dir(settings,body['tag'])
    def calibration(path, values):
        with h5py.File(path,'w') as h:
            h['freqs_mhz']=[484.,460.,430.,400.]
            h['rank1_ratios']=values
            h['ant_ids']=[9,10]
    candidate=root/'candidate.h5'; deployed=tmp_path/'deployed.h5'
    calibration(candidate,[1.,2.,20.,np.nan]);calibration(deployed,[10.,20.,30.,40.])
    workspace.save_json(root/'summary.json',{'paths':{'cal_h5':str(candidate)}})
    monkeypatch.setattr(variants,'deployed_product',lambda settings:{'cal_file':str(deployed),'date_deployed':'today'})
    response=client.get('/api/calibration/builds/test_revision/rank1')
    assert response.status_code == 200,response.text
    result=response.json(); rows={row['key']:row for row in result['curves']}
    assert rows['regular']['values']==[1.,2.,20.,None]
    assert rows['regular']['median']==2. and rows['deployed']['median']==25.
    assert 'static' in result['unavailable']
    calibration(deployed,[20.,30.,40.,50.])
    result=client.get('/api/calibration/builds/test_revision/rank1').json()
    assert next(c for c in result['curves'] if c['key']=='deployed')['median']==35.
    assert 'in-band' not in json.dumps(result)


def test_sky_planner_is_read_only_and_validates_date(setup, monkeypatch):
    from casm_monitor.web import calibration_planning
    _, store, client, _ = setup
    before = store.list_jobs()
    def plan(date):
        if date == 'bad':
            raise ValueError('bad date')
        return {'date': date, 'windows': []}
    monkeypatch.setattr(calibration_planning, 'sky_plan', plan)
    response = client.get('/api/calibration/sky-plan?date=2026-09-18')
    assert response.status_code == 200
    assert response.json()['date'] == '2026-09-18'
    assert client.get('/api/calibration/sky-plan?date=bad').status_code == 400
    assert store.list_jobs() == before


def test_action_admission_and_grid_roundtrip():
    record = {'params': {'antennas': [9, 10, 12], 'ref_ant': 9}}
    for request in ({'action': 'other'}, {'action': 'grid', 'alt_min': float('nan'), 'replace_custom_cells': True}, {'action': 'grid'}):
        with pytest.raises(ValueError):
            workspace.action_params(request, record)
    grid = workspace.action_params({'action': 'grid', 'alt_min': 20, 'replace_custom_cells': True}, record)
    assert workspace.action_params(grid, record) == grid


def test_isolation_refuses_nested_store_and_symlinks(tmp_path):
    settings = Settings(store_root=tmp_path / 'prod', observation_cache_root=tmp_path / 'prod' / 'child')
    with pytest.raises(ValueError):
        workspace.workspace_settings(settings)
    root = tmp_path / 'preview'
    root.mkdir()
    (root / 'calibration').symlink_to(tmp_path / 'prod')
    with pytest.raises(ValueError):
        workspace.workspace_settings(dataclasses.replace(settings, observation_cache_root=root))


def test_workspace_cannot_inherit_live_upload_authority(tmp_path):
    settings = Settings(store_root=tmp_path / 'production', observation_cache_root=tmp_path / 'preview', allow_upload=True)
    assert not workspace.workspace_settings(settings).allow_upload


def test_artifacts_reject_escaping_symlinks(setup, tmp_path):
    settings, _, client, body = setup
    assert client.post('/api/calibration/builds', json=body).status_code == 200
    root = workspace.build_dir(settings, body['tag'])
    secret = tmp_path / 'secret.json'
    secret.write_text('private')
    (root / 'escape.json').symlink_to(secret)
    assert 'escape.json' not in [item['name'] for item in workspace.artifact_entries(settings, body['tag'])]


def test_notebook_must_really_execute(tmp_path):
    path = tmp_path / 'notebook.ipynb'
    assert not notebook_executed(None)
    for outputs, count, expected in [([], None, False), ([{'output_type': 'error'}], 1, False),
                                      ([{'text': 'MISSING FIGURE: example'}], 1, False), ([], 1, True)]:
        path.write_text(json.dumps({'cells': [{'cell_type': 'code', 'execution_count': count, 'outputs': outputs}]}))
        assert notebook_executed(path) == expected


@pytest.fixture
def uploaded_recipe(setup, tmp_path, monkeypatch):
    settings, store, client, _ = setup
    # This historical upload fixture must not age out as the wall clock advances.
    parse_window = workspace._window
    monkeypatch.setattr(workspace, '_window', lambda value, field:
                        parse_window(value, field, now=datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()))
    calibration = tmp_path / 'cal_uploaded.h5'
    calibration.write_bytes(b'identity fixture; no HDF5 reads')
    params = dict(out_dir=str(tmp_path), tag='uploaded', cal_source='sun', cal_path=None,
                  antennas=[9, 10], source_window=['2026-09-17 19:17:00', '2026-09-17 20:17:00'],
                  static_window=['2026-09-17 03:00:00', '2026-09-17 03:30:00'])
    report = tmp_path / 'report_uploaded.json'
    report.write_text(json.dumps(dict(params=params)))
    # A newer, never-uploaded report must not become the initial selection.
    (tmp_path / 'report_throwaway.json').write_text(json.dumps(dict(params={**params, 'tag': 'throwaway',
        'source_window': ['2026-09-29 19:00:00', '2026-09-29 20:00:00']})))
    monkeypatch.setattr(workspace, 'deployed_product', lambda settings: dict(cal_file=str(calibration),
        weights_file='uploaded_weights.h5', date_deployed='2026-09-18 07:51:57 UTC'))
    def defaults(day, settings):
        return dict(date=day, source='sun', alt_max_utc=f'{day}T19:47:00Z',
                    source_window=[f'{day}T19:00:00Z', f'{day}T20:00:00Z'],
                    static_window=[f'{day}T04:00:00Z', f'{day}T04:30:00Z'], antennas=[9, 10])
    monkeypatch.setattr(workspace, 'cal_defaults', defaults)
    return store, client, report, params


def test_initial_windows_follow_uploaded_recipe_not_newer_build(uploaded_recipe):
    store, client, report, _ = uploaded_recipe
    before = store.list_jobs()
    for suffix in ('', '?date=2026-09-17'):
        response = client.get('/api/calibration' + suffix)
        assert response.status_code == 200, response.text
        defaults = response.json()['defaults']
        assert defaults['date'] == '2026-09-17'
        assert defaults['source_window'] == ['2026-09-17T19:17:00+00:00', '2026-09-17T20:17:00+00:00']
        assert defaults['static_window'] == ['2026-09-17T03:00:00+00:00', '2026-09-17T03:30:00+00:00']
        assert defaults['defaults_basis']['kind'] == 'uploaded_recipe'
        assert defaults['defaults_basis']['report'] == str(report)
        assert defaults['window_center_offset_min'] == 0
        assert defaults['antennas'] == [9, 10]
        assert defaults['current_calibration']['source'] == 'sun'
        assert defaults['current_calibration']['date_uploaded'] == '2026-09-18 07:51:57 UTC'
    assert store.list_jobs() == before


def test_explicit_other_date_uses_date_based_windows(uploaded_recipe):
    _, client, _, _ = uploaded_recipe
    defaults = client.get('/api/calibration?date=2026-09-20').json()['defaults']
    assert defaults['date'] == '2026-09-20'
    assert defaults['source_window'][0] == '2026-09-20T19:00:00Z'
    assert defaults['defaults_basis']['kind'] == 'date_based'
    assert defaults['current_calibration']['date'] == '2026-09-17'
    assert defaults['current_calibration']['source_window'][0] == '2026-09-17T19:17:00+00:00'


@pytest.mark.parametrize('night', [False, True])
def test_uploaded_defaults_round_trip_without_editing_times(uploaded_recipe, monkeypatch, night):
    _, client, report, params = uploaded_recipe
    if not night:
        report.write_text(json.dumps({'params': {**params, 'static_window': None}}))
    defaults = client.get('/api/calibration').json()['defaults']
    assert defaults['defaults_basis']['kind'] == 'uploaded_recipe'
    assert defaults['source_window'][0].endswith('+00:00')
    seen = []
    def coverage(directory, windows):
        seen.append(windows)
        return {'available': True, 'windows': []}
    monkeypatch.setattr(workspace, 'coverage', coverage)
    query = dict(source_start=defaults['source_window'][0], source_end=defaults['source_window'][1])
    if night:
        query.update(night_start=defaults['static_window'][0], night_end=defaults['static_window'][1])
    checked = client.get('/api/calibration/coverage', params=query)
    assert checked.status_code == 200 and checked.json()['available']
    assert seen[0]['Solve'] == params['source_window']
    assert ('Night' in seen[0]) == night
    submitted = client.post('/api/calibration/builds', json={**defaults, 'tag': 'roundtrip', 'ref_ant': 9,
        'reviewed': True, 'use_night_window': night, 'night_window': defaults['static_window']})
    assert submitted.status_code == 200, submitted.text


def test_registry_conflict_is_not_reported_as_missing_upload(uploaded_recipe, monkeypatch):
    _, client, _, _ = uploaded_recipe
    reason = 'Weights registry has incomplete or conflicting stream records; current calibration cannot be identified.'
    monkeypatch.setattr(workspace, 'deployed_product', lambda settings: dict(reference_error=reason))
    current = client.get('/api/calibration?date=2026-09-20').json()['defaults']['current_calibration']
    assert current['unavailable'] and current['reason'] == reason
    assert 'No uploaded' not in current['reason']


@pytest.mark.parametrize('change', [{'tag': 'wrong'}, {'static_window': ['bad', 'bad']},
                                  {'static_window': None, 'static_path': 'unknown-static.npz'}])
def test_unbound_or_invalid_uploaded_recipe_is_labelled_fallback(uploaded_recipe, change):
    _, client, report, params = uploaded_recipe
    report.write_text(json.dumps(dict(params={**params, **change})))
    defaults = client.get('/api/calibration?date=2026-09-20').json()['defaults']
    assert defaults['defaults_basis']['kind'] == 'fallback'
    assert defaults['defaults_basis']['reason']
    assert defaults['current_calibration']['unavailable']
    assert defaults['source_window'][0] == '2026-09-20T19:00:00Z'


def test_uploaded_no_static_and_four_hour_solve_preserved(uploaded_recipe):
    _, client, report, params = uploaded_recipe
    params.update(static_window=None, source_window=['2026-09-17 17:00:00', '2026-09-17 21:00:00'])
    report.write_text(json.dumps(dict(params=params)))
    defaults = client.get('/api/calibration').json()['defaults']
    assert defaults['defaults_basis']['kind'] == 'uploaded_recipe'
    assert defaults['static_window'] is None
    assert defaults['window_half_min'] == 120
    assert defaults['window_center_offset_min'] == -47
