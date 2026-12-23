#!/usr/bin/env python3
"""Stamp ``index_epoch`` on visibility shards already written under the current input map.

Views count a ``vis_full`` or ``vis_avg8`` shard that ends at or after the
input index boundary (``snap.reindexed``, else ``snap.rewired``) only when its
meta carries ``index_epoch`` equal to that boundary. A collector that ran the
current map without that stamp wrote correct shards that stay hidden. This
script adopts such a shard only when all hold:

- no ``index_epoch`` in its meta (with ``--restamp``: or another value);
- its observation (``meta.obs``) started at or after the boundary;
- per packet input, its ``corr_inputs``, ``slots`` and ``adcs`` equal the
  configured map's (``snap.provisional_map.inputs_csv``, else ``layout_csv``).

Shards from code that wrote no ``corr_inputs``/``slots``/``adcs`` (the 24-input
August mapping) never match. A staged ``vis_avg8`` buffer (``staging/``)
without the stamp is adopted when its observation started at or after the
boundary and its input list equals that of a ``vis_full`` shard of the same
observation that carries the current identity; otherwise the collector would
publish it without identity and it would stay hidden. Dry run unless
``--apply``. Run it with the vis collector stopped; it changes only the
``meta`` column of matching rows and the stamp of an adopted staging file.
A row whose meta changed between the read and the update is left alone and
counted.

    python scripts/adopt_index_epoch.py --config ~/.config/casm-monitor/collector.yaml
    python scripts/adopt_index_epoch.py --config ~/.config/casm-monitor/collector.yaml --apply
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

# The repo this script sits in, ahead of any installed copy.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from casm_monitor.collectors import rowmap  # noqa: E402
from casm_monitor.collectors.vis import (STREAM_AVG8, STREAM_FULL, input_corr,  # noqa: E402
                                         input_table, obs_start_unix, read_avg8_staging,
                                         write_avg8_staging)
from casm_monitor.config import config_path, load_settings  # noqa: E402

STREAMS = (STREAM_FULL, STREAM_AVG8)


def expected_identity(settings) -> dict[int, tuple]:
    """packet_idx -> (file index, slot, ADC) of every cached input of the map."""
    layout = rowmap.array_layout(settings)
    corr = input_corr(layout)
    rows = {r["packet_idx"]: r for r in input_table(layout)}
    return {p: (corr.get(p), rows[p].get("slot"), rows[p].get("adc")) for p in rows}


def verdict(meta: dict, boundary: float, expected: dict[int, tuple], restamp: bool = False) -> str:
    """``adopt`` or the reason a shard is left alone."""
    if meta.get(rowmap.INDEX_EPOCH) == boundary:
        return "already stamped"
    if rowmap.INDEX_EPOCH in meta and not restamp:
        return "stamped with another boundary (--restamp to replace)"
    try:
        if obs_start_unix(str(meta.get("obs"))) < boundary:
            return "observation started before the boundary"
    except ValueError:
        return "no observation start"
    inputs = meta.get("inputs") or []
    found = list(zip(meta.get("corr_inputs") or [], meta.get("slots") or [], meta.get("adcs") or []))
    if not inputs or len(found) != len(inputs):
        return "no per-input identity (other code)"
    if any(expected.get(p) != tuple(f) for p, f in zip(inputs, found)):
        return "identity differs from the configured map"
    return "adopt"


def staging_verdict(obs: str, staged: dict | None, boundary: float, verified: dict[str, list],
                    restamp: bool = False) -> str:
    """``adopt`` or the reason a staged ``vis_avg8`` buffer is left alone."""
    if not staged or not staged["samples"]:
        return "empty or unreadable"
    if staged["index_epoch"] == boundary:
        return "already stamped"
    if staged["index_epoch"] is not None and not restamp:
        return "stamped with another boundary (--restamp to replace)"
    try:
        if obs_start_unix(obs) < boundary:
            return "observation started before the boundary"
    except ValueError:
        return "no observation start"
    if obs not in verified or staged["inputs"] != verified[obs]:
        return "no vis_full shard of this observation with the current identity and these inputs"
    return "adopt"


def run(config: str | None, apply: bool, out=sys.stdout, restamp: bool = False) -> dict[str, int]:
    if not config_path(config).is_file():
        raise SystemExit(f"Config {config_path(config)} not found: name the monitor YAML with --config.")
    settings = load_settings(config)
    boundary = rowmap.index_ts(settings)
    if boundary is None:
        raise SystemExit("No snap.rewired or snap.reindexed in this config: nothing to adopt.")
    expected = expected_identity(settings)
    # A dry run opens the store read-only.
    con = (sqlite3.connect(settings.db_path, timeout=30) if apply
           else sqlite3.connect(f"file:{settings.db_path}?mode=ro", uri=True, timeout=30))
    counts: dict[str, int] = {}
    adopted: list[tuple[float, float]] = []
    verified: dict[str, list] = {}  # obs -> inputs of its newest vis_full shard with the current identity
    try:
        with con:
            for stream in STREAMS:
                rows = con.execute("SELECT id, t0, t1, meta FROM shards WHERE stream=? AND t1>=? ORDER BY t1",
                                   (stream, boundary)).fetchall()
                for sid, t0, t1, text in rows:
                    meta = json.loads(text or "{}")
                    why = verdict(meta, boundary, expected, restamp)
                    if why == "adopt" and apply:
                        stamped = {**meta, rowmap.INDEX_EPOCH: boundary}
                        changed = con.execute("UPDATE shards SET meta=? WHERE id=? AND meta=?",
                                              (json.dumps(stamped), sid, text)).rowcount
                        if changed != 1:
                            why = "changed during the run, not stamped"
                    counts[f"{stream}: {why}"] = counts.get(f"{stream}: {why}", 0) + 1
                    if stream == STREAM_FULL and (why == "adopt" or meta.get(rowmap.INDEX_EPOCH) == boundary):
                        verified[str(meta.get("obs"))] = list(meta.get("inputs") or [])
                    if why == "adopt":
                        adopted.append((t0, t1))
    finally:
        con.close()
    staged_adopted = []
    for path in sorted((Path(settings.store_root) / "staging").glob("vis_avg8_*.npz")):
        obs = path.name[len("vis_avg8_"):-len(".npz")]
        staged = read_avg8_staging(settings, obs)
        why = staging_verdict(obs, staged, boundary, verified, restamp)
        counts[f"staged vis_avg8: {why}"] = counts.get(f"staged vis_avg8: {why}", 0) + 1
        if why != "adopt":
            continue
        staged_adopted.append(f"{obs} ({len(staged['samples'])} integrations)")
        if apply:
            write_avg8_staging(settings, obs, staged["inputs"], staged["samples"], boundary)
    stamp = lambda t: time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(t))  # noqa: E731
    print(f"Store {settings.db_path}", file=out)
    print(f"Boundary {rowmap.stamp_pt_utc(boundary)}; map {rowmap.array_layout(settings)}", file=out)
    for key in sorted(counts):
        print(f"  {key}: {counts[key]}", file=out)
    if adopted:
        print(f"{'Stamped' if apply else 'Would stamp'} {len(adopted)} shards, "
              f"{stamp(min(a for a, _ in adopted))} to {stamp(max(b for _, b in adopted))}", file=out)
    else:
        print("No shard to adopt.", file=out)
    for item in staged_adopted:
        print(f"{'Stamped' if apply else 'Would stamp'} the staged vis_avg8 buffer of {item}", file=out)
    if not apply:
        print("Dry run: nothing changed. Add --apply to stamp.", file=out)
    return counts


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", help="monitor YAML (default: CASM_MONITOR_CONFIG, else ~/.config/casm/monitor.yaml)")
    parser.add_argument("--apply", action="store_true", help="write the stamp (default: dry run)")
    parser.add_argument("--restamp", action="store_true",
                        help="also replace a stamp naming another boundary (identity checks still apply)")
    args = parser.parse_args(argv)
    run(args.config, args.apply, restamp=args.restamp)


if __name__ == "__main__":
    main()
