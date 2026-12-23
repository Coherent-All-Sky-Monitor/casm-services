"""Predicted Sun response of each dumped beam (exact array factor of the live weights)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np


def weights_h5(registry: Path, product_id: str) -> str:
    return json.load(open(Path(registry) / "products" / f"{product_id}.json"))["h5_path"]


class SunModel:
    """R[beam](t) at 1 min from bf_weights_generator's exact array factor, cached per UTC day."""

    def __init__(self, weights: str, beams: list[int], cache_dir: Path):
        self.weights, self.beams, self.cache = weights, list(beams), Path(cache_dir)
        self.days: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    def _day(self, day: str):
        if day not in self.days:
            path = self.cache / f"sun_response_{day}.npz"
            if path.exists():
                d = np.load(path)
                if list(d["beams"]) == self.beams:
                    self.days[day] = (d["t"], d["r"])
                    return self.days[day]
            from bf_weights_generator.plot_transit import array_factor_response
            r = array_factor_response(self.weights, "sun", date=day, time_tz="UTC", time_start="00:00",
                                      time_end="23:59", dt_minutes=1.0, beams=self.beams)
            t = np.asarray(r["times"].unix)
            self.cache.mkdir(parents=True, exist_ok=True)
            np.savez(path, t=t, r=r["response"], beams=np.asarray(self.beams))
            self.days[day] = (t, r["response"])
        return self.days[day]

    def response(self, unix: float) -> dict[int, float]:
        t, r = self._day(datetime.fromtimestamp(unix, timezone.utc).strftime("%Y-%m-%d"))
        k = int(np.argmin(np.abs(t - unix)))
        return {b: float(r[i, k]) for i, b in enumerate(self.beams)}


def sun_altitude(unix: float) -> float:
    from casm_vis_analysis.sources import source_altaz
    return float(source_altaz("sun", np.array([unix]))[0][0])
