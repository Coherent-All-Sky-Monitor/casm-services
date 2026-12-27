"""T2 daemon: ingest, cluster, classify, trigger, record.

Owns the eight TCP ports hella publishes to, coalesces the jobs' batches per
gulp, clusters each gulp with DBSCAN, and runs every cluster through the
decision chain:

    injection match -> beam veto -> wide-beam RFI cut -> beam-occupancy
    veto -> SNR tier -> trigger budgets + disk guard -> dump + trigger card

Each dump daemon reads 28 s behind its ring writer, and T2 sees a candidate
about 61 s after its data stamp by the host clock (stamps trail the host).
With ``trigger.fast_path`` on, trigger-worthy candidates are evaluated per batch
on cheap per-trial thresholds and the dump fires at once; the clustering path
then recognises the same event, reuses its name, back-fills cluster_id and
enriches the trigger card. The post-cluster path is the fallback and the audit
trail. Strict cluster-first (fast_path off) records ring-window misses as
refused_daemon instead.

Everything lands in the SQLite event DB: tiered clusters with their event names,
per-gulp funnel statistics, and an audit row for every trigger decision
including refusals. Per-kind token buckets cap intensity and voltage dumps per
day and any trigger whose target filesystem is low is refused. Injections are
matched against the ledger and never trigger.

Storm defences, both counted per gulp in gulp_stats: ``veto_widths`` drops whole
boxcar-width indices at parse time, ``max_cands_per_gulp`` bounds what reaches
DBSCAN with a per-beam S/N quota then a global truncation with a per-beam floor.
Without them a storm gulp of 80,000 trials takes DBSCAN 83-137 s against an
8.7 s real-time budget and ingest stalls.

Service settings come from t2d.yaml. ``--shadow`` runs the full chain without
dump commands or trigger cards; ``dumps_enabled: false`` is the same
suppression as a persistent key, recorded as 'suppressed_commissioning'. A YAML
without ``shadow`` or ``dumps_enabled`` runs in shadow mode with dumps off.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import contextlib
import dataclasses
import functools
import heapq
import json
import logging
import math
import os
import shlex
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

from casm_io.site import site_path, site_value

import yaml

import casm_t2
from casm_t2 import (beams, cluster, db, events, gulp_card, logsetup, policy, rfi_extent,
                     run_mode, voltage_archive, weights_registry, sdnotify, timing, wire)
from casm_t2.dump_client import request_dump_async, request_voltage_dump_async
from casm_t2.release import release_commit

logger = logging.getLogger("t2d")

LOCAL_HOSTNAME = socket.gethostname().split(".")[0]

# Stage-1 per-beam quota when the storm cap trips, as a fraction of the cap:
# quota = ceil(max_cands_per_gulp / BEAM_QUOTA_DIVISOR).
BEAM_QUOTA_DIVISOR = 64

# Stage-2 floor: candidates every populated beam keeps regardless of its global
# rank, so a bright storm elsewhere cannot evict a single-beam FRB.
BEAM_FLOOR = 4

# How far a cluster stamp may sit before and after its ledger row, s. The row is
# written at FIFO write time, up to ~24 s after the pulse enters the stream.
# Data stamps also fall behind the host clock while the SNAP sample clock runs
# slow (14 s per day at 160 ppm), and only a SNAP sync takes that back. The beam
# and DM have to match as well, so a long window on this side is safe.
INJECTION_LEAD_MAX_S = 600
INJECTION_LAG_MAX_S = 60

# Injection ledger cache lifetime, s, for the per-gulp refresh.
INJECTION_CACHE_TTL_S = 30

# Timeout per git call behind the t2d_commit card key, s.
GIT_TIMEOUT_S = 5.0

# Default cap on one connection's batch, bytes. hella sends at most 10,000
# candidates per job per gulp at under 90 bytes a line, so under 1 MB.
DEFAULT_MAX_BATCH_BYTES = 16 * 1024 * 1024

# Bytes asked for per read of an ingest connection.
READ_CHUNK_BYTES = 64 * 1024


async def read_batch(reader: asyncio.StreamReader, max_bytes: int) -> bytes | None:
    """A connection's whole payload, or None once it passes ``max_bytes``."""
    chunks, n_bytes = [], 0
    while chunk := await reader.read(READ_CHUNK_BYTES):
        n_bytes += len(chunk)
        if n_bytes > max_bytes:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def apply_width_veto(cands: list[wire.Candidate],
                     veto_widths: set[int] | list[int]) -> tuple[list[wire.Candidate], int]:
    """Drop candidates whose boxcar width index is vetoed.

    Width index 6 (67 ms) is 97-98.6% of a quiet day's stored rows, red-noise
    junk at DM >= 200 that pays full DBSCAN cost and triggers nothing. An empty
    veto list returns the input untouched. Returns (kept, n_vetoed).
    """
    if not veto_widths:
        return cands, 0
    keep = [c for c in cands if c.width not in veto_widths]
    return keep, len(cands) - len(keep)


def apply_storm_cap(cands: list[wire.Candidate], max_cands: int,
                    beam_floor: int = BEAM_FLOOR) -> tuple[list[wire.Candidate], int]:
    """Shed a runaway gulp down to a bound on what DBSCAN will see.

    Nothing is shed at or below ``max_cands``. Above it, two stages:

    Stage 1, per-beam quota. Each global beam keeps its top
    ``ceil(max_cands / 64)`` by S/N, which handles RFI concentrated in a few
    beams and keeps the shed fair across the sky.

    Stage 2, global truncation with a floor. Stage 1 alone allows
    quota x populated beams (313 x 512 at the shipped cap), so a storm spread
    over every beam passes untouched. If stage 1 leaves more than
    ``max_cands``, keep the global top ``max_cands`` by S/N, then add back each
    populated beam's top ``beam_floor`` so a storm elsewhere cannot evict a
    single-beam FRB. Worst case kept is ``max_cands + beam_floor x 512``.

    Returns (kept, n_shed), survivors in input order. ``max_cands <= 0``
    disables the cap.
    """
    if max_cands <= 0 or len(cands) <= max_cands:
        return cands, 0

    def by_beam(idxs: list[int]) -> dict[int, list[int]]:
        out: dict[int, list[int]] = defaultdict(list)
        for i in idxs:
            out[cands[i].beam].append(i)
        return out

    def top(idxs: list[int], n: int) -> list[int]:
        if len(idxs) <= n:
            return idxs
        return heapq.nlargest(n, idxs, key=lambda i: cands[i].snr)

    quota = max(1, math.ceil(max_cands / BEAM_QUOTA_DIVISOR))
    survivors: list[int] = []
    for idxs in by_beam(range(len(cands))).values():
        survivors.extend(top(idxs, quota))

    if len(survivors) > max_cands:
        keep_idx = set(top(survivors, max_cands))
        for idxs in by_beam(survivors).values():
            keep_idx.update(top(idxs, beam_floor))
        survivors = list(keep_idx)

    keep = [cands[i] for i in sorted(survivors)]
    return keep, len(cands) - len(keep)


def build_beam_footprint(
        cands: list[wire.Candidate]) -> tuple[list[int], list[int]]:
    """(samples sorted ascending, beams in the same order) for one gulp.

    Built from the raw candidates before the storm cap sheds anything, so a junk
    event's beam footprint survives the shed. hella-side truncation is the
    remaining blind spot: the production binary stops searching a gulp at its
    own 10k cap, so capped storm gulps arrive with a 1-beam footprint (see
    casm-wiki hella-t1-saturation.md).
    """
    order = sorted(range(len(cands)), key=lambda i: cands[i].samp)
    return ([cands[i].samp for i in order], [cands[i].beam for i in order])


def occupancy_beams(samps: list[int], beam_by_samp: list[int],
                    peak_samp: int, window_samp: int) -> int:
    """Distinct beams with any candidate within +-window_samp of peak_samp.

    The broadband junk discriminator. A real source lights more beams the
    brighter it is and the narrower the beams: on the 36-antenna, 512-beam grid
    a point source lights a median 9 beams at S/N 20 and up to 54 at S/N 100.
    Counted on raw candidates, DBSCAN fragmenting junk into single-beam
    clusters.
    """
    lo = bisect.bisect_left(samps, peak_samp - window_samp)
    hi = bisect.bisect_right(samps, peak_samp + window_samp)
    return len(set(beam_by_samp[lo:hi]))


def source_version() -> str:
    """Git commit of the release or the casm_t2 checkout this process imports from.

    "<sha>" for a release or a tree with no tracked changes, "<sha>+dirty" when
    tracked files differ from HEAD, "unknown" when git cannot answer. Never raises.
    """
    if commit := release_commit():
        return commit
    try:
        repo = str(Path(casm_t2.__file__).resolve().parent.parent)
        head = subprocess.run(
            ["git", "-C", repo, "rev-parse", "--short=12", "HEAD"],
            capture_output=True, text=True, timeout=GIT_TIMEOUT_S)
        if head.returncode != 0 or not head.stdout.strip():
            return "unknown"
        status = subprocess.run(
            ["git", "-C", repo, "status", "--porcelain", "--untracked-files=no"],
            capture_output=True, text=True, timeout=GIT_TIMEOUT_S)
        if status.returncode != 0:
            return "unknown"
    except Exception:  # provenance only: a failed lookup must not stop the daemon
        return "unknown"
    sha = head.stdout.strip()
    return f"{sha}+dirty" if status.stdout.strip() else sha


class DiskMonitor:
    """Cached free-space checks for the dump filesystems on both nodes.

    The local node is checked synchronously via statvfs, remote nodes over ssh
    on a timer. Unknown state refuses the dump.
    """

    def __init__(self, floor_gb: float, remote_hosts: set[str], probe_path: str):
        self.floor_gb = floor_gb
        self.probe_path = probe_path
        self.remote_free: dict[str, tuple[float, float]] = {}  # host -> (mono_ts, GB)
        self._hosts = remote_hosts

    async def poll_remotes(self) -> None:
        while True:
            for host in self._hosts:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        "ssh", host, f"df --output=avail -B1 {self.probe_path} | tail -1",
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                    out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
                    self.remote_free[host] = (time.monotonic(), int(out.strip()) / 1e9)
                except (OSError, ValueError, asyncio.TimeoutError) as exc:
                    logger.warning("disk poll of %s failed: %s", host, exc)
            await asyncio.sleep(120)

    def refusal(self, host: str, path: str) -> str | None:
        if host == LOCAL_HOSTNAME:
            return policy.disk_refusal(path, self.floor_gb)
        ts_free = self.remote_free.get(host)
        if ts_free is None or time.monotonic() - ts_free[0] > 600:
            return "disk_unknown_remote"
        if ts_free[1] < self.floor_gb:
            return f"disk_low:{ts_free[1]:.0f}GB<{self.floor_gb:.0f}GB"
        return None


class T2Daemon:
    def __init__(self, cfg: dict, shadow: bool):
        self.cfg = cfg
        self.shadow = shadow
        cc = cfg.get("cluster", {})
        self.params = cluster.ClusterParams(
            eps=cc.get("eps", 1.0), min_samples=cc.get("min_samples", 5),
            samp_scale=cc.get("samp_scale", 64.0),
            dm_idx_scale=cc.get("dm_idx_scale", 32.0),
            width_scale=cc.get("width_scale", 2.0),
            beam_fwhm_x_deg=cc.get("beam_fwhm_x_deg", 18.1),
            beam_fwhm_y_deg=cc.get("beam_fwhm_y_deg", 3.9),
            beam_scale=cc.get("beam_scale", 4.0))
        # Pointing tables, one per weights product, built lazily and reused.
        # Weights change days apart, so a gulp costs a registry lookup and a
        # dict hit.
        self._sky_tables: dict[str, cluster.SkyTable] = {}
        # Cluster params per weights product. The sky link scales are the beam
        # ellipse of the live weights, off the registry product when it carries
        # one and from config otherwise.
        self._sky_params: dict[str, cluster.ClusterParams] = {}

        tiers = cfg.get("tiers", {})
        self.tier_a = tiers.get("A", 30.0)
        self.tier_b = tiers.get("B", 15.0)
        self.tier_c = tiers.get("C", 12.0)
        self.store_min_snr = cfg.get("store_min_snr", self.tier_c)

        filt = cfg.get("filters", {})
        self.veto = set(filt.get("beam_veto", []))
        self.max_nbeam = filt.get("max_nbeam", 32)
        # Sky-extent RFI cut, degrees. n_beams is a count, not a footprint: on
        # the non-sky-ordered grid a burst across 20 scattered beams never
        # reaches max_nbeam. A real source spans about one E-W beam width plus a
        # beam spacing. 0 disables.
        self.max_sky_extent_deg = float(filt.get("max_sky_extent_deg", 25.0))
        self.dm_floor = filt.get("dm_floor", 20.0)
        # DM-floor veto: a bright zero-DM impulse of 10-20 ms still gives
        # S/N ~20 at the lowest DM trial, and hella never searches below DM_MIN
        # so it cannot see that DM 0 fits better. A cluster whose dm_lo sits at
        # the floor with a wide boxcar is that leak.
        dfv = filt.get("dm_floor_veto") or {}
        self.dm_floor_veto_max_dm_lo = float(dfv.get("max_dm_lo", 0.0))
        self.dm_floor_veto_min_width = int(dfv.get("min_width", 4))
        # Beam-occupancy veto: tag any cluster whose surrounding raw candidates
        # span >= min_beams distinct beams within +-window_samp. 0 disables.
        occ = cfg.get("occupancy", {}) or {}
        self.occ_min_beams = int(occ.get("min_beams", 0))
        self.occ_window_samp = int(occ.get("window_samp", 256))
        # Extent rule (casm_t2.rfi_extent): recorded per stored cluster in the
        # rfi_extent table. It is no tag, since a known-source window refuses a
        # cluster with a tag it does not list.
        self.record_rfi_extent = bool(filt.get("record_rfi_extent", False))
        # (coalescer key, candidates) of the last flushed gulps. The rule needs
        # two; the others are room for fragments of a late job.
        self._flushed_cands: deque[tuple[tuple, list[wire.Candidate]]] = deque(maxlen=4)
        if self.record_rfi_extent:
            logger.info("extent rule on: verdicts go to the rfi_extent table, no trigger reads them")

        # Storm defences. The width veto discards real data, so it defaults
        # off; the storm cap is a liveness guard and defaults on.
        self.veto_widths = set(cfg.get("veto_widths", []))
        self.max_cands_per_gulp = int(cfg.get("max_cands_per_gulp", 20000))
        # Memory guard: a larger batch is dropped unread, never parsed.
        self.max_batch_bytes = int(cfg.get("max_batch_bytes", DEFAULT_MAX_BATCH_BYTES))
        # Alternative to the two-stage cap: a gulp over the cap is dropped
        # whole (n_shed = everything), trading FRB-during-a-storm survival for
        # zero storm work.
        self.storm_skip_gulp = bool(cfg.get("storm_skip_gulp", False))
        # Kill-switch: evaluate and record every trigger decision, send no dump
        # command and write no trigger card. Off when the YAML omits it.
        self.dumps_enabled = run_mode.flag(cfg, "dumps_enabled")

        trig = cfg.get("trigger", {})
        icfg = trig.get("intensity", {})
        vcfg = trig.get("voltage", {})
        self.budget_int = policy.TriggerBudget(icfg.get("min_spacing_s", 120),
                                               icfg.get("daily_max", 20))
        self.budget_vol = policy.TriggerBudget(vcfg.get("min_spacing_s", 600),
                                               vcfg.get("daily_max", 2))
        self.voltage_enabled = bool(vcfg.get("enabled", False))
        self.voltage_tier = vcfg.get("tier", "A")
        # Known-source DM windows: voltages for a matching cluster at any tier,
        # requested before the intensity dump. Independent of `enabled` above.
        self.voltage_windows = [policy.VoltageWindow.from_config(w)
                                for w in vcfg.get("dm_windows", []) or []
                                if w.get("enabled", True)]
        self.window_budgets = {w.name: policy.TriggerBudget(w.min_spacing_s, w.daily_max)
                               for w in self.voltage_windows}
        self._window_dumped: set[str] = set()
        # Window dumps move from the janitor-trimmed live tree into
        # <archive_root>/<event>/voltages/stream_N on the node that wrote them.
        # Empty leaves them in place.
        self.voltage_archive_root = vcfg.get("archive_root") or None
        self._source_altaz_cache: dict[tuple, tuple[float, float] | None] = {}
        self.pre_s = trig.get("pre_s", 2.0)
        self.post_s = trig.get("post_s", 2.0)
        # Storm lockout, seconds: a blind trigger is refused within this long
        # of the last clock restart. 0 disables. storm_lockout_reset says what
        # restarts the clock: "eligible" (every trigger-eligible event, dumped
        # or not, so a storm gets one dump) or "triggered" (only a dump that
        # went out, so at most one blind dump per storm_lockout_s).
        self.storm_lockout_s = float(trig.get("storm_lockout_s", 0.0))
        self.storm_lockout_reset = str(trig.get("storm_lockout_reset", "eligible"))
        if self.storm_lockout_reset not in ("eligible", "triggered"):
            raise ValueError("trigger.storm_lockout_reset must be 'eligible' or "
                             f"'triggered', not {self.storm_lockout_reset!r}")
        self._lockout_clock: datetime | None = None
        # Strict mode (fast_path: false) waits for clustering before any dump.
        # Ring-window misses are then recorded rather than dodged.
        self.fast_path = bool(trig.get("fast_path", True))
        self.disk = DiskMonitor(trig.get("disk_floor_gb", 200.0),
                                set(beams.correlators()) - {LOCAL_HOSTNAME},
                                str(site_path("cand_beam_dump_dir")))

        ctx = cfg.get("context", {})
        self.ctx_window_s = ctx.get("window_s", 4.0)
        self.ctx_delay_s = ctx.get("delay_s", 8.0)
        self.ctx_max_members = ctx.get("max_members", 3000)
        self.context: deque[tuple[float, int, float, float, int]] = deque(maxlen=400_000)

        # Gulp coalescing. The eight hella jobs finish seconds apart, so a
        # fixed hold after the first batch splits a gulp into fragments and each
        # per-gulp veto sees only its own fragment. A key flushes when all
        # expected jobs have reported and the quiet hold has passed, or at
        # coalesce_max_s, whichever comes first.
        self.coalesce_s = float(cfg.get("coalesce_s", 0.25))
        self.coalesce_jobs = int(cfg.get(
            "coalesce_jobs", len(cfg.get("ports", range(beams.NSTREAM)))))
        # One gulp length. A job over a gulp late is stuck and the dump ring
        # cannot absorb the wait: requests already land 54-72 s after the event
        # by the host clock, against a reach of about 76 s.
        self.coalesce_max_s = float(cfg.get("coalesce_max_s", 8.0))

        self.db_path = site_path("t2_db", override=cfg.get("db"))
        self.conn = db.connect(self.db_path)
        # Beam pointings come from the weights live at the event time
        # (casm_t2.weights_registry), never from a static table.
        self.registry = weights_registry.Registry(cfg.get("weights_registry"))
        self.pending: dict[tuple, list[wire.Candidate]] = defaultdict(list)
        self.pending_jobs: dict[tuple, int] = {}
        # Coalescer bookkeeping: when the key opened, when its last batch
        # landed, and the event a new batch sets to wake the waiter.
        self.pending_first: dict[tuple, float] = {}
        self.pending_last: dict[tuple, float] = {}
        self.pending_event: dict[tuple, asyncio.Event] = {}
        # Keys already flushed, with the monotonic flush time, so a batch
        # arriving afterwards is recognised and counted.
        self._flushed: dict[tuple, float] = {}
        self.n_late_batches = 0
        self.n_oversize_batches = 0
        self.n_skipped_gulps = 0
        # Width-vetoed trials per coalescer key: filtered per batch in _handle,
        # reported per gulp by _flush_later.
        self.pending_vetoed: dict[tuple, int] = {}
        self.tasks: set[asyncio.Task] = set()
        self.n_batches = self.n_cands = self.n_clusters = self.n_triggers = 0
        # Fast-path bookkeeping: fast triggers awaiting their cluster
        # (name -> (event_epoch, beam, dm)), plus a dedup clock so an event
        # spread over several jobs' batches fires once.
        self.pending_fast: dict[str, tuple[float, int, float]] = {}
        self._last_fast_mono = -math.inf  # time.monotonic() can start near 0 at boot
        # Rate-limiter state for the two log lines that can fire per gulp or
        # per connection during a storm.
        self._ingest_errors: dict[str, int] = {}
        self._n_storm_caps = 0
        # Injection ledger cache, refreshed per gulp from the DB.
        self._inj_cache: list[tuple[float, int, float]] = []  # (epoch, beam, dm)
        self._inj_cache_ts = -math.inf
        # Trigger-card reporting only, read by no decision: post-width-veto
        # candidate counts of the last few flushed gulps, and the thresholds
        # the card's gulp block quotes.
        self._recent_counts: deque[int] = deque(maxlen=gulp_card.STORM_RECENT_GULPS)
        # Injection gulp blocks for t3-replay-injection's bottom row, one JSON
        # per injection cluster; unset disables. Reporting only, like the card.
        inj_cfg = cfg.get("injection") or {}
        self.injection_gulp_dir = inj_cfg.get("gulp_dir") or None
        self.injection_gulp_keep_days = float(inj_cfg.get("gulp_keep_days", 14.0))
        # Software revision stamped on every trigger card, read once at startup.
        self.t2d_commit = source_version()
        self.card_rules = {
            # the v2 card schema's names, where t2d has the same rule
            "snr": float(self.tier_b),
            "dm_floor": float(self.dm_floor),
            "max_beams": int(self.max_nbeam),
            "max_extent_deg": float(self.max_sky_extent_deg),
            "storm_skip": (self.max_cands_per_gulp if self.storm_skip_gulp else 0),
            "injections_dump": False,
            # t2d's own
            "tiers": {"A": float(self.tier_a), "B": float(self.tier_b),
                      "C": float(self.tier_c)},
            "beam_veto": sorted(self.veto),
            "veto_widths": sorted(self.veto_widths),
            "dm_floor_veto": {"max_dm_lo": self.dm_floor_veto_max_dm_lo,
                              "min_width": self.dm_floor_veto_min_width},
            "occupancy": {"min_beams": self.occ_min_beams,
                          "window_samp": self.occ_window_samp},
            "max_cands_per_gulp": self.max_cands_per_gulp,
            "storm_skip_gulp": self.storm_skip_gulp,
            "storm_lockout_s": self.storm_lockout_s,
            "storm_lockout_reset": self.storm_lockout_reset,
            "min_spacing_s": float(icfg.get("min_spacing_s", 120)),
        }

    # ------------------------------------------------------------- ingest

    async def serve(self) -> None:
        host = self.cfg.get("listen_host", "127.0.0.1")
        ports = self.cfg.get("ports")
        if not ports:
            raise ValueError("the t2d YAML needs ports: the TCP ports hella publishes to, one per job")
        servers = []
        for job, port in enumerate(ports):
            handler = functools.partial(self._handle, job=job)
            servers.append(await asyncio.start_server(handler, host, port))
            logger.info("listening on %s:%d", host, port)
        # Ready only once every port is bound. systemd starts the watchdog
        # clock from here (see _heartbeat).
        sdnotify.ready()
        sdnotify.status(f"listening on {len(servers)} ports")
        async with asyncio.TaskGroup() as tg:
            tg.create_task(self._heartbeat())
            tg.create_task(self.disk.poll_remotes())
            for s in servers:
                tg.create_task(s.serve_forever())

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                      job: int = 0) -> None:
        try:
            payload = await asyncio.wait_for(read_batch(reader, self.max_batch_bytes), timeout=30)
        except (asyncio.TimeoutError, ConnectionError) as exc:
            self._log_ingest_error(exc)
            return
        finally:
            writer.close()
        if payload is None:
            self._log_oversize_batch(job)
            return
        batch = wire.parse_batch(payload.decode(errors="replace"))
        self.n_batches += 1
        self.n_cands += len(batch.cands)   # raw arrivals, before any veto
        # Width veto at parse time, ahead of every consumer: the fast path
        # triggers per batch, so a later veto would still let junk fire a dump.
        # Vetoed trials also stay out of the trigger-card context deque.
        key = (batch.utc_start, batch.gulp)
        cands, n_vetoed = apply_width_veto(batch.cands, self.veto_widths)
        if n_vetoed:
            # Filtering is per batch, accounting per gulp: aggregate under the
            # coalescer key for _flush_later.
            self.pending_vetoed[key] = self.pending_vetoed.get(key, 0) + n_vetoed
        # Empty batches still register, so all-quiet gulps get a gulp_stats row
        # and the duty cycle counts observed time, not busy time.
        if cands and batch.utc_start is not None:
            epoch = timing.parse_dada_utc(batch.utc_start).timestamp()
            tsamp = batch.tsamp_s or timing.TSAMP_S
            for c in cands:
                self.context.append((epoch + c.samp * tsamp, c.beam, c.dm, c.snr, c.width))
        if self.fast_path and cands:
            self._spawn(self._fast_path(dataclasses.replace(batch, cands=cands)))
        now_mono = time.monotonic()
        first = key not in self.pending
        if first and key in self._flushed:
            # A ninth-or-later batch, or one after the coalesce timeout. It
            # opens a fresh pending entry under the same key and is processed as
            # its own fragment gulp. Logged, since a hella job was late enough
            # that the per-gulp vetoes did not see it.
            self.n_late_batches += 1
            logger.warning("late batch for gulp %s (job %d, %d candidates) "
                           "%.1f s after that gulp flushed; it becomes its own "
                           "fragment (occurrence %d)", key, job, len(cands),
                           now_mono - self._flushed[key], self.n_late_batches)
        self.pending[key].extend(cands)
        self.pending_jobs[key] = self.pending_jobs.get(key, 0) + 1
        self.pending_last[key] = now_mono
        if first:
            self.pending_first[key] = now_mono
            self.pending_event[key] = asyncio.Event()
            self._spawn(self._flush_later(key))
        else:
            self.pending_event[key].set()

    def _log_ingest_error(self, exc: BaseException) -> None:
        """Rate-limited ingest-error log: first of each kind, then every 100th.

        The exception class is logged because `str(asyncio.TimeoutError())` is
        empty, and an outage otherwise emits thousands of blank warnings.
        """
        kind = type(exc).__name__
        n = self._ingest_errors[kind] = self._ingest_errors.get(kind, 0) + 1
        if n == 1 or n % 100 == 0:
            logger.warning("ingest connection error: %s: %s (occurrence %d)",
                           kind, str(exc) or "<no detail>", n)

    def _log_oversize_batch(self, job: int) -> None:
        """Rate-limited log of a dropped over-size batch: first, then every 100th."""
        self.n_oversize_batches += 1
        n = self.n_oversize_batches
        if n == 1 or n % 100 == 0:
            logger.warning("dropped a batch from job %d over max_batch_bytes %d "
                           "(occurrence %d)", job, self.max_batch_bytes, n)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _wait_for_jobs(self, key: tuple) -> tuple[float, bool]:
        """Hold a coalescer key open until the gulp is complete, or time out.

        Returns (wait in seconds, whether all expected jobs reported). Two
        deadlines race: all ``coalesce_jobs`` reported plus ``coalesce_s`` of
        quiet since the last batch, or ``coalesce_max_s`` since the key opened.
        The waiter sleeps on an Event each later batch sets, so a slow gulp
        costs one wakeup per batch rather than a poll. Completeness is read at
        exit, a trickling gulp being able to reach the maximum wait with every
        job present.
        """
        ev = self.pending_event[key]
        t0 = self.pending_first[key]
        while True:
            now = time.monotonic()
            max_left = self.coalesce_max_s - (now - t0)
            if max_left <= 0:
                break
            quiet_left = self.coalesce_s - (now - self.pending_last[key])
            complete = self.pending_jobs.get(key, 0) >= self.coalesce_jobs
            if complete and quiet_left <= 0:
                break
            timeout = min(max_left, quiet_left) if quiet_left > 0 else max_left
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=max(timeout, 0.0))
            except asyncio.TimeoutError:
                pass
        return (time.monotonic() - t0,
                self.pending_jobs.get(key, 0) >= self.coalesce_jobs)

    async def _flush_later(self, key: tuple) -> None:
        waited, complete = await self._wait_for_jobs(key)
        coalesce_wait_ms = waited * 1e3
        cands = self.pending.pop(key, [])
        n_jobs = self.pending_jobs.pop(key, 0)
        self.pending_first.pop(key, None)
        self.pending_last.pop(key, None)
        self.pending_event.pop(key, None)
        # Remember the flush so a later batch under the same key is spotted.
        # Bounded: a gulp key is never revisited after minutes.
        self._flushed[key] = time.monotonic()
        if len(self._flushed) > 512:
            cutoff = time.monotonic() - 300
            for k in [k for k, t in self._flushed.items() if t < cutoff]:
                self._flushed.pop(k, None)
        # Already applied per batch in _handle; this is the gulp total.
        n_vetoed = self.pending_vetoed.pop(key, 0)
        utc_start_s, gulp = key
        # Card reporting: this gulp's post-width-veto count, skipped or not.
        self._recent_counts.append(len(cands))
        recent = tuple(self._recent_counts)
        extent_cands = None
        if self.record_rfi_extent:
            # Taken now: later gulps push these out of the deque while this one
            # waits for a dump daemon.
            self._flushed_cands.append((key, cands))
            extent_cands = self._gulp_and_previous(key)
        if not complete:
            # An incomplete gulp is dropped rather than clustered on partial
            # sky. Every per-gulp veto reasons about the whole sky, and the
            # fragment holding the bright beam need not hold the evidence
            # against it.
            self.n_skipped_gulps += 1
            logger.warning("gulp %s skipped: only %d/%d jobs within %.1f s "
                           "(%d candidates discarded, occurrence %d)",
                           gulp, n_jobs, self.coalesce_jobs, waited,
                           len(cands) + n_vetoed, self.n_skipped_gulps)
            db.insert_gulp_stats(self.conn, utc_start_s or "", gulp,
                                 self._gulp_utc(key), n_jobs,
                                 len(cands) + n_vetoed, 0, 0, 0, 0.0,
                                 n_vetoed=n_vetoed, n_shed=0,
                                 coalesce_wait_ms=coalesce_wait_ms, skipped=1)
            return
        if not cands:
            # Quiet gulp: nothing survived, but it was observed. A fully
            # vetoed gulp lands here too, so n_cands is the veto count.
            db.insert_gulp_stats(self.conn, utc_start_s or "", gulp,
                                 self._gulp_utc(key), n_jobs, n_vetoed,
                                 0, 0, 0, 0.0, n_vetoed=n_vetoed, n_shed=0,
                                 coalesce_wait_ms=coalesce_wait_ms)
            return
        # Beam footprint for the occupancy veto, from the FULL pre-shed set.
        footprint = (build_beam_footprint(cands)
                     if self.occ_min_beams else None)
        # Shed before clustering: DBSCAN cost is what wedges the loop. n_cands
        # is the raw count in, with the two losses accounted separately.
        n_cands = len(cands) + n_vetoed
        if (self.storm_skip_gulp and self.max_cands_per_gulp > 0
                and len(cands) > self.max_cands_per_gulp):
            # storm_skip_gulp: drop the whole gulp rather than shed to the cap.
            n_shed, cands = len(cands), []
            self._n_storm_caps += 1
            if self._n_storm_caps == 1 or self._n_storm_caps % 50 == 0:
                logger.warning(
                    "storm skip: gulp %s dropped whole (%d candidates > cap "
                    "%d, occurrence %d)", key, n_shed,
                    self.max_cands_per_gulp, self._n_storm_caps)
        else:
            cands, n_shed = apply_storm_cap(cands, self.max_cands_per_gulp)
            if n_shed:
                self._n_storm_caps += 1
                if self._n_storm_caps == 1 or self._n_storm_caps % 50 == 0:
                    logger.warning(
                        "storm cap: gulp %s shed %d of %d candidates down to %d "
                        "(cap %d, per-beam quota %d, per-beam floor %d, "
                        "occurrence %d)", key, n_shed, n_cands, len(cands),
                        self.max_cands_per_gulp,
                        max(1, math.ceil(self.max_cands_per_gulp / BEAM_QUOTA_DIVISOR)),
                        BEAM_FLOOR, self._n_storm_caps)
        # One pointing-table lookup per gulp, cached by weights id. DBSCAN
        # clusters on sky position, not beam index.
        sky = self._sky_table(key)
        params = self._params_for(sky)
        t0 = time.monotonic()
        clusters, labels = await asyncio.to_thread(
            cluster.cluster_candidates_labelled, cands, params, sky)
        dt = time.monotonic() - t0
        # Everything the trigger card's gulp block reports, none of it read by
        # a decision.
        report = gulp_card.GulpReport(
            gulp=gulp, utc_start=utc_start_s,
            weights_id=sky.weights_id if sky is not None else None,
            n_raw=n_cands, n_width_dropped=n_vetoed, n_shed=n_shed,
            cands=cands, labels=labels, clusters=clusters, outcomes=[],
            rules=self.card_rules, raw_recent=recent, stormy=n_shed > 0)
        try:
            await self._process(key, clusters, n_jobs, n_cands, dt * 1e3,
                                n_vetoed, n_shed, footprint=footprint,
                                coalesce_wait_ms=coalesce_wait_ms,
                                report=report, extent_cands=extent_cands)
        except Exception:
            logger.exception("processing gulp %s failed", key)

    # ------------------------------------------------------------ fast path

    @staticmethod
    def _near_injection(event_epoch: float, inj_epoch: float) -> bool:
        """True when a data stamp can belong to a ledger row written at inj_epoch."""
        return -INJECTION_LEAD_MAX_S <= event_epoch - inj_epoch <= INJECTION_LAG_MAX_S

    def _cand_injection_match(self, epoch: float, beam: int, dm: float,
                              sky: cluster.SkyTable | None = None) -> bool:
        """Match a synthetic pulse in its exact global beam.

        ``sky`` is retained for caller compatibility, but does not affect
        injection matching. Real-event sky clustering is separate.
        """
        for inj_epoch, inj_beam, inj_dm in self._inj_cache:
            if (self._near_injection(epoch, inj_epoch)
                    and beam == inj_beam
                    and abs(dm - inj_dm) <= max(0.1 * inj_dm, 5)):
                return True
        return False

    async def _fast_path(self, batch: wire.Batch) -> None:
        """Per-batch trigger evaluation, ~1 s after T1 reports."""
        if batch.utc_start is None:
            return
        utc_start = timing.parse_dada_utc(batch.utc_start)
        tsamp = batch.tsamp_s or timing.TSAMP_S
        self._refresh_injections()

        best = None
        for c in batch.cands:
            if c.beam in self.veto:
                continue
            event_utc = timing.samp_to_utc(c.samp, utc_start, tsamp)
            reason = None
            if c.snr >= self.tier_b and c.dm >= self.dm_floor:
                reason = "tier_A" if c.snr >= self.tier_a else "tier_B"
            if reason is None:
                continue
            # Injections are never dumped: CAND_DUMP_BLOCK 0 sits upstream of
            # the injection merge, so a dump cannot contain the pulse. The
            # gallery renders truth plots from the generated .fil.
            if self._cand_injection_match(event_utc.timestamp(), c.beam, c.dm):
                continue
            if best is None or c.snr > best[0].snr:
                best = (c, event_utc, reason)
        if best is None:
            return
        c, event_utc, reason = best
        pseudo = cluster.Cluster(peak=c, n_members=1, n_beams=1,
                                 beam_lo=c.beam, beam_hi=c.beam, dm_lo=c.dm,
                                 dm_hi=c.dm, samp_lo=c.samp, samp_hi=c.samp)
        # Blind tier trigger: same ledger race as the slow path, and here the
        # cache is at most one batch old, which is not enough.
        if (reason.startswith("tier_")
                and self._recheck_injection(pseudo, event_utc.timestamp())):
            logger.info("injection tag applied on forced ledger re-read: %s",
                        f"beam {c.beam} dm {c.dm:.1f}")
            return
        if time.monotonic() - self._last_fast_mono < 60:
            return  # one fast attempt per minute; budgets do the real limiting
        self._last_fast_mono = time.monotonic()

        # Names of fast triggers still awaiting their cluster. Each has a
        # triggers row already, but this batch's row is written only when
        # _trigger runs below, so exclude the in-flight ones.
        exclude = set(self.pending_fast)
        name = events.new_event_name(self.conn, event_utc, exclude=exclude)
        self.pending_fast[name] = (event_utc.timestamp(), c.beam, c.dm)
        tier = ("A" if c.snr >= self.tier_a else
                "B" if c.snr >= self.tier_b else "C")
        await self._trigger(pseudo, name, event_utc, tier, f"fast:{reason}", None)

    def _match_fast(self, cl: cluster.Cluster, event_epoch: float) -> str | None:
        """Name of a pending fast trigger this cluster corresponds to."""
        for name, (epoch, beam, dm) in self.pending_fast.items():
            if (abs(event_epoch - epoch) <= 30
                    and cl.beam_lo - 2 <= beam <= cl.beam_hi + 2
                    and cl.dm_lo - 5 <= dm <= cl.dm_hi + 5):
                return name
        return None

    # ----------------------------------------------------------- decisions

    def _refresh_injections(self, force: bool = False) -> None:
        """Reload the injection ledger cache; force skips the TTL.

        force is for the blind-trigger path only: the bot writes the row at
        fire time, after the pulse is already in the stream, so a cached read
        can predate the row of the very injection about to be dumped.
        """
        if not force and time.monotonic() - self._inj_cache_ts < INJECTION_CACHE_TTL_S:
            return
        self._inj_cache_ts = time.monotonic()
        since = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat(
            timespec="milliseconds")
        self._inj_cache = [
            (datetime.fromisoformat(r[0]).timestamp(), int(r[1]), float(r[2]))
            for r in self.conn.execute(
                "SELECT inject_utc, beam, dm FROM injections WHERE inject_utc >= ?",
                (since,))]

    def _injection_match(self, cl: cluster.Cluster, event_epoch: float,
                         sky: cluster.SkyTable | None = None) -> bool:
        """Require the cluster peak in the injected global beam, ignoring sky."""
        for inj_epoch, inj_beam, inj_dm in self._inj_cache:
            if (self._near_injection(event_epoch, inj_epoch)
                    and cl.peak.beam == inj_beam
                    and cl.dm_lo - max(0.1 * inj_dm, 5) <= inj_dm
                    and inj_dm <= cl.dm_hi + max(0.1 * inj_dm, 5)):
                return True
        return False

    def _recheck_injection(self, cl: cluster.Cluster, event_epoch: float,
                           sky: cluster.SkyTable | None = None) -> bool:
        """Force a ledger re-read and re-match, for blind trigger candidates.

        The bot inserts the row at fire time, 16-24 s after the pulse entered
        the stream, and t2d classifies ~47 s after the pulse, so a cache up to
        INJECTION_CACHE_TTL_S old can miss the row and the cluster gets dumped
        as a candidate. One extra query, only on the path that would dump.
        """
        self._refresh_injections(force=True)
        return self._injection_match(cl, event_epoch, sky)

    def _is_dm_floor_leak(self, cl: cluster.Cluster) -> bool:
        """Wide cluster whose lowest DM sits at hella's first trial."""
        return (self.dm_floor_veto_max_dm_lo > 0
                and cl.dm_lo <= self.dm_floor_veto_max_dm_lo
                and cl.peak.width >= self.dm_floor_veto_min_width)

    def _classify(self, cl: cluster.Cluster, event_utc: datetime | None,
                  sky: cluster.SkyTable | None = None) -> tuple[str, list[str]]:
        tags = []
        if event_utc is not None and self._injection_match(
                cl, event_utc.timestamp(), sky):
            tags.append("injection")
        if cl.peak.beam in self.veto:
            tags.append("veto")
        if (cl.n_beams > self.max_nbeam
                or (self.max_sky_extent_deg > 0
                    and cl.sky_extent_deg > self.max_sky_extent_deg)):
            tags.append("rfi_wide")
        if self._is_dm_floor_leak(cl):
            tags.append("dm_floor")
        snr = cl.peak.snr
        tier = ("A" if snr >= self.tier_a else
                "B" if snr >= self.tier_b else
                "C" if snr >= self.tier_c else "-")
        return tier, tags

    def _wants_trigger(self, cl: cluster.Cluster, tier: str, tags: list[str]) -> str | None:
        """Why this cluster deserves a dump, or None."""
        if any(t in ("injection", "veto", "rfi_wide", "dm_floor")
               or t.startswith("occupancy:") for t in tags):
            return None
        if tier in ("A", "B") and cl.peak.dm >= self.dm_floor:
            return f"tier_{tier}"
        return None

    def _outcome(self, cl: cluster.Cluster, tier: str, tags: list[str],
                 reason: str | None) -> tuple[str, str]:
        """(outcome, detail) of one cluster for the trigger card's gulp block.

        Reporting only: a restatement of what _classify, the tag loop in
        _process and _wants_trigger already decided, in _wants_trigger's order.
        """
        p = cl.peak
        what = f"tier {tier}, peak S/N {p.snr:.1f} at DM {p.dm:.1f}"
        if "fast_triggered" in tags:
            return "fast_triggered", f"{what}; dumped by the fast path"
        if "injection" in tags:
            return "injection", f"{what}; ledger match, not dumped"
        if "veto" in tags:
            return "veto", f"{what}; peak beam {p.beam} is on the beam veto list"
        if "rfi_wide" in tags:
            if cl.n_beams > self.max_nbeam:
                return "too_many_beams", (f"{what}; {cl.n_beams} distinct beams"
                                          f" > {self.max_nbeam}")
            return "too_wide", (f"{what}; member beams span "
                                f"{cl.sky_extent_deg:.1f} deg > "
                                f"{self.max_sky_extent_deg:g} deg")
        if "dm_floor" in tags:
            return "dm_floor_leak", (f"{what}; zero-DM leak at hella's lowest "
                                     "DM trials")
        occ = [t for t in tags if t.startswith("occupancy:")]
        if occ:
            return "occupancy", (f"{what}; {occ[0].split(':', 1)[1]} beams within "
                                 f"+-{self.occ_window_samp} samples >= "
                                 f"{self.occ_min_beams}")
        if tier not in ("A", "B"):
            return "snr_below", f"{what}; S/N < tier B {self.tier_b:g}"
        if reason is None:
            return "dm_below", f"{what}; DM < floor {self.dm_floor:g}"
        return "triggered", f"{what}; {reason}"

    async def _process(self, key: tuple, clusters: list[cluster.Cluster],
                       n_jobs: int, n_cands: int, clustering_ms: float,
                       n_vetoed: int = 0, n_shed: int = 0,
                       footprint: tuple[list[int], list[int]] | None = None,
                       coalesce_wait_ms: float = 0.0,
                       report: gulp_card.GulpReport | None = None,
                       extent_cands: list[wire.Candidate] | None = None) -> None:
        utc_start_s, gulp = key
        utc_start = timing.parse_dada_utc(utc_start_s) if utc_start_s else None
        self._refresh_injections()

        # Expire stale fast-trigger entries whose cluster never showed up.
        now_ts = datetime.now(timezone.utc).timestamp()
        for name in [n for n, (e, _, _) in self.pending_fast.items()
                     if now_ts - e > 120]:
            self.pending_fast.pop(name, None)

        rows, to_trigger, fast_names, window_hits = [], [], [], []
        # Names minted for this gulp. Inserts happen after the loop, so the
        # uniqueness SELECT cannot see them and the batch could collide with
        # itself.
        minted: set[str] = set()
        # DM-floor leak: DBSCAN fragments one zero-DM impulse into several
        # clusters up the bowtie and only the lowest touches the floor. Tag
        # every cluster within the occupancy window of a floor fragment so the
        # next fragment up cannot trigger.
        sky = self._sky_table(key)
        floor_samps = [cl.peak.samp for cl in clusters if self._is_dm_floor_leak(cl)]
        # Card reporting: each cluster's outcome, and to_trigger's cluster index.
        outcomes: list[tuple[str, str]] = []
        trigger_idx: list[int] = []
        # Injection gulp blocks: cluster index -> (name, event_utc) as stored.
        stored_as: dict[int, tuple[str, str]] = {}
        for k, cl in enumerate(clusters):
            event_utc = (timing.samp_to_utc(cl.peak.samp, utc_start)
                         if utc_start else None)
            tier, tags = self._classify(cl, event_utc, sky)
            if ("dm_floor" not in tags and floor_samps
                    and any(abs(cl.peak.samp - s) <= self.occ_window_samp
                            for s in floor_samps)):
                tags.append("dm_floor")
            if self.occ_min_beams and footprint is not None:
                n_occ = occupancy_beams(footprint[0], footprint[1],
                                        cl.peak.samp, self.occ_window_samp)
                if n_occ >= self.occ_min_beams:
                    tags.append(f"occupancy:{n_occ}")
            reason = self._wants_trigger(cl, tier, tags)
            # Blind tier trigger: no known source, nothing but S/N and DM
            # behind it. Re-read the ledger before dumping.
            forced_inj = (reason is not None and reason.startswith("tier_")
                          and event_utc is not None
                          and self._recheck_injection(
                              cl, event_utc.timestamp(), sky))
            if forced_inj:
                tags.append("injection")
                reason = None
            vwin = (self._voltage_window_for(cl, event_utc, tags)
                    if self.voltage_windows else None)
            # A window hit also gets the intensity dump and card, as a known
            # source: no tier needed and the blind storm lockout does not apply.
            if vwin is not None and vwin.intensity and (
                    reason is None or reason.startswith("tier")):
                reason = f"dm_window:{vwin.name}"
            fast_name = (self._match_fast(cl, event_utc.timestamp())
                         if event_utc else None)
            store = (tier != "-" or reason is not None or "injection" in tags
                     or fast_name is not None or vwin is not None)
            if not store:
                outcomes.append(self._outcome(cl, tier, tags, reason))
                continue
            if fast_name is not None:
                # The fast path already triggered and named this event.
                name = self.pending_fast.pop(fast_name, None) and fast_name
                tags.append("fast_triggered")
                fast_names.append(name)
                reason = None
            else:
                name = events.new_event_name(
                    self.conn, event_utc or datetime.now(timezone.utc),
                    exclude=minted)
                minted.add(name)
            if forced_inj:
                logger.info("injection tag applied on forced ledger re-read: %s",
                            name)
            ev_iso = event_utc.isoformat(timespec="milliseconds") if event_utc else ""
            sky_row = self._sky(event_utc, cl.peak.beam, radec=False)
            rows.append((cl, utc_start_s or "", gulp, ev_iso, tier, ",".join(tags), name, sky_row))
            outcomes.append(self._outcome(cl, tier, tags, reason))
            stored_as[k] = (name, ev_iso)
            if reason is not None and event_utc is not None:
                to_trigger.append((cl, name, event_utc, tier, reason))
                trigger_idx.append(k)
            if vwin is not None and vwin.voltage:
                window_hits.append((cl, name, event_utc, vwin))

        if rows:
            # One vectorised RA/Dec transform per gulp, not one per cluster.
            weights_registry.fill_radec([r[7] for r in rows],
                                        [datetime.fromisoformat(r[3]) if r[3] else datetime.now(timezone.utc) for r in rows])
        ids = db.insert_clusters(self.conn, rows) if rows else []
        # insert_clusters returns None for a skipped row. A trigger for such a
        # cluster is still recorded, with a NULL cluster_id.
        id_by_name = {row[6]: cid for row, cid in zip(rows, ids) if cid is not None}
        # Voltage windows go first: t2d sees a gulp only seconds before the
        # voltage daemons stop reaching it, so these requests must not wait
        # behind an intensity dump. The yield lets them reach the network.
        if window_hits:
            self._dispatch_voltage_windows(window_hits, id_by_name)
            await asyncio.sleep(0)
        n_stored = sum(1 for cid in ids if cid is not None)
        self.n_clusters += n_stored
        for name in fast_names:
            if name in id_by_name:
                with self.conn:
                    self.conn.execute(
                        "UPDATE triggers SET cluster_id = ? WHERE candname = ?"
                        " AND cluster_id IS NULL", (id_by_name[name], name))

        gulp_utc = (timing.samp_to_utc(min(c.samp_lo for c in clusters), utc_start)
                    .isoformat(timespec="milliseconds") if clusters and utc_start else "")
        db.insert_gulp_stats(self.conn, utc_start_s or "", gulp, gulp_utc, n_jobs,
                             n_cands, len(clusters), n_stored, len(to_trigger),
                             clustering_ms, n_vetoed, n_shed,
                             coalesce_wait_ms=coalesce_wait_ms)

        # One dump per gulp: one physical event can fragment into several
        # clusters. Fire the strongest and audit the rest; a voltage-window hit
        # goes first so a brighter blind cluster cannot take its dump.
        order = sorted(range(len(to_trigger)),
                       key=lambda j: (not to_trigger[j][4].startswith("dm_window:"),
                                      -to_trigger[j][0].peak.snr))
        to_trigger = [to_trigger[j] for j in order]
        trigger_idx = [trigger_idx[j] for j in order]
        card_gulp = None
        if report is not None and to_trigger:
            for k in trigger_idx[1:]:
                outcomes[k] = ("also_triggerable",
                               outcomes[k][1] + ";gulp_dup, a brighter cluster"
                               " in this gulp went first")
            report.outcomes = outcomes
            card_gulp = (report, trigger_idx[0])
        for i, (cl, name, event_utc, tier, reason) in enumerate(to_trigger):
            if i == 0:
                await self._trigger(cl, name, event_utc, tier, reason,
                                    id_by_name.get(name), card_gulp=card_gulp)
            else:
                db.insert_trigger(self.conn, id_by_name.get(name), name,
                                  beams.stream_for_beam(cl.peak.beam),
                                  "suppressed", f"{reason};gulp_dup")

        if report is not None and self.injection_gulp_dir:
            self._queue_injection_gulps(report, outcomes, stored_as, id_by_name)
        if extent_cands is not None and n_stored:
            stored = [(cid, row[0].peak) for row, cid in zip(rows, ids) if cid is not None]
            self._spawn(self._record_rfi_extent(stored, extent_cands))

    def _gulp_and_previous(self, key: tuple) -> list[wire.Candidate]:
        """Candidates of one gulp and the one before it, after the width veto."""
        utc_start_s, gulp = key
        keys = {key} if gulp is None else {key, (utc_start_s, gulp - 1)}
        return [c for k, cands in self._flushed_cands if k in keys for c in cands]

    async def _record_rfi_extent(self, stored: list[tuple[int, wire.Candidate]],
                                 cands: list[wire.Candidate]) -> None:
        """Check the stored clusters of a gulp and write the verdicts.

        Runs after the gulp's dumps are requested, in a thread with its own
        database connection, so neither the arithmetic nor a locked database
        holds up the event loop. A failure costs the verdicts and nothing else.
        """
        def check_and_write() -> None:
            checks = rfi_extent.check_clusters([peak for _, peak in stored], cands)
            with contextlib.closing(sqlite3.connect(self.db_path, timeout=30)) as conn:
                conn.execute("PRAGMA synchronous=NORMAL")   # no fsync under the write lock
                db.insert_rfi_extent(conn, [(cid, chk) for (cid, _), chk in zip(stored, checks)])
        try:
            await asyncio.to_thread(check_and_write)
        except Exception:
            logger.exception("extent rule failed; %d clusters have no verdict", len(stored))

    def _queue_injection_gulps(self, report: gulp_card.GulpReport,
                               outcomes: list[tuple[str, str]],
                               stored_as: dict[int, tuple[str, str]],
                               id_by_name: dict[str, int]) -> None:
        """Spawn the write of this gulp's injection blocks, if it has any.

        After every decision of the gulp is made and recorded; the file I/O
        runs in a thread and no failure leaves this method or the task.
        """
        try:
            refs = []
            for k, (outcome, _) in enumerate(outcomes):
                if outcome != "injection":
                    continue
                name, ev_iso = stored_as.get(k, (None, None))
                refs.append((k, id_by_name.get(name), name, ev_iso or None))
            if not refs:
                return
            report.outcomes = list(outcomes)
            self._spawn(self._write_injection_gulps(report, refs))
        except Exception:
            logger.exception("injection gulp block for gulp %s not queued",
                             report.gulp)

    async def _write_injection_gulps(self, report: gulp_card.GulpReport,
                                     refs: list) -> None:
        try:
            paths = await asyncio.to_thread(
                gulp_card.write_injection_blocks, self.injection_gulp_dir,
                report, refs, self.injection_gulp_keep_days)
        except Exception:
            logger.exception("injection gulp block for gulp %s failed; the "
                             "replay figure falls back to the legacy bottom row",
                             report.gulp)
            return
        for p in paths:
            logger.info("injection gulp block -> %s", p)

    # ----------------------------------------------------------- triggering

    async def _trigger(self, cl: cluster.Cluster, name: str, event_utc: datetime,
                       tier: str, reason: str, cluster_id: int | None,
                       card_gulp: tuple[gulp_card.GulpReport, int] | None = None
                       ) -> None:
        """Dump for one cluster, recording the decision.

        ``card_gulp`` is (the gulp's report, this cluster's index in it) for
        the trigger card's gulp block; it plays no part in the decision.
        """
        c = cl.peak
        stream = beams.stream_for_beam(c.beam)
        loc = beams.stream_location(stream)
        start = event_utc - timedelta(seconds=self.pre_s)
        stop = event_utc + timedelta(
            seconds=timing.dispersion_sweep_s(c.dm) + (2 ** c.width) * timing.TSAMP_S + self.post_s)
        now = datetime.now(timezone.utc)
        start_s, stop_s = timing.format_dada_utc(start), timing.format_dada_utc(stop)

        logger.info("trigger candidate %s (%s): snr=%.1f dm=%.2f beam=%d nbeam=%d "
                    "sky_extent=%.1f deg",
                    name, reason, c.snr, c.dm, c.beam, cl.n_beams,
                    cl.sky_extent_deg)

        # Two suppressions, both recording the decision in full: --shadow /
        # shadow: true (dry run), and dumps_enabled: false (kill-switch).
        # Neither sends a dump command or spools a trigger card.
        if self.shadow or not self.dumps_enabled:
            action = "shadow" if self.shadow else "suppressed_commissioning"
            db.insert_trigger(self.conn, cluster_id, name, stream, action, reason,
                              dump_utc_start=start_s, dump_utc_stop=stop_s)
            return

        # Storm lockout. With storm_lockout_reset "eligible" any eligible event
        # restarts the clock whether or not it dumped, so a storm costs one
        # dump; with "triggered" only a dump that went out restarts it (below).
        # Fast-path reasons carry a "fast:" prefix and are not locked out.
        lockout = self.storm_lockout_s > 0 and reason.startswith("tier")
        if lockout:
            prev = self._lockout_clock
            if self.storm_lockout_reset == "eligible":
                self._lockout_clock = now
            if prev is not None and (now - prev).total_seconds() < self.storm_lockout_s:
                logger.warning("blind trigger %s locked out: lockout clock "
                               "restarted %.1f s ago (< %.0f s, reset on %s)",
                               name, (now - prev).total_seconds(),
                               self.storm_lockout_s, self.storm_lockout_reset)
                db.insert_trigger(self.conn, cluster_id, name, stream, "refused",
                                  f"{reason};storm_lockout")
                return

        budget = self.budget_int
        refusal = budget.check(now) or self.disk.refusal(loc.host, loc.dump_dir)
        if refusal:
            logger.warning("intensity trigger %s refused: %s", name, refusal)
            db.insert_trigger(self.conn, cluster_id, name, stream, "refused",
                              f"{reason};{refusal}")
        else:
            try:
                reply = await request_dump_async(loc.host, loc.control_port, start, stop)
            except (OSError, asyncio.TimeoutError) as exc:
                db.insert_trigger(self.conn, cluster_id, name, stream, "failed",
                                  f"{reason};{exc}")
            else:
                action = "triggered" if reply == "OK" else "refused_daemon"
                db.insert_trigger(self.conn, cluster_id, name, stream, action,
                                  f"{reason};{reply}", dump_utc_start=start_s,
                                  dump_utc_stop=stop_s)
                if reply == "OK":
                    budget.record(now)
                    if lockout and self.storm_lockout_reset == "triggered":
                        self._lockout_clock = now
                    self._spawn(self._delayed_card(cl, name, event_utc,
                                                   start_s, stop_s, loc, reason,
                                                   card_gulp=card_gulp))

        if (self.voltage_enabled and tier != "-" and tier <= self.voltage_tier
                and name not in self._window_dumped):
            v_refusal = self.budget_vol.check(now)
            if v_refusal:
                db.insert_trigger(self.conn, cluster_id, name, -1, "refused",
                                  f"{reason};voltage_{v_refusal}", kind="voltage")
            else:
                replies = await request_voltage_dump_async(start, stop)
                ok = sum(1 for r in replies.values() if r == "OK")
                if ok:
                    self.budget_vol.record(now)
                db.insert_trigger(self.conn, cluster_id, name, -1,
                                  "triggered" if ok == len(replies) else "partial",
                                  f"{reason};{json.dumps(replies)}", kind="voltage",
                                  dump_utc_start=start_s, dump_utc_stop=stop_s)

    # ------------------------------------------------- voltage windows

    def _source_altaz(self, w: policy.VoltageWindow, utc: datetime) -> tuple[float, float] | None:
        """alt/az of a window's source, cached to 10 s (the source moves 2.5 arcmin)."""
        key = (w.name, int(utc.timestamp() // 10))
        if key not in self._source_altaz_cache:
            if len(self._source_altaz_cache) > 256:
                self._source_altaz_cache.clear()
            try:
                self._source_altaz_cache[key] = weights_registry.radec_to_altaz(
                    w.ra_deg, w.dec_deg, utc)
            except Exception:
                logger.exception("source position failed for voltage window %s", w.name)
                self._source_altaz_cache[key] = None
        return self._source_altaz_cache[key]

    def _voltage_window_for(self, cl: cluster.Cluster, event_utc: datetime | None,
                            tags: list[str]) -> policy.VoltageWindow | None:
        """The first voltage window this cluster qualifies for, or None."""
        if event_utc is None:
            return None
        c = cl.peak
        for w in self.voltage_windows:
            if not (w.dm_lo <= c.dm <= w.dm_hi and c.snr >= w.min_snr):
                continue
            beam_altaz = src_altaz = None
            if w.has_sky:
                sky = self._sky(event_utc, c.beam, radec=False)
                beam_altaz = (sky["alt_deg"], sky["az_deg"]) if sky else None
                src_altaz = self._source_altaz(w, event_utc)
            why = policy.voltage_window_refusal(w, c.dm, c.snr, tags, beam_altaz, src_altaz,
                                                floor_leak=self._is_dm_floor_leak(cl),
                                                width_idx=c.width)
            if why is None:
                return w
            logger.info("voltage window %s: beam %d dm %.2f snr %.1f not taken (%s)",
                        w.name, c.beam, c.dm, c.snr, why)
        return None

    def _dispatch_voltage_windows(self, hits: list, id_by_name: dict[str, int]) -> None:
        """One voltage dump per window per gulp, for its brightest match, started at once."""
        best: dict[str, tuple] = {}
        for hit in hits:
            if hit[3].name not in best or hit[0].peak.snr > best[hit[3].name][0].peak.snr:
                best[hit[3].name] = hit
        for cl, name, _, w in hits:
            if best[w.name][1] != name:
                db.insert_trigger(self.conn, id_by_name.get(name), name, -1, "suppressed",
                                  f"dm_window:{w.name};gulp_dup", kind="voltage")
        for cl, name, event_utc, w in best.values():
            if len(self._window_dumped) > 1000:
                self._window_dumped.clear()
            self._window_dumped.add(name)
            self._spawn(self._voltage_window_dump(cl, name, event_utc, w,
                                                  id_by_name.get(name)))

    async def _voltage_window_dump(self, cl: cluster.Cluster, name: str, event_utc: datetime,
                                   w: policy.VoltageWindow, cluster_id: int | None) -> None:
        """Request the window's voltage dump on all six streams and record the outcome."""
        c = cl.peak
        start = event_utc - timedelta(seconds=w.pre_s)
        stop = event_utc + timedelta(seconds=timing.dispersion_sweep_s(c.dm)
                                     + (2 ** c.width) * timing.TSAMP_S + w.post_s)
        start_s, stop_s = timing.format_dada_utc(start), timing.format_dada_utc(stop)
        reason = f"dm_window:{w.name}"
        if self.shadow or not self.dumps_enabled:
            action = "shadow" if self.shadow else "suppressed_commissioning"
            db.insert_trigger(self.conn, cluster_id, name, -1, action, reason, kind="voltage",
                              dump_utc_start=start_s, dump_utc_stop=stop_s)
            return
        now = datetime.now(timezone.utc)
        budget = self.window_budgets[w.name]
        hosts = sorted({h for h, _ in beams.voltage_endpoints()})
        dump_dir = str(site_path("voltage_dump_dir"))
        refusal = budget.check(now) or next(
            (r for r in (self.disk.refusal(h, dump_dir) for h in hosts) if r), None)
        if refusal:
            logger.warning("voltage window %s refused for %s: %s", w.name, name, refusal)
            db.insert_trigger(self.conn, cluster_id, name, -1, "refused",
                              f"{reason};{refusal}", kind="voltage")
            return
        budget.record(now)
        logger.info("voltage window %s: dumping %s (dm %.2f snr %.1f beam %d) [%s .. %s]",
                    w.name, name, c.dm, c.snr, c.beam, start_s, stop_s)
        sent = time.time()
        replies = await request_voltage_dump_async(start, stop, timeout=w.timeout_s)
        ok = sum(1 for r in replies.values() if r == "OK")
        action = "triggered" if ok == len(replies) else ("partial" if ok else "failed")
        db.insert_trigger(self.conn, cluster_id, name, -1, action,
                          f"{reason};{json.dumps(replies)}", kind="voltage",
                          dump_utc_start=start_s, dump_utc_stop=stop_s)
        if ok and self.voltage_archive_root:
            self._spawn(self._archive_window_voltages(name, start_s, stop_s, replies, sent))

    async def _archive_window_voltages(self, name: str, start_s: str, stop_s: str,
                                       replies: dict[str, str], since: float) -> None:
        """Move a window dump's files into the event folder on each node (fail soft).

        Each node runs casm_t2/voltage_archive.py itself, the remote one over
        ssh, so files never cross the network. Outcomes go to the log and to
        manifest_<host>.json beside the files.
        """
        dest = f"{self.voltage_archive_root}/{name}/voltages"
        by_host: dict[str, list[int]] = {}
        for stream, (host, port) in enumerate(beams.voltage_endpoints()):
            if replies.get(f"{host}:{port}") == "OK":
                by_host.setdefault(host, []).append(stream)
        source = Path(voltage_archive.__file__).read_bytes()
        args = json.dumps({"dest": dest, "start": start_s, "stop": stop_s,
                           "since": since - 5.0, "wait_s": 120.0,
                           "live_dir": str(site_path("voltage_dump_dir"))})

        async def one(host: str, streams: list[int]) -> None:
            a = json.dumps({**json.loads(args), "streams": streams})
            cmd = (["python3", "-", a] if host == LOCAL_HOSTNAME else
                   ["ssh", "-o", "BatchMode=yes", host, "python3", "-", shlex.quote(a)])
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
                out, err = await asyncio.wait_for(proc.communicate(source), timeout=900)
                res = json.loads(out.decode().strip().splitlines()[-1])
            except (OSError, ValueError, IndexError, asyncio.TimeoutError) as exc:
                logger.warning("voltage archive %s on %s failed: %s", name, host, exc)
                return
            states = {s: v["state"] for s, v in res["streams"].items()}
            log = logger.info if all(v == "moved" for v in states.values()) else logger.warning
            log("voltage archive %s on %s -> %s: %s", name, host, dest, states)

        await asyncio.gather(*(one(h, s) for h, s in by_host.items()))

    # ---------------------------------------------------------- trigger card

    def _collect_context(self, event_epoch: float) -> list[list]:
        sel = [m for m in self.context if abs(m[0] - event_epoch) <= self.ctx_window_s]
        sel.sort(key=lambda m: -m[3])
        del sel[self.ctx_max_members:]
        sel.sort(key=lambda m: m[0])
        return [[round(t - event_epoch, 4), b, round(dm, 3), round(snr, 2), w]
                for t, b, dm, snr, w in sel]

    def _sky(self, event_utc: datetime | None, beam: int, radec: bool = True,
             sun: bool = False) -> dict | None:
        """Pointing of ``beam`` from the weights live at ``event_utc``; None if unresolvable."""
        if event_utc is None:
            return None
        try:
            return self.registry.sky_for(event_utc, int(beam), radec=radec, sun=sun)
        except Exception:
            logger.exception("weights registry lookup failed")
            return None

    def _gulp_utc(self, key: tuple) -> str:
        """ISO arrival time of a gulp's first sample, or '' without a UTC_START."""
        utc_start_s, gulp = key
        if not utc_start_s:
            return ""
        return timing.samp_to_utc(
            int(gulp or 0) * 8192,
            timing.parse_dada_utc(utc_start_s)).isoformat(timespec="milliseconds")

    def _sky_table(self, key: tuple) -> cluster.SkyTable | None:
        """Beam pointing table for one gulp, or None to fall back to beam index.

        Resolved once per gulp from the weights live at the gulp's start time
        and cached by weights id. None when the registry cannot name a single
        product for the time (no event, partial deploy, unregistered payload);
        clustering then degrades to the beam-index axis and tags nothing on an
        unmeasured sky extent.
        """
        utc_start_s, gulp = key
        if not utc_start_s:
            return None
        try:
            gulp_utc = timing.samp_to_utc(int(gulp or 0) * 8192,
                                          timing.parse_dada_utc(utc_start_s))
            pointings = self.registry.pointings_for(gulp_utc)
        except Exception:
            logger.exception("weights registry pointings lookup failed")
            return None
        if not pointings:
            return None
        wid = pointings.get("weights_id") or ""
        table = self._sky_tables.get(wid)
        if table is None:
            table = cluster.SkyTable.from_pointings(pointings)
            if table is None:
                return None
            self._sky_tables[wid] = table
            self._sky_params[wid] = self._params_for_pointings(wid, pointings)
            logger.info("beam pointing table loaded for weights %s (%d beams)",
                        wid or "<unnamed>", table.n)
        else:
            # The registry watcher can add widths after this product's first
            # gulp. Reuse immutable pointings, but refresh derived link scales.
            params = self._sky_params.get(wid, self.params)
            fx, fy = pointings.get('beam_fwhm_x_deg'), pointings.get('beam_fwhm_y_deg')
            expected = (float(fx), float(fy)) if fx and fy and fx > 0 and fy > 0 else (
                self.params.beam_fwhm_x_deg, self.params.beam_fwhm_y_deg)
            if (params.beam_fwhm_x_deg, params.beam_fwhm_y_deg) != expected:
                self._sky_params[wid] = self._params_for_pointings(wid, pointings)
        return table

    def _params_for_pointings(self, wid: str, pointings: dict) -> cluster.ClusterParams:
        """Cluster params for one weights product: the registry's beam ellipse
        when the product carries one, the configured fallback otherwise."""
        fx, fy = pointings.get("beam_fwhm_x_deg"), pointings.get("beam_fwhm_y_deg")
        if fx and fy and fx > 0 and fy > 0:
            logger.info("sky link scales for weights %s from the registry product: "
                        "%.2f deg E-W x %.2f deg N-S", wid or "<unnamed>", fx, fy)
            return dataclasses.replace(self.params, beam_fwhm_x_deg=float(fx), beam_fwhm_y_deg=float(fy))
        logger.info("weights %s carries no beam ellipse; sky link scales from config: "
                    "%.2f deg E-W x %.2f deg N-S", wid or "<unnamed>",
                    self.params.beam_fwhm_x_deg, self.params.beam_fwhm_y_deg)
        return self.params

    def _params_for(self, sky: cluster.SkyTable | None) -> cluster.ClusterParams:
        """Cluster params to use for a gulp given its pointing table."""
        if sky is None:
            return self.params
        return self._sky_params.get(sky.weights_id or "", self.params)

    def _pointings(self, event_utc: datetime | None) -> dict | None:
        if event_utc is None:
            return None
        try:
            return self.registry.pointings_for(event_utc)
        except Exception:
            logger.exception("weights registry pointings lookup failed")
            return None

    async def _delayed_card(self, cl: cluster.Cluster, name: str, event_utc: datetime,
                            start_s: str, stop_s: str, loc: beams.StreamLocation,
                            reason: str,
                            card_gulp: tuple[gulp_card.GulpReport, int] | None = None
                            ) -> None:
        # Hold the card back so context candidates from lagging jobs arrive.
        await asyncio.sleep(self.ctx_delay_s)
        c = cl.peak
        # Fast-path cards start as single trials. The cluster row usually
        # exists by now, so take the envelope numbers from it.
        row = self.conn.execute("SELECT n_members, n_beams, sky_extent_deg"
                                " FROM clusters WHERE name = ?", (name,)).fetchone()
        n_members, n_beams, sky_extent = (
            row if row else (cl.n_members, cl.n_beams, cl.sky_extent_deg))
        card = {
            "candname": name,
            "source": "blind",
            "t2d_commit": self.t2d_commit,
            "event_utc": event_utc.isoformat(timespec="milliseconds"),
            "beam": c.beam,
            "local_beam": beams.local_beam(c.beam),
            "stream": loc.stream,
            "snr": c.snr,
            "dm": c.dm,
            "width": c.width,
            "samp": c.samp,
            "n_members": n_members,
            "n_beams": n_beams,
            # Largest pairwise sky separation of the cluster's beams, degrees.
            # Null when no pointing table was available at clustering time.
            "sky_extent_deg": sky_extent,
            "sky": self._sky(event_utc, c.beam, sun=True),
            # Full pointing table of the weights live at the event, so the
            # plotter on either node draws the footprint without the registry.
            "pointings": self._pointings(event_utc),
            "trigger_reason": reason,
            "dump_utc_start": start_s,
            "dump_utc_stop": stop_s,
            "dump_dir": loc.dump_dir,
            "context": {
                "window_s": self.ctx_window_s,
                "members": self._collect_context(event_utc.timestamp()),
            },
        }
        if card_gulp is not None:
            # Every trial of the gulp and what t2d decided about each cluster,
            # for T3's bottom row. Fail soft: a card without it still plots.
            try:
                card["gulp"] = gulp_card.gulp_block(*card_gulp)
                body = gulp_card.card_json(card)
            except Exception:
                logger.exception("gulp block for card %s failed; card written "
                                 "without it", name)
                card.pop("gulp", None)
                body = gulp_card.card_json(card)
        else:
            body = gulp_card.card_json(card)
        fname = f"{name}.json"
        try:
            if loc.host == LOCAL_HOSTNAME:
                Path(loc.spool_dir).mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=loc.spool_dir, suffix=".tmp")
                with os.fdopen(fd, "w") as f:
                    f.write(body)
                os.rename(tmp, Path(loc.spool_dir) / fname)
            else:
                proc = await asyncio.create_subprocess_exec(
                    "ssh", loc.host,
                    f"mkdir -p {loc.spool_dir} && cat > {loc.spool_dir}/{fname}.tmp "
                    f"&& mv {loc.spool_dir}/{fname}.tmp {loc.spool_dir}/{fname}",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
                _, err = await proc.communicate(body.encode())
                if proc.returncode != 0:
                    raise OSError(err.decode(errors="replace"))
        except Exception:
            logger.exception("trigger card %s write failed", name)
            return
        logger.info("trigger card %s -> %s:%s", name, loc.host, loc.spool_dir)

    # ------------------------------------------------------------- heartbeat

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(60)
            # Pet the watchdog from the event loop itself, that being the
            # thread that wedges. WatchdogSec=180 tolerates two missed beats.
            sdnotify.watchdog()
            n_trig = self.conn.execute(
                "SELECT count(*) FROM triggers WHERE created_utc >= ?",
                ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(
                    timespec="milliseconds"),)).fetchone()[0]
            mode = (" [SHADOW]" if self.shadow else
                    "" if self.dumps_enabled else " [DUMPS DISABLED]")
            logger.info("heartbeat: %d batches, %d cands -> %d clusters stored, "
                        "%d trigger decisions (last minute), %d gulps skipped "
                        "incomplete / %d late batches (totals)%s",
                        self.n_batches, self.n_cands, self.n_clusters, n_trig,
                        self.n_skipped_gulps, self.n_late_batches, mode)
            self.n_batches = self.n_cands = self.n_clusters = 0


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="T2 clustering + trigger daemon")
    p.add_argument("config", nargs="?")
    p.add_argument("--shadow", action="store_true",
                   help="full chain but no dumps, no trigger cards")
    p.add_argument("--log-file")
    args = p.parse_args(argv)
    args.log_file = site_value("t2d_log", override=args.log_file)

    logsetup.setup(args.log_file)
    with site_path("t2_config", override=args.config).open() as f:
        cfg = yaml.safe_load(f)
    try:
        shadow = run_mode.flag(cfg, "shadow") or args.shadow
        run_mode.flag(cfg, "dumps_enabled")
    except ValueError as exc:
        sys.exit(f"t2d: {exc}")
    for line in run_mode.assumptions(cfg):
        logger.warning(line)

    daemon = T2Daemon(cfg, shadow=shadow)
    logger.info("t2d starting%s: t2d_commit=%s, db=%s, dumps=%s, voltage=%s, "
                "dm_windows=%s, veto_widths=%s, max_cands_per_gulp=%d",
                " in SHADOW mode" if shadow else "",
                daemon.t2d_commit,
                site_value("t2_db", override=cfg.get("db")),
                "enabled" if daemon.dumps_enabled else "DISABLED (commissioning)",
                "enabled" if daemon.voltage_enabled else "disabled",
                ", ".join(f"{w.name}(voltage={'on' if w.voltage else 'off'}, "
                          f"intensity={'on' if w.intensity else 'off'})"
                          for w in daemon.voltage_windows) or "none",
                sorted(daemon.veto_widths) or "none", daemon.max_cands_per_gulp)
    try:
        asyncio.run(daemon.serve())
    except KeyboardInterrupt:
        logger.info("stopped")


if __name__ == "__main__":
    main()
