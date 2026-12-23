"""Beam-pattern test: a solar burst is brightest in a beam holding the Sun and weak in far beams.

Ground RFI reaches every beam alike. While a coherent beam holds the Sun, the coherent
beams decide and the IB is context: a solar burst is stronger in the Sun beam than in
the IB, so an IB event the Sun beam does not see is rejected. When no coherent beam
holds the Sun (after the CB windows, or no CB data), IB events are rejected unless
ib_only_posts is set; then an IB event passes only when it is obvious: slow-branch
pieces that together are broadband, and a strong peak.
"""
from __future__ import annotations

import warnings

import numpy as np


def window_score(z: np.ndarray, t0: float, dt: float, t_a: float, t_b: float, sub_lo: int, sub_hi: int,
                 stat=np.nanmean) -> float:
    """Mean (or stat) significance over rows [t_a, t_b] and sub-bands [sub_lo, sub_hi) of one stream."""
    r0 = max(0, int(np.floor((t_a - t0) / dt)))
    r1 = min(len(z), max(r0 + 1, int(np.ceil((t_b - t0) / dt))))
    if r0 >= len(z):
        return float("nan")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return float(stat(z[r0:r1, sub_lo:sub_hi]))


def obvious(ib_events: list[dict], s) -> bool:
    """IB slow events of one candidate, clear enough to post without a coherent-beam check:
    the strongest piece is bright, and the pieces together cover a wide band. Burst pieces
    drift, so one piece alone is often narrow (18 to 36 MHz each, 93 MHz together)."""
    if not ib_events:
        return False
    peak = max(e["peak_z"] for e in ib_events)
    bw = max(e["f_hi"] for e in ib_events) - min(e["f_lo"] for e in ib_events)
    dur = max(e["t_end"] for e in ib_events) - min(e["t_start"] for e in ib_events)
    return peak >= s.ib_min_sigma and bw >= s.ib_min_bw_mhz and dur >= s.ib_min_dur_s


def judge(scores: dict[str, float], response: dict[str, float], s, detected=frozenset(),
          ib_events: list[dict] | None = None) -> dict:
    """scores/response keyed by stream name ('CB 181', ..., 'IB'); response only for CB streams.

    detected: streams with their own event in this candidate; ib_events: the IB's slow events in it.
    """
    cb = {k: v for k, v in scores.items() if k != "IB" and np.isfinite(v)}
    out = {"scores": {k: round(v, 2) for k, v in scores.items() if np.isfinite(v)},
           "response": {k: round(v, 3) for k, v in response.items()}}
    sun_beams = [k for k in cb if response.get(k, 0.0) >= s.r_sun]
    if not sun_beams:
        if "IB" not in detected:
            return {**out, "verdict": "rejected", "reason": "no coherent beam holds the Sun and the IB sees nothing"}
        if not s.ib_only_posts:
            return {**out, "verdict": "rejected", "reason": "IB only (no coherent beam on the Sun); IB-only posting is off"}
        if any(k in detected for k in cb):
            return {**out, "verdict": "rejected", "reason": "IB event also detected in coherent beams away from the Sun (RFI-like)"}
        if not obvious(ib_events, s):
            return {**out, "verdict": "rejected", "reason": "IB only, not an obvious broadband burst"}
        return {**out, "top": "IB", "verdict": "candidate",
                "reason": "IB only (no coherent beam on the Sun), obvious broadband burst"}
    top = max(cb, key=cb.get)
    out["top"] = top
    far = [k for k in cb if response.get(k, 0.0) < s.r_far and k != top]
    if top not in detected:
        sun = max(sun_beams, key=lambda k: response[k])
        return {**out, "verdict": "rejected",
                "reason": f"no detection in a coherent beam on the Sun ({sun}, response {response[sun]:.2f})"
                          if "IB" in detected else f"brightest coherent beam {top} has no detection of its own"}
    if cb[top] <= 0:
        return {**out, "verdict": "rejected", "reason": "no excess in any coherent beam"}
    if response.get(top, 0.0) < s.r_sun:
        return {**out, "verdict": "rejected", "reason": f"brightest beam {top} is not holding the Sun"}
    if len(far) < 2:
        return {**out, "verdict": "rejected", "reason": "fewer than 2 far beams to compare"}
    vals = np.array([cb[k] for k in far])
    if np.median(vals) > s.far_frac * cb[top] or int((vals >= s.far_hit_frac * cb[top]).sum()) >= 2:
        return {**out, "verdict": "rejected", "reason": "also strong in beams far from the Sun (RFI-like)"}
    return {**out, "verdict": "candidate", "reason": "brightest in a Sun beam, far beams quiet"}
