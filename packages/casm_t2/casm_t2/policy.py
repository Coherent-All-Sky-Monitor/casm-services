"""Trigger budgets, disk safety and known-source voltage windows.

Each dump kind gets a minimum spacing plus a hard daily cap, and every trigger
must pass a free-space check on the target filesystem. Refusals come back as
reason strings for the trigger audit; nothing here raises.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta


class TriggerBudget:
    """Per-dump-kind rate limiting: minimum spacing plus a daily cap."""

    def __init__(self, min_spacing_s: float, daily_max: int):
        self._min_spacing = timedelta(seconds=min_spacing_s)
        self._daily_max = daily_max
        self._last: datetime | None = None
        self._day: str | None = None
        self._count = 0

    def check(self, now: datetime) -> str | None:
        """Return a refusal reason, or None if a trigger is allowed."""
        if self._last is not None and now - self._last < self._min_spacing:
            return "spacing"
        if now.strftime("%Y-%m-%d") == self._day and self._count >= self._daily_max:
            return "daily_cap"
        return None

    def record(self, now: datetime) -> None:
        day = now.strftime("%Y-%m-%d")
        if day != self._day:
            self._day, self._count = day, 0
        self._last = now
        self._count += 1


def disk_refusal(path: str, floor_gb: float) -> str | None:
    """Refusal reason if the filesystem holding path is too full, else None.

    An unstattable path is itself a refusal.
    """
    try:
        st = os.statvfs(path)
    except OSError as exc:
        return f"disk_stat_failed:{exc}"
    free_gb = st.f_bavail * st.f_frsize / 1e9
    if free_gb < floor_gb:
        return f"disk_low:{free_gb:.0f}GB<{floor_gb:.0f}GB"
    return None


@dataclass(frozen=True)
class VoltageWindow:
    """A known-source DM window: voltages for any matching cluster, whatever its tier.

    The source position (J2000, deg) and ``radius_deg`` bound where the peak beam
    may point; ``min_alt_deg`` keeps the rule off while the source is down.
    ``allow_tags`` are tag prefixes that do not disqualify a cluster (a bright
    pulse lights many beams, so ``occupancy`` is allowed by default); every other
    tag does. ``width_caps`` holds (S/N, max boxcar index) pairs: a cluster at
    or above that S/N may have a peak boxcar of at most 2**index samples, the
    cap of the highest S/N it reaches applying. Wide boxcars at a narrow-pulse
    source's DM are mostly RFI near the hella floor. Allowing ``dm_floor`` admits a cluster that only inherited the tag
    from a zero-DM impulse in the same gulp; a cluster that is itself a floor
    leak is still refused. The dump window is
    [event - pre_s, event + sweep + width + post_s]. ``intensity`` also sends
    the match through the intensity trigger (dump, card, T3 figure and post),
    exempt from tiers and the blind storm lockout. ``voltage`` false keeps the
    match, its storage and that intensity route but requests no voltages.
    """
    name: str
    dm_lo: float
    dm_hi: float
    min_snr: float
    width_caps: tuple[tuple[float, int], ...] = ()
    ra_deg: float | None = None
    dec_deg: float | None = None
    radius_deg: float | None = None
    min_alt_deg: float = 0.0
    allow_tags: tuple[str, ...] = ("occupancy",)
    pre_s: float = 1.0
    post_s: float = 1.0
    timeout_s: float = 30.0
    min_spacing_s: float = 60.0
    daily_max: int = 10
    intensity: bool = True
    voltage: bool = True

    @classmethod
    def from_config(cls, d: dict) -> "VoltageWindow":
        w = cls(name=str(d["name"]), dm_lo=float(d["dm_lo"]), dm_hi=float(d["dm_hi"]),
                min_snr=float(d.get("min_snr", 12.0)),
                width_caps=tuple(sorted(((float(s), int(i)) for s, i in d.get("width_caps") or []),
                                        reverse=True)),
                ra_deg=None if d.get("ra_deg") is None else float(d["ra_deg"]),
                dec_deg=None if d.get("dec_deg") is None else float(d["dec_deg"]),
                radius_deg=None if d.get("radius_deg") is None else float(d["radius_deg"]),
                min_alt_deg=float(d.get("min_alt_deg", 0.0)),
                allow_tags=tuple(str(t) for t in d.get("allow_tags", ["occupancy"])),
                pre_s=float(d.get("pre_s", 1.0)), post_s=float(d.get("post_s", 1.0)),
                timeout_s=float(d.get("timeout_s", 30.0)),
                min_spacing_s=float(d.get("min_spacing_s", 60.0)),
                daily_max=int(d.get("daily_max", 10)),
                intensity=bool(d.get("intensity", True)),
                voltage=bool(d.get("voltage", True)))
        if not w.dm_lo < w.dm_hi:
            raise ValueError(f"voltage window {w.name}: dm_lo must be below dm_hi")
        if not (w.intensity or w.voltage):
            raise ValueError(f"voltage window {w.name}: intensity and voltage both off;"
                             " use enabled: false")
        if any(i < 0 for _, i in w.width_caps):
            raise ValueError(f"voltage window {w.name}: width_caps indices must be >= 0")
        if len({w.ra_deg is None, w.dec_deg is None, w.radius_deg is None}) > 1:
            raise ValueError(f"voltage window {w.name}: give ra_deg, dec_deg and radius_deg"
                             " together, or none of them")
        return w

    @property
    def has_sky(self) -> bool:
        return self.radius_deg is not None

    def width_cap(self, snr: float) -> int | None:
        """Largest boxcar index allowed at this S/N, or None for no cap."""
        for cap_snr, idx in self.width_caps:
            if snr >= cap_snr:
                return idx
        return None


def altaz_separation_deg(alt1: float, az1: float, alt2: float, az2: float) -> float:
    """Great-circle angle between two alt/az directions, degrees."""
    a1, a2 = math.radians(alt1), math.radians(alt2)
    daz = math.radians(az1 - az2)
    c = math.sin(a1) * math.sin(a2) + math.cos(a1) * math.cos(a2) * math.cos(daz)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def voltage_window_refusal(w: VoltageWindow, dm: float, snr: float, tags: list[str],
                           beam_altaz: tuple[float, float] | None,
                           source_altaz: tuple[float, float] | None,
                           floor_leak: bool = False, width_idx: int = 0) -> str | None:
    """None when the cluster qualifies for ``w``, else the first failed check.

    ``floor_leak``: the cluster itself starts at hella's first DM trial with a
    wide boxcar (a zero-DM impulse), whatever its tags allow.
    """
    if not w.dm_lo <= dm <= w.dm_hi:
        return "dm"
    if snr < w.min_snr:
        return "snr"
    cap = w.width_cap(snr)
    if cap is not None and width_idx > cap:
        return f"width:{width_idx}>{cap}"
    if floor_leak:
        return "dm_floor_leak"
    for t in tags:
        if not any(t.startswith(a) for a in w.allow_tags):
            return f"tag:{t}"
    if w.has_sky:
        if beam_altaz is None or source_altaz is None:
            return "sky_unknown"
        if source_altaz[0] < w.min_alt_deg:
            return f"source_alt:{source_altaz[0]:.1f}"
        sep = altaz_separation_deg(*beam_altaz, *source_altaz)
        if sep > w.radius_deg:
            return f"sep:{sep:.1f}"
    return None
