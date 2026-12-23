"""read_input_autos reads small input groups and returns the same autos."""

import numpy as np
import pytest

pytest.importorskip("casm_io")

from casm_monitor.collectors import rowmap


class FakeReader:
    """Stand-in for casm_io VisibilityReader: auto of input c is c + 1 on every channel."""

    groups: list[list[int]] = []

    def __init__(self, *args, **kwargs):
        pass

    def read(self, *, inputs, **kwargs):
        from casm_io.correlator.baselines import triu_flat_index

        FakeReader.groups.append(list(inputs))
        n = len(inputs)
        vis = np.zeros((3, 4, n * (n + 1) // 2), dtype=np.complex64)
        for k, c in enumerate(inputs):
            vis[:, :, triu_flat_index(n, k, k)] = c + 1
        return {'vis': vis, 'freq_mhz': np.array([480.0, 470.0, 460.0, 450.0])}


@pytest.fixture
def fake_reader(monkeypatch):
    import casm_io.correlator.reader as reader

    FakeReader.groups = []
    monkeypatch.setattr(reader, 'VisibilityReader', FakeReader)
    return FakeReader


def test_groups_are_small_and_autos_keep_input_order(fake_reader):
    inputs = list(range(60)) + list(range(70, 82)) + list(range(106, 118))
    autos, freq = rowmap.read_input_autos('/nowhere', 'obs', 0, reversed(inputs))
    assert all(len(g) <= rowmap.AUTO_READ_GROUP for g in fake_reader.groups)
    assert sorted(c for g in fake_reader.groups for c in g) == sorted(inputs)
    assert autos.shape == (84, 4) and autos.dtype == np.float64
    assert np.array_equal(autos[:, 0], np.array(sorted(inputs), dtype=float) + 1)
    assert np.array_equal(freq, [480.0, 470.0, 460.0, 450.0])
