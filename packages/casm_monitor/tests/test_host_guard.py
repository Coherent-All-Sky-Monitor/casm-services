"""Host and Origin checks on every request to the web app."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from casm_monitor.config import load_settings
from casm_monitor.web.app import create_app

NOOP_JOB = {"kind": "noop", "params": {}}
LOCAL = "http://127.0.0.1:8061"


@pytest.fixture
def client(settings, monkeypatch):
    monkeypatch.delenv("CASM_MONITOR_WORKSPACE", raising=False)
    monkeypatch.delenv("CASM_MONITOR_READ_ONLY", raising=False)
    with TestClient(create_app(replace(settings, web_allowed_hosts=("monitor.example",)))) as c:
        yield c


def queued_jobs(client):
    return client.get(LOCAL + "/api/jobs").json()["jobs"]


@pytest.mark.parametrize("base", ["http://evil.example:8061", "http://127.0.0.1.evil.example:8061"])
def test_unknown_host_is_refused_for_reads_and_writes(client, base):
    read = client.get(base + "/api/health")
    write = client.post(base + "/api/jobs", json=NOOP_JOB, headers={"Origin": base})
    page = client.get(base + "/")
    assert read.status_code == write.status_code == page.status_code == 403
    assert "web.allowed_hosts" in read.json()["detail"]
    assert queued_jobs(client) == []


@pytest.mark.parametrize("base", [LOCAL, "http://localhost:8061", "http://[::1]:8061", "http://monitor.example:8061"])
def test_loopback_and_allowed_hosts_are_served(client, base):
    assert client.get(base + "/api/health").status_code == 200
    assert client.post(base + "/api/jobs", json=NOOP_JOB, headers={"Origin": base}).status_code == 200


@pytest.mark.production_hosts
def test_the_testclient_host_name_is_refused_in_production(client):
    page = client.get("http://testserver/api/health")
    write = client.post("http://testserver/api/jobs", json=NOOP_JOB, headers={"Origin": "http://testserver"})
    assert page.status_code == write.status_code == 403
    assert queued_jobs(client) == []


@pytest.mark.parametrize("origin", ["http://evil.example", "http://127.0.0.1:18062", "https://127.0.0.1:8061",
                                    "http://localhost:8061", "null"])
def test_cross_origin_write_is_refused(client, origin):
    write = client.post(LOCAL + "/api/jobs", json=NOOP_JOB, headers={"Origin": origin})
    cancel = client.post(LOCAL + "/api/jobs/1/cancel", headers={"Origin": origin})
    assert write.status_code == cancel.status_code == 403
    assert "Origin" in write.json()["detail"]
    assert queued_jobs(client) == []


def test_write_without_origin_is_served(client):
    # Scripts and curl send no Origin header; the Host check still applies.
    assert client.post(LOCAL + "/api/jobs", json=NOOP_JOB).status_code == 200


def test_cross_origin_read_is_served(client):
    assert client.get(LOCAL + "/api/health", headers={"Origin": "http://evil.example"}).status_code == 200


def test_websocket_to_unknown_host_is_closed(client):
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("ws://evil.example:8061/ws/status"):
            pass
    assert closed.value.code == 1008
    with client.websocket_connect("ws://127.0.0.1:8061/ws/status") as ws:
        assert "items" in ws.receive_json()


@pytest.mark.parametrize("origin", ["http://evil.example", "http://localhost:8061", "null"])
def test_cross_origin_websocket_is_closed(client, origin):
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("ws://127.0.0.1:8061/ws/status", headers={"Origin": origin}):
            pass
    assert closed.value.code == 1008


def test_same_origin_websocket_is_served(client):
    with client.websocket_connect("ws://127.0.0.1:8061/ws/status", headers={"Origin": LOCAL}) as ws:
        assert "items" in ws.receive_json()


def test_allowed_hosts_from_yaml_and_environment(tmp_path, monkeypatch):
    cfg = tmp_path / "m.yaml"
    cfg.write_text("web:\n  allowed_hosts:\n    - Monitor.Example\n    - other.example\n")
    monkeypatch.delenv("CASM_MONITOR_WEB_ALLOWED_HOSTS", raising=False)
    assert load_settings(cfg).web_allowed_hosts == ("monitor.example", "other.example")
    monkeypatch.setenv("CASM_MONITOR_WEB_ALLOWED_HOSTS", "a.example, b.example")
    assert load_settings(cfg).web_allowed_hosts == ("a.example", "b.example")
    monkeypatch.delenv("CASM_MONITOR_WEB_ALLOWED_HOSTS")
    cfg.write_text("web:\n  allowed_hosts: monitor.example\n")
    with pytest.raises(ValueError, match="web.allowed_hosts"):
        load_settings(cfg)
    cfg.write_text("web:\n  port: 8061\n")
    assert load_settings(cfg).web_allowed_hosts == ()
