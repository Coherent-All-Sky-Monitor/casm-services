"""Reduce one stream's 1 ms data to the products the detector uses.

slow     [rows, nchan]   mean over slow_t native samples, native channels
mask     [nchan] bool    variability flag (casm-wiki event-figures rule (a))
subbands [rows, nsub]    masked mean over slow_f channels of slow (the band-MEAN rule (b2))
fast     [nt, nsub_fast] 1 ms, masked mean over fast_f channels (for spikes)

Parts are casm_io.open_dump_part memmaps [ndump, nbeam, nchan, samps_per_dump];
filterbank blocks are time-major arrays [nt, nchan].
"""
from __future__ import annotations

import warnings

import numpy as np
from scipy.ndimage import median_filter

DUMPS_PER_READ = 32


def slow_from_part(data, row: int, st: int) -> np.ndarray:
    out = []
    for i in range(0, data.shape[0], DUMPS_PER_READ):
        x = np.asarray(data[i:i + DUMPS_PER_READ, row], dtype=np.float32)      # [n, nchan, ninner]
        n, nchan, ninner = x.shape
        y = x.reshape(n, nchan, ninner // st, st).mean(-1)                     # reduce before transposing
        out.append(y.transpose(0, 2, 1).reshape(-1, nchan))
    return np.concatenate(out) if out else np.zeros((0, data.shape[2]), np.float32)


def slow_from_array(x: np.ndarray, st: int, rows_per_read: int = 65536) -> np.ndarray:
    n = (len(x) // st) * st
    step = (rows_per_read // st) * st
    return np.concatenate([np.asarray(x[i:min(i + step, n)], dtype=np.float32).reshape(-1, st, x.shape[1]).mean(1)
                           for i in range(0, n, step)]) if n else np.zeros((0, x.shape[1]), np.float32)


def variability_mask(slow: np.ndarray, nmed: int = 101, thresh: float = 4.0) -> np.ndarray:
    """Flag channels that flicker: relative std above thresh x its running median along frequency.

    Steady carriers divide out in the background and are kept on purpose.
    """
    with np.errstate(invalid="ignore", divide="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        mean = np.nanmean(slow, 0)
        rel = np.nanstd(slow, 0) / mean
    bad = ~np.isfinite(rel) | ~(mean > 0)
    fill = np.nanmedian(rel[~bad]) if (~bad).any() else 0.0
    rel = np.where(bad, fill, rel)
    return bad | (rel > thresh * median_filter(rel, size=nmed, mode="nearest"))


def band_mask(freqs: np.ndarray, bands) -> np.ndarray:
    """True for channels whose centre lies in any (lo, hi) MHz band."""
    bad = np.zeros(len(freqs), bool)
    for lo, hi in bands:
        bad |= (freqs >= lo) & (freqs <= hi)
    return bad


def negative_channels(slow: np.ndarray) -> float:
    """Fraction of channels with a negative time mean. Never above 0 for an unsubtracted beam."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return float(np.mean(np.nanmean(slow, 0) < 0)) if len(slow) else 0.0


def _weights(bad: np.ndarray, sf: int) -> np.ndarray:
    """[nsub*sf, nsub] matrix that averages the unflagged channels of each sub-band (NaN when all flagged)."""
    nsub = len(bad) // sf
    good = (~bad[:nsub * sf]).astype(np.float32).reshape(nsub, sf)
    cnt = good.sum(1)
    w = np.zeros((nsub * sf, nsub), np.float32)
    for j in range(nsub):
        w[j * sf:(j + 1) * sf, j] = good[j] / cnt[j] if cnt[j] else np.nan
    return w


def _group_mean(x: np.ndarray, bad: np.ndarray, sf: int, rows_per_read: int = 65536) -> np.ndarray:
    w = _weights(bad, sf)
    n = w.shape[0]
    return np.concatenate([np.asarray(x[i:i + rows_per_read, :n], dtype=np.float32) @ w
                           for i in range(0, len(x), rows_per_read)]) if len(x) else np.zeros((0, w.shape[1]), np.float32)


def subbands(slow: np.ndarray, bad: np.ndarray, sf: int) -> np.ndarray:
    return _group_mean(slow, bad, sf)


def fast_from_part(data, row: int, bad: np.ndarray, sf: int) -> np.ndarray:
    w = _weights(bad, sf)
    n = w.shape[0]
    out = []
    for i in range(0, data.shape[0], DUMPS_PER_READ):
        x = np.asarray(data[i:i + DUMPS_PER_READ, row, :n], dtype=np.float32)    # [n, nchan, ninner]
        out.append(np.matmul(w.T[None], x).transpose(0, 2, 1).reshape(-1, w.shape[1]))
    return np.concatenate(out) if out else np.zeros((0, w.shape[1]), np.float32)


def fast_from_array(x: np.ndarray, bad: np.ndarray, sf: int) -> np.ndarray:
    return _group_mean(np.asarray(x, dtype=np.float32), bad, sf)


def subband_freqs(freqs: np.ndarray, sf: int) -> np.ndarray:
    nsub = len(freqs) // sf
    return freqs[:nsub * sf].reshape(nsub, sf).mean(1)
