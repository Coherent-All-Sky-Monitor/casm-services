"""Background, significance and event finding on reduced dynamic spectra.

Arrays are [rows, nsub] with rows in time. The background is a running median:
medians of block_rows-long blocks, then a median over `blocks` neighbouring blocks.
"""
from __future__ import annotations

import warnings

import numpy as np
from scipy.ndimage import binary_closing, binary_opening, find_objects, label


def _quiet(fn, *a, **k):
    with warnings.catch_warnings(), np.errstate(invalid="ignore", divide="ignore"):
        warnings.simplefilter("ignore", RuntimeWarning)
        return fn(*a, **k)


def running_baseline(x: np.ndarray, block_rows: int, blocks: int) -> np.ndarray:
    nb = max(1, int(np.ceil(len(x) / block_rows)))
    blk = np.stack([_quiet(np.nanmedian, x[i * block_rows:(i + 1) * block_rows], 0) for i in range(nb)])
    half = blocks // 2
    sm = np.stack([_quiet(np.nanmedian, blk[max(0, i - half):i + half + 1], 0) for i in range(nb)])
    return sm[np.minimum(np.arange(len(x)) // block_rows, nb - 1)]


def robust_sigma(r: np.ndarray, axis=0) -> np.ndarray:
    med = _quiet(np.nanmedian, r, axis)
    return 1.4826 * _quiet(np.nanmedian, np.abs(r - np.expand_dims(med, axis)), axis)


def significance(history: np.ndarray, n_current: int, block_rows: int, blocks: int):
    """z and fractional excess for the last n_current rows; history includes them."""
    base = running_baseline(history, block_rows, blocks)
    res = history - base
    sig = robust_sigma(res)
    sig = np.where(sig > 0, sig, np.nan)
    z = (res / sig)[-n_current:]
    exc = _quiet(np.divide, history, base)[-n_current:] - 1.0
    return z, exc


def fast_significance(x: np.ndarray):
    base = _quiet(np.nanmedian, x, 0)
    sig = robust_sigma(x - base)
    sig = np.where(sig > 0, sig, np.nan)
    return (x - base) / sig, _quiet(np.divide, x, base) - 1.0


def find_events(z, t0: float, dt: float, fsub, *, stream: str, kind: str, zthr: float,
                min_rows: int, min_subs: int, max_rows: int | None = None) -> list[dict]:
    raw = np.nan_to_num(z, nan=0.0) > zthr
    # core: pixels inside a run of at least min_rows consecutive hits, so 1 ms pulses that
    # closing chains together never make an event on their own
    core = binary_opening(raw, structure=np.ones((min_rows, 1), bool))
    # pad so closing does not erode hits on the band edge or the block edge
    hit = binary_closing(np.pad(raw, 1), structure=np.ones((3, 3), bool))[1:-1, 1:-1]
    lab, _ = label(hit, structure=np.ones((3, 3), bool))
    events = []
    for k, sl in enumerate(find_objects(lab), 1):
        if sl is None:
            continue
        rows, subs = sl
        nr, ns = rows.stop - rows.start, subs.stop - subs.start
        if nr < min_rows or ns < min_subs or (max_rows is not None and nr > max_rows):
            continue
        comp = lab[sl] == k
        if int((core[sl] & comp).any(0).sum()) < min_subs:
            continue
        zc = np.where(comp, z[sl], np.nan)
        band = _quiet(np.nanmean, zc, 1)
        pr = int(np.nanargmax(band))
        f = np.asarray(fsub)[subs]
        events.append(dict(
            stream=stream, kind=kind,
            t_start=t0 + rows.start * dt, t_peak=t0 + (rows.start + pr) * dt, t_end=t0 + rows.stop * dt,
            f_lo=float(f.min()), f_hi=float(f.max()), sub_lo=subs.start, sub_hi=subs.stop,
            peak_z=float(np.nanmax(zc)), band_z=float(band[pr]), rows=nr, subbands=ns))
    return events


def group_kind(grp: list[dict]) -> str:
    """'burst' when the candidate has a slow event, else 'spike' (1 ms only)."""
    return "burst" if any(e["kind"] == "slow" for e in grp) else "spike"


def group(events: list[dict], gap_s: float) -> list[list[dict]]:
    """Events overlapping in time (within gap_s), in any stream, form one candidate."""
    out, cur, end = [], [], -np.inf
    for ev in sorted(events, key=lambda e: e["t_start"]):
        if cur and ev["t_start"] > end + gap_s:
            out.append(cur)
            cur, end = [], -np.inf
        cur.append(ev)
        end = max(end, ev["t_end"])
    if cur:
        out.append(cur)
    return out
