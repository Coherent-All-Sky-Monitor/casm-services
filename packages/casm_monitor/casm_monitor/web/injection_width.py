"""CPU-only reference for the current injection/HELLA width comparison.

This is a prediction, not a replay or a fit to the recovered candidate. The
reference uses the Oct 14 HELLA configuration (DM 0..1000, tolerance 1.3,
intrinsic width 1000 us, WIDTH_RATIO 2). No GPU, pipeline or raw data is opened.
"""
from functools import lru_cache

import numpy as np

from casm_t2.hella_kernel import TSAMP_MS, _kernel, kernel_fwhm_ms

MODEL = {
    'name': 'HELLA reference · Oct 14 configuration',
    'kernel_fwhm_ms': [kernel_fwhm_ms(i) for i in range(7)],
    'description': 'Sampled Gaussian, integer channel-centre delays, nearest search DM, '
                   'adjacent-DM smoothing (0.3, 1, 0.3), and HELLA polynomial kernels. '
                   'Selects the highest signal / white-noise response. '
                   'No physical intra-channel smear is added.',
    'limitations': 'Reference prediction, not a replay. Assumes equal channel noise; '
                  'does not model live RFI masks, bandpass, baseline subtraction, '
                  '8-bit amplitude clipping, finite injection-buffer truncation, or clustering. '
                  'Actual recovered widths can differ. Recheck after HELLA settings change.',
}


@lru_cache(maxsize=1)
def dm_grid():
    """dedisp generate_dm_list recurrence; float32 storage as in kernels.cuh."""
    f = (484.375 + (3072/2-.5)*(-.030517578125))*1e-3
    a2 = (8.3*(-.030517578125)/f**3)**2
    b2 = a2*3072**2/16
    tol2 = float(np.float32(1.3))**2
    c = ((TSAMP_MS*1000)**2+1000**2)*(tol2-1)
    grid = [0.]
    while grid[-1] < 1000:
        prev = grid[-1]
        k = c+tol2*a2*prev**2
        grid.append(float(np.float32((b2*prev+np.sqrt(-a2*b2*prev**2+(a2+b2)*k))/(a2+b2))))
    return np.array(grid)


@lru_cache(maxsize=1024)
def expected_width(dm: float, sigma_ms: float):
    """Bounded, deterministic reference. Return None outside its domain."""
    if not (np.isfinite(dm) and np.isfinite(sigma_ms) and 0 <= dm <= 1000 and 0 < sigma_ms <= 100):
        return None
    # The live generator rounds command-line DM/sigma and floors sigma at one sample.
    dm = round(dm, 3)
    sigma = max(1., round(sigma_ms, 2)/TSAMP_MS)
    grid = dm_grid()
    index = int(np.argmin(abs(grid-dm)))
    frequencies = 484.375-np.arange(3072)*.030517578125
    injected_delay = np.rint(4.148808e6*dm*(frequencies**-2-484.375**-2)/TSAMP_MS).astype(int)
    # dedisp's delay table uses float32 and 4.15e3 (MHz, seconds).
    f32 = frequencies.astype(np.float32)
    inverse = np.float32(1)/f32
    reference_inverse = np.float32(1)/np.float32(484.375)
    delay_table = (np.float32(4150/(TSAMP_MS/1000)) *
                   (inverse*inverse-reference_inverse*reference_inverse)).astype(np.float32)
    indices = [j for j in (index-1, index, index+1) if 0 <= j < len(grid)]
    weights = np.array([1. if j == index else .3 for j in indices])
    weights /= weights.sum()
    search_delays = [np.rint(delay_table*np.float32(grid[j])).astype(int) for j in indices]
    residuals = [injected_delay-d for d in search_delays]
    lo, hi = min(int(r.min()) for r in residuals), max(int(r.max()) for r in residuals)
    half = int(np.ceil(4*sigma))
    pulse = np.exp(-.5*(np.arange(-half, half+1)/sigma)**2)
    profile = np.zeros(hi-lo+1)
    for weight, residual in zip(weights, residuals):
        profile += weight*np.bincount(residual-lo, minlength=len(profile))/3072
    profile = np.convolve(profile, pulse)
    scores = []
    for ibox in range(7):
        kernel = _kernel(ibox)
        autocorr = np.correlate(kernel, kernel, mode='full')
        centre = len(kernel)-1
        # Account for correlation between neighbouring DM trials in white noise.
        variance = 0.
        for a, da in enumerate(search_delays):
            for b, db in enumerate(search_delays):
                shifts = da-db+centre
                valid = (shifts >= 0) & (shifts < len(autocorr))
                variance += weights[a]*weights[b]*float(autocorr[shifts[valid]].sum())/3072
        scores.append(float(np.convolve(profile, kernel).max())/np.sqrt(variance))
    best = int(np.argmax(scores))
    return dict(expected_ibox=best, expected_width_ms=kernel_fwhm_ms(best),
                reference_dm=float(grid[index]), dm_mismatch=dm-float(grid[index]))
