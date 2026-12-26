"""Bound Kafka resources to a single owned subprocess per consumer.

kafka-python 3.0.11 leaks a thread on failed eager bootstrap, and some failed
sockets depend on cyclic garbage collection even after explicit client close.
Keep this dependency out of the shared collector process. A failed operation
closes, terminates and reaps its worker before another attempt is permitted.
The private inherited socket carries Python records, never broker-supplied
pickle data. No listener, database handle or consumer group is created here.
"""

from __future__ import annotations

import logging
import os
import pickle
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any

log = logging.getLogger(__name__)
KAFKA_VERSION = "3.0.11"
BOOTSTRAP_TIMEOUT_MS = 5000
MAX_MESSAGE_BYTES = 128 * 1024 * 1024
METHODS = frozenset({"assign", "end_offsets", "beginning_offsets", "seek",
                     "poll", "partitions_for_topic"})


class KafkaWorkerError(RuntimeError):
    """The isolated consumer failed or exceeded its request deadline."""


def _remaining(sock: socket.socket, deadline: float | None) -> None:
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Kafka worker deadline exceeded")
        sock.settimeout(remaining)


def _send(sock: socket.socket, value: Any, deadline: float | None = None) -> None:
    payload = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    if len(payload) > MAX_MESSAGE_BYTES:
        raise ValueError("Kafka worker response exceeds 128 MiB")
    _remaining(sock, deadline)
    sock.sendall(struct.pack("!I", len(payload)))
    _remaining(sock, deadline)
    sock.sendall(payload)


def _receive(sock: socket.socket, deadline: float | None = None) -> Any:
    def exact(size: int) -> bytearray:
        data = bytearray(size)
        view = memoryview(data)
        offset = 0
        while offset < size:
            _remaining(sock, deadline)
            count = sock.recv_into(view[offset:])
            if count == 0:
                raise EOFError("Kafka worker disconnected")
            offset += count
        return data

    size = struct.unpack("!I", exact(4))[0]
    if size > MAX_MESSAGE_BYTES:
        raise ValueError("Kafka worker response exceeds 128 MiB")
    return pickle.loads(exact(size))


class ManagedKafkaConsumer:
    """Read-only Kafka consumer proxy with bounded requests and owned lifetime.

    One private socket and one child belong to this object. Calls are serial.
    Closing or failing a call releases both, including a half-built consumer.
    The subprocess uses exec, not forked Python state from a collector thread.
    """

    def __init__(self, **configs: Any) -> None:
        if configs.get("group_id") is not None or configs.get("enable_auto_commit", False):
            raise ValueError("Monitor Kafka consumers must be group-less and read-only")
        if "kafka_client" in configs:
            raise ValueError("Monitor owns the Kafka worker configuration")
        configs.setdefault("bootstrap_timeout_ms", BOOTSTRAP_TIMEOUT_MS)
        configs.setdefault("request_timeout_ms", 15000)
        configs.update(group_id=None, enable_auto_commit=False, allow_auto_create_topics=False)
        self._timeout_s = configs["request_timeout_ms"] / 1000 + 3
        self._lock = threading.RLock()
        self._process: subprocess.Popen | None = None
        self._socket: socket.socket | None = None
        parent, child = socket.socketpair()
        self._socket = parent
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-m", "casm_monitor.kafka_client", str(child.fileno())],
                pass_fds=(child.fileno(),), close_fds=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            child.close()
            self._request("init", (configs,), {}, configs["bootstrap_timeout_ms"] / 1000 + 3)
        except BaseException:
            self._dispose()
            raise
        finally:
            child.close()

    def __getattr__(self, name: str) -> Any:
        if name not in METHODS:
            raise AttributeError(name)

        def call(*args: Any, **kwargs: Any) -> Any:
            return self._request(name, args, kwargs, self._timeout_s)

        return call

    def _request(self, method: str, args: tuple, kwargs: dict, timeout: float) -> Any:
        with self._lock:
            if self._socket is None:
                raise KafkaWorkerError("Kafka worker is closed")
            try:
                deadline = time.monotonic() + timeout
                _send(self._socket, (method, args, kwargs), deadline)
                ok, result = _receive(self._socket, deadline)
                if not ok:
                    raise KafkaWorkerError(result)
                return result
            except BaseException:
                self._dispose()
                raise

    def _dispose(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None
        process = self._process
        if process is not None:
            if process.poll() is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
            self._process = None

    def close(self, autocommit: bool = False) -> None:
        if autocommit:
            raise ValueError("Monitor Kafka consumers never commit offsets")
        with self._lock:
            try:
                if self._socket is not None:
                    self._request("close", (), {}, 2.0)
            except Exception:
                log.warning("Kafka worker close failed; worker terminated", exc_info=True)
            finally:
                self._dispose()


def _serve(sock: socket.socket, factory: Any) -> None:
    """One worker session. Any operation error ends this consumer's lifetime."""
    consumer = None
    while True:
        method, args, kwargs = _receive(sock)
        try:
            if method == "init" and consumer is None:
                consumer = factory(**args[0])
                result = None
            elif consumer is None:
                raise ValueError("Kafka worker is not initialized")
            elif method == "close":
                consumer.close(autocommit=False, timeout_ms=1000)
                result = None
            elif method in METHODS:
                result = getattr(consumer, method)(*args, **kwargs)
            else:
                raise ValueError("Unsupported Kafka worker operation")
        except Exception as exc:
            _send(sock, (False, f"{type(exc).__name__}: {exc}"[:2000]))
            return
        _send(sock, (True, result))
        if method == "close":
            return


def _main(fd: int) -> None:
    # Exit even if the dependency leaked a thread or has a broken exit hook.
    # The parent separately enforces deadlines and terminate/kill/wait.
    try:
        with socket.socket(fileno=fd) as sock:
            def create(**configs: Any) -> Any:
                from kafka import KafkaConsumer, __version__

                if __version__ != KAFKA_VERSION:
                    raise RuntimeError(f"Expected kafka-python {KAFKA_VERSION}, found {__version__}")
                return KafkaConsumer(**configs)

            _serve(sock, create)
    finally:
        os._exit(0)


if __name__ == "__main__":  # pragma: no cover - exercised by subprocess tests
    _main(int(sys.argv[1]))
