"""t2d as systemd runs it: the console script, a notify socket and eight hella connections."""

import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
import yaml

from conftest import make_payload, recent_utc_start

EXAMPLE_YAML = Path(__file__).resolve().parents[1] / "config" / "t2d.example.yaml"
MAX_BATCH = 50_000


def wait_for(condition, what: str, timeout_s: float = 30.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if result := condition():
            return result
        time.sleep(0.05)
    raise AssertionError(f"no {what} within {timeout_s:.0f} s")


def free_ports(n: int) -> list[int]:
    held = [socket.create_server(("127.0.0.1", 0)) for _ in range(n)]
    ports = [s.getsockname()[1] for s in held]
    for s in held:
        s.close()
    return ports


@pytest.fixture
def running_t2d(tmp_path, monkeypatch):
    """The shipped example configuration on free ports and a throwaway database."""
    script = shutil.which("t2d", path=str(Path(sys.executable).parent))
    if script is None:
        pytest.skip("the t2d console script is not installed")
    cfg = yaml.safe_load(EXAMPLE_YAML.read_text())
    cfg.update(ports=free_ports(8), db=str(tmp_path / "t2.sqlite"), max_batch_bytes=MAX_BATCH,
               coalesce_max_s=1.0)
    config, log = tmp_path / "t2d.yaml", tmp_path / "t2d.log"
    config.write_text(yaml.safe_dump(cfg))
    fake_ssh = tmp_path / "bin" / "ssh"           # the disk check of the other node
    fake_ssh.parent.mkdir()
    fake_ssh.write_text("#!/bin/sh\nexit 1\n")
    fake_ssh.chmod(0o755)
    notify = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    name = f"t2d-test-{uuid.uuid4().hex}"
    notify.bind("\0" + name)
    notify.settimeout(30)
    env = dict(os.environ, NOTIFY_SOCKET="@" + name, PATH=f"{fake_ssh.parent}:{os.environ['PATH']}")
    with open(tmp_path / "stderr.txt", "w") as err:
        proc = subprocess.Popen([script, str(config), "--log-file", str(log)], env=env,
                                stdout=err, stderr=err)
    try:
        yield proc, cfg, notify, log
    finally:
        proc.kill()
        proc.wait()
        notify.close()


def send(port: int, payload: bytes) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        try:
            sock.sendall(payload)
            sock.shutdown(socket.SHUT_WR)
            sock.recv(1)                           # t2d closes when it has read the batch
        except OSError:
            pass                                   # it closes early on an over-size batch


def test_t2d_survives_bad_batches_and_stops_on_sigterm(running_t2d, make_cand):
    proc, cfg, notify, log = running_t2d
    assert notify.recv(100) == b"READY=1"
    utc_start, ports = recent_utc_start(), cfg["ports"]

    def gulp(number: int, jobs) -> None:
        for job in jobs:
            cands = [make_cand(beam=64 * job + b, samp=8192 * number + 7 * b) for b in range(3)]
            send(ports[job], make_payload(cands, utc_start, number))

    def rows():
        with sqlite3.connect(f"file:{cfg['db']}?mode=ro", uri=True) as db:
            return db.execute("SELECT gulp, n_jobs, n_cands FROM gulp_stats "
                              "WHERE gulp IS NOT NULL ORDER BY id").fetchall()

    gulp(1, range(8))
    wait_for(lambda: rows() == [(1, 8, 24)], "row for a complete gulp")
    send(ports[0], b"not a preamble\nfoo bar\n1 2 3\n")
    send(ports[1], b"")
    send(ports[2], make_payload([make_cand()] * 5000, utc_start, 2))
    assert 5000 * 20 > MAX_BATCH
    gulp(3, range(7))                              # one hella job is down
    gulp(4, range(8))
    wait_for(lambda: sorted(rows()[1:]) == [(3, 7, 21), (4, 8, 24)],
             "rows for the gulps after the bad batches")
    assert "dropped a batch from job 2" in log.read_text()

    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) == -signal.SIGTERM


def test_example_config_starts_nothing_live():
    cfg = yaml.safe_load(EXAMPLE_YAML.read_text())
    assert cfg["shadow"] is True and cfg["dumps_enabled"] is False
    assert cfg["listen_host"] == "127.0.0.1"
    assert cfg["injection"]["enabled"] is False
    assert not cfg["trigger"]["voltage"]["enabled"]
