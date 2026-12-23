"""
Build the full 512-long pointing list for a given time.

The beamformer always expects exactly ``n_beams`` (512) beams. The user typically
specifies only a few; the rest are auto-filled:

  * ``grid``        (default) a uniform alt-az survey grid via
                    ``generate_beam_grid_altaz`` (elliptical spacing from the
                    array when available), subsampled/tightened to exactly the
                    number of free slots.
  * ``zero``        null beams (placeholder pointing, weights zeroed downstream).
  * ``from_weights`` reuse an existing 512-beam weights file's pointings, so the
                    untouched beams stay bit-faithful to the live survey.

``build_pointings`` returns the full ordered pointing list plus a boolean
``zero_mask`` marking which beam slots must have their weights zeroed.
"""

from __future__ import annotations

from typing import List, Tuple

import numpy as np

from bf_weights_generator.weights import StationaryPointing, generate_beam_grid_altaz

from .spec import TrackingSpec
from .sources import radec_to_altaz

# Reference frequency (Hz) for elliptical grid FWHM, mid-band.
_GRID_FREQ_HZ = 437.5e6
# Placeholder direction for zeroed beams (zenith); weights are zeroed anyway.
_ZERO_PLACEHOLDER = (90.0, 0.0)


def _beam_to_pointing(beam, unix_time: float) -> StationaryPointing:
    """Convert one user BeamSpec to a StationaryPointing at the given time."""
    if beam.is_tracking:
        alt, az = radec_to_altaz(beam.ra_deg, beam.dec_deg, unix_time)
        return StationaryPointing.from_altaz(alt, az, name=beam.name or "track")
    return StationaryPointing.from_altaz(beam.alt_deg, beam.az_deg, name=beam.name or "stationary")


def _grid_fill(n_fill: int, fill, positions_enu) -> List[StationaryPointing]:
    """Generate exactly ``n_fill`` survey-grid pointings.

    Generate a grid, then subsample evenly if too many or tighten the spacing if
    too few, so the result is always exactly ``n_fill`` long.
    """
    if n_fill <= 0:
        return []

    kw = dict(alt_min_deg=fill.alt_min_deg, alt_max_deg=fill.alt_max_deg)
    if fill.elliptical and positions_enu is not None:
        kw.update(positions_enu=positions_enu, freq_hz=_GRID_FREQ_HZ)
    else:
        kw.update(spacing_deg=fill.spacing_deg)

    grid = generate_beam_grid_altaz(**kw)

    # Too few: tighten the (isotropic) spacing until we have enough. Note this
    # drops elliptical spacing for the retry, which is acceptable because the default
    # 30-90° grid yields far more than 512 beams, so this path is only reached
    # for a deliberately narrow alt range.
    spacing = fill.spacing_deg
    attempts = 0
    while len(grid) < n_fill and attempts < 20:
        spacing *= 0.8
        grid = generate_beam_grid_altaz(
            alt_min_deg=fill.alt_min_deg, alt_max_deg=fill.alt_max_deg, spacing_deg=spacing
        )
        attempts += 1

    if len(grid) < n_fill:
        # Degenerate request: can't tile enough distinct beams. Refuse rather
        # than pad with duplicates (which would alias one pointing across slots
        # and produce a near-useless weight file).
        raise ValueError(
            f"grid fill cannot produce {n_fill} distinct beams in alt "
            f"[{fill.alt_min_deg}, {fill.alt_max_deg}]° (max {len(grid)} at spacing "
            f"{spacing:.3g}°). Widen the alt range, reduce spacing_deg, or specify "
            f"fewer beams / use fill.mode='zero'."
        )
    if len(grid) > n_fill:
        # Subsample evenly, guaranteeing n_fill DISTINCT indices.
        idx = sorted(set(np.linspace(0, len(grid) - 1, n_fill).round().astype(int)))
        pool = iter(i for i in range(len(grid)) if i not in set(idx))
        while len(idx) < n_fill:
            idx.append(next(pool))
        idx = sorted(idx)[:n_fill]
        grid = [grid[i] for i in idx]

    # Re-label fill beams for clarity (distinct objects, so no aliasing).
    for k, p in enumerate(grid):
        p.name = f"grid_{k:04d}"
    return grid


def _load_survey_pointings(path: str, n_beams: int):
    """Load (alt_deg, az_deg) for all beams of an existing int8 weights file.

    Requires at least ``n_beams`` beams so that each free slot can be filled by
    the survey file's pointing for *that same slot* (index-preserving), keeping
    untouched beams bit-faithful to the live survey.
    """
    import h5py

    with h5py.File(path, "r") as f:
        alt = f["pointings/alt_deg"][:]
        az = f["pointings/az_deg"][:]
    if len(alt) < n_beams:
        raise ValueError(
            f"fill.path '{path}' has only {len(alt)} beams but the spec needs "
            f"{n_beams} (from_weights fill is index-preserving and requires a file "
            f"with at least n_beams pointings)"
        )
    return alt, az


def build_pointings(
    spec: TrackingSpec, unix_time: float, positions_enu=None
) -> Tuple[List[StationaryPointing], np.ndarray]:
    """Assemble the full ``n_beams`` pointing list for ``unix_time``.

    Parameters
    ----------
    spec : TrackingSpec
        Parsed spec (beams already have assigned indices).
    unix_time : float
        Time at which tracking beams are pointed.
    positions_enu : np.ndarray, optional
        Active antenna ENU positions, used for elliptical grid spacing.

    Returns
    -------
    (pointings, zero_mask)
        ``pointings`` is a list of length ``spec.n_beams`` indexed by beam slot;
        ``zero_mask`` is a bool array (True where the beam's weights must be zeroed).
    """
    n = spec.n_beams
    pointings: List[StationaryPointing] = [None] * n
    zero_mask = np.zeros(n, dtype=bool)

    # 1) Place the user's explicit beams.
    used = set()
    for beam in spec.beams:
        pointings[beam.index] = _beam_to_pointing(beam, unix_time)
        used.add(beam.index)

    free = [i for i in range(n) if i not in used]
    n_fill = len(free)

    # 2) Fill the rest.
    if n_fill:
        mode = spec.fill.mode
        if mode == "zero":
            for i in free:
                pointings[i] = StationaryPointing.from_altaz(
                    *_ZERO_PLACEHOLDER, name=f"null_{i:04d}"
                )
                zero_mask[i] = True
        elif mode == "from_weights":
            # Index-preserving: each free slot gets the survey file's pointing
            # for THAT slot, so untouched beams match the live survey exactly.
            alt, az = _load_survey_pointings(spec.fill.path, n)
            for slot in free:
                pointings[slot] = StationaryPointing.from_altaz(
                    float(alt[slot]), float(az[slot]), name=f"survey_{slot:04d}"
                )
        else:  # grid
            fillers = _grid_fill(n_fill, spec.fill, positions_enu)
            for slot, p in zip(free, fillers):
                pointings[slot] = p

    # Safety: every slot must be populated.
    missing = [i for i, p in enumerate(pointings) if p is None]
    if missing:
        raise RuntimeError(f"internal error: unpopulated beam slots {missing[:8]}...")

    return pointings, zero_mask
