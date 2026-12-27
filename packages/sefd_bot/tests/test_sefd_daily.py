"""The SEFD fit on simulated transits, and the check of the input list."""

from types import SimpleNamespace

import numpy as np
import pytest

import sefd_daily as sefd

NOW = 1_750_000_000.0                        # 2025-06-15, inside the bundled Earth rotation tables
SEFD_MJY = np.array([0.8, 1.0, 1.5, 2.0, 2.5, 3.0])
FREQ_MHZ = np.linspace(452.5, 461.5, 6)


def row(x, y, pol="0", **kw):
    return dict(x=str(x), y=str(y), z="0", pol=pol, antenna="1", row="N1", col="E1", **kw)


@pytest.fixture
def layout(monkeypatch):
    xy = [(0, 0), (3, 6), (-4, 13), (6, 19), (-2, 27), (5, 34)]
    lay = {2 * k + 64: row(x, y, vis_index=str(2 * k + 62)) for k, (x, y) in enumerate(xy)}
    monkeypatch.setenv("CASM_SEFD_INPUTS", ",".join(map(str, lay)))
    return lay


def transit(inputs, lay, t0, t1, rng):
    """Coherences of both sources and a static signal, autos of one, at the noise of 137 s and 1.5 MHz."""
    tu = np.arange(t0, t1, 137.0)
    sky = sefd.sky(tu)
    pos = np.array([[float(lay[i][c]) for c in "xyz"] for i in inputs])
    vis = []
    for i in range(len(inputs)):
        for j in range(i, len(inputs)):
            c = np.full((len(tu), len(FREQ_MHZ)), 1.0 if i == j else 2e-3, complex)
            if i != j:
                for name, (_, _, _, s400, alpha) in sefd.SOURCES.items():
                    beam = np.exp(-4 * np.log(2) * ((sky[name]["ns"] / sefd.FWHM_NS_DEG) ** 2
                                                    + (sky[name]["ew"] / sefd.FWHM_EW_DEG) ** 2))
                    flux = s400 * (FREQ_MHZ.mean() / 400.0) ** alpha
                    delay = sky[name]["enu"] @ (pos[i] - pos[j]) / sefd.C_LIGHT
                    c += (flux * 1e-6 / np.sqrt(SEFD_MJY[i] * SEFD_MJY[j]) * beam[:, None]
                          * np.exp(-2j * np.pi * FREQ_MHZ * 1e6 * delay[:, None]))
                c += 7e-5 * (rng.normal(size=c.shape) + 1j * rng.normal(size=c.shape)) / np.sqrt(2)
            vis.append(c)
    return np.stack(vis, -1), FREQ_MHZ, tu


@pytest.mark.parametrize("source", sefd.SOURCES)
def test_the_fit_gives_back_the_simulated_sefd(layout, monkeypatch, source):
    rng = np.random.default_rng(1)
    monkeypatch.setattr(sefd, "read_window",
                        lambda t0, t1, lay: transit(sefd.packet_indices(), lay, t0, t1, rng))
    result = sefd.solve_source(source, NOW, layout)
    assert result["ok"] and result["quality"] == "ok", result
    assert result["sefd_mjy"] == pytest.approx(SEFD_MJY, rel=0.15)


def test_no_data_gives_no_value(layout, monkeypatch):
    def missing(*a):
        raise FileNotFoundError("no files")
    monkeypatch.setattr(sefd, "read_window", missing)
    result = sefd.solve_source("casa", NOW, layout)
    assert not result["ok"] and "no complete data" in result["reason"]


def test_the_files_are_read_by_visibility_index(layout, monkeypatch, tmp_path):
    asked = []
    import casm_io.correlator as correlator
    monkeypatch.setenv("CASM_VIS_DIR", str(tmp_path))
    monkeypatch.setattr(correlator, "read_visibilities", lambda *a, inputs, **kw: asked.append(inputs)
                        or SimpleNamespace(vis=None, freq_mhz=[], time_unix=[]))
    sefd.read_window(NOW, NOW + 60, layout)
    assert asked == [[62, 64, 66, 68, 70, 72]]
    assert sefd.file_inputs([7], {7: row(0, 0)}) == [7]


@pytest.mark.parametrize("change, message", [
    ({}, None),
    ({65: row(0, 0, pol="1")}, "one polarization"),
    ({65: row(3, 6)}, "66 and 65 have the same position"),
    ({65: None}, r"\[65\] have no antenna"),
])
def test_an_unusable_input_list_is_refused(layout, change, message):
    inputs = [*layout, *change]
    lay = {**layout, **{k: v for k, v in change.items() if v}}
    if message is None:
        sefd.check_inputs(inputs, lay)
        return
    with pytest.raises(ValueError, match=message):
        sefd.check_inputs(inputs, lay)
