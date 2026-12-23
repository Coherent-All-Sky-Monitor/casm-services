"""No hardware: serialized-payload identities and shared aperture metadata."""
import json

import h5py
import numpy as np

from bf_weights_generator.beam_metadata import cb_payload_md5s
from casm_t2 import weights_deploy as deploy
from casm_t2 import weights_registry as wr


def product(tmp_path):
    path = tmp_path/'weights.h5'
    with h5py.File(path, 'w') as f:
        w = np.zeros((2, 3072, 2, 2, 3), dtype='i1')
        w[0, 0, 0, 0, 0] = 1
        w[1, -1, 1, 1, 1] = -1
        f['weights_int8'] = w
        f['array_config/positions_enu'] = [[0,0,0],[3,21,0],[200,200,0]]
        f['array_config/active_mask'] = [True, True, True]  # stale metadata
        f['frequencies_hz'] = [437.5e6]
    return path


def test_subset_has_full_product_identity_and_only_selected_events(tmp_path, monkeypatch):
    path = product(tmp_path)
    reg = wr.Registry(tmp_path/'registry')
    monkeypatch.setattr(wr, 'default_registry', lambda: reg)
    hashes = cb_payload_md5s(path)
    with h5py.File(path, 'r') as f:
        selected = {s:f['weights_int8'][:,s*512:(s+1)*512].tobytes() for s in (1,4)}
    original = reg.record_live_event
    def event(**kwargs):
        prod = reg.product(wr.product_id_from_payloads(hashes))
        assert prod['beam_fwhm_x_deg'] > 0  # present before any live event
        return original(**kwargs)
    monkeypatch.setattr(reg, 'record_live_event', event)
    pid = deploy._record_registry(path, selected, [60.]*512, [180.]*512,
                                  '2026-10-06-00:00:00', 8064, [1,4], False)
    assert pid == wr.product_id_from_payloads(hashes)
    events = [json.loads(line) for line in reg.events_path.read_text().splitlines()]
    assert [e['stream'] for e in events] == [1,4]
