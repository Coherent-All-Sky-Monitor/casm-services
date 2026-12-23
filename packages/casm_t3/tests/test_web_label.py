"""The legacy viewer listens on loopback, serves only known host names and
writes labels only when started to, and only for its own page."""

import importlib
import sqlite3

import pytest

pytest.importorskip("casm_io")

from fastapi.testclient import TestClient

from casm_t2 import db as t2db

LOCAL = "http://127.0.0.1:8050"
LABEL = {"label": "frb", "notes": "test", "who": "tester"}


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    for key in ("t2_db", "t2_config", "candidates_dir"):
        monkeypatch.setenv("CASM_" + key.upper(), str(tmp_path / key))
    t3app = importlib.import_module("casm_t3.web.app")
    db = tmp_path / "t2.sqlite"
    t2db.connect(db).close()
    monkeypatch.setattr(t3app, "DB_PATH", db)
    monkeypatch.setattr(t3app, "CANDIDATES_DIR", tmp_path / "candidates")
    # app.state keeps its values in a dict that monkeypatch cannot restore.
    state = t3app.app.state
    saved = state.allow_label_writes, state.allowed_hosts
    state.allow_label_writes, state.allowed_hosts = True, frozenset()
    yield t3app, db
    state.allow_label_writes, state.allowed_hosts = saved


def labels(db):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT name, label, who FROM labels").fetchall()


def db_bytes(db):
    return {path.name: path.read_bytes() for path in sorted(db.parent.glob(db.name + "*"))}


def post_label(t3app, base=LOCAL, headers=None):
    client = TestClient(t3app.app, follow_redirects=False)
    return client.post(base + "/event/261222aaaa/label", data=LABEL, headers=headers or {})


def test_label_writes_are_off_by_default(viewer):
    t3app, db = viewer
    t3app.app.state.allow_label_writes = False
    before = db_bytes(db)
    response = post_label(t3app, headers={"Origin": LOCAL})
    assert response.status_code == 403
    assert "--allow-label-writes" in response.json()["detail"]
    assert db_bytes(db) == before


@pytest.mark.parametrize("base,headers", [(LOCAL, {"Origin": LOCAL}), ("http://localhost:8050", {}),
                                          ("http://[::1]:8050", {"Origin": "http://[::1]:8050"})])
def test_label_from_the_page_itself_is_written(viewer, base, headers):
    t3app, db = viewer
    assert post_label(t3app, base, headers).status_code == 303
    assert labels(db) == [("261222aaaa", "frb", "tester")]


@pytest.mark.parametrize("base,origin", [("http://evil.example:8050", "http://evil.example:8050"),
                                         ("http://evil.example:8050", None),
                                         (LOCAL, "http://evil.example"),
                                         (LOCAL, "http://localhost:8050"),
                                         (LOCAL, "null")])
def test_label_from_another_host_or_origin_is_refused(viewer, base, origin):
    t3app, db = viewer
    assert post_label(t3app, base, {"Origin": origin} if origin else {}).status_code == 403
    assert labels(db) == []


def test_label_through_an_allowed_host_is_refused(viewer):
    # --allowed-host serves pages; label writes still need a loopback name.
    t3app, db = viewer
    t3app.app.state.allowed_hosts = frozenset({"viewer.example"})
    base = "http://viewer.example:8050"
    assert post_label(t3app, base, {"Origin": base}).status_code == 403
    assert labels(db) == []


def test_reads_need_a_known_host(viewer):
    t3app, _ = viewer
    client = TestClient(t3app.app, follow_redirects=False)
    refused = client.get("http://evil.example:8050/frbs")
    assert refused.status_code == 403 and "--allowed-host" in refused.json()["detail"]
    assert client.get(LOCAL + "/frbs").status_code == 200
    assert client.get("http://viewer.example:8050/frbs").status_code == 403
    assert client.get("http://testserver/frbs").status_code == 403
    t3app.app.state.allowed_hosts = frozenset({"viewer.example"})
    assert client.get("http://viewer.example:8050/frbs").status_code == 200


def test_direct_label_call_is_unchecked(viewer):
    # The monitor's Candidates tab calls label() as a function.
    t3app, db = viewer
    t3app.app.state.allow_label_writes = False
    t3app.label(name="261222aaaa", label="pulsar", notes="", who="monitor")
    assert labels(db) == [("261222aaaa", "pulsar", "monitor")]


def test_main_options(viewer, monkeypatch):
    import uvicorn

    t3app, _ = viewer
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: calls.append(kw))
    t3app.main([])
    assert (calls[-1]["host"], calls[-1]["port"]) == ("127.0.0.1", 8050)
    assert t3app.app.state.allow_label_writes is False and t3app.app.state.allowed_hosts == frozenset()
    t3app.main(["--host", "0.0.0.0", "--port", "9050", "--allowed-host", "Viewer.Example",
                "--allow-label-writes"])
    assert (calls[-1]["host"], calls[-1]["port"]) == ("0.0.0.0", 9050)
    assert t3app.app.state.allow_label_writes is True
    assert t3app.app.state.allowed_hosts == frozenset({"viewer.example"})
