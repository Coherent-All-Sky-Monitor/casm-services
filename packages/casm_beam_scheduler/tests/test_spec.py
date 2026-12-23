"""Tests for JSON spec parsing/validation."""

import pytest

pytest.importorskip("bf_weights_generator")

from casm_beam_scheduler.spec import (
    TrackingSpec, BeamSpec, SpecError, DEFAULT_N_BEAMS,
)


def _spec_dict(layout_csv, **over):
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "cadence_sec": 60,
        "n_beams": 32,
        "beams": [
            {"track": {"ra_deg": 53.247, "dec_deg": 54.579}, "name": "B0329", "index": 0},
            {"stationary": {"alt_deg": 90, "az_deg": 0}, "name": "zenith", "index": 5},
        ],
        "fill": {"mode": "grid"},
        "output": {"upload": False},
    }
    d.update(over)
    return d


def test_valid_spec(layout_csv):
    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    assert spec.n_beams == 32
    assert spec.n_specified == 2
    assert spec.n_fill == 30
    assert spec.beams[0].is_tracking
    assert spec.tracking_indices == [0]


def test_default_scale_is_the_live_cb_pairing(layout_csv):
    d = _spec_dict(layout_csv)
    del d["scale"]
    spec = TrackingSpec.from_dict(d, resolve_sources=False)
    assert spec.scale == 8064


def test_index_autoassign(layout_csv):
    d = _spec_dict(layout_csv)
    # remove explicit indices -> auto-assign 0,1
    for b in d["beams"]:
        b.pop("index")
    spec = TrackingSpec.from_dict(d, resolve_sources=False)
    assert [b.index for b in spec.beams] == [0, 1]


def test_explicit_index_respected_and_complement_filled(layout_csv):
    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    assert spec.beams[0].index == 0
    assert spec.beams[1].index == 5


def test_duplicate_index_error(layout_csv):
    d = _spec_dict(layout_csv)
    d["beams"][1]["index"] = 0
    with pytest.raises(SpecError, match="duplicate"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_index_out_of_range(layout_csv):
    d = _spec_dict(layout_csv, n_beams=4)
    d["beams"][1]["index"] = 99
    with pytest.raises(SpecError, match="out of range"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_track_requires_coords(layout_csv):
    d = _spec_dict(layout_csv)
    d["beams"] = [{"track": {"ra_deg": 10.0}, "name": "bad"}]
    with pytest.raises(SpecError, match="track must provide"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_stationary_requires_altaz(layout_csv):
    d = _spec_dict(layout_csv)
    d["beams"] = [{"stationary": {"alt_deg": 45.0}, "name": "bad"}]
    with pytest.raises(SpecError, match="stationary must provide"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_beam_needs_exactly_one_kind(layout_csv):
    d = _spec_dict(layout_csv)
    d["beams"] = [{"track": {"ra_deg": 1, "dec_deg": 2}, "stationary": {"alt_deg": 1, "az_deg": 2}}]
    with pytest.raises(SpecError, match="exactly one"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_bad_fill_mode(layout_csv):
    d = _spec_dict(layout_csv, fill={"mode": "nonsense"})
    with pytest.raises(SpecError, match="fill.mode"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_from_weights_requires_path(layout_csv):
    d = _spec_dict(layout_csv, fill={"mode": "from_weights"})
    with pytest.raises(SpecError, match="requires fill.path"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_too_many_beams(layout_csv):
    d = _spec_dict(layout_csv, n_beams=1)
    with pytest.raises(SpecError, match="beams specified but n_beams"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_bad_freq_config(layout_csv):
    d = _spec_dict(layout_csv, freq_config="layout_999ant")
    with pytest.raises(SpecError, match="freq_config"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_source_resolution(layout_csv):
    d = _spec_dict(layout_csv)
    d["beams"] = [{"track": {"source": "crab"}}]
    spec = TrackingSpec.from_dict(d, resolve_sources=True)
    b = spec.beams[0]
    assert b.name == "crab"
    assert abs(b.ra_deg - 83.633) < 0.1
    assert abs(b.dec_deg - 22.014) < 0.1


def test_unknown_source(layout_csv):
    d = _spec_dict(layout_csv)
    d["beams"] = [{"track": {"source": "nope"}}]
    with pytest.raises(ValueError, match="unknown source"):
        TrackingSpec.from_dict(d, resolve_sources=True)
