"""Collector runner isolation plus the pure parsers of each collector."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
import time

import pytest

from casm_monitor.collectors import CollectorContext, HellaCollector
from casm_monitor.collectors.base import Collector
from casm_monitor.collectors.hella import parse_cfg_files, parse_hella_cfg, split_marked
from casm_monitor.collectors.nodes import DisksCollector, StoreCollector
from casm_monitor.collectors.obs import parse_daemon_status, parse_ps
from casm_monitor.collectors.runner import CollectorRunner, default_collectors
from casm_monitor.collectors.services import SnapGatewayCollector, snap_gateway_interval_s
from casm_monitor.collectors.weights import (
    WeightsCollector,
    ledger_weights_basename,
    read_last_ledger_row,
)
from casm_monitor.store import ShardWriter, Store


HELLA_CFG = """OUTPUT BOTH
OUTPUTPATH /example/candidates/cands_2026-09-04-16:42:39.dat.0
HOST 198.51.100.11
PORT 40001
DM_MIN 20
DM_MAX 1000
WIDTH_MIN 1
WIDTH_MAX 128
SNR 15
OUTPUT_BANDPASS 0
NBEAM 64
GPU 2
BEAM0 0
"""

LMC_REPLY = (
    "<lmc_reply><daemons_state>running</daemons_state>"
    "<area name='control' id='-1'><daemon type='server' name='casm_tcs'>True</daemon></area>"
    "<area name='antenna' id='0'><daemon type='stream' name='casm_ant_recv'>True</daemon>"
    "<daemon type='stream' name='casm_bfcorr'>False</daemon></area></lmc_reply>"
)

# Synthetic command lines include a
# /bin/sh numactl wrapper, and medusa also runs python daemons of the same name.
PS_OUTPUT = """/bin/sh -c numactl -C 47 --membind=0 -- casm_corr_dump -b 32 -f 3072 -i 128 -k b000 -o /example/vis//2026-09-04-16:43:47.dat -n 32
casm_corr_dump -b 32 -f 3072 -i 128 -k b000 -o /example/vis//2026-09-04-16:43:47.dat -n 32
/bin/sh -c numactl -C 3,4 --membind=0 -- casm_bfcorr -a 64 -f 512 -i a000 --sub_incoh -m bf --bf_out a00c --bf_scale_factor 8
casm_bfcorr -a 64 -f 512 -i a000 -m corr --sub_incoh -t 2048 -d 0 -m bf --bf_out a00c --bf_weights a024 --bf_scale_factor 8
casm_bfcorr -a 64 -f 512 -i a002 -m corr --sub_incoh -t 2048 -d 1 -m bf --bf_out a00e --bf_weights a026 --bf_scale_factor 8
python /example/bin/casm_bfcorr.py 0 bf_proc
/bin/sh -c numactl -C 21,22 --membind=0 -- /example/bin/hella_fork_wrapper.sh -c /example/hella/hella_0.cfg
/example/bin/casm_hella_refactored -c /example/hella/hella_0.cfg
/example/bin/casm_hella_refactored -c /example/hella/hella_1.cfg
python /example/bin/casm_hella.py 2 bf_proc
"""


# -- parsers ------------------------------------------------------------
def test_parse_hella_cfg():
    cfg = parse_hella_cfg(HELLA_CFG)
    assert cfg["SNR"] == "15" and cfg["DM_MIN"] == "20"
    assert cfg["OUTPUTPATH"].endswith(".dat.0")


def test_parse_cfg_files_keys_on_the_filename():
    """Parse each file once and derive the job ID from its filename."""
    files = {
        "/example/hella/hella_0.cfg": HELLA_CFG,
        "/example/hella/hella_3.cfg": HELLA_CFG.replace(".dat.0", ".dat.3").replace("SNR 15", "SNR 12"),
    }
    blocks = parse_cfg_files(files)
    assert sorted(blocks) == [0, 3]
    assert blocks[0]["SNR"] == "15" and blocks[3]["SNR"] == "12"
    # every key of every file survives (a concatenation split on 'OUTPUT '
    # merged these into one block)
    assert blocks[3]["OUTPUT_BANDPASS"] == "0" and blocks[3]["OUTPUT"] == "BOTH"


def config_files(jobs):
    return {f"/example/hella/hella_{i}.cfg": HELLA_CFG.replace(".dat.0", f".dat.{i}").replace("BEAM0 0", f"BEAM0 {64*i}")
            for i in jobs}


def marked_configs():
    return "".join(f"=== {path}\n{text}" for path, text in config_files(range(4, 8)).items())


def test_parse_local_cfg_fixtures():
    files = config_files(range(4))
    blocks = parse_cfg_files(files)
    assert sorted(blocks) == [0, 1, 2, 3]
    assert {b["SNR"] for b in blocks.values()} == {"15"}
    assert {b["DM_MIN"] for b in blocks.values()} == {"20"}
    assert [blocks[j]["OUTPUTPATH"].rsplit(".", 1)[-1] for j in sorted(blocks)] == list("0123")
    assert [blocks[j]["BEAM0"] for j in sorted(blocks)] == ["0", "64", "128", "192"]


def test_parse_live_secondary_marked_fixture():
    """The remote ssh read (``=== <file>`` markers): jobs 4-7, same thresholds."""
    text = marked_configs()
    files = split_marked(text)
    assert sorted(files) == [f"/example/hella/hella_{i}.cfg" for i in (4, 5, 6, 7)]
    blocks = parse_cfg_files(files)
    assert sorted(blocks) == [4, 5, 6, 7]
    assert {b["SNR"] for b in blocks.values()} == {"15"}
    assert {b["DM_MIN"] for b in blocks.values()} == {"20"}
    assert [blocks[j]["BEAM0"] for j in sorted(blocks)] == ["256", "320", "384", "448"]


def test_parse_daemon_status():
    status = parse_daemon_status(LMC_REPLY)
    assert status["daemons_state"] == "running"
    assert status["up"] == 2 and status["down"] == 1
    assert status["daemons"]["antenna[0].casm_bfcorr"] is False


def test_parse_ps():
    info = parse_ps(PS_OUTPUT)
    assert info["utc_start"] == "2026-09-04-16:43:47"
    assert info["sub_incoh"] == 1  # all searching bfcorr processes carry the flag
    assert info["n_bfcorr"] == 2 and info["n_sub_incoh"] == 2
    assert info["bf_scale_factor"] == 8.0
    assert info["n_hella"] == 2  # the two search binaries, not wrappers or .py
    assert info["n_corr_dump"] == 1


def test_parse_ps_with_wrappers():
    text = PS_OUTPUT + "\n".join(
        line.replace("hella_0.cfg", "hella_2.cfg").replace("hella_1.cfg", "hella_3.cfg")
        for line in PS_OUTPUT.splitlines()
        if "hella" in line or line.startswith("casm_bfcorr -a 64 -f 512 -i a002")
    )
    info = parse_ps(text)
    assert info["utc_start"] == "2026-09-04-16:43:47"
    assert info["n_corr_dump"] == 1  # the binary, not its /bin/sh numactl wrapper
    assert info["n_bfcorr"] == 3 and info["n_sub_incoh"] == 3 and info["sub_incoh"] == 1
    assert info["bf_scale_factor"] == 8.0
    # four search binaries; the four fork wrappers and the four casm_hella.py
    # medusa daemons must not be counted
    assert info["n_hella"] == 4


def test_parse_ps_partial_sub_incoh():
    text = PS_OUTPUT.replace(
        "casm_bfcorr -a 64 -f 512 -i a002 -m corr --sub_incoh",
        "casm_bfcorr -a 64 -f 512 -i a002 -m corr",
    )
    info = parse_ps(text)
    assert info["n_bfcorr"] == 2 and info["n_sub_incoh"] == 1
    assert info["sub_incoh"] == 0


def test_ledger_row_parsing(tmp_path):
    csv_path = tmp_path / "deployed_weights.csv"
    csv_path.write_text(
        "date_deployed,weights_file,cal_file,n_ant_set,n_ant_live,threshold,amplitude,notes\n"
        "2026-08-31 23:39:32 UTC,/a/w_aug31.h5 (+ ib_aug31.h5),/a/cal_aug30.h5,17,17,1,uniform,\"multi\nline note\"\n"
        "2026-09-04 08:42:33 UTC,/b/w_sep04.h5 (+ ib_sep04.h5),/b/cal_sep03.h5,17,17,1,uniform,\"note\"\n"
    )
    row = read_last_ledger_row(csv_path)
    assert row["date_deployed"].startswith("2026-09-04")
    assert ledger_weights_basename(row) == "w_sep04.h5"
    assert read_last_ledger_row(tmp_path / "missing.csv") is None


# -- runner isolation ---------------------------------------------------
class GoodCollector(Collector):
    name = "good"

    def __init__(self, settings):
        super().__init__(settings, cadence_s=0.01)
        self.calls = 0

    def collect(self, ctx: CollectorContext) -> None:
        self.calls += 1
        ctx.scalar("good.value", float(self.calls))


class BadCollector(Collector):
    name = "bad"

    def __init__(self, settings):
        super().__init__(settings, cadence_s=0.01)

    def collect(self, ctx: CollectorContext) -> None:
        raise RuntimeError("collector exploded")


class SlowCollector(Collector):
    name = "slow"
    timeout_s = 0.05

    def __init__(self, settings):
        super().__init__(settings, cadence_s=0.01)

    def collect(self, ctx: CollectorContext) -> None:
        time.sleep(1.0)


def test_failing_collector_does_not_stop_others(settings, store: Store):
    good, bad, slow = GoodCollector(settings), BadCollector(settings), SlowCollector(settings)
    runner = CollectorRunner(settings, [good, bad, slow], store=store)

    async def three_passes():
        for _ in range(3):
            for collector in runner.collectors:
                await runner.run_once(collector)

    asyncio.run(three_passes())

    assert good.calls == 3
    assert store.latest_scalar("good.value")["value"] == 3.0
    hb = store.heartbeats()
    assert hb["good"]["last_ok"] is not None
    assert "collector exploded" in hb["bad"]["last_err"]
    assert "timeout" in hb["slow"]["last_err"]
    # a collector_ok scalar per collector, 0 for the broken ones
    oks = {
        r["tags"]: r["value"]
        for r in store.query("SELECT tags, value FROM scalars WHERE name = 'collector_ok'")
    }
    assert '{"collector": "good"}' in oks and oks['{"collector": "good"}'] == 1
    assert oks['{"collector": "bad"}'] == 0
    # three consecutive failures -> exactly one error event for the raiser
    failing = store.events(kind="collector_failing")
    assert {e["subject"] for e in failing} == {"bad"}
    assert all(e["severity"] == "error" for e in failing)
    assert len(failing) == 1
    # 'slow' timed out once and was then SKIPPED (its thread was still alive),
    # so it never got a second and third failure. This tests the overlap guard.
    assert "timeout" in hb["slow"]["last_err"]
    assert [e["subject"] for e in store.events(kind="collector_overlap")] == ["slow"]
    runner.close()


def test_on_change_emits_only_on_change(settings, store: Store):
    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    assert ctx.on_change("obs.utc_start", "A", kind="obs_restart") is False  # first sighting
    assert ctx.on_change("obs.utc_start", "A", kind="obs_restart") is False
    assert ctx.on_change("obs.utc_start", "B", kind="obs_restart") is True
    events = store.events(kind="obs_restart")
    assert len(events) == 1
    assert events[0]["detail"]["from"] == "A" and events[0]["detail"]["to"] == "B"


def test_default_collector_set_names(settings):
    names = [c.name for c in default_collectors(settings)]
    assert names == [
        "obs",
        "hella",
        "hella_secondary",
        "hella_runtime_local",
        "hella_runtime_remote",
        "services",
        "kafka_bp",
        "snap_gateway",
        "disks",
        "gpus",
        "weights",
        "sky",
        "snapread",
        "vis",
        "search",
        "figures",
        "store",
    ]


def test_snap_gateway_probe_is_rate_limited(settings, store: Store, monkeypatch):
    """The hourly guard is persisted, so no restart loop can hammer the SNAP gateway."""
    calls: list[list[str]] = []

    def fake_run(cmd, timeout=10.0):
        calls.append(cmd)
        return 0, "", ""

    monkeypatch.setattr("casm_monitor.collectors.services.run", fake_run)
    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    collector = SnapGatewayCollector(settings)
    collector.collect(ctx)
    collector.collect(ctx)
    collector.collect(ctx)
    assert len(calls) == 1
    assert calls[0][:3] == ["ssh", "-o", "BatchMode=yes"]
    assert store.latest_scalar("services.snap_gateway_ok")["value"] == 1

    # only after the interval has passed does a second probe happen
    store.set_watermark(settings.snap_gateway_ssh, "last_probe_ts", time.time() - 2 * 3600.0)
    collector.collect(ctx)
    assert len(calls) == 2


def test_snap_gateway_interval_is_clamped_to_an_hour(settings, store: Store, monkeypatch):
    """A config asking for a 1 s interval still cannot probe more than hourly."""
    impatient = dataclasses.replace(settings, snap_gateway_min_interval_s=1.0)
    assert snap_gateway_interval_s(impatient) == 3600.0

    calls: list[list[str]] = []
    monkeypatch.setattr(
        "casm_monitor.collectors.services.run",
        lambda cmd, timeout=10.0: (calls.append(cmd), (0, "", ""))[1],
    )
    ctx = CollectorContext(settings=impatient, store=store, shards=ShardWriter(store))
    collector = SnapGatewayCollector(impatient)
    collector.collect(ctx)
    store.set_watermark(settings.snap_gateway_ssh, "last_probe_ts", time.time() - 120.0)  # 2 min ago
    collector.collect(ctx)
    assert len(calls) == 1


def test_snap_gateway_slot_is_taken_atomically(settings, store: Store, monkeypatch):
    """Two collector instances racing on one store: exactly one probe."""
    calls: list[float] = []
    barrier = threading.Barrier(2)

    def fake_run(cmd, timeout=10.0):
        calls.append(time.time())
        return 0, "", ""

    monkeypatch.setattr("casm_monitor.collectors.services.run", fake_run)

    def probe():
        collector = SnapGatewayCollector(settings)
        ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
        barrier.wait(timeout=10)
        collector.collect(ctx)

    threads = [threading.Thread(target=probe) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert len(calls) == 1


def test_disks_and_store_collectors_run_locally(settings, store: Store, tmp_path):
    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    local = dataclasses.replace(settings, disks=(str(tmp_path),))
    DisksCollector(local).collect(
        CollectorContext(settings=local, store=store, shards=ShardWriter(store))
    )
    from casm_monitor.collectors.nodes import _key

    assert store.latest_scalar(f"disk.{_key(str(tmp_path))}.pct_used")["value"] >= 0.0

    StoreCollector(settings).collect(ctx)
    assert store.latest_scalar("store.sqlite_bytes")["value"] > 0
    assert store.latest_scalar("store.shards")["value"] == 0


def test_hella_collector_reads_local_cfgs(settings, store: Store, tmp_path, monkeypatch):
    from casm_monitor.web.search import node_for_job
    from casm_monitor.web.status import hella_items

    monkeypatch.setenv("CASM_PRIMARY_LABEL", "west")
    collector = HellaCollector(settings)
    assert collector.local and node_for_job(0) == collector.node == "west"
    assert hella_items()[0].scalar == "hella.west.snr"
    monkeypatch.setattr(collector, "_read", lambda: parse_cfg_files({"/example/hella/hella_0.cfg": HELLA_CFG}))
    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    collector.collect(ctx)
    assert store.latest_scalar("hella.west.snr")["value"] == 15.0
    assert store.latest_scalar("hella.west.dm_min")["value"] == 20.0
    assert store.latest_scalar("hella.west.n_jobs")["value"] == 1


def test_hella_secondary_failure_is_tolerated(settings, store: Store, monkeypatch):
    collector = HellaCollector(settings, node="remote")
    def boom():
        raise RuntimeError("ssh remote.example failed")
    monkeypatch.setattr(collector, "_read", boom)
    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    collector.collect(ctx)  # must not raise
    assert store.latest_scalar("hella.remote.n_jobs")["value"] == 0
    assert store.events(kind="hella_cfg_unavailable")


def test_hella_unset_config_dir_is_reported(settings, store: Store, monkeypatch, tmp_path):
    site = tmp_path / "site.toml"
    site.write_text('primary_label = "local"\n')
    monkeypatch.setenv("CASM_SITE_CONFIG", str(site))
    monkeypatch.delenv("CASM_HELLA_CONFIG_DIR", raising=False)
    collector = HellaCollector(settings, node="local")
    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    collector.collect(ctx)
    assert store.latest_scalar("hella.local.n_jobs")["value"] == 0
    error = store.events(kind="hella_cfg_unavailable")[0]["detail"]["error"]
    assert "hella_config_dir" in error
    assert str(site) not in error


def test_hella_secondary_uses_the_marked_ssh_read(settings, store: Store, monkeypatch):
    """remote is read with the per-file marker command and parsed per file."""
    captured: dict[str, list[str]] = {}
    text = marked_configs()

    def fake_run(cmd, timeout=10.0):
        captured["cmd"] = cmd
        return 0, text, ""

    monkeypatch.setattr("casm_monitor.collectors.hella.run", fake_run)
    collector = HellaCollector(settings, node="remote")
    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    collector.collect(ctx)
    assert 'for f in /example/hella/hella_*.cfg' in captured["cmd"][-1]
    assert store.latest_scalar("hella.remote.n_jobs")["value"] == 4
    assert store.latest_scalar("hella.remote.jobs")["value"] == "4,5,6,7"
    assert store.latest_scalar("hella.remote.snr")["value"] == 15.0
    assert store.latest_scalar("hella.remote.dm_min")["value"] == 20.0


# -- overlap guard ------------------------------------------------------
def test_timed_out_collector_is_not_started_again(settings, store: Store):
    """A collector still in its thread is skipped, not launched a second time."""

    class Stuck(Collector):
        name = "stuck"
        timeout_s = 0.05

        def __init__(self, s):
            super().__init__(s, cadence_s=0.01)
            self.entered = 0
            self.release = threading.Event()

        def collect(self, ctx: CollectorContext) -> None:
            self.entered += 1
            self.release.wait(timeout=10)

    stuck = Stuck(settings)
    runner = CollectorRunner(settings, [stuck], store=store)

    async def two_passes():
        assert await runner.run_once(stuck) is False  # timeout
        assert await runner.run_once(stuck) is False  # skipped, thread alive

    try:
        asyncio.run(two_passes())
        assert stuck.entered == 1
        overlaps = [
            r["value"]
            for r in store.query("SELECT value FROM scalars WHERE name = 'collector_overlap'")
        ]
        assert overlaps == [1]
        assert [e["subject"] for e in store.events(kind="collector_overlap")] == ["stuck"]

        # once the thread finishes, the collector runs again
        stuck.release.set()
        for _ in range(100):
            if runner._inflight["stuck"].done():
                break
            time.sleep(0.05)
        asyncio.run(runner.run_once(stuck))
        assert stuck.entered == 2
    finally:
        stuck.release.set()
        runner.close()


def test_t2d_port_comes_from_the_t2d_yaml(settings, store: Store, tmp_path, monkeypatch):
    from casm_monitor.collectors import services

    t2d_yaml = tmp_path / "t2d.yaml"
    t2d_yaml.write_text("ports: [40001, 40002]\n")
    monkeypatch.setenv("CASM_T2_CONFIG", str(t2d_yaml))
    assert services.t2d_port() == 40001

    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    collector = services.ServicesCollector(settings)
    monkeypatch.setattr(services, "run", lambda cmd, timeout=10.0: (0, "4242\n", ""))
    monkeypatch.setattr(services, "_listening_ports", lambda: {40001})
    collector._t2d(ctx)
    assert store.latest_scalar("services.t2d_ok")["value"] == 1

    # No ports in the YAML: t2d cannot be checked and reads as down.
    t2d_yaml.write_text("listen_host: 0.0.0.0\n")
    assert services.t2d_port() is None
    collector._t2d(ctx)
    assert store.latest_scalar("services.t2d_port_listening")["value"] == 0



def test_missing_site_value_skips_only_that_check(settings, store: Store, tmp_path, monkeypatch):
    from casm_monitor.collectors import services

    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    collector = services.ServicesCollector(settings)
    monkeypatch.setattr(services.ServicesCollector, "_kafka", lambda self, ctx: ctx.scalar("services.kafka_ok", 1))
    monkeypatch.setattr(services, "run", lambda cmd, timeout=10.0: (0, "4242\n", ""))
    monkeypatch.setattr(services, "_listening_ports", lambda: {40001})
    t2d_yaml = tmp_path / "t2d.yaml"
    t2d_yaml.write_text("ports: [40001]\n")
    monkeypatch.setenv("CASM_T2_CONFIG", str(t2d_yaml))
    monkeypatch.delenv("CASM_LMC_PORT", raising=False)

    # The site file has no lmc_port, which the redis check reads from it.
    collector.collect(ctx)
    assert store.latest_scalar("services.redis_unavailable")["value"] == "site value 'lmc_port' is not set"
    assert store.latest_scalar("services.redis_ok") is None
    assert store.latest_scalar("services.t2d_ok")["value"] == 1
    assert store.latest_scalar("services.t2d_unavailable")["value"] == ""

    # Now t2_config is missing too: t2d is skipped, kafka still runs.
    monkeypatch.delenv("CASM_T2_CONFIG")
    (tmp_path / "empty.toml").write_text("")
    monkeypatch.setenv("CASM_SITE_CONFIG", str(tmp_path / "empty.toml"))
    collector.collect(ctx)
    assert store.latest_scalar("services.t2d_unavailable")["value"] == "site value 't2_config' is not set"
    assert len(store.query("SELECT 1 FROM scalars WHERE name = 'services.kafka_ok'")) == 2
    # The empty site file also drops primary_host, which redis now reports.
    assert store.latest_scalar("services.redis_unavailable")["value"] == "site value 'primary_host' is not set"
    assert sorted(e["subject"] for e in store.events(kind="service_unavailable")) == ["redis", "t2d"]

# -- kafka / weights conclusions ---------------------------------------
def test_kafka_ok_requires_every_topic(settings, store: Store, monkeypatch):
    """kafka_ok stays 0 while a configured topic has no end offsets."""
    from casm_monitor.collectors.services import ServicesCollector

    ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store))
    collector = ServicesCollector(settings)

    class FakeConsumer:
        def __init__(self, offsets):
            self._offsets = offsets

        def partitions_for_topic(self, topic):
            return {0} if topic in self._offsets else set()

        def end_offsets(self, tps):
            return {tp: self._offsets[tp.topic] for tp in tps}

        def close(self, autocommit=False):
            pass

    def install(offsets):
        import sys
        import types

        module = types.ModuleType("kafka")
        monkeypatch.setattr(
            "casm_monitor.collectors.services.ManagedKafkaConsumer",
            lambda **_kw: FakeConsumer(offsets),
        )
        module.TopicPartition = lambda topic, p: type(
            "TP", (), {"topic": topic, "partition": p, "__hash__": lambda s: hash((topic, p))}
        )()
        monkeypatch.setitem(sys.modules, "kafka", module)

    topics = list(settings.kafka_topics)
    install({topics[0]: 10, topics[1]: 20})  # third topic missing
    collector._kafka(ctx)
    assert store.latest_scalar("services.kafka_ok")["value"] == 0
    assert topics[2] in store.latest_scalar("services.kafka_topics_missing")["value"]

    install({topics[0]: 11, topics[1]: 21, topics[2]: 31})
    collector._kafka(ctx)
    assert store.latest_scalar("services.kafka_ok")["value"] == 1

    # one topic stops moving: it is named, the other two stay advancing
    install({topics[0]: 12, topics[1]: 21, topics[2]: 32})
    collector._kafka(ctx)
    assert store.latest_scalar("services.kafka_advancing")["value"] == 0
    assert store.latest_scalar("services.kafka_stalled_topic")["value"] == topics[1]
    assert store.latest_scalar(f"kafka.{topics[0]}.advancing")["value"] == 1


def test_weights_missing_product_is_flagged_not_substituted(settings, store: Store, tmp_path):
    """A live event naming a product the registry lacks is a mismatch."""
    registry = tmp_path / "registry"
    (registry / "products").mkdir(parents=True)
    (registry / "products" / "OTHER0101.json").write_text(
        json.dumps({"product_id": "OTHER0101", "h5_path": "/a/newest.h5", "recorded_utc": "2026-09-07T00:00:00Z"})
    )
    (registry / "live_events.jsonl").write_text(
        json.dumps({"utc": "2026-09-08T00:00:00Z", "product_id": "GONE0908", "source": "deploy"}) + "\n"
    )
    local = dataclasses.replace(settings, registry_dir=registry)
    ctx = CollectorContext(settings=local, store=store, shards=ShardWriter(store))
    WeightsCollector(local).collect(ctx)

    assert store.latest_scalar("weights.product_missing")["value"] == 1
    assert store.latest_scalar("weights.registry_mismatch")["value"] == 1
    assert store.latest_scalar("weights.product_source")["value"] == "missing"
    # never the newest unrelated product
    assert store.latest_scalar("weights.product_id")["value"] == "unknown"
    assert store.latest_scalar("weights.weights_file")["value"] == "unknown"
    assert store.events(kind="registry_product_missing")[0]["detail"]["product_id"] == "GONE0908"
