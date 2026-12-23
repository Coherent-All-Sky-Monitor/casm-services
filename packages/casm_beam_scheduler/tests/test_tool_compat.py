"""
A snapshot must be a standard v2.0 int8 file usable by the existing tools:
weights_inspect.inspect_snap_weights and plot_transit's loader. Also exercises
the full 512-beam path (the hard beamformer constraint).
"""

import json
import numpy as np
import pytest

pytest.importorskip("bf_weights_generator")

from casm_beam_scheduler.spec import TrackingSpec
from casm_beam_scheduler.snapshot import assemble_snapshot
from casm_beam_scheduler.sources import radec_to_altaz

T0 = 1780000000.0


def _spec_512(layout_csv):
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "n_beams": 512,
        "beams": [
            {"track": {"ra_deg": 53.247, "dec_deg": 54.579}, "name": "B0329", "index": 0},
            {"track": {"source": "crab"}, "name": "Crab", "index": 1},
        ],
        "fill": {"mode": "grid", "spacing_deg": 4, "elliptical": True},
        "output": {"upload": False},
    }
    return TrackingSpec.from_dict(d, resolve_sources=True)


@pytest.fixture(scope="module")
def snapshot_file(layout_csv, tmp_path_factory):
    from bf_weights_generator.io import save_int8_weights_hdf5
    spec = _spec_512(layout_csv)
    snap = assemble_snapshot(spec, T0)
    out = tmp_path_factory.mktemp("snap") / "track_512.h5"
    save_int8_weights_hdf5(snap.weights, str(out), overwrite=True)
    return str(out), snap


def test_exactly_512_beams_and_format(snapshot_file):
    import h5py
    path, _ = snapshot_file
    with h5py.File(path, "r") as f:
        assert f.attrs["n_beams"] == 512
        assert f.attrs["format_type"] == "int8_snap_weights"
        assert f["weights_int8"].shape == (2, 3072, 2, 512, 64)  # 64 CB antenna inputs
        assert f.attrs["n_antennas"] == 64
        assert len(json.loads(f["pointings"].attrs["names"])) == 512


def test_inspect_snap_weights_reads_it(snapshot_file, layout_csv):
    from bf_weights_generator.weights_inspect import inspect_snap_weights
    path, _ = snapshot_file
    info = inspect_snap_weights(path, layout=layout_csv, print_table=False)
    assert info["n_beams"] == 512
    assert info["n_chan"] == 3072


def test_plot_transit_loader_reads_it(snapshot_file):
    from bf_weights_generator.plot_transit import _load_beams_from_hdf5
    path, _ = snapshot_file
    loaded = _load_beams_from_hdf5(path)
    # loader returns beam alt/az + array positions; just assert it parses 512 beams
    # (return shape/type is implementation-defined; check it does not raise and has 512)
    # Most implementations return a dict or tuple containing alt/az arrays.
    if isinstance(loaded, dict):
        alt = loaded.get("alt_deg") if "alt_deg" in loaded else loaded.get("alt")
    else:
        alt = loaded[0]
    assert len(np.asarray(alt)) == 512


def test_tracked_beams_point_at_sources(snapshot_file):
    from casm_beam_scheduler.sources import resolve_source
    _, snap = snapshot_file
    # beam 0 used explicit ra/dec; beam 1 used the named "crab" -> use resolved coords
    targets = [(0, (53.247, 54.579)), (1, resolve_source("crab"))]
    for idx, (ra, dec) in targets:
        alt, az = radec_to_altaz(ra, dec, T0)
        assert abs(snap.pointings[idx].alt_deg - alt) < 1e-6
        assert abs(snap.pointings[idx].az_deg - az) < 1e-6
