"""Manual voltage requests: simulated sockets and tiny local files only."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import socket
import sys
import threading

import pytest

pytest.importorskip("casm_io")

from casm_t2 import dump_client as dc
from casm_t2.timing import format_dada_utc


NOW = datetime(2026, 10, 14, 20, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("offline test attempted network or subprocess access")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(dc.subprocess, "run", forbidden)


def test_completion_budget_covers_future_window_and_io():
    start, stop = dc.voltage_window(NOW, ahead=20)
    assert dc.voltage_reply_timeout(NOW, start, stop) == 105
    assert dc.voltage_reply_timeout(NOW, start, stop, 3) == 3
    start, stop = dc.voltage_window(NOW, last=20)
    assert dc.voltage_reply_timeout(NOW, start, stop) == 80


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_invalid_completion_budget(value):
    with pytest.raises(ValueError):
        dc.voltage_reply_timeout(NOW, NOW, NOW + timedelta(seconds=1), value)


def test_all_six_commands_are_sent_before_any_reply_is_waited_out(monkeypatch):
    # Each simulated recorder withholds its reply until all six have commands.
    # A sequential client breaks this barrier and fails the test.
    barrier = threading.Barrier(6, timeout=2)
    commands, connect_budgets, reply_budgets = {}, [], []

    class Recorder:
        def __init__(self, endpoint, timeout):
            self.endpoint = endpoint
            connect_budgets.append(timeout)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def sendall(self, command):
            commands[self.endpoint] = command

        def shutdown(self, how):
            assert how == socket.SHUT_WR

        def settimeout(self, timeout):
            reply_budgets.append(timeout)

        def recv(self, size):
            barrier.wait()
            return b"OK"

    monkeypatch.setattr(socket, "create_connection", Recorder)
    start, stop = dc.voltage_window(NOW, ahead=20)
    result = dc.request_voltage_streams(list(range(6)), start, stop, 5, 105)
    assert len(result) == 6 and all(r.state == "completed" for r in result.values())
    assert set(commands) == set(dc.voltage_endpoints())
    assert len(set(commands.values())) == 1
    assert connect_budgets == [5] * 6 and reply_budgets == [105] * 6


@pytest.mark.parametrize("reply,expected", [(b"", "uncertain"), (b"ERROR stale", "refused"),
                                           (b"OK", "completed"), (None, "uncertain")])
def test_receive_outcomes_preserve_uncertainty(monkeypatch, reply, expected):
    class Recorder:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def sendall(self, command):
            pass
        def shutdown(self, how):
            pass
        def settimeout(self, timeout):
            assert timeout == 60
        def recv(self, size):
            if reply is None:
                raise socket.timeout("timed out")
            return reply
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: Recorder())
    results = dc.request_voltage_streams([0], NOW, NOW + timedelta(seconds=1), 5, 60)
    assert results[0].state == expected


def test_connection_refusal_is_a_failure(monkeypatch):
    def refused(*args, **kwargs):
        raise ConnectionRefusedError("connection refused")
    monkeypatch.setattr(socket, "create_connection", refused)
    result = dc.request_voltage_streams([0], NOW, NOW + timedelta(seconds=1), 5, 60)
    assert result[0].state == "failed"


def write_dump(path, start, stop, *, stream=0, payload=1000, offset=0, total=1000,
               field_overrides=None):
    header = {"DUMP_UTC_START": format_dada_utc(start), "DUMP_UTC_STOP": format_dada_utc(stop),
              "UTC_START": format_dada_utc(start), "OBS_OFFSET": str(offset),
              "BYTES_PER_SECOND": "1000", "DUMP_BYTES": str(total), "HDR_SIZE": "4096",
              "FILE_NUMBER": "0", "STREAM_SUBBAND_ID": str(stream)}
    header.update(field_overrides or {})
    data = "\n".join(f"{key} {value}" for key, value in header.items()).encode() + b"\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.ljust(4096, b"\0") + b"x" * payload)
    return str(path)


@pytest.fixture
def offline_capture(tmp_path, monkeypatch):
    class Clock(datetime):
        current = NOW
        @classmethod
        def now(cls, tz=None):
            return cls.current
    monkeypatch.setattr(dc, "datetime", Clock)
    monkeypatch.setattr(dc, "VOLTAGE_BYTES_PER_SECOND", 1000)
    monkeypatch.setenv("CASM_VOLTAGE_DUMP_DIR", str(tmp_path / "live"))
    monkeypatch.setattr(dc, "local_hostname", lambda: "node-a")
    monkeypatch.setattr(dc, "voltage_endpoint", lambda stream: ("node-a", 41000 + stream))
    monkeypatch.setattr(dc, "free_bytes", lambda host: 10**12)
    monkeypatch.setattr(dc, "gather_destination_preflight", lambda dest, *args: str(dest))
    return Clock, tmp_path / "archive"


def test_valid_split_dump_with_file_numbers_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(dc, "VOLTAGE_BYTES_PER_SECOND", 1000)
    stop = NOW + timedelta(seconds=1)
    paths = [write_dump(tmp_path / "a.dada", NOW, stop, payload=600),
             write_dump(tmp_path / "b.dada", NOW, stop, payload=400, offset=600)]
    assert dc.verify_voltage_files(paths, NOW, stop, 0) is None


@pytest.mark.parametrize("overrides,payload", [
    ({"DUMP_UTC_START": "2026-10-14-19:59:59.000"}, 1000),
    ({"STREAM_SUBBAND_ID": "1"}, 1000), ({"OBS_OFFSET": "100"}, 1000),
    ({"DUMP_BYTES": "100"}, 1000), ({"HDR_SIZE": "-1"}, 1000), ({}, 500),
])
def test_wrong_or_incomplete_dump_cannot_clear_timeout(tmp_path, monkeypatch, overrides, payload):
    monkeypatch.setattr(dc, "VOLTAGE_BYTES_PER_SECOND", 1000)
    stop = NOW + timedelta(seconds=1)
    path = write_dump(tmp_path / "part.dada", NOW, stop, payload=payload, field_overrides=overrides)
    assert dc.verify_voltage_files([path], NOW, stop, 0) is not None


def test_missing_middle_part_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(dc, "VOLTAGE_BYTES_PER_SECOND", 1000)
    stop = NOW + timedelta(seconds=1)
    paths = [write_dump(tmp_path / "a.dada", NOW, stop, payload=600),
             write_dump(tmp_path / "b.dada", NOW, stop, payload=600, offset=700)]
    assert "missing" in dc.verify_voltage_files(paths, NOW, stop, 0)


@pytest.mark.parametrize("entry", ["cli", "python"])
@pytest.mark.parametrize("outcome", ["timeout", "ok", "refused", "copy_failure", "wrong_window"])
def test_manual_entrypoints_reconcile_only_verified_copies(
        offline_capture, monkeypatch, capsys, entry, outcome):
    clock, dest = offline_capture
    calls = []
    def recorder(host, port, start, stop, **kwargs):
        calls.append((start, stop))
        stream = port - 41000
        name = f"{format_dada_utc(start)}_{0:016d}.000000.dada"
        overrides = {"DUMP_UTC_START": format_dada_utc(start - timedelta(seconds=1))} if outcome == "wrong_window" else {}
        write_dump(Path(dc.stream_dir(stream)) / name, start, stop, stream=stream,
                   field_overrides=overrides)
        if outcome == "refused":
            return "ERROR stale"
        if outcome == "ok":
            return "OK"
        raise dc.DumpReplyMissing("completion reply timed out")
    monkeypatch.setattr(dc, "request_dump", recorder)
    if outcome == "copy_failure":
        def broken_copy(*args):
            raise OSError("simulated full disk")
        monkeypatch.setattr(dc, "copy_local_dump", broken_copy)
    def run():
        if entry == "python":
            return dc.dump_voltages(str(dest), past_duration=1, streams=[0, 1])
        monkeypatch.setattr(sys, "argv", ["casm-voltage-dump", "--last", "1", "--streams", "0,1",
                                         "--gather", str(dest), "--yes"])
        return dc.voltage_main()
    if outcome in ("ok", "timeout"):
        run()
        assert len(list(dest.glob("stream_*/*.dada"))) == 2
        assert "2/2 selected stream(s) verified" in capsys.readouterr().out
    else:
        with pytest.raises(SystemExit if entry == "cli" else RuntimeError):
            run()
    assert len(calls) == 2  # no retries


def test_relative_window_is_computed_after_prompt_and_listing(offline_capture, monkeypatch):
    clock, dest = offline_capture
    real_listing = dc.stream_file_sizes
    def listing(*args):
        clock.current += timedelta(seconds=10)
        return real_listing(*args)
    def confirm(*args):
        clock.current += timedelta(seconds=100)
        return "yes"
    seen = []
    def request(streams, start, stop, *args):
        seen.append((start, stop))
        return {0: dc.VoltageRequestResult("refused", "simulated refusal")}
    monkeypatch.setattr(dc, "stream_file_sizes", listing)
    monkeypatch.setattr("builtins.input", confirm)
    monkeypatch.setattr(dc, "request_voltage_streams", request)
    monkeypatch.setattr(sys, "argv", ["casm-voltage-dump", "--next", "20", "--streams", "0",
                                     "--gather", str(dest)])
    with pytest.raises(SystemExit):
        dc.voltage_main()
    assert seen == [(NOW + timedelta(seconds=115), NOW + timedelta(seconds=135))]


@pytest.mark.parametrize("entry", ["cli", "python"])
def test_dry_run_has_no_requests_listing_copy_or_destination(offline_capture, monkeypatch, entry, capsys):
    _, dest = offline_capture
    def forbidden(*args, **kwargs):
        raise AssertionError("dry run reached capture execution")
    monkeypatch.setattr(dc, "run_voltage_capture", forbidden)
    monkeypatch.setattr(dc, "stream_file_sizes", forbidden)
    if entry == "python":
        assert dc.dump_voltages(str(dest), next_duration=20, dry_run=True) == (str(dest), None)
    else:
        monkeypatch.setattr(sys, "argv", ["casm-voltage-dump", "--next", "20", "--gather", str(dest), "--dry-run"])
        dc.voltage_main()
    assert "completion wait 105.0 s" in capsys.readouterr().out
    assert not dest.exists()


def test_timeout_without_gather_stays_uncertain(offline_capture, monkeypatch, capsys):
    def request(*args, **kwargs):
        raise dc.DumpReplyMissing("completion reply timed out")
    monkeypatch.setattr(dc, "request_dump", request)
    monkeypatch.setattr(sys, "argv", ["casm-voltage-dump", "--last", "1", "--streams", "0", "--yes"])
    with pytest.raises(SystemExit, match="unresolved requests \\[0\\]"):
        dc.voltage_main()
    assert "disk files not verified" in capsys.readouterr().out


def test_unreadable_pretrigger_listing_sends_nothing(offline_capture, monkeypatch):
    _, dest = offline_capture
    monkeypatch.setattr(dc, "stream_file_sizes", lambda *args: None)
    with pytest.raises(RuntimeError, match="nothing sent"):
        dc.dump_voltages(str(dest), next_duration=20, streams=[0])


def test_explicit_window_that_ages_out_during_confirmation_is_not_sent(offline_capture, monkeypatch):
    clock, _ = offline_capture
    def confirm(*args):
        clock.current += timedelta(seconds=100)
        return "yes"
    monkeypatch.setattr("builtins.input", confirm)
    monkeypatch.setattr(sys, "argv", ["casm-voltage-dump", "--start", format_dada_utc(NOW),
                                     "--stop", format_dada_utc(NOW + timedelta(seconds=1)),
                                     "--streams", "0"])
    with pytest.raises(SystemExit, match="nothing sent"):
        dc.voltage_main()


def test_python_relative_window_is_finalized_after_preflight(offline_capture, monkeypatch):
    clock, dest = offline_capture
    def preflight(*args):
        clock.current += timedelta(seconds=100)
        return str(dest)
    seen = []
    def request(streams, start, stop, *args):
        seen.append((start, stop))
        return {0: dc.VoltageRequestResult("refused", "simulated refusal")}
    monkeypatch.setattr(dc, "gather_destination_preflight", preflight)
    monkeypatch.setattr(dc, "request_voltage_streams", request)
    with pytest.raises(RuntimeError, match="request failures"):
        dc.dump_voltages(str(dest), past_duration=1, streams=[0])
    assert seen == [(NOW + timedelta(seconds=97), NOW + timedelta(seconds=98))]


def test_missing_recording_is_reported_even_after_recorder_ok(offline_capture, monkeypatch):
    _, dest = offline_capture
    monkeypatch.setattr(dc, "request_dump", lambda *args, **kwargs: "OK")
    ticks = iter([0, 1000])
    monkeypatch.setattr(dc.time, "monotonic", lambda: next(ticks))
    with pytest.raises(RuntimeError, match="recording/gather incomplete"):
        dc.dump_voltages(str(dest), past_duration=1, streams=[0])
    assert not dest.exists()
