"""Failure cleanup and bounded retries, without a production broker or store."""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import textwrap
import threading
import time
from unittest.mock import Mock

import pytest

from casm_monitor.collectors.base import CollectorContext
from casm_monitor.collectors.kafka_bp import KafkaBandpassCollector
from casm_monitor.collectors.services import ServicesCollector
from casm_monitor.kafka_client import ManagedKafkaConsumer, _serve
from casm_monitor.store import ShardWriter


@pytest.fixture
def ctx(settings, store):
    return CollectorContext(settings=settings, store=store, shards=ShardWriter(store))


def bare_proxy(parent, process=None):
    proxy = ManagedKafkaConsumer.__new__(ManagedKafkaConsumer)
    proxy._lock = threading.RLock()
    proxy._process = process
    proxy._socket = parent
    proxy._timeout_s = 1
    return proxy


@pytest.mark.parametrize("close_fails", [False, True])
def test_worker_protocol_and_idempotent_close(close_fails):
    parent, child = socket.socketpair()
    consumer = Mock()
    consumer.poll.return_value = {"topic": [b"raw Kafka bytes", ("header", b"value")]}
    if close_fails:
        consumer.close.side_effect = RuntimeError("close failed")

    def serve():
        with child:
            _serve(child, lambda **kw: consumer)

    server = threading.Thread(target=serve)
    server.start()
    proxy = bare_proxy(parent)
    try:
        proxy._request("init", ({},), {}, 1)
        assert proxy.poll(timeout_ms=1) == consumer.poll.return_value
        proxy.close()
        proxy.close()
        assert proxy._socket is None
        consumer.close.assert_called_once_with(autocommit=False, timeout_ms=1000)
    finally:
        proxy._dispose()
        server.join(1)
    assert not server.is_alive()


def test_oversized_reply_closes_owned_socket():
    from casm_monitor.kafka_client import MAX_MESSAGE_BYTES

    parent, child = socket.socketpair()
    proxy = bare_proxy(parent)
    with child:
        child.sendall(struct.pack("!I", MAX_MESSAGE_BYTES + 1))
        with pytest.raises(ValueError, match="128 MiB"):
            proxy.poll()
    assert proxy._socket is None


def test_managed_consumer_disables_topic_creation(monkeypatch):
    captured = {}
    process = Mock()
    monkeypatch.setattr("casm_monitor.kafka_client.subprocess.Popen", lambda *a, **kw: process)

    def request(self, method, args, kwargs, timeout):
        if method == "init":
            captured.update(args[0])

    monkeypatch.setattr(ManagedKafkaConsumer, "_request", request)
    consumer = ManagedKafkaConsumer(allow_auto_create_topics=True)
    consumer.close()
    assert captured["allow_auto_create_topics"] is False
    assert captured["group_id"] is None
    assert captured["enable_auto_commit"] is False


def test_spawn_failure_closes_socketpair(monkeypatch):
    before = len(os.listdir("/proc/self/fd"))
    monkeypatch.setattr("casm_monitor.kafka_client.subprocess.Popen", Mock(side_effect=OSError("spawn")))
    with pytest.raises(OSError, match="spawn"):
        ManagedKafkaConsumer()
    assert len(os.listdir("/proc/self/fd")) == before


@pytest.mark.parametrize("partial_reply", [False, True])
def test_deadline_kills_and_reaps_worker_even_with_partial_reply(partial_reply):
    before = len(os.listdir("/proc/self/fd"))
    parent, child = socket.socketpair()
    code = (
        "import signal,socket,struct,sys,time; "
        "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
        "s=socket.socket(fileno=int(sys.argv[1])); s.recv(4096); "
        + ("s.sendall(struct.pack('!I',100)+b'x'); " if partial_reply else "")
        + "time.sleep(30)"
    )
    process = subprocess.Popen([sys.executable, "-c", code, str(child.fileno())],
                               pass_fds=(child.fileno(),))
    child.close()
    proxy = bare_proxy(parent, process)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        proxy._request("poll", (), {}, 0.15)
    assert time.monotonic() - started < 3
    assert process.poll() is not None
    assert proxy._socket is None and proxy._process is None
    assert len(os.listdir("/proc/self/fd")) == before


@pytest.mark.parametrize("options", [{"group_id": "writers"}, {"enable_auto_commit": True}])
def test_managed_consumer_refuses_broker_state(options):
    with pytest.raises(ValueError, match="read-only"):
        ManagedKafkaConsumer(**options)


def test_services_retry_backoff_and_recovery(ctx, monkeypatch):
    from casm_monitor.collectors import services

    clock = [100.0]
    monkeypatch.setattr(services.time, "monotonic", lambda: clock[0])
    constructor = Mock(side_effect=RuntimeError("broker unavailable"))
    monkeypatch.setattr(services, "ManagedKafkaConsumer", constructor)
    collector = ServicesCollector(ctx.settings)
    for expected_delay in (30, 60, 120, 240, 300, 300):
        collector._kafka(ctx)
        assert collector._kafka_retry_at == clock[0] + expected_delay
        attempts = constructor.call_count
        clock[0] += expected_delay - 0.1
        collector._kafka(ctx)
        assert constructor.call_count == attempts
        assert ctx.store.latest_scalar("services.kafka_ok")["value"] == 0
        assert ctx.store.latest_scalar("services.kafka_advancing")["value"] == 0
        clock[0] += 0.1

    consumer = Mock()
    consumer.partitions_for_topic.return_value = {0}
    consumer.end_offsets.side_effect = lambda tps: {tp: 10 for tp in tps}
    constructor.side_effect = None
    constructor.return_value = consumer
    collector._kafka(ctx)
    consumer.close.assert_called_once_with(autocommit=False)
    assert collector._kafka_backoff_s == 30
    assert collector._kafka_retry_at == 0
    assert ctx.store.latest_scalar("services.kafka_ok")["value"] == 1
    assert ctx.store.latest_scalar("services.kafka_error")["value"] == ""


def test_services_metadata_failure_closes_consumer(ctx, monkeypatch):
    consumer = Mock()
    consumer.partitions_for_topic.side_effect = RuntimeError("metadata failed")
    monkeypatch.setattr(
        "casm_monitor.collectors.services.ManagedKafkaConsumer", lambda **kw: consumer
    )
    ServicesCollector(ctx.settings)._kafka(ctx)
    consumer.close.assert_called_once_with(autocommit=False)
    assert ctx.store.latest_scalar("services.kafka_ok")["value"] == 0


@pytest.mark.parametrize("stage", ["assign", "end_offsets", "beginning_offsets", "seek"])
def test_bandpass_setup_failure_closes_local_consumer(ctx, monkeypatch, stage):
    consumer = Mock()
    consumer.end_offsets.side_effect = lambda tps: {tp: 10 for tp in tps}
    consumer.beginning_offsets.side_effect = lambda tps: {tp: 0 for tp in tps}
    getattr(consumer, stage).side_effect = RuntimeError(f"{stage} failed")
    monkeypatch.setattr("casm_monitor.kafka_client.ManagedKafkaConsumer", lambda **kw: consumer)
    collector = KafkaBandpassCollector(ctx.settings)
    assert not collector._connect(ctx)
    assert collector._consumer is None
    consumer.close.assert_called_once_with(autocommit=False)
    assert collector._backoff_until > 0


def test_bandpass_poll_failure_closes_consumer(ctx):
    consumer = Mock()
    consumer.poll.side_effect = RuntimeError("connection lost")
    collector = KafkaBandpassCollector(ctx.settings)
    collector._consumer = consumer
    collector.collect(ctx)
    consumer.close.assert_called_once_with(autocommit=False)
    assert collector._consumer is None


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="Linux FD accounting required")
@pytest.mark.parametrize("blackhole", [False, True])
def test_real_client_repeated_failures_do_not_leak(blackhole):
    """An isolated interpreter bounds even a regression to the original leak.

    The refused port is reserved without listening. The blackhole accepts TCP
    and returns no Kafka response. Neither path can reach a production broker.
    """
    code = textwrap.dedent("""
        import json, logging, os, socket, threading
        from casm_monitor.kafka_client import ManagedKafkaConsumer, KafkaWorkerError
        logging.disable(logging.CRITICAL)
        blackhole = BLACKHOLE
        attempts = int(os.environ.get('CASM_KAFKA_STRESS_ATTEMPTS', '40'))
        stop = threading.Event()
        peers = []
        with socket.socket() as guard:
            guard.bind(('127.0.0.1', 0))
            endpoint = '127.0.0.1:%d' % guard.getsockname()[1]
            if blackhole:
                guard.listen()
                guard.settimeout(0.05)
                def accept():
                    while not stop.is_set():
                        try:
                            peer, _ = guard.accept()
                            peers.append(peer)
                        except socket.timeout:
                            pass
                server = threading.Thread(target=accept)
                server.start()
            def counts():
                # Ignore the test server's accepted endpoints, not client FDs.
                return [len(os.listdir('/proc/self/fd')) - len(peers),
                        threading.active_count()]
            before = counts()
            maximum = before[:]
            try:
                for i in range(attempts):
                    try:
                        ManagedKafkaConsumer(bootstrap_servers=endpoint,
                            bootstrap_timeout_ms=50, request_timeout_ms=1000)
                    except KafkaWorkerError as exc:
                        assert 'KafkaTimeoutError' in str(exc), str(exc)
                    else:
                        raise AssertionError('Unexpected successful bootstrap')
                    after = counts()
                    maximum = [max(a, b) for a, b in zip(maximum, after)]
                    assert after == before, (i, before, after)
                print(json.dumps(dict(attempts=attempts, before=before, after=after,
                                      maximum=maximum, blackhole=blackhole)))
            finally:
                stop.set()
                if blackhole:
                    server.join(1)
                for peer in peers:
                    peer.close()
    """).replace("BLACKHOLE", repr(blackhole))
    attempts = int(os.environ.get("CASM_KAFKA_STRESS_ATTEMPTS", "40"))
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            timeout=max(55, attempts))
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    print(json.dumps(report))
    assert report["before"] == report["after"] == report["maximum"]
