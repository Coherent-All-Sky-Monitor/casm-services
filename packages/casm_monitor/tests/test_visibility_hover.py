import gzip
import json

import numpy as np
import pytest
from fastapi import HTTPException

from casm_monitor.web.visibility_hover import HoverStore, hover_store
from casm_monitor.web.science_array import DT_S, image_tile


def unpack(store, url):
    raw = gzip.decompress(store.response(url.split('=')[-1]).body)
    size = int.from_bytes(raw[:4], 'little')
    meta = json.loads(raw[4:4+size])
    return meta, np.frombuffer(raw[4+size:], '<f4').reshape(meta['shape'])


def test_hover_matches_numeric_preview_before_colour_clipping_and_preserves_gaps():
    values = np.array([[1., 1e12], [np.nan, -2]])
    tile = image_tile(values, [100, 100+2*DT_S], 'real')
    meta, actual = unpack(hover_store, tile['hover_url'])
    assert meta['columns'] == [0, -1, 1]
    np.testing.assert_allclose(actual, values, equal_nan=True)
    assert actual[0, 1] > tile['max']  # readout must not return the clipped colour value


def test_hover_power_db_matches_image_transform_and_nonpositive_is_undefined():
    tile = image_tile([[100, 10, 0, -1]], [100], 'amp', power_scale='db')
    _, values = unpack(hover_store, tile['hover_url'])
    np.testing.assert_allclose(values, [[20, 10, np.nan, np.nan]], equal_nan=True)


def test_hover_cache_is_bounded_immutable_and_expiry_is_explicit():
    store = HoverStore(max_bytes=300)
    first = store.put([[1, 2]], [100], np.array([0]))
    assert first == store.put([[1, 2]], [100], np.array([0]))
    for i in range(10):
        store.put([[i, i+1]], [100+i], np.array([0]))
    assert store.bytes <= 300
    with pytest.raises(HTTPException) as exc:
        store.response(first.split('=')[-1])
    assert exc.value.status_code == 410


def test_native_hover_compression_is_deferred_and_reused(monkeypatch):
    calls=[];compress=gzip.compress
    def counted(*args,**kwargs):
        calls.append(1)
        return compress(*args,**kwargs)
    monkeypatch.setattr(gzip,'compress',counted)
    store=HoverStore();values=np.ones((100,3072))
    url=store.put(values,np.arange(100),np.arange(100))
    assert not calls
    _,actual=unpack(store,url)
    np.testing.assert_equal(actual,values)
    unpack(store,url)
    assert len(calls)==1
    assert store.bytes==sum(len(item[0]) for item in store.entries.values())
