"""Observation activity from the collector's saved local process snapshot.

Medusa control daemons can run with no observation. This module does no I/O;
running processes also do not establish healthy data flow on either correlator.
"""
from __future__ import annotations

import math
from typing import Any

from .util import iso, utc_start_to_unix

PROCESS_KEYS = ("obs.n_corr_dump", "obs.n_bfcorr", "obs.n_hella")
MAX_AGE_S = 120.0
MAX_SNAPSHOT_SPREAD_S = 5.0


def observation_state(latest: dict[str, dict[str, Any]], now: float) -> dict[str, Any]:
    """Return off/running/partial/unknown, with the oldest evidence timestamp.

The existing collector writes identity and counts after one successful ps.
Reject mixed poll cycles and old/missing evidence, including after ps failure.
"""
    keys = ("obs.utc_start", *PROCESS_KEYS)
    rows = [latest.get(key, {}) for key in keys]
    stamps = [row.get("ts") for row in rows]
    valid_stamps = [t for t in stamps if isinstance(t, (int, float)) and math.isfinite(t)]
    ts = min(valid_stamps) if valid_stamps else None
    result = {"value": "unknown", "ts": ts, "observed_at": iso(ts),
              "age_s": max(0, now - ts) if ts is not None else None,
              "source": "local process snapshot", "reason": "Observation process evidence unavailable."}
    if len(valid_stamps) != len(keys):
        return result
    if now - ts > MAX_AGE_S:
        return {**result, "reason": "Observation process evidence is stale."}
    if max(stamps) > now + MAX_SNAPSHOT_SPREAD_S or max(stamps) - ts > MAX_SNAPSHOT_SPREAD_S:
        return {**result, "reason": "Observation process evidence is not from one current check."}
    counts = [row.get("value") for row in rows[1:]]
    if any(type(n) not in (int, float) or not math.isfinite(n) or n < 0 or int(n) != n for n in counts):
        return result
    identity = rows[0].get("value")
    if not isinstance(identity, str) or (identity != "none" and utc_start_to_unix(identity) is None):
        return {**result, "reason": "Observation identity unavailable."}
    if identity == "none" and all(n == 0 for n in counts):
        return {**result, "value": "off", "reason": "No observation processes on the local node."}
    if identity != "none" and counts[0] > 0:
        return {**result, "value": "running", "reason": "Observation writer active on the local node; check data flow separately."}
    return {**result, "value": "partial", "reason": "Some observation processes are present without a matching recording identity."}
