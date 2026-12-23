"""Tests for per-timestep snapshot assembly."""

import numpy as np
import pytest

pytest.importorskip("bf_weights_generator")

from casm_beam_scheduler.spec import TrackingSpec
from casm_beam_scheduler.snapshot import assemble_snapshot, build_context
from casm_beam_scheduler.sources import radec_to_altaz

T0 = 1780000000.0


def _spec(layout_csv, n_beams=16, fill_mode="zero"):
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "n_beams": n_beams,
        "beams": [
            {"track": {"ra_deg": 53.247, "dec_deg": 54.579}, "name": "B0329", "index": 0},
            {"stationary": {"alt_deg": 72.5, "az_deg": 123.0}, "name": "stat", "index": 1},
        ],
        "fill": {"mode": fill_mode, "spacing_deg": 8, "elliptical": False},
        "output": {"upload": False},
    }
    return TrackingSpec.from_dict(d, resolve_sources=False)


def test_snapshot_shape_and_count(layout_csv):
    spec = _spec(layout_csv, n_beams=16)
    snap = assemble_snapshot(spec, T0)
    w = snap.weights
    assert w.n_beams == 16
    # (2, n_chan, 2, n_beams, n_cb_ant); layout_64ant => 3072 chan, 64 CB antenna
    # inputs (the 72 SNAP wiring slots belong to the IB/layout axis).
    assert w.weights_int8.shape == (2, 3072, 2, 16, 64)
    assert w.weights_int8.dtype == np.int8


def test_tracked_beam_points_at_source(layout_csv):
    spec = _spec(layout_csv)
    snap = assemble_snapshot(spec, T0)
    alt, az = radec_to_altaz(53.247, 54.579, T0)
    assert abs(snap.pointings[0].alt_deg - alt) < 1e-6
    assert abs(snap.pointings[0].az_deg - az) < 1e-6


def test_stationary_beam_preserved(layout_csv):
    spec = _spec(layout_csv)
    snap = assemble_snapshot(spec, T0)
    assert abs(snap.pointings[1].alt_deg - 72.5) < 1e-6
    assert abs(snap.pointings[1].az_deg - 123.0) < 1e-6


def test_zero_fill_beams_are_zero(layout_csv):
    spec = _spec(layout_csv, n_beams=16, fill_mode="zero")
    snap = assemble_snapshot(spec, T0)
    # beams 2..15 are zero-filled
    assert snap.zero_mask.sum() == 14
    zeroed = snap.weights.weights_int8[:, :, :, snap.zero_mask, :]
    assert np.all(zeroed == 0)
    # user beams 0,1 must have some nonzero weights
    assert np.any(snap.weights.weights_int8[:, :, :, 0, :] != 0)
    assert np.any(snap.weights.weights_int8[:, :, :, 1, :] != 0)


def test_context_reuse_matches_single(layout_csv):
    spec = _spec(layout_csv)
    ctx = build_context(spec)
    s1 = assemble_snapshot(ctx, T0)
    s2 = assemble_snapshot(spec, T0)  # builds its own context
    assert np.array_equal(s1.weights.weights_int8, s2.weights.weights_int8)
