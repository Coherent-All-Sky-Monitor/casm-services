"""One detection pass over a time block of every stream (one dump part, or one filterbank block).

Per stream: slow reduction, variability mask, sub-band dynamic spectrum, significance
against a running-median background that carries over from the previous block. Slow
events in every stream; 1 ms spike events in the streams holding the Sun (and the IB).
Events overlapping in time form one candidate, which the beam-pattern gate judges.
Every detection is logged; candidates get the zoomed dynamic spectrum. Posting is
separate (post.Poster).
"""
from __future__ import annotations

import json
import secrets
import string
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import numpy as np

from . import detect, figures, gate, reduce, sky
from .config import Settings


@dataclass
class Block:
    """One stream over one block. slow/fast/native are deferred so only needed reads happen."""
    name: str                 # "CB 181" or "IB"
    t0: float                 # unix time of the first sample
    tsamp: float              # s
    freqs: np.ndarray         # native channel centres, MHz, as stored (descending)
    slow: Callable[[], np.ndarray]
    fast: Callable[[np.ndarray], np.ndarray]                       # bad mask -> [nt, nsub_fast]
    native: Callable[[float, float], tuple[float, np.ndarray]]      # (t_a, t_b) -> (t_first, [nt, nchan])
    sub_k: float = 0.0        # restored from CB - sub_k * IB; 0 when the data were never subtracted


def _utc(ts: float, fmt="%Y-%m-%dT%H:%M:%S.%f") -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime(fmt)[:-3] + "Z"


class Engine:
    def __init__(self, s: Settings, out_dir: Path, sun=None, gate_enabled: bool = True, pointing=sky.coord_line):
        self.s, self.out, self.sun, self.gate_enabled = s, Path(out_dir), sun, gate_enabled
        p = self.out / "candidates.jsonl"
        self.names = {json.loads(x).get("name") for x in open(p)} if p.exists() else set()
        self.pointing = pointing
        (self.out / "figures").mkdir(parents=True, exist_ok=True)
        self.prev: dict[str, np.ndarray] = {}
        self.prev_sub: dict[str, np.ndarray] = {}
        self.figures_by_day: dict[str, int] = {}

    def reset(self):
        """Forget the background history (after a gap, at night, or after a restart)."""
        self.prev, self.prev_sub = {}, {}

    def _log(self, name: str, row: dict):
        with open(self.out / name, "a") as f:
            f.write(json.dumps(row) + "\n")

    def process(self, blocks: dict[str, Block]) -> list[dict]:
        s = self.s
        blocks = dict(blocks)
        any_b = next(iter(blocks.values()))
        dt = s.slow_t * any_b.tsamp
        block_rows = max(1, int(round(s.block_s / dt)))
        fsub = reduce.subband_freqs(any_b.freqs, s.slow_f)
        fsub_fast = reduce.subband_freqs(any_b.freqs, s.fast_f)
        # channels left out of decisions (events, gate, S/N), if any; figures show every channel
        band = reduce.band_mask(any_b.freqs, s.exclude_bands_mhz)
        z, z_sub, prod, events = {}, {}, {}, []
        ib_slow = {}

        def ib():
            if "x" not in ib_slow:
                ib_slow["x"] = blocks["IB"].slow()
            return ib_slow["x"]
        for name, b in list(blocks.items()):
            slow = ib() if name == "IB" else b.slow()
            # CB minus IB that was not restored: the dB figure and the gate need a positive background
            if name != "IB" and (neg := reduce.negative_channels(slow)) > s.max_negative_channels:
                self._log("skipped_streams.jsonl", {"stream": name, "t0": _utc(b.t0), "negative_channels": round(neg, 3),
                                                    "reason": "negative channel means: IB-subtracted and not restored"})
                del blocks[name]
                continue
            flicker = reduce.variability_mask(slow, s.mask_nmed, s.mask_thresh)
            bad = flicker | band
            dyn = reduce.subbands(slow, bad, s.slow_f)
            hist = np.concatenate([self.prev[name], dyn]) if name in self.prev else dyn
            z[name], _ = detect.significance(hist, len(dyn), block_rows, s.blocks)
            prod[name] = dict(slow=slow, bad=bad, flicker=flicker)
            events += detect.find_events(z[name], b.t0, dt, fsub, stream=name, kind="slow",
                                         zthr=s.z_slow, min_rows=s.min_rows, min_subs=s.min_subbands)
            self.prev[name] = dyn
            if (b.sub_k and "IB" in blocks and abs(blocks["IB"].t0 - b.t0) < 0.5 * b.tsamp
                    and ib().shape == slow.shape):
                self._shadow(name, b, slow - b.sub_k * ib(), bad, block_rows, dt, fsub, z_sub)
        if not z:
            return []
        mid = any_b.t0 + 0.5 * len(next(iter(z.values()))) * dt
        resp = {}
        if self.sun is not None:
            resp = {f"CB {b}": r for b, r in self.sun.response(mid).items()}
        fast_streams = [n for n in blocks if n == "IB" or resp.get(n, 0.0) >= s.r_sun or not self.gate_enabled]
        for name in fast_streams:
            zf, _ = detect.fast_significance(blocks[name].fast(prod[name]["bad"]))
            events += detect.find_events(zf, blocks[name].t0, blocks[name].tsamp, fsub_fast, stream=name,
                                         kind="fast", zthr=s.z_fast, min_rows=s.min_fast_rows,
                                         min_subs=s.min_fast_subbands, max_rows=s.max_fast_rows)
        # Bursts come from slow events only. 1 ms spikes make their own spike-only groups, so
        # interference pulses never stretch a burst's time, band or peak.
        slow = [e for e in events if e["kind"] == "slow"]
        # One connected slow event this long is interference chained across a part, not a burst:
        # logged and left out, so it neither makes nor stretches a candidate.
        for e in [e for e in slow if e["t_end"] - e["t_start"] >= s.max_event_s]:
            self._log("long_events.jsonl", {"stream": e["stream"], "t_start": _utc(e["t_start"]), "t_end": _utc(e["t_end"]),
                                              "f_lo_mhz": round(e["f_lo"], 1), "f_hi_mhz": round(e["f_hi"], 1),
                                              "peak_sigma": round(e["peak_z"], 1)})
        slow = [e for e in slow if e["t_end"] - e["t_start"] < s.max_event_s]
        groups = detect.group(slow, s.group_gap_s)
        spans = [(min(e["t_start"] for e in g) - s.group_gap_s, max(e["t_end"] for e in g) + s.group_gap_s)
                 for g in groups]
        lone = [e for e in events if e["kind"] == "fast" and not any(a <= e["t_peak"] <= b for a, b in spans)]
        groups += detect.group(lone, s.group_gap_s)
        return [self._candidate(grp, blocks, z, prod, resp, fsub, dt, z_sub)
                for grp in sorted(groups, key=lambda g: min(e["t_start"] for e in g))]

    def _shadow(self, name, b, slow_sub, bad, block_rows, dt, fsub, z_sub):
        """The same CB with the IB subtracted (as dumped): significance and events, logged only.

        Nothing here changes a verdict, a figure or a post; it records how a gate on subtracted
        data would see each candidate (scores_sub) and what such a detector would find (events_sub.jsonl)."""
        s = self.s
        dyn = reduce.subbands(slow_sub, bad, s.slow_f)
        hist = np.concatenate([self.prev_sub[name], dyn]) if name in self.prev_sub else dyn
        z_sub[name], _ = detect.significance(hist, len(dyn), block_rows, s.blocks)
        self.prev_sub[name] = dyn
        for e in detect.find_events(z_sub[name], b.t0, dt, fsub, stream=name, kind="slow",
                                    zthr=s.z_slow, min_rows=s.min_rows, min_subs=s.min_subbands):
            self._log("events_sub.jsonl", {"stream": name, "t_start": _utc(e["t_start"]), "t_peak": _utc(e["t_peak"]),
                                           "t_end": _utc(e["t_end"]), "f_lo_mhz": round(e["f_lo"], 1),
                                           "f_hi_mhz": round(e["f_hi"], 1), "peak_sigma": round(e["peak_z"], 1)})

    def _candidate(self, grp, blocks, z, prod, resp, fsub, dt, z_sub=None) -> dict:
        s = self.s
        best = max(grp, key=lambda e: e["peak_z"])
        t_a, t_b = min(e["t_start"] for e in grp), max(e["t_end"] for e in grp)
        f_lo, f_hi = min(e["f_lo"] for e in grp), max(e["f_hi"] for e in grp)
        subs = np.flatnonzero((fsub >= f_lo - 0.5) & (fsub <= f_hi + 0.5))
        sub_lo, sub_hi = (int(subs.min()), int(subs.max()) + 1) if subs.size else (0, len(fsub))
        scores = {n: gate.window_score(z[n], blocks[n].t0, dt, t_a, t_b, sub_lo, sub_hi) for n in blocks}
        shadow = {}
        if z_sub:                                  # logged only: the same window on IB-subtracted data
            sc = {n: gate.window_score(z_sub[n], blocks[n].t0, dt, t_a, t_b, sub_lo, sub_hi) for n in z_sub}
            pk = {n: gate.window_score(z_sub[n], blocks[n].t0, dt, t_a, t_b, sub_lo, sub_hi, np.nanmax) for n in z_sub}
            shadow = {"scores_sub": {n: round(v, 2) for n, v in sc.items() if np.isfinite(v)},
                      "peak_sigma_sub": {n: round(v, 1) for n, v in pk.items() if np.isfinite(v)}}
        detected = {e["stream"] for e in grp}
        ib_slow = [e for e in grp if e["stream"] == "IB" and e["kind"] == "slow"]
        slow_ev = [e for e in grp if e["kind"] == "slow"]
        if self.gate_enabled:
            verdict = gate.judge(scores, resp, s, detected, ib_slow)
        else:
            verdict = {"verdict": "ungated", "reason": "no beam-pattern test in this run",
                       "scores": {k: round(v, 2) for k, v in scores.items() if np.isfinite(v)}}
        top = verdict.get("top") or best["stream"]
        # logged only: the top stream's strongest pixel outside the radar band over the event time
        lo_r, hi_r = s.radar_band_mhz
        outside = (fsub < lo_r) | (fsub > hi_r)
        pk_out = float("nan")
        if top in z:
            r0 = max(0, int(np.floor((t_a - blocks[top].t0) / dt)))
            r1 = min(len(z[top]), max(r0 + 1, int(np.ceil((t_b - blocks[top].t0) / dt))))
            win = z[top][r0:r1][:, outside]
            if win.size and np.isfinite(win).any():
                pk_out = float(np.nanmax(win))
        rec = {"t_start": _utc(t_a), "t_peak": _utc(best["t_peak"]), "t_end": _utc(t_b),
               "duration_s": round(t_b - t_a, 3), "f_lo_mhz": round(f_lo, 1), "f_hi_mhz": round(f_hi, 1),
               "stream": top, "kind": detect.group_kind(grp), "peak_sigma": round(best["peak_z"], 1),
               "sigma_binning": "16.8 ms x 0.98 MHz" if best["kind"] == "slow" else "1.05 ms x 5.9 MHz",
               "streams_with_events": sorted(detected), "ib_obvious": gate.obvious(ib_slow, s),
               "peak_sigma_outside_radar_band": round(pk_out, 1) if np.isfinite(pk_out) else None, **verdict, **shadow}
        self._log("detections.jsonl", rec)
        if rec["verdict"] in ("candidate", "ungated") and (slow_ev or s.figure_spikes):
            day = rec["t_peak"][:10]
            if self.figures_by_day.get(day, 0) < s.max_figures_per_day and top in blocks:
                rec["name"] = self._new_name(best["t_peak"])
                line, rec["sky"] = self.pointing(best["t_peak"], top, resp.get(top))
                header = [f"Solar burst {rec['name']}   "
                          f"{_utc(best['t_peak'], '%Y-%m-%d %H:%M:%S.%f').replace('Z', ' UTC')}",
                          f"Peak S/N = {rec['peak_sigma']}",
                          line]
                rec.update(self._figure(blocks[top], prod[top], t_a, t_b, best["t_peak"], top, header, rec["name"]))
                self.figures_by_day[day] = self.figures_by_day.get(day, 0) + 1
            rec["caption"] = self.caption(rec)
            self._log("candidates.jsonl", rec)
        return rec

    @staticmethod
    def _stream_label(name: str) -> str:
        return "CASM incoherent beam" if name == "IB" else f"CASM coherent beam {name.split()[1]}"

    def _new_name(self, t_peak: float) -> str:
        """casm-candidates style ID: UTC date of the burst plus 4 random letters, unique in this run."""
        day = datetime.fromtimestamp(t_peak, timezone.utc).strftime("%y%m%d")
        while (name := day + "".join(secrets.choice(string.ascii_lowercase) for _ in range(4))) in self.names:
            pass
        self.names.add(name)
        return name

    def _figure(self, b: Block, p: dict, t_a: float, t_b: float, t_peak: float, name: str,
                header: list[str] | None = None, cand: str | None = None) -> dict:
        s = self.s
        need = (t_b - t_a) + 2 * max(s.fig_pad_min_s, s.fig_pad_frac * (t_b - t_a))
        w = min(max(need, s.fig_min_window_s), s.fig_max_window_s)
        centre = 0.5 * (t_a + t_b) if need <= s.fig_max_window_s else t_peak
        lo, hi = centre - w / 2, centre + w / 2
        t_first, native = b.native(lo, hi)
        if native.size == 0:
            return {"figure_error": "no native data in window"}
        # Background per channel: the block's slow rows outside the event (2 s margin).
        dt = s.slow_t * b.tsamp
        rows = np.arange(len(p["slow"])) * dt + b.t0
        quiet = (rows < t_a - 2) | (rows > t_b + 2)
        base = np.nanmedian(p["slow"][quiet] if quiet.sum() > 10 else p["slow"], 0)
        stamp = datetime.fromtimestamp(t_peak, timezone.utc).strftime("%Y%m%dT%H%M%S")
        out = self.out / "figures" / (f"{cand}.png" if cand else f"candidate_{stamp}_{name.replace(' ', '')}.png")
        return figures.dynamic_spectrum(native, t_first, b.tsamp, b.freqs, base, p["flicker"], self._stream_label(name),
                                        t_peak, str(out), header=header, vmin=s.fig_vmin_db, vmax=s.fig_vmax_db,
                                        pool=s.fig_pool)

    @staticmethod
    def caption(r: dict) -> str:
        """One line like casm-candidates: ID, S/N, stream, UTC and Pacific time (local date if it differs)."""
        utc = datetime.fromisoformat(r["t_peak"].replace("Z", "+00:00"))
        local = utc.astimezone(figures.LOCAL)
        lf = "%H:%M:%S %Z" if local.date() == utc.date() else "%Y-%m-%d %H:%M:%S %Z"
        return (f"*{r.get('name', '?')}*: solar burst, {r['peak_sigma']:.1f}\u03c3, {r['stream']}, "
                f"{utc:%Y-%m-%d %H:%M:%S} UTC \u00b7 {local.strftime(lf)}")
