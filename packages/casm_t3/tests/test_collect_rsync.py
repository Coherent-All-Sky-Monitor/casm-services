"""t3-collect's event pull leaves node-local voltage dumps on the secondary correlator."""

from pathlib import Path

import pytest

pytest.importorskip("casm_io")

from casm_t3.apps import collect


def test_events_pull_excludes_voltages(monkeypatch):
    calls = []

    class Done:
        returncode = 0
        stderr = ""
    monkeypatch.setattr(collect.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or Done())
    collect._rsync("node-b:/test/events/", Path("/tmp/x"),
                   exclude=collect.NODE_LOCAL_EVENT_DIRS)
    collect._rsync("node-b:/a/", Path("/tmp/y"))
    assert calls[0][:3] == ["rsync", "-a", "--exclude=voltages/stream_*"]
    assert calls[1] == ["rsync", "-a", "node-b:/a/", "/tmp/y"]
