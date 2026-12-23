import json
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytest.importorskip("bf_weights_generator")
pytest.importorskip("casm_io")
pytest.importorskip("casm_vis_analysis")

from casm_monitor.config import Settings
from casm_monitor.store import Store
from casm_monitor.web import calibration_diagnostics as diagnostics, calibration_workspace as workspace
from test_calibration_coverage import recording


def test_transit_window_is_shared_with_worker(monkeypatch):
    from casm_vis_analysis import calibration_checks
    monkeypatch.setattr(calibration_checks, 'transit_center', lambda *args: 1700000000.)
    windows = diagnostics.diagnostic_windows({'action': 'transit', 'source': 'cyg-a', 'date': '2026-10-20'}, {'params': {}})
    from datetime import timezone
    stamps = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc).timestamp() for t in windows['cyg-a transit']]
    assert stamps == [1700000000 - 9000, 1700000000 + 9000]


@pytest.mark.parametrize('action', ['transit', 'inspect', 'phase'])
def test_damaged_diagnostic_rejected_before_queue_and_read(recording, monkeypatch, action):
    from casm_monitor.jobs import calibration_workspace as worker
    from casm_vis_analysis import calibration_checks
    root, window, file = recording
    file(0, count=0)
    settings = workspace.workspace_settings(Settings(store_root=root/'prod', observation_cache_root=root/'preview', vis_dir=root))
    store = Store(settings.db_path, store_root=settings.store_root)
    build = workspace.build_dir(settings, 'test')
    build.mkdir(parents=True)
    record = {'params': {'tag': 'test', 'antennas': [9, 10], 'ref_ant': 9,
                        'source_window': [t.replace('+00:00', 'Z') for t in window(0, 360)], 'static_window': None}}
    workspace.save_json(build/'request.json', record)
    workspace.save_json(build/'summary.json', {'paths': {'cal_h5': 'must-not-load.h5'}})
    monkeypatch.setattr(diagnostics, 'diagnostic_windows', lambda *args: {action: window(0, 360)})
    def forbidden(*args, **kwargs):
        raise AssertionError('Damaged diagnostic must not reach the visibility reader')
    monkeypatch.setattr(calibration_checks, 'read_selected', forbidden)
    selection = workspace.action_params({'action': action}, record)
    app = FastAPI()
    app.include_router(workspace.build_router(settings, store))
    with TestClient(app) as client:
        result = client.get('/api/calibration/diagnostic-coverage', params={'tag': 'test', 'selection': json.dumps(selection)})
        assert result.status_code == 200 and not result.json()['can_run']
        response = client.post('/api/calibration/builds/test/actions', json=selection)
        assert response.status_code == 400 and 'Empty visibility file' in response.json()['detail']
        assert store.list_jobs() == []
    with pytest.raises(ValueError, match='data unavailable.*UTC.*P[DS]T'):
        worker.diagnose(settings, build, root, record, action, selection)
    store.close()


def test_partial_history_marks_bad_days_and_rechecks_files(recording, monkeypatch):
    root, window, file = recording
    healthy = file(0)
    file(1, count=0)
    monkeypatch.setattr(diagnostics, 'diagnostic_windows', lambda *args: {'day0': window(0, 360), 'day-1': window(960, 1320)})
    result = diagnostics.diagnostic_coverage(root, {'action': 'history'}, {}, require=True)
    assert result['can_run'] and not result['available']
    assert [row['available'] for row in result['windows']] == [True, False]
    healthy.unlink()
    with pytest.raises(ValueError, match='data unavailable'):
        diagnostics.diagnostic_coverage(root, {'action': 'history'}, {}, require=True)


def test_history_window_default_is_ten_minutes_and_keeps_offsets(monkeypatch):
    from bf_weights_generator import sawtooth_compare
    from datetime import timedelta, timezone
    calls = []
    def solar(day, minutes):
        calls.append((day, minutes))
        start = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        return start, start+timedelta(minutes=minutes), None
    monkeypatch.setattr(sawtooth_compare, 'sun_peak_window', solar)
    diagnostics.diagnostic_windows({'action': 'history', 'date': '2026-10-20', 'days': 3}, {'params': {}})
    assert calls == [('2026-10-20', 10), ('2026-10-19', 10), ('2026-10-18', 10)]
