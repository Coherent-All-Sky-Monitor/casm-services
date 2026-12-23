"""Moving a window dump from the live tree into an event folder.

Tiny fake .dada files in tmp_path only; the daemon test runs the real helper
as a local subprocess, the way t2d runs it on the node that owns the streams.
"""

import json
import os
import time
from pathlib import Path

from casm_t2 import beams, voltage_archive as va
from casm_t2.apps import t2d

START, STOP = "2026-10-30-06:00:00.500", "2026-10-30-06:00:03.100"


def dada(path: Path, start=START, stop=STOP, payload=1000, dump_bytes=1000, offset=0):
    hdr = (f"HDR_SIZE 4096\nUTC_START 2026-10-30-05:26:36\nOBS_OFFSET {offset}\n"
           f"DUMP_UTC_START {start}\nDUMP_UTC_STOP {stop}\nDUMP_BYTES {dump_bytes}\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(hdr.ljust(4096, b"\0") + b"x" * payload)


def test_complete_streams_move_and_others_stay(tmp_path):
    live, dest = tmp_path / "live", tmp_path / "EVENTS/261030abcdef/voltages"
    dada(live / "stream_0/a_0.dada", payload=600)
    dada(live / "stream_0/a_600.dada", payload=400, offset=600)
    dada(live / "stream_1/b.dada", payload=300)                      # still being written
    dada(live / "stream_0/other.dada", start="2026-10-30-06:10:00.000")  # another window
    res = va.archive(str(dest), START, STOP, [0, 1, 2], since=time.time() - 60,
                     wait_s=0, live_dir=str(live), poll_s=0)
    s = res["streams"]
    assert s["0"]["state"] == "moved" and s["0"]["bytes"] == 2 * 4096 + 1000
    assert sorted(os.listdir(dest / "stream_0")) == ["a_0.dada", "a_600.dada"]
    assert s["1"]["state"] == "incomplete" and (live / "stream_1/b.dada").exists()
    assert s["2"]["state"] == "missing"
    assert (live / "stream_0/other.dada").exists()
    manifest = json.loads(next(dest.glob("manifest_*.json")).read_text())
    assert manifest["streams"]["0"]["files"] == ["a_0.dada", "a_600.dada"]


def test_files_older_than_the_request_are_ignored(tmp_path):
    live = tmp_path / "live"
    dada(live / "stream_0/old.dada")
    os.utime(live / "stream_0/old.dada", (1, 1))
    res = va.archive(str(tmp_path / "dest"), START, STOP, [0], since=time.time() - 60,
                     wait_s=0, live_dir=str(live), poll_s=0)
    assert res["streams"]["0"]["state"] == "missing"


def test_daemon_runs_the_helper_on_the_owning_node(daemon, tmp_path, monkeypatch):
    live, root = tmp_path / "live", tmp_path / "EVENTS"
    dada(live / "stream_0/a.dada")
    monkeypatch.setenv("CASM_VOLTAGE_DUMP_DIR", str(live))
    monkeypatch.setattr(beams, "voltage_endpoints", lambda: [(t2d.LOCAL_HOSTNAME, 41000)])
    d = daemon()
    d.voltage_archive_root = str(root)
    import asyncio
    asyncio.run(d._archive_window_voltages(
        "261030abcdef", START, STOP, {f"{t2d.LOCAL_HOSTNAME}:41000": "OK"}, time.time()))
    assert (root / "261030abcdef/voltages/stream_0/a.dada").exists()
    assert not (live / "stream_0/a.dada").exists()


def test_archive_is_spawned_only_when_configured(daemon, ingest, make_cand, monkeypatch):
    from test_voltage_windows import NO_SKY, pulse, windowed
    for root, expect in ((None, 0), ("/tmp/never-written", 1)):
        d, _ = windowed(daemon, monkeypatch)
        d.voltage_archive_root = root
        seen = []

        async def record(name, start_s, stop_s, replies, since):
            seen.append((name, start_s, stop_s))
        monkeypatch.setattr(d, "_archive_window_voltages", record)
        ingest(d, pulse(make_cand, snr=13.0))
        assert len(seen) == expect
