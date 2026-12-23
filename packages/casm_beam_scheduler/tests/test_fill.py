"""Tests for the fill-to-N-beams helper."""

import numpy as np
import pytest

pytest.importorskip("bf_weights_generator")

from casm_beam_scheduler.spec import TrackingSpec
from casm_beam_scheduler.fill import build_pointings


def _spec(layout_csv, fill, n_beams=32, beams=None):
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "n_beams": n_beams,
        "beams": beams if beams is not None else [
            {"track": {"ra_deg": 53.247, "dec_deg": 54.579}, "name": "B0329", "index": 0},
            {"stationary": {"alt_deg": 90, "az_deg": 0}, "name": "zenith", "index": 1},
        ],
        "fill": fill,
        "output": {"upload": False},
    }
    return TrackingSpec.from_dict(d, resolve_sources=False)


T0 = 1780000000.0


def test_grid_fill_exactly_n_beams(layout_csv):
    spec = _spec(layout_csv, {"mode": "grid", "spacing_deg": 6, "elliptical": False})
    pts, zero = build_pointings(spec, T0)
    assert len(pts) == spec.n_beams == 32
    assert all(p is not None for p in pts)
    assert not zero.any()  # grid fill never zeros


def test_grid_fill_large_subsample(layout_csv):
    # Dense grid (small spacing) must be subsampled down to exactly n_fill.
    spec = _spec(layout_csv, {"mode": "grid", "spacing_deg": 2, "elliptical": False}, n_beams=20)
    pts, zero = build_pointings(spec, T0)
    assert len(pts) == 20


def test_zero_fill_sets_mask(layout_csv):
    spec = _spec(layout_csv, {"mode": "zero"})
    pts, zero = build_pointings(spec, T0)
    assert len(pts) == 32
    # beams 0 and 1 are user beams; the other 30 are zeroed
    assert zero.sum() == 30
    assert not zero[0] and not zero[1]
    assert all(p is not None for p in pts)  # placeholder pointings still present


def test_explicit_indices_complement(layout_csv):
    beams = [
        {"track": {"ra_deg": 10, "dec_deg": 20}, "index": 3},
        {"stationary": {"alt_deg": 80, "az_deg": 10}, "index": 17},
    ]
    spec = _spec(layout_csv, {"mode": "zero"}, beams=beams)
    pts, zero = build_pointings(spec, T0)
    # user beams not zeroed; everything else is
    assert not zero[3] and not zero[17]
    assert zero.sum() == 30


def test_tracking_pointing_changes_with_time(layout_csv):
    spec = _spec(layout_csv, {"mode": "zero"})
    pts0, _ = build_pointings(spec, T0)
    pts1, _ = build_pointings(spec, T0 + 1800.0)  # 30 min later
    # beam 0 is the B0329 tracker; its alt/az should change over 30 min
    assert pts0[0].alt_deg != pts1[0].alt_deg or pts0[0].az_deg != pts1[0].az_deg
    # beam 1 (stationary zenith) must NOT change
    assert pts0[1].alt_deg == pts1[1].alt_deg
    assert pts0[1].az_deg == pts1[1].az_deg
