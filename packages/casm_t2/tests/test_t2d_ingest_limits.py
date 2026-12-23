"""Ingest guards: t2d listens on loopback unless told otherwise, and drops an
over-size batch without stopping."""

import asyncio
from pathlib import Path

import pytest
import yaml

from conftest import FakeReader, FakeWriter, make_payload
from casm_t2.apps import t2d

EXAMPLE_YAML = Path(__file__).resolve().parents[1] / "config" / "t2d.example.yaml"


def stream(payload: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(payload)
    reader.feed_eof()
    return reader


def test_read_batch_stops_past_the_cap():
    async def run():
        payload = b"x" * (3 * t2d.READ_CHUNK_BYTES + 5)
        assert await t2d.read_batch(stream(payload), len(payload)) == payload
        assert await t2d.read_batch(stream(payload), len(payload) - 1) is None
        assert await t2d.read_batch(stream(b""), 10) == b""
    asyncio.run(run())


def test_oversize_batch_is_dropped_and_the_next_one_counts(daemon, make_cand, caplog):
    small = make_payload([make_cand(beam=b) for b in range(3)])
    d = daemon(max_batch_bytes=len(small))
    big = make_payload([make_cand(beam=b) for b in range(50)])

    async def run():
        d._spawn = lambda coro: coro.close()
        await d._handle(FakeReader(big), FakeWriter(), job=2)
        assert (d.n_batches, d.n_oversize_batches, dict(d.pending)) == (0, 1, {})
        await d._handle(FakeReader(small), FakeWriter(), job=2)

    with caplog.at_level("WARNING", logger="t2d"):
        asyncio.run(run())
    assert (d.n_batches, d.n_cands, d.n_oversize_batches) == (1, 3, 1)
    assert "dropped a batch from job 2 over max_batch_bytes" in caplog.text


def test_default_cap_is_far_above_a_full_hella_batch(daemon, make_cand):
    # 10,000 candidates is hella's most per job per gulp.
    full = make_payload([make_cand(snr=123.456, samp=99_999_999, dm=1999.99, dm_idx=1999, beam=511)] * 10_000)
    d = daemon()
    assert d.max_batch_bytes == t2d.DEFAULT_MAX_BATCH_BYTES >= 10 * len(full)


@pytest.mark.parametrize("cfg,host", [({}, "127.0.0.1"), ({"listen_host": "192.0.2.1"}, "192.0.2.1")])
def test_listen_host_defaults_to_loopback(daemon, monkeypatch, cfg, host):
    bound = []

    async def start_server(handler, host_, port):
        bound.append((host_, port))
        raise RuntimeError("stop")

    monkeypatch.setattr(t2d.asyncio, "start_server", start_server)
    d = daemon(ports=[40001], **cfg)
    with pytest.raises(RuntimeError, match="stop"):
        asyncio.run(d.serve())
    assert bound == [(host, 40001)]


def test_example_config_is_safe_to_start():
    cfg = yaml.safe_load(EXAMPLE_YAML.read_text())
    assert cfg["listen_host"] == "127.0.0.1"
    assert cfg["shadow"] is True and cfg["dumps_enabled"] is False
    assert cfg["max_batch_bytes"] == t2d.DEFAULT_MAX_BATCH_BYTES
    icfg = cfg["injection"]
    assert icfg["enabled"] is False
    assert icfg["replay"]["post"] == "never"
    assert icfg["slack"]["enabled"] is False
