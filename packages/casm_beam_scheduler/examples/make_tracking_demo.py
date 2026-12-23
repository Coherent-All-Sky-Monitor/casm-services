#!/usr/bin/env python3
"""
Offline proof that a re-uploaded stationary snapshot tracks a source.

Runs entirely through the real pipeline coordinate code (no production contact):
for B0329 and the Crab, plots the great-circle offset between the source and
(a) the tracking beam (held at the source's position at each cadence step's
window midpoint) and (b) a stationary control beam fixed at the start position.

    MPLBACKEND=Agg python examples/make_tracking_demo.py
"""

import numpy as np
import matplotlib.pyplot as plt

from casm_beam_scheduler.sources import resolve_source, radec_to_altaz

FWHM_DEG = 3.72        # CASM CB narrow-axis FWHM
CADENCE = 60.0
LOOKAHEAD = 5.0
DURATION = 4 * 3600
START = 1780000000.0   # arbitrary UTC; B0329 is ~circumpolar at OVRO
OUT = "examples/tracking_demo.png"


def sep_deg(alt1, az1, alt2, az2):
    a1, z1, a2, z2 = map(np.radians, (alt1, az1, alt2, az2))
    c = np.sin(a1) * np.sin(a2) + np.cos(a1) * np.cos(a2) * np.cos(z1 - z2)
    return np.degrees(np.arccos(np.clip(c, -1, 1)))


def main():
    fine = np.arange(0, DURATION, 30.0)
    fig, axes = plt.subplots(1, 2, figsize=(13, 5))
    for ax, (name, (ra, dec)) in zip(
        axes, [("B0329+54", resolve_source("b0329+54")), ("Crab", resolve_source("crab"))]
    ):
        src = np.array([radec_to_altaz(ra, dec, START + t) for t in fine])
        k = np.floor(fine / CADENCE).astype(int)
        ptime = START + k * CADENCE + LOOKAHEAD + CADENCE / 2.0
        beam = np.array([radec_to_altaz(ra, dec, pt) for pt in ptime])
        off_track = sep_deg(src[:, 0], src[:, 1], beam[:, 0], beam[:, 1])
        s0 = radec_to_altaz(ra, dec, START + LOOKAHEAD + CADENCE / 2.0)
        off_stat = sep_deg(src[:, 0], src[:, 1], s0[0], s0[1])
        ax.plot(fine / 3600, off_stat, color="crimson", label="stationary beam (fixed)")
        ax.plot(fine / 3600, off_track, color="navy", lw=2, label="tracking beam (60s re-upload)")
        ax.axhline(FWHM_DEG / 2, ls="--", c="gray", label=f"half-FWHM ({FWHM_DEG/2:.2f}°)")
        ax.axhline(FWHM_DEG, ls=":", c="gray", label=f"FWHM ({FWHM_DEG:.2f}°)")
        ax.set_title(f"{name}: beam-to-source offset over 4h")
        ax.set_xlabel("hours from start"); ax.set_ylabel("great-circle offset [deg]")
        ax.legend(fontsize=8); ax.grid(alpha=0.3)
        print(f"{name}: tracking max={off_track.max():.3f}° mean={off_track.mean():.3f}°; "
              f"stationary reaches {off_stat.max():.1f}° in 4h")
    fig.suptitle("casm_beam_scheduler: tracking vs stationary beam (offline proof, OVRO)")
    fig.tight_layout()
    fig.savefig(OUT, dpi=110)
    print("SAVED:", OUT)


if __name__ == "__main__":
    main()
