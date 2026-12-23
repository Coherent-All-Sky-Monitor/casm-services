"""Zoomed dynamic spectrum of a candidate, in the solar-watch event-pack style.

Single panel, native channels, time mean-pooled by a fixed factor, dB above a
per-channel background, inferno with masked channels mid grey, one fixed dB colour
scale for every figure (vmin, vmax), Pacific local time on the x axis. The title is the
casm-candidate header (time in UTC; peak S/N; beam alt/az, or the Sun for the IB).
The plotted time x frequency resolution sits under the bottom right corner. Nothing is drawn on the data; the details go in the caption.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np

LOCAL = ZoneInfo("America/Los_Angeles")


def _dn(ts: float) -> float:
    return mdates.date2num(datetime.fromtimestamp(ts, timezone.utc))


def _hms(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M:%S")


def _tick(x, _pos=None) -> str:
    """Local time of a tick: HH:MM:SS on whole seconds, else HH:MM:SS.s (short windows tick at 0.5 s)."""
    t = mdates.num2date(x, tz=LOCAL)
    t = t.replace(microsecond=0) + timedelta(seconds=round(t.microsecond / 1e5) / 10)    # nearest 0.1 s
    return t.strftime("%H:%M:%S") if t.microsecond == 0 else t.strftime("%H:%M:%S.%f")[:-5]


def _meanpool(a: np.ndarray, f: int) -> np.ndarray:
    if f <= 1:
        return a
    n = (len(a) // f) * f
    return a[:n].reshape(n // f, f, *a.shape[1:]).mean(1)


def dynamic_spectrum(native: np.ndarray, t0: float, tsamp: float, freqs: np.ndarray, base: np.ndarray,
                     bad: np.ndarray, stream: str, t_peak: float, out: str, dpi: int = 150,
                     header: list[str] | None = None, vmin: float = -0.36, vmax: float = 1.45,
                     pool: int | None = None) -> dict:
    """native [nt, nchan] (channels as in freqs, descending); base, bad per channel.

    pool: native samples per plotted time bin; None fits the window to the raster."""
    nonpos = ~(base > 0)                         # dB needs a positive background; counted in the result
    with np.errstate(invalid="ignore", divide="ignore"):
        db = 10.0 * np.log10(np.clip(native / base[None, :], 1e-6, None))
    db[:, bad | nonpos] = np.nan
    fig = plt.figure(figsize=(15.0, 6.5), dpi=dpi)
    ax = fig.add_axes([0.06, 0.12, 0.84, 0.74])
    cax = fig.add_axes([0.915, 0.12, 0.012, 0.74])
    px = ax.get_position().width * fig.get_size_inches()[0] * dpi
    f = pool or max(1, int(np.ceil(len(db) / (2.0 * px))))             # else within 2x the raster
    e = _meanpool(db, f)
    t_end = t0 + len(e) * f * tsamp
    cmap = plt.get_cmap("inferno").copy()
    cmap.set_bad("0.5")
    im = ax.imshow(e.T, aspect="auto", origin="upper", cmap=cmap, vmin=vmin, vmax=vmax,
                   extent=[_dn(t0), _dn(t_end), freqs.min(), freqs.max()], interpolation="antialiased")
    ax.xaxis_date()
    ax.xaxis.set_major_formatter(plt.FuncFormatter(_tick))
    day = datetime.fromtimestamp(t0, timezone.utc).strftime("%Y-%m-%d")
    local = datetime.fromtimestamp(t_peak, LOCAL)
    res_ms = f * tsamp * 1e3
    chan = abs(float(freqs[1] - freqs[0]))
    window = (f"{day}   |   {_hms(t0)}-{_hms(t_end)} UT   |   {freqs.min():.0f}-{freqs.max():.0f} MHz   |   "
              f"{res_ms:.1f} ms x {chan:.3f} MHz")
    if header:
        ax.set_title("\n".join(header), fontsize=12, pad=14, linespacing=1.6)
        ax.text(1.0, -0.075, f"{res_ms:.1f} ms x {chan * 1e3:.1f} kHz", transform=ax.transAxes,
                ha="right", va="top", fontsize=10)                       # plotted time x frequency resolution
    else:
        ax.set_title(f"Candidate at {_hms(t_peak)} UT, {stream}\n{window}", fontsize=13, fontweight="bold")
    ax.set_ylabel("Frequency (MHz)")
    ax.set_xlabel(f"Local time ({local.strftime('%Z')}) on {local.strftime('%Y-%m-%d')}")
    cb = fig.colorbar(im, cax=cax)
    cb.set_label("dB above background", fontsize=9)
    fig.savefig(out, dpi=dpi, bbox_inches="tight")
    plt.close(fig)
    return {"png": out, "pool": f, "resolution_ms": round(res_ms, 2), "vmax_db": round(vmax, 3),
            "bg_nonpositive_channels": int((nonpos & ~bad).sum())}
