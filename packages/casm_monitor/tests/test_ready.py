"""Replies prepared before anyone asks: the schedule, and that a visitor reuses them."""
import json
import re
import threading
from pathlib import Path

from casm_monitor.web.ready import ReadyReplies, Step


def test_steps_run_on_their_own_intervals_and_a_failure_stops_nothing(caplog):
    calls, enough = [], threading.Event()

    def fails():
        calls.append('fails')
        raise RuntimeError('store is locked')

    def works():
        calls.append('works')
        if calls.count('works') >= 3 and calls.count('fails') >= 3:
            enough.set()

    ready = ReadyReplies([Step('broken', .01, fails), Step('good', .01, works),
                          Step('rare', 3600, lambda: calls.append('rare'))])
    ready.start()
    assert enough.wait(10)
    ready.stop()
    assert not ready._thread.is_alive()
    assert calls.count('rare') == 1
    # One warning for the streak of failures, not one per try.
    assert [r.getMessage() for r in caplog.records].count(
        'Could not prepare the broken replies; retrying quietly') == 1


def test_stop_does_not_wait_for_the_next_run():
    ready = ReadyReplies([Step('rare', 3600, lambda: None)])
    ready.start()
    ready.stop(timeout=5)
    assert not ready._thread.is_alive()


def test_opening_view_is_what_the_page_asks_for():
    """The prepared snapshot helps only if it is the one the page opens with; the
    same address is checked against the page's own code in strip-early-prefetch.test.mjs."""
    from casm_monitor.web.science_array import OPENING_VIEW
    source = (Path(__file__).parent.parent / 'frontend/tests/strip-early-prefetch.test.mjs').read_text()
    query = re.search(r"'/api/science/array\?(resolution=full&statistic=latest&mode=auto[^']*)'", source).group(1)
    asked = dict(pair.split('=') for pair in query.split('&'))
    assert asked == {k: f'{v:g}' if isinstance(v, float) and v == int(v) else str(v) for k, v in OPENING_VIEW.items()}


def t1_client(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.config import Settings
    from casm_monitor.web import t1
    builds, renders = [], []

    def build(reader, *, t0=None, t1=None, ledger_db=None, activity_only=False):
        builds.append((t0, t1, activity_only))
        return dict(status='ok', number=len(builds))

    def render(data, *, compact=False, hover=None):
        renders.append(compact)
        if hover is not None:
            hover['panels'] = []
        return b'\x89PNG' + json.dumps([data['number'], compact]).encode()

    monkeypatch.setattr(t1, 'build_t1', build)
    monkeypatch.setattr(t1, 'render_t1', render)
    router = t1.build_router(None, Settings(observation_cache_root=tmp_path))
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), router, builds, renders


def test_prepared_search_view_is_served_without_a_build(tmp_path, monkeypatch):
    client, router, builds, renders = t1_client(tmp_path, monkeypatch)
    products = tmp_path / 't1_products'
    router.prepare(activity_only=False)
    router.prepare(activity_only=True)
    assert len(builds) == len(renders) == 2
    assert not products.exists()  # nobody has looked yet
    zone = 'time_tz=America/Los_Angeles'
    full = client.get('/api/t1?' + zone)
    activity = client.get(f'/api/t1?compact=true&activity_only=true&{zone}')
    assert (len(builds), len(renders)) == (2, 2)
    assert client.get(full.json()['plot_url']).content.startswith(b'\x89PNG')
    assert client.get(activity.json()['activity_plot_url']).content.startswith(b'\x89PNG')
    assert len(list(products.iterdir())) == 2
    # A poll of the same view has no body; the next copy has a new tag.
    tag = {'If-None-Match': full.headers['etag']}
    same = client.get('/api/t1?' + zone, headers=tag)
    assert same.status_code == 304 and not same.content
    router.prepare(activity_only=False)
    changed = client.get('/api/t1?' + zone, headers=tag)
    assert changed.status_code == 200 and changed.json()['number'] == 3
    # Another window is still built on request.
    assert client.get('/api/t1?t0=0&t1=3600&' + zone).json()['number'] == 4


def test_previous_search_view_is_served_while_the_next_is_made(tmp_path, monkeypatch):
    from casm_monitor.web import t1
    client, router, builds, _ = t1_client(tmp_path, monkeypatch)
    router.prepare(activity_only=False)
    started, finish, render = threading.Event(), threading.Event(), t1.render_t1

    def slow(*args, **kwargs):
        started.set()
        assert finish.wait(10)
        return render(*args, **kwargs)

    monkeypatch.setattr(t1, 'render_t1', slow)
    worker = threading.Thread(target=router.prepare, kwargs={'activity_only': False})
    worker.start()
    try:
        assert started.wait(10)
        assert client.get('/api/t1').json()['number'] == 1
    finally:
        finish.set()
        worker.join()
    assert client.get('/api/t1').json()['number'] == 2


def test_calibration_prepares_the_plan_of_the_date_the_page_opens_with(monkeypatch):
    from casm_monitor.web import calibration_planning, calibration_workspace
    planned = []
    monkeypatch.setattr(calibration_workspace, 'workspace_defaults', lambda settings: dict(date='2026-12-22'))
    monkeypatch.setattr(calibration_planning, 'sky_plan', planned.append)
    calibration_workspace.build_router(object(), object()).prepare()
    assert planned == ['2026-12-22']
