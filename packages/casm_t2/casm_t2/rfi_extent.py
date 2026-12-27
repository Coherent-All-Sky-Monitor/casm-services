"""Extent rule: tell RFI from a pulse by the DM trials that light up around it.

A dispersed pulse is seen only in DM trials close to its own DM. Two kinds of
RFI reach much further in the same beam:

- a narrowband burst has no DM. Every trial finds it, each at the time that
  trial gives to the burst's frequency.
- a broadband burst peaks at DM 0 and is weaker at higher DM.

``check_clusters`` looks for candidates in those places. It is a pure function
of hella's candidates. t2d records its verdict and takes no decision from it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np

from casm_t2.timing import TSAMP_S, dispersion_sweep_s
from casm_t2.wire import Candidate

SEARCH_SNR = 10.0            # hella's S/N threshold: a weaker trial is not in the list
# A pulse in a narrower band reaches more DM trials and can be called RFI. The
# smearing falls with frequency: 15 MHz at 430 MHz is as 19 MHz at 465 MHz.
NARROWEST_PULSE_MHZ = 15.0
REFERENCE_GHZ = 0.43
SNR_ALLOWANCE = 1.1
MIN_REACH_TRIALS = 4         # reach at least this many DM steps, however faint the pulse

FAR_RANGE_DM = 60.0          # pc/cc past the reach in which far trials are counted
MIN_FAR_TRIALS = 3           # a single chance candidate must not decide
LOW_DM = 10.0                # pc/cc, candidates below this count as DM 0 power
TIME_SLACK_S = 0.05

SWEEP_SAMP_PER_DM = dispersion_sweep_s(1.0) / TSAMP_S
TIME_SLACK_SAMP = TIME_SLACK_S / TSAMP_S


@dataclass(frozen=True, slots=True)
class ExtentCheck:
    far_dm_trials: int   # distinct DM trials with a candidate beyond a pulse's reach
    low_dm_snr: float    # best S/N below LOW_DM within one sweep, 0 without any
    is_rfi: bool


def pulse_dm_reach(snr: float, width_idx: int, dm: float) -> float:
    """DM offset, pc/cc, past which a real pulse falls below the search threshold.

    A DM error smears a pulse of width W by dt and leaves S/N * sqrt(W / (W + dt)).
    ``snr`` is the best trial's. The pulse may be brighter: the trial can be half
    a DM step off, and SNR_ALLOWANCE covers a pulse that is no boxcar. For a faint
    pulse the noise matters more, and half a width is added instead.
    """
    dm_step = 0.518 * (1 + 1.3 * (dm / 900) ** 2)   # fit to hella's trial list
    smear_ms_per_dm = 8.3e-3 * NARROWEST_PULSE_MHZ / REFERENCE_GHZ**3
    width_ms = 2**width_idx * TSAMP_S * 1e3
    seen_ms = width_ms + smear_ms_per_dm * dm_step / 2
    power = (snr / SEARCH_SNR) ** 2
    smear_ms = max((power + 0.5) * width_ms, SNR_ALLOWANCE**2 * power * seen_ms) - width_ms
    return max(MIN_REACH_TRIALS * dm_step, smear_ms / smear_ms_per_dm)


def _check_peak(peak: Candidate, samp: np.ndarray, dm: np.ndarray, snr: np.ndarray,
                dm_idx: np.ndarray) -> ExtentCheck:
    """The rule for one cluster peak, given all candidates of its beam."""
    d_samp, d_dm = samp - peak.samp, dm - peak.dm

    # A signal at one frequency moves earlier as the trial DM rises, by at most
    # the sweep over the whole band.
    reach = pulse_dm_reach(peak.snr, peak.width, peak.dm)
    far = (np.abs(d_dm) > reach) & (np.abs(d_dm) < reach + FAR_RANGE_DM)
    shift = -SWEEP_SAMP_PER_DM * d_dm
    in_fan = ((d_samp > np.minimum(shift, 0) - TIME_SLACK_SAMP)
              & (d_samp < np.maximum(shift, 0) + TIME_SLACK_SAMP))
    far_dm_trials = len(np.unique(dm_idx[far & in_fan]))

    low = ((dm < LOW_DM) & (d_samp > -2 * TIME_SLACK_SAMP)
           & (d_samp < SWEEP_SAMP_PER_DM * peak.dm + 2 * TIME_SLACK_SAMP))
    low_dm_snr = float(snr[low].max()) if low.any() else 0.0
    return ExtentCheck(far_dm_trials, low_dm_snr,
                       far_dm_trials >= MIN_FAR_TRIALS or low_dm_snr >= peak.snr)


def check_clusters(peaks: list[Candidate], cands: Iterable[Candidate]) -> list[ExtentCheck]:
    """Apply the rule to each cluster peak.

    ``cands`` are the candidates of the peaks' gulp and the one before it: a
    burst near the start of a gulp has its higher DM trials in the gulp before.
    Its lower DM trials can lie in the next gulp, which a decision cannot wait
    for, so a burst near the end of a gulp can pass. A peak below LOW_DM is
    always RFI: it is its own low DM candidate.
    """
    by_beam: dict[int, list[Candidate]] = {p.beam: [] for p in peaks}
    for c in cands:
        if c.beam in by_beam:
            by_beam[c.beam].append(c)
    columns = {beam: (np.array([c.samp for c in rows], dtype=np.int64),
                      np.array([c.dm for c in rows], dtype=float),
                      np.array([c.snr for c in rows], dtype=float),
                      np.array([c.dm_idx for c in rows], dtype=np.int64))
               for beam, rows in by_beam.items()}
    return [_check_peak(p, *columns[p.beam]) for p in peaks]
