"""Follow the solar run's dump parts as they close and run the detector on each.

The observation comes from the solar janitor's binding (its state directory), so the
bot always reads the observation the janitor protects. Part k of every family is
processed once part k+1 exists (k is closed). The first run starts at the newest
closed part, never racing the janitor for older ones. Night parts are skipped, and so
is each observation's first part, which holds block-shaped start-up transients.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from casm_io.site import site_path

from casm_io.filterbank.beam_dump import open_dump_part

from .config import Settings
from .engine import Engine
from .post import Poster
from .sources import IB_FAMILY, _unix, add_back_factor, part_blocks, sub_incoh
from .sun import SunModel, sun_altitude, weights_h5


def obs_dir_name(tag: str) -> str:
    return "obs_" + tag.replace("-", "").replace(":", "")


def _part_path(roots: dict, fam: str, tag: str, k) -> Path:
    return Path(roots["IB" if fam == IB_FAMILY else "CB"]) / f"{fam}_{tag}.dat.{k}"


def attach_check(tag: str, families: list[str], roots: dict) -> dict:
    """IB subtraction state of the observation, from its newest readable CB part header.

    Stops with a plain message when the CB parts hold CB minus IB and the binding has no IB
    family to restore them. One bfcorr setting holds for a whole observation."""
    cb = [f for f in families if f != IB_FAMILY]
    for fam in cb[:1]:
        parts = sorted(_part_path(roots, fam, tag, 0).parent.glob(f"{fam}_{tag}.dat.*"),
                       key=lambda p: int(p.name.rsplit(".", 1)[1]))
        for path in reversed(parts[-3:]):
            try:
                hdr = open_dump_part(str(path))["header"]
            except (OSError, KeyError, ValueError):
                continue
            if not sub_incoh(hdr):
                return {"ib_subtraction": "off", "checked": path.name}
            if IB_FAMILY not in families:
                raise SystemExit(f"IB subtraction is on in {path.name}, but the janitor binding has no IB "
                                 f"family, so the CB parts cannot be restored. Bind the IB dump and start again.")
            ibp = _part_path(roots, IB_FAMILY, tag, path.name.rsplit(".", 1)[1])
            try:
                k = add_back_factor(hdr, open_dump_part(str(ibp))["header"])
            except (OSError, KeyError, ValueError) as exc:
                return {"ib_subtraction": "on", "checked": path.name, "k": f"unknown ({exc!r:.80})"}
            return {"ib_subtraction": "on", "checked": path.name, "k": k}
    return {"ib_subtraction": "unknown until the first CB part"}


class Live:
    def __init__(self, janitor_state: Path, plan_path: Path, s: Settings, sun=None, altitude=sun_altitude,
                 notifier=None, skip_saved: bool = False):
        b = json.load(open(Path(janitor_state) / "binding.json"))
        self.tag, self.families = b["utc_start"], sorted(b["origins"])
        plan = json.load(open(plan_path))
        self.s, self.altitude = s, altitude
        self.roots = s.dump_roots()
        self.out = site_path("solar_bot_dir", override=s.out_root) / obs_dir_name(self.tag)
        self.out.mkdir(parents=True, exist_ok=True)
        self.sun = sun or SunModel(weights_h5(site_path("weights_registry", override=s.registry), plan["weights_product"]), plan["dump_beams"], self.out)
        self.engine = Engine(s, self.out, self.sun, gate_enabled=True)
        self.poster = Poster(self.out, notifier, s.max_posts_per_hour, s.min_post_snr) if notifier else None
        self.skipped = self.poster.skip_saved() if self.poster and skip_saved else 0
        self.state_path = self.out / "state.json"
        self.last = json.load(open(self.state_path))["last_index"] if self.state_path.exists() else None
        self.subtraction = attach_check(self.tag, self.families, self.roots)

    def path(self, fam: str, k: int) -> Path:
        return _part_path(self.roots, fam, self.tag, k)

    def _newest_closed(self) -> int | None:
        idx = []
        for fam in self.families:
            ks = [int(p.name.rsplit(".", 1)[1]) for p in self.path(fam, 0).parent.glob(f"{fam}_{self.tag}.dat.*")]
            if not ks:
                return None
            idx.append(max(ks))
        return min(idx) - 1

    def _save(self, k: int, status: str):
        self.last = k
        self.state_path.write_text(json.dumps({"last_index": k, "status": status,
                                               "utc": datetime.now(timezone.utc).isoformat()}))

    def step(self) -> str:
        if self.last is None:
            newest = self._newest_closed()
            if newest is None or newest < 0:
                return "waiting"
            self.last = newest - 1
        k = self.last + 1
        if not all(self.path(f, k + 1).exists() for f in self.families):
            return "waiting"
        if not all(self.path(f, k).exists() for f in self.families):
            self.engine.reset()
            self.engine._log("gaps.jsonl", {"part": k, "utc": datetime.now(timezone.utc).isoformat()})
            self._save(k, "gap")
            return "gap"
        if k < self.s.skip_first_parts:
            self.engine.reset()
            self._save(k, "startup")
            return "startup"
        try:
            p0 = open_dump_part(str(self.path(self.families[0], k)))
        except (OSError, KeyError, ValueError) as exc:          # e.g. a header cut short by a full disk
            self.engine.reset()
            self.engine._log("bad_parts.jsonl", {"part": k, "error": repr(exc)[:200],
                                                 "utc": datetime.now(timezone.utc).isoformat()})
            self._save(k, "bad part")
            return "bad part"
        mid = _unix(p0["tstart_mjd"]) + 0.5 * p0["data"].shape[0] * p0["data"].shape[3] * p0["tsamp"]
        if self.altitude(mid) < self.s.min_sun_alt:
            self.engine.reset()
            self._save(k, "night")
            return "night"
        paths = {f: self.path(f, k) for f in self.families}
        neigh = {f: [self.path(f, k - 1), self.path(f, k), self.path(f, k + 1)] for f in self.families}
        t = time.time()
        try:
            blocks = part_blocks(paths, neigh, self.s.slow_t, self.s.fast_f)
        except (OSError, KeyError, ValueError) as exc:
            self.engine.reset()
            self.engine._log("bad_parts.jsonl", {"part": k, "error": repr(exc)[:200],
                                                 "utc": datetime.now(timezone.utc).isoformat()})
            self._save(k, "bad part")
            return "bad part"
        cands = self.engine.process(blocks)
        n_ok = sum(c["verdict"] == "candidate" for c in cands)
        sub = "IB subtraction on" if self.families[0] != IB_FAMILY and sub_incoh(p0["header"]) else "IB subtraction off"
        self._save(k, f"part {k}: {len(cands)} detections, {n_ok} candidates, {time.time() - t:.0f} s, {sub}")
        return f"processed part {k}: {len(cands)} detections, {n_ok} candidates"

    def run(self, interval_s: float = 20.0, once: bool = False):
        print(json.dumps({"utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "observation": self.tag,
                          **self.subtraction, "posting": self.poster is not None,
                          "excluded_bands_mhz": [list(x) for x in self.s.exclude_bands_mhz],
                          "skipped_saved_candidates": self.skipped}), flush=True)
        while True:
            status = self.step()
            if self.poster is not None:
                self.poster.step()
            print(json.dumps({"utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "status": status}),
                  flush=True)
            if once and status not in ("night", "gap", "startup", "bad part"):
                return status
            if status == "waiting":
                time.sleep(interval_s)
