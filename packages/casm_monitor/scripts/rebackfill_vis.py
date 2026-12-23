#!/usr/bin/env python
"""Re-read one observation's visibilities into full-input monitor shards.

The Visibilities cache can hold integrations of an observation saved under an
earlier, smaller input set. This script re-reads those integrations from the
raw correlator files with the collector's own code
(``VisCollector._process_run`` and ``_flush_buffer``: ``read_run``, the shard
arrays, metadata and input identity) and replaces their ``vis_full`` and
``vis_avg8`` shards with ones over the input set the collector caches now.
Every replaced ``vis_avg8`` shard keeps exactly the integrations it held.

Scope: integrations of ``--obs`` from ``--since`` up to the first one the store
already holds at the full input set (the live collector's). Nothing from there
on is written, nor the ``vis`` watermark, the latest-integration mirror or the
collector's ``vis_avg8`` staging file; the collector code's side outputs go to
a private directory under ``$TMPDIR``.

Order for each group (one ``vis_avg8`` shard and its ``vis_full`` shards):

1. read the raw files, holding no database lock;
2. note the group in the journal (``staging/rebackfill_vis_<obs>.json``);
3. write the new shard directories under new names (``ShardWriter``, the
   manifest insert deferred);
4. one ``BEGIN IMMEDIATE`` transaction inserts the new manifest rows and
   deletes the old ones, after checking the old ones are still there;
5. after ``GRACE_S`` the replaced directories go to ``.trash`` and are removed.

Readers list shards through the manifest, so they see either the old shards or
the new ones, never a missing or half-written one. After a crash, a rerun
removes every directory of a journaled integration that the manifest does not
reference (an unpublished new one or a replaced old one), then continues.

Dry run (the default) prints the plan and changes nothing::

    PYTHONPATH=. python scripts/rebackfill_vis.py --config CONFIG \\
        --obs 2026-12-19-06:22:24 --since 2026-12-19T06:22:24Z

A gap with no shards at all (the collector was down longer than
``vis.backfill_hours``) has no smaller shard to end the scope; give its end
with ``--until`` (the first integration not to write). Integrations already
held at the full input set are skipped.

Execute (``--limit N`` stops after N integrations; a rerun continues)::

    TMPDIR=<scratch_dir> PYTHONPATH=. python scripts/rebackfill_vis.py ... --execute
"""

from __future__ import annotations

import argparse
import dataclasses
import fcntl
import json
import logging
import math
import os
import shutil
import signal
import sqlite3
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

from casm_monitor.collectors import rowmap
from casm_monitor.collectors import vis as V
from casm_monitor.collectors.base import CollectorContext
from casm_monitor.config import Settings, load_settings
from casm_monitor.store import ShardWriter, Store, ensure_contained, iso_compact, referenced_shard_ids
from casm_monitor.store.db import _jdump
from casm_monitor.store.shards import TRASH_DIRNAME
from casm_monitor.util import parse_iso

log = logging.getLogger("rebackfill_vis")

# Input-set identity a new shard must share with the collector's newest shard.
IDENTITY_KEYS = ("inputs", "corr_inputs", "input_map", "slots", "adcs",
                 "nchan", "chan_avg", "freq_top_mhz", "chan_bw_mhz", "freq_order")
GRACE_S = 120.0       # replaced directories outlive the swap this long (s): reads that listed them finish
PAUSE_S = 1.0         # sleep per integration read (s)
NICE = 10             # os.nice increment
FREE_FACTOR = 3.0     # free space needed on the store disk, in multiples of the bytes written
EST_READ_S = 1.0      # raw read per integration at about 70 inputs, cold file, measured 0.3-0.9 (s)
EST_WRITE_S = 3.0     # shard writes per integration at 72 inputs, measured on the scratch disk (s)
PROGRESS_EVERY = 10   # integrations


class Refusal(Exception):
    """A plain reason to change nothing."""


class Changed(Exception):
    """The manifest changed under a group between plan and swap."""


# -- small helpers --------------------------------------------------------
def utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{n / 1e6:.1f} MB"


def split(k: int) -> tuple[int, int]:
    """Integration number -> (file_idx, int_idx)."""
    return divmod(int(k), V.INTEGRATIONS_PER_FILE)


def number(file_idx: int, int_idx: int) -> int:
    return int(file_idx) * V.INTEGRATIONS_PER_FILE + int(int_idx)


def label(k: int) -> str:
    f, i = split(k)
    return f"{f}/{i}"


def dir_bytes(path: str | os.PathLike[str]) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.stat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def identity(meta: dict[str, Any]) -> dict[str, Any]:
    return {k: meta.get(k) for k in IDENTITY_KEYS}


def journal_path(settings: Settings, obs: str) -> Path:
    return Path(settings.store_root) / "staging" / f"rebackfill_vis_{obs}.json"


def lock_path(settings: Settings) -> Path:
    return Path(settings.store_root) / "staging" / "rebackfill_vis.lock"


def read_journal(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise Refusal(f"The journal {path} is unreadable ({exc}). Inspect it by hand.") from exc
    data.setdefault("entries", [])
    return data


def save_journal(path: Path, data: dict[str, Any]) -> None:
    """Atomic replace, fsynced: the journal must survive a crash right after."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    with open(tmp, "w") as fh:
        json.dump(data, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def discard_dir(path: Path, store_root: Path) -> None:
    """Move an unreferenced shard directory to ``.trash`` and remove it there.

    The retention pass empties ``.trash`` too, so a failed removal is retried.
    """
    root = Path(store_root).resolve()
    src = ensure_contained(path, root / "shards")
    trash = root / TRASH_DIRNAME
    trash.mkdir(parents=True, exist_ok=True)
    dest = ensure_contained(trash / f"rebackfill-{uuid.uuid4().hex[:12]}", trash)
    os.rename(src, dest)
    try:
        shutil.rmtree(dest)
    except OSError as exc:
        log.warning("could not remove %s (left in .trash for the retention pass): %s", dest, exc)


def unreferenced_dirs(store: Store, settings: Settings, entry: dict[str, Any]) -> list[Path]:
    """Shard directories of a journaled group that the manifest does not reference.

    A directory belongs to an integration by name: ``<iso t0>`` (the collector)
    or ``<iso t0>_<6 hex>`` (a second write for the same t0).
    """
    root = Path(settings.store_root).resolve()
    out = []
    for stream, t0s in entry["t0s"].items():
        sdir = root / "shards" / stream
        if not sdir.is_dir():
            continue
        for t0 in t0s:
            base = iso_compact(float(t0))
            for child in sorted(sdir.glob(f"{base}*")):
                tail = child.name[len(base):]
                if tail and not (len(tail) == 7 and tail[0] == "_"
                                 and all(c in "0123456789abcdef" for c in tail[1:])):
                    continue
                path = ensure_contained(child, root)
                if not store.query("SELECT 1 FROM shards WHERE path = ?", (str(path),)):
                    out.append(path)
    return out


# -- the plan -------------------------------------------------------------
@dataclass
class Group:
    """One ``vis_avg8`` shard's integrations (or a run of integrations with
    none) and what is rewritten for them."""

    members: list[int]
    rewrite_full: list[int]
    full_rows: dict[int, dict[str, Any]]
    avg8_row: dict[str, Any] | None
    rewrite_avg8: bool
    problem: str | None = None

    def old_rows(self) -> list[dict[str, Any]]:
        rows = [self.full_rows[k] for k in self.rewrite_full if k in self.full_rows]
        if self.rewrite_avg8 and self.avg8_row is not None:
            rows.append(self.avg8_row)
        return rows


@dataclass
class Plan:
    obs: str
    obs_t0: float
    layout: Path
    wired: list[int]
    newest_full: dict[str, Any]
    newest_avg8: dict[str, Any] | None
    since_k: int
    join_k: int | None
    groups: list[Group] = field(default_factory=list)     # this run
    later: list[Group] = field(default_factory=list)      # beyond --limit
    skipped: list[Group] = field(default_factory=list)    # with a problem
    full_bytes: float = 0.0
    avg8_bytes: float = 0.0
    old_full_bytes: float = 0.0
    old_avg8_bytes: float = 0.0
    free_bytes: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    pending: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def n_read(self) -> int:
        return sum(len(g.members) for g in self.groups)

    @property
    def bytes_write(self) -> float:
        return sum(len(g.rewrite_full) * self.full_bytes
                   + (len(g.members) * self.avg8_bytes if g.rewrite_avg8 else 0.0) for g in self.groups)

    @property
    def bytes_freed(self) -> float:
        return sum(sum(1 for k in g.rewrite_full if k in g.full_rows) * self.old_full_bytes
                   + (len(g.members) * self.old_avg8_bytes if g.rewrite_avg8 and g.avg8_row else 0.0)
                   for g in self.groups)


def obs_rows(store: Store, stream: str, obs: str, obs_t0: float) -> list[dict[str, Any]]:
    """Committed shards of ``stream`` that belong to ``obs``, oldest first."""
    return [r for r in store.list_shards(stream, t0=obs_t0 - V.DT_S)
            if (r["meta"] or {}).get("obs") == obs]


def members_of(row: dict[str, Any]) -> list[int]:
    meta = row["meta"] or {}
    files, ints = meta.get("file_idx"), meta.get("int_idx")
    if isinstance(files, list):
        return [number(f, i) for f, i in zip(files, ints)]
    return [number(files, ints)]


def raw_checker(vis_dir: Path, obs: str) -> Callable[[int], str | None]:
    """Integration number -> None when complete in its raw file, else why not."""
    files = {f.index: f for f in V.scan_observation_files(vis_dir, obs)}
    newest = max(files, default=None)
    complete: dict[int, int] = {}

    def problem(k: int) -> str | None:
        f, i = split(k)
        entry = files.get(f)
        name = f"{obs}.dat.{f}"
        if entry is None:
            return f"raw file {name} is missing"
        if f not in complete:
            try:
                offset = V.header_bytes(entry.path)
            except OSError as exc:
                return f"raw file {name} is unreadable ({exc})"
            complete[f] = V.safe_integrations(entry.size, offset, growing=not entry.full and f == newest)
        if i >= complete[f]:
            return f"raw file {name} holds {complete[f]} complete integrations; integration {i} is not one of them"
        return None

    return problem


def make_plan(settings: Settings, store: Store, obs: str, since_ts: float, *,
              limit: int | None = None, journal: dict[str, Any] | None = None,
              until_ts: float | None = None) -> Plan:
    """Work out what a run would read and replace. Reads only."""
    try:
        obs_t0 = V.obs_start_unix(obs)
    except ValueError as exc:
        raise Refusal(f"--obs {obs!r} is not an observation name like 2026-12-19-06:22:24.") from exc
    layout = rowmap.array_layout(settings)
    wired = V.input_sets(layout)["wired"]
    if not wired:
        raise Refusal(f"The layout in force ({layout}) has no wired inputs.")
    collector = V.VisCollector(settings)
    want = {"inputs": wired, **{k: None for k in IDENTITY_KEYS if k != "inputs"},
            **collector._identity(wired)}

    fulls = obs_rows(store, V.STREAM_FULL, obs, obs_t0)
    avgs = obs_rows(store, V.STREAM_AVG8, obs, obs_t0)
    if not fulls:
        raise Refusal(f"The store holds no vis_full shard of {obs}.")
    newest = fulls[-1]
    newest_inputs = [int(i) for i in newest["meta"].get("inputs") or []]
    if len(wired) < len(newest_inputs):
        raise Refusal(f"The layout in force ({layout.name}) gives {len(wired)} inputs, fewer than the "
                      f"{len(newest_inputs)} of the newest shard ({utc(newest['t0'])}). Nothing was changed.")
    ident_newest = {k: v for k, v in identity(newest["meta"]).items() if k not in ("nchan", "chan_avg",
                    "freq_top_mhz", "chan_bw_mhz", "freq_order")}
    ident_want = {k: v for k, v in want.items() if k in ident_newest}
    if ident_newest != ident_want:
        raise Refusal(f"The layout in force ({layout.name}, {len(wired)} inputs) differs from the one the "
                      f"collector used for the newest shard ({utc(newest['t0'])}, {len(newest_inputs)} inputs). "
                      "Rerun once the collector has published an integration under this layout.")
    full_ident = identity(newest["meta"])

    def is_full(row: dict[str, Any]) -> bool:
        return identity(row["meta"] or {}) == full_ident

    by_k: dict[int, dict[str, Any]] = {}
    for row in fulls:
        k = members_of(row)[0]
        if k in by_k:
            raise Refusal(f"Two vis_full shards hold integration {label(k)} of {obs} "
                          f"(ids {by_k[k]['id']} and {row['id']}). Resolve that by hand first.")
        by_k[k] = row
    avg8_of: dict[int, dict[str, Any]] = {}
    for row in avgs:
        for k in members_of(row):
            if k in avg8_of:
                raise Refusal(f"Two vis_avg8 shards hold integration {label(k)} of {obs} "
                              f"(ids {avg8_of[k]['id']} and {row['id']}). Resolve that by hand first.")
            avg8_of[k] = row
    avg8_ident = {k: v for k, v in full_ident.items() if k not in ("nchan", "chan_avg", "freq_top_mhz", "chan_bw_mhz")}

    def avg8_is_full(row: dict[str, Any]) -> bool:
        return {k: (row["meta"] or {}).get(k) for k in avg8_ident} == avg8_ident

    avg8_full = [r for r in avgs if avg8_is_full(r)]

    # The live collector's full-input shards begin after the last smaller one.
    reduced = [k for k, row in by_k.items() if not is_full(row)]
    join_k = None
    if reduced:
        after = sorted(k for k, row in by_k.items() if k > max(reduced) and is_full(row))
        if not after:
            raise Refusal("No full-input shard follows the last smaller one: the collector has not yet "
                          "published under this layout. Nothing was changed.")
        join_k = after[0]
    elif until_ts is not None:
        # A gap with no shards at all (the collector was down longer than
        # backfill_hours): fill up to --until, which a full shard must follow.
        until_k = math.ceil((until_ts - obs_t0) / V.DT_S - 1e-6)
        if not any(k >= until_k and is_full(row) for k, row in by_k.items()):
            raise Refusal(f"No full-input shard at or after --until {utc(until_ts)}. Nothing was changed.")
        join_k = until_k
    noted = (journal or {}).get("join")
    if noted is not None:
        noted_k = number(*noted)
        if join_k is not None and join_k != noted_k:
            raise Refusal(f"The journal names the first full-input integration {label(noted_k)}; the store says "
                          f"{label(join_k)}. Inspect {journal_path(settings, obs)} by hand.")
        join_k = noted_k

    since_k = max(0, math.ceil((since_ts - obs_t0) / V.DT_S - 1e-6))
    plan = Plan(obs=obs, obs_t0=obs_t0, layout=layout, wired=wired, newest_full=newest,
                newest_avg8=avg8_full[-1] if avg8_full else None, since_k=since_k, join_k=join_k,
                pending=list((journal or {}).get("entries") or []))
    rewired = getattr(settings, "snap_rewired_ts", None)
    first_ts = V.integration_time(obs_t0, *split(since_k))
    if rewired is not None and first_ts < rewired:
        plan.notes.append(
            f"snap.rewired in this config is {utc(rewired)}: the page shows no history before it. To show the "
            f"re-read hours, set snap.rewired.utc to {utc(first_ts)} in the web and collector configs and "
            "restart both.")
    if join_k is None or since_k >= join_k:
        plan.notes.append("Every integration in range already holds the full input set.")
        return plan

    targets = range(since_k, join_k)
    state = {k: ("full" if k in by_k and is_full(by_k[k]) else "smaller" if k in by_k else "missing")
             for k in targets}
    plan.counts = {"smaller": sum(v == "smaller" for v in state.values()),
                   "missing": sum(v == "missing" for v in state.values()),
                   "full": sum(v == "full" for v in state.values())}
    raw = raw_checker(Path(settings.vis_dir), obs)
    try:
        referenced = referenced_shard_ids(store)
    except sqlite3.OperationalError:
        referenced = set()

    def needs_full(k: int) -> bool:
        return k < join_k and not (k in by_k and is_full(by_k[k]))

    groups: list[Group] = []
    seen: set[int] = set()
    loose: list[int] = []

    def close_loose() -> None:
        while loose:
            run = [loose.pop(0)]
            while loose and loose[0] == run[-1] + 1 and len(run) < V.AVG_BUFFER:
                run.append(loose.pop(0))
            groups.append(Group(members=run, rewrite_full=[k for k in run if needs_full(k)],
                                full_rows={k: by_k[k] for k in run if k in by_k}, avg8_row=None, rewrite_avg8=True))

    for k in targets:
        if k in seen:
            continue
        row = avg8_of.get(k)
        if row is None:
            if needs_full(k):
                loose.append(k)
            continue
        close_loose()
        members = sorted(members_of(row))
        seen.update(members)
        rewrite_full = [m for m in members if needs_full(m)]
        rewrite_avg8 = not avg8_is_full(row)
        if not rewrite_full and not rewrite_avg8:
            continue
        group = Group(members=members, rewrite_full=rewrite_full,
                      full_rows={m: by_k[m] for m in members if m in by_k}, avg8_row=row, rewrite_avg8=rewrite_avg8)
        if members[0] < since_k:
            plan.notes.append(f"The vis_avg8 shard at {utc(row['t0'])} starts before --since: all "
                              f"{len(members)} of its integrations are re-read.")
        if members[-1] >= join_k:
            plan.notes.append(f"The vis_avg8 shard at {utc(row['t0'])} reaches past the first full-input "
                              "integration: it is replaced whole, its later vis_full shards are left as they are.")
        groups.append(group)
    close_loose()

    for group in groups:
        reasons = [p for p in (raw(k) for k in group.members) if p]
        for old in group.old_rows():
            if int(old["id"]) in referenced or (old["meta"] or {}).get("pinned"):
                reasons.append(f"shard {old['id']} ({old['stream']}) is pinned or referenced")
            if not set(int(i) for i in old["meta"].get("inputs") or []) <= set(wired):
                reasons.append(f"shard {old['id']} holds inputs the layout in force does not cache")
        if reasons:
            group.problem = "; ".join(dict.fromkeys(reasons))

    # Oldest first; a group is never split, and once one waits for a rerun the rest do too.
    budget = None if limit is None else int(limit)
    for group in groups:
        if group.problem:
            plan.skipped.append(group)
        elif plan.later or (budget is not None and plan.groups and plan.n_read + len(group.members) > budget):
            plan.later.append(group)
        else:
            plan.groups.append(group)

    # Bytes per shard from the newest full-input shards on disk; old ones from the first replaced.
    n_bl = len(wired) * (len(wired) + 1) // 2
    plan.full_bytes = float(dir_bytes(newest["path"]) or n_bl * V.NCHAN * 8)
    if plan.newest_avg8 is not None:
        plan.avg8_bytes = dir_bytes(plan.newest_avg8["path"]) / max(1, len(members_of(plan.newest_avg8)))
    plan.avg8_bytes = plan.avg8_bytes or n_bl * V.AVG_NCHAN * 8
    first = plan.groups[0] if plan.groups else None
    if first is not None:
        old_full = next((first.full_rows[k] for k in first.rewrite_full if k in first.full_rows), None)
        if old_full is not None:
            plan.old_full_bytes = float(dir_bytes(old_full["path"]))
        if first.avg8_row is not None and first.rewrite_avg8:
            plan.old_avg8_bytes = dir_bytes(first.avg8_row["path"]) / max(1, len(first.members))
    plan.free_bytes = shutil.disk_usage(settings.store_root).free
    return plan


def print_plan(plan: Plan, out: Callable[[str], None] = print, pause_s: float = PAUSE_S) -> None:
    out(f"Observation {plan.obs} (started {utc(plan.obs_t0)}).")
    out(f"Layout in force: {plan.layout} ({len(plan.wired)} inputs); the newest vis_full shard "
        f"({utc(plan.newest_full['t0'])}) holds the same inputs.")
    for note in plan.notes:
        out(f"Note: {note}")
    if plan.pending:
        out(f"A previous run left {len(plan.pending)} group(s) in its journal: --execute first removes "
            "their unreferenced shard directories.")
    if plan.join_k is None:
        return
    join_ts = V.integration_time(plan.obs_t0, *split(plan.join_k))
    out(f"Full-input shards begin at integration {label(plan.join_k)} ({utc(join_ts)}); "
        "nothing from there on is written.")
    if plan.since_k >= plan.join_k:
        return
    since_ts = V.integration_time(plan.obs_t0, *split(plan.since_k))
    n_target = plan.join_k - plan.since_k
    out(f"From {utc(since_ts)}: {n_target} integrations before that point: {plan.counts.get('smaller', 0)} "
        f"with fewer inputs, {plan.counts.get('missing', 0)} with no vis_full shard, "
        f"{plan.counts.get('full', 0)} already full.")
    all_groups = plan.groups + plan.later
    n_full = sum(len(g.rewrite_full) for g in all_groups)
    n_fill = sum(sum(1 for k in g.rewrite_full if k not in g.full_rows) for g in all_groups)
    avg_old = [g for g in all_groups if g.rewrite_avg8 and g.avg8_row is not None]
    avg_new = [g for g in all_groups if g.rewrite_avg8 and g.avg8_row is None]
    out(f"  vis_full: {n_full - n_fill} shards to replace, {n_fill} missing integrations to fill.")
    out(f"  vis_avg8: {len(avg_old)} shards ({sum(len(g.members) for g in avg_old)} integrations) to replace "
        f"with the same grouping, {len(avg_new)} new.")
    if plan.later:
        out(f"This run (--limit): {plan.n_read} integrations in {len(plan.groups)} group(s); "
            f"{sum(len(g.members) for g in plan.later)} are left for a rerun.")
    files: dict[int, list[int]] = {}
    for g in plan.groups:
        for k in g.members:
            f, i = split(k)
            files.setdefault(f, []).append(i)
    out(f"This run reads {plan.n_read} integrations from {len(files)} raw file(s) (read only):")
    for f, ints in sorted(files.items()):
        out(f"  {plan.obs}.dat.{f}  integrations {min(ints)}-{max(ints)} ({len(ints)})")
    if plan.skipped:
        out(f"Skipped, left as they are ({len(plan.skipped)} group(s)):")
        for g in plan.skipped:
            out(f"  integrations {label(g.members[0])}-{label(g.members[-1])}: {g.problem}")
    else:
        out("Skipped: none.")
    need = FREE_FACTOR * plan.bytes_write
    out(f"Bytes to write: about {gb(plan.bytes_write)} ({gb(plan.full_bytes)} per vis_full shard, "
        f"{gb(plan.avg8_bytes)} per integration of vis_avg8). The replaced shards free about "
        f"{gb(plan.bytes_freed)} {GRACE_S:.0f} s after each swap.")
    out(f"Free on the store disk: {gb(plan.free_bytes)}; needed {FREE_FACTOR:.0f} x {gb(plan.bytes_write)} = {gb(need)}.")
    per = EST_READ_S * len(plan.wired) / 70.0 + EST_WRITE_S + pause_s
    out(f"Expected time: about {plan.n_read * per / 60:.0f} min ({per:.1f} s per integration).")


# -- the collector's publish code, captured ---------------------------------
class _Capture:
    """Takes ShardWriter's place in the collector context: keeps each shard
    the collector code would publish, in memory."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def write(self, stream, array, *, t0, t1=None, meta=None, chunks=None):
        self.items.append(dict(stream=stream, array=np.asarray(array), t0=float(t0),
                               t1=float(t0 if t1 is None else t1), meta=dict(meta or {}), chunks=chunks))
        return {}


class _NullStore:
    """Takes the collector's scalars, events and watermarks and keeps none."""

    read_only = False

    def put_scalar(self, *args, **kwargs) -> None:
        pass

    def put_scalars(self, *args, **kwargs) -> None:
        pass

    def latest_scalar(self, name):
        return None

    def add_event(self, *args, **kwargs) -> int:
        return 0

    def set_watermark(self, *args, **kwargs) -> None:
        pass

    def get_watermark(self, stream, key, default=None):
        return default


class _Deferred:
    """Store stand-in for ShardWriter: its replay check finds nothing (the old
    row is still committed, so a new directory name is chosen) and its manifest
    insert is kept for the swap transaction."""

    read_only = False

    def __init__(self, store_root: Path) -> None:
        self.store_root = Path(store_root)
        self.rows: list[dict[str, Any]] = []

    def list_shards(self, *args, **kwargs) -> list:
        return []

    def register_shard(self, **row) -> int:
        self.rows.append(row)
        return 0


def read_group(collector: V.VisCollector, sink: CollectorContext, plan: Plan, group: Group) -> list[dict[str, Any]]:
    """Run the collector's read and publish code over one group; return the
    shards it would publish (vis_full per member, then one vis_avg8)."""
    sink.shards.items.clear()
    collector._buffer, collector._buffer_inputs, collector._buffer_obs = [], [], None
    items = [V.PendingIntegration(file_idx=split(k)[0], int_idx=split(k)[1],
                                  ts=V.integration_time(plan.obs_t0, *split(k)), first_of_file=split(k)[1] == 0)
             for k in group.members]
    for run in V.contiguous_runs(items, V.AVG_BUFFER):
        collector._process_run(sink, plan.obs, run, plan.wired)
    collector._flush_buffer(sink, force=True)
    return list(sink.shards.items)


def check_capture(plan: Plan, group: Group, items: list[dict[str, Any]]) -> tuple[dict[int, dict], dict]:
    """The captured shards match the group and the collector's newest identity, or Changed."""
    fulls = [c for c in items if c["stream"] == V.STREAM_FULL]
    avgs = [c for c in items if c["stream"] == V.STREAM_AVG8]
    if len(fulls) != len(group.members) or len(avgs) != 1:
        raise Changed(f"the raw read gave {len(fulls)} of {len(group.members)} integrations")
    want = identity(plan.newest_full["meta"])
    by_k = {}
    for c, k in zip(fulls, group.members):
        if number(c["meta"]["file_idx"], c["meta"]["int_idx"]) != k:
            raise Changed(f"integration {label(k)} came back as {c['meta']['file_idx']}/{c['meta']['int_idx']}")
        if identity(c["meta"]) != want:
            raise Changed(f"integration {label(k)} was read with another input identity")
        old = group.full_rows.get(k)
        if old is not None and float(old["t0"]) != c["t0"]:
            raise Changed(f"integration {label(k)} re-reads with time {c['t0']!r}, stored {old['t0']!r}")
        by_k[k] = c
    avg = avgs[0]
    if avg["meta"].get("t") != [by_k[k]["t0"] for k in group.members]:
        raise Changed("the vis_avg8 shard came back with other integrations")
    if group.avg8_row is not None and [float(t) for t in group.avg8_row["meta"].get("t") or []] != avg["meta"]["t"]:
        raise Changed("the stored vis_avg8 shard holds other time stamps")
    if plan.newest_avg8 is not None:
        keys = ("inputs", "corr_inputs", "input_map", "slots", "adcs", "chan_avg", "freq_top_mhz", "chan_bw_mhz")
        if {k: avg["meta"].get(k) for k in keys} != {k: plan.newest_avg8["meta"].get(k) for k in keys}:
            raise Changed("the vis_avg8 shard was built with another input identity")
    return by_k, avg


def swap(store: Store, new_rows: list[dict[str, Any]], old_rows: list[dict[str, Any]],
         keys: list[tuple[str, float]]) -> None:
    """One transaction: the old rows must still be there and alone at their t0;
    insert the new rows, delete the old ones."""
    old_ids = [int(r["id"]) for r in old_rows]
    marks = ",".join("?" * len(old_ids))
    with store.transaction() as conn:
        if old_ids:
            found = {int(r[0]) for r in conn.execute(f"SELECT id FROM shards WHERE id IN ({marks})", old_ids)}
            if found != set(old_ids):
                raise Changed("a shard to replace is gone from the manifest")
        for stream, t0 in keys:
            ids = {int(r[0]) for r in conn.execute("SELECT id FROM shards WHERE stream = ? AND t0 = ?", (stream, t0))}
            if ids - set(old_ids):
                raise Changed(f"another {stream} shard now holds t0 {t0!r}")
        now = time.time()
        for row in new_rows:
            conn.execute(
                "INSERT INTO shards (stream, t0, t1, path, dtype, shape, meta, committed_ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (row["stream"], row["t0"], row["t1"], row["path"], row["dtype"],
                 json.dumps(list(row["shape"])), _jdump(row["meta"]), now))
        if old_ids:
            conn.execute(f"DELETE FROM shards WHERE id IN ({marks})", old_ids)


# -- execution ------------------------------------------------------------
def clean_entries(store: Store, settings: Settings, journal: dict[str, Any], jpath: Path, *,
                  grace_s: float, wait: bool, out: Callable[[str], None]) -> int:
    """Remove the unreferenced directories of journaled groups whose grace has
    passed (all of them with ``wait``); drop those entries. Returns removals."""
    def due(entry: dict[str, Any]) -> float:
        return float(entry.get("swapped_at") or entry.get("started_at") or 0.0) + grace_s

    if wait and journal["entries"]:
        last = max(due(e) for e in journal["entries"])
        if time.time() < last:
            out(f"Waiting {last - time.time():.0f} s so page reads of the replaced shards finish.")
            time.sleep(max(0.0, last - time.time()))
    removed = 0
    keep = []
    for entry in journal["entries"]:
        if time.time() < due(entry):
            keep.append(entry)
            continue
        for path in unreferenced_dirs(store, settings, entry):
            discard_dir(path, Path(settings.store_root))
            removed += 1
    if len(keep) != len(journal["entries"]):
        journal["entries"] = keep
        save_journal(jpath, journal)
    return removed


def execute(settings: Settings, store: Store, plan: Plan, *, sink_dir: Path, pause_s: float = PAUSE_S,
            grace_s: float = GRACE_S, out: Callable[[str], None] = print,
            stop: Callable[[], bool] = lambda: False) -> dict[str, Any]:
    """Do the plan's groups; returns counts and timings."""
    jpath = journal_path(settings, plan.obs)
    journal = read_journal(jpath) or {"obs": plan.obs, "entries": []}
    journal["join"] = list(split(plan.join_k)) if plan.join_k is not None else journal.get("join")
    if plan.groups:
        save_journal(jpath, journal)
    sink = CollectorContext(settings=dataclasses.replace(settings, store_root=Path(sink_dir)),
                            store=_NullStore(), shards=_Capture())
    collector = V.VisCollector(settings)
    root = Path(settings.store_root)
    stats = dict(read=0, full_written=0, avg8_written=0, rows_deleted=0, bytes_written=0, dirs_removed=0,
                 read_s=0.0, write_s=0.0, skipped=[], stopped=False)
    started = time.time()
    last_report = 0
    total = plan.n_read
    for group in plan.groups:
        if stop():
            stats["stopped"] = True
            out("Stopping as asked; rerun the same command to continue.")
            break
        t_read = time.time()
        try:
            items = read_group(collector, sink, plan, group)
            by_k, avg = check_capture(plan, group, items)
        except Changed as exc:
            stats["skipped"].append((group, str(exc)))
            out(f"Skipped integrations {label(group.members[0])}-{label(group.members[-1])}: {exc}. Nothing written for them.")
            continue
        stats["read_s"] += time.time() - t_read
        stats["read"] += len(group.members)

        t_write = time.time()
        writes = [by_k[k] for k in group.rewrite_full] + ([avg] if group.rewrite_avg8 else [])
        keys = [(c["stream"], c["t0"]) for c in writes]
        old = group.old_rows()
        entry = {"t0s": {}, "old": [{"id": r["id"], "stream": r["stream"], "path": r["path"]} for r in old],
                 "started_at": time.time(), "swapped_at": None}
        for stream, t0 in keys:
            entry["t0s"].setdefault(stream, []).append(t0)
        journal["entries"].append(entry)
        save_journal(jpath, journal)
        deferred = _Deferred(root)
        writer = ShardWriter(deferred, settings.shards_root)
        try:
            for c in writes:
                writer.write(c["stream"], c["array"], t0=c["t0"], t1=c["t1"], meta=c["meta"], chunks=c["chunks"])
            swap(store, deferred.rows, old, keys)
        except Changed as exc:
            for row in deferred.rows:
                discard_dir(Path(row["path"]), root)
            journal["entries"].remove(entry)
            save_journal(jpath, journal)
            stats["skipped"].append((group, str(exc)))
            out(f"Skipped integrations {label(group.members[0])}-{label(group.members[-1])}: {exc}. "
                "Its new directories were removed.")
            continue
        entry["swapped_at"] = time.time()
        save_journal(jpath, journal)
        stats["write_s"] += time.time() - t_write
        stats["full_written"] += len(group.rewrite_full)
        stats["avg8_written"] += int(group.rewrite_avg8)
        stats["rows_deleted"] += len(old)
        stats["bytes_written"] += sum(dir_bytes(r["path"]) for r in deferred.rows)
        stats["dirs_removed"] += clean_entries(store, settings, journal, jpath, grace_s=grace_s, wait=False, out=out)

        if stats["read"] // PROGRESS_EVERY > last_report // PROGRESS_EVERY or stats["read"] == total:
            elapsed = time.time() - started
            left = elapsed / stats["read"] * (total - stats["read"])
            out(f"[{stats['read']}/{total}] up to {utc(by_k[group.members[-1]]['t0'])}: read "
                f"{stats['read_s'] / stats['read']:.1f} s and write {stats['write_s'] / stats['read']:.1f} s per "
                f"integration, {gb(stats['bytes_written'])} written, {elapsed / 60:.1f} min so far, "
                f"about {left / 60:.0f} min left.")
        last_report = stats["read"]
        time.sleep(pause_s * len(group.members))

    stats["dirs_removed"] += clean_entries(store, settings, journal, jpath, grace_s=grace_s, wait=True, out=out)
    if not journal["entries"] and not plan.later and not plan.skipped and not stats["skipped"] and not stats["stopped"]:
        jpath.unlink(missing_ok=True)
    stats["elapsed_s"] = time.time() - started
    return stats


def recover(settings: Settings, store: Store, obs: str, *, grace_s: float, out: Callable[[str], None]) -> int:
    """Finish what a crashed run left: unreferenced directories of journaled groups."""
    jpath = journal_path(settings, obs)
    journal = read_journal(jpath)
    if not journal or not journal["entries"]:
        return 0
    out(f"Clearing {len(journal['entries'])} group(s) a previous run left in its journal.")
    removed = clean_entries(store, settings, journal, jpath, grace_s=grace_s, wait=True, out=out)
    out(f"Removed {removed} unreferenced shard directories.")
    return removed


# -- command line -----------------------------------------------------------
def lower_priority(nice: int) -> str:
    parts = []
    if nice:
        os.nice(int(nice))
        parts.append(f"nice +{int(nice)}")
    try:
        import psutil

        psutil.Process().ionice(psutil.IOPRIO_CLASS_BE, 7)
        parts.append("I/O best effort, lowest level")
    except Exception as exc:  # psutil missing or no permission
        parts.append(f"I/O priority unchanged ({exc})")
    return ", ".join(parts)


def sink_parent() -> Path:
    """$TMPDIR, refused when unset or under /tmp (the root disk)."""
    text = os.environ.get("TMPDIR")
    if not text:
        raise Refusal("Set TMPDIR to a scratch directory on a data disk: the collector code writes a "
                      "latest-integration copy (about 65 MB at 72 inputs) there for every integration.")
    path = Path(text).resolve()
    if path == Path("/tmp") or Path("/tmp") in path.parents:
        raise Refusal(f"TMPDIR {path} is on the root disk; point it at a data disk.")
    path.mkdir(parents=True, exist_ok=True)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Re-read one observation's visibilities into full-input vis_full and vis_avg8 shards.")
    parser.add_argument("--config", required=True, help="the collector's YAML config")
    parser.add_argument("--obs", required=True, help="observation, e.g. 2026-12-19-06:22:24")
    parser.add_argument("--since", required=True, help="UTC ISO time of the first integration to re-read")
    parser.add_argument("--until", default=None,
                        help="UTC ISO end of a gap with no shards (the first integration not written); "
                             "only used when the store holds no smaller shards")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the plan and change nothing (default)")
    mode.add_argument("--execute", action="store_true", help="do it")
    parser.add_argument("--limit", type=int, default=None, help="stop after N integrations; a rerun continues")
    parser.add_argument("--nice", type=int, default=NICE, help=f"nice increment (default {NICE}; 0 keeps it)")
    parser.add_argument("--pause", type=float, default=PAUSE_S,
                        help=f"sleep per integration read, s (default {PAUSE_S})")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)  # progress reaches a log file as it happens

    since_ts = parse_iso(args.since)
    if since_ts is None:
        print(f"Refused: --since {args.since!r} is not an ISO time such as 2026-12-19T06:22:24Z.")
        return 2
    until_ts = parse_iso(args.until) if args.until else None
    if args.until and until_ts is None:
        print(f"Refused: --until {args.until!r} is not an ISO time.")
        return 2
    if args.limit is not None and args.limit < 1:
        print("Refused: --limit must be at least 1.")
        return 2
    try:
        settings = load_settings(args.config)
        if not Path(settings.db_path).is_file():
            raise Refusal(f"No monitor store at {settings.db_path}.")
        print(f"Store: {settings.store_root}. Raw files: {settings.vis_dir} (read only).")
        if not args.execute:
            store = Store(settings.db_path, read_only=True, store_root=settings.store_root, timeout=30.0)
            try:
                plan = make_plan(settings, store, args.obs, since_ts, limit=args.limit,
                                 journal=read_journal(journal_path(settings, args.obs)), until_ts=until_ts)
                print_plan(plan, pause_s=args.pause)
            finally:
                store.close()
            if plan.groups and FREE_FACTOR * plan.bytes_write > plan.free_bytes:
                print("An --execute run would refuse: not enough free space.")
                return 2
            print("Dry run: nothing was changed. Add --execute to do it.")
            return 0

        sink_root = sink_parent()
        print(f"Priority: {lower_priority(args.nice)}.")
        lpath = lock_path(settings)
        lpath.parent.mkdir(parents=True, exist_ok=True)
        with open(lpath, "a") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise Refusal(f"Another rebackfill run holds {lpath}.") from exc
            store = Store(settings.db_path, store_root=settings.store_root, timeout=30.0)
            try:
                recover(settings, store, args.obs, grace_s=GRACE_S, out=print)
                plan = make_plan(settings, store, args.obs, since_ts, limit=args.limit,
                                 journal=read_journal(journal_path(settings, args.obs)), until_ts=until_ts)
                print_plan(plan, pause_s=args.pause)
                if not plan.groups:
                    print("Nothing to do.")
                    return 0
                need = FREE_FACTOR * plan.bytes_write
                if need > plan.free_bytes:
                    raise Refusal(f"The store disk has {gb(plan.free_bytes)} free, under {FREE_FACTOR:.0f} x the "
                                  f"{gb(plan.bytes_write)} this run writes. Nothing was changed.")
                asked = {"stop": False}

                def on_signal(signum, _frame):
                    if asked["stop"]:
                        raise KeyboardInterrupt
                    asked["stop"] = True
                    print("Stop asked: finishing the current group. Send it again to stop at once.")

                handlers = {s: signal.signal(s, on_signal) for s in (signal.SIGINT, signal.SIGTERM)}
                try:
                    with tempfile.TemporaryDirectory(prefix="rebackfill-vis-", dir=sink_root) as sink_dir:
                        stats = execute(settings, store, plan, sink_dir=Path(sink_dir), pause_s=args.pause,
                                        grace_s=GRACE_S, out=print, stop=lambda: asked["stop"])
                finally:
                    for s, handler in handlers.items():
                        signal.signal(s, handler)
            finally:
                store.close()
                lpath.unlink(missing_ok=True)
        n = max(1, stats["read"])
        print(f"Done: {stats['read']} integrations read; {stats['full_written']} vis_full and "
              f"{stats['avg8_written']} vis_avg8 shards written ({gb(stats['bytes_written'])}); "
              f"{stats['rows_deleted']} old rows replaced, {stats['dirs_removed']} old directories removed; "
              f"{stats['read_s'] / n:.1f} s read and {stats['write_s'] / n:.1f} s write per integration; "
              f"{stats['elapsed_s'] / 60:.1f} min.")
        if stats["skipped"]:
            print(f"Skipped {len(stats['skipped'])} group(s); see the messages above.")
        if plan.later or stats["stopped"]:
            print("More integrations remain: rerun the same command to continue.")
        return 0
    except Refusal as exc:
        print(f"Refused: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
