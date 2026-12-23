import json
from pathlib import Path

import numpy as np
import pytest
import zarr

from casm_monitor.web.local_array import local_rows


@pytest.mark.parametrize('whole', [False, True])
@pytest.mark.parametrize('dtype', ['complex64', 'float64', 'uint64'])
def test_local_rows_match_zarr_with_missing_chunks_and_repeated_rows(shard_writer, whole, dtype):
    data = np.arange(6*64).reshape(6,64).astype(dtype)
    data[2] = 0  # Zarr omits all-fill chunks; the reader must restore the declared fill.
    if dtype != 'uint64':
        data[1,5] = np.nan
        data[4,8] = -13
    if dtype == 'complex64':
        data[3] += 4j
    row = shard_writer.write('fixture',data,t0=1,chunks=data.shape if whole else (1,64))
    wanted = [4,2,1,4,0]
    reference = np.asarray(zarr.open_group(row['path'],mode='r')['data'][...])
    np.testing.assert_array_equal(local_rows(row,wanted),reference[wanted])
    np.testing.assert_array_equal(local_rows(row),reference)


def test_local_rows_declines_other_chunk_grids_and_axes(shard_writer):
    row = shard_writer.write('fixture',np.ones((6,64),dtype='float32'),t0=1,chunks=(1,8))
    assert local_rows(row,[0]) is None
    row = shard_writer.write('fixture',np.ones((2,6,64),dtype='complex64'),t0=2)
    assert local_rows(row,[0]) is None


def test_local_rows_rejects_corruption_and_manifest_mismatch(shard_writer):
    row = shard_writer.write('fixture',np.ones((6,64),dtype='complex64'),t0=1,chunks=(1,64))
    with pytest.raises(ValueError,match='shape/dtype'):
        local_rows(dict(row,shape=[7,64]),[0])
    (Path(row['path'])/'data/c/0/0').write_bytes(b'corrupt zstd')
    with pytest.raises(Exception):
        local_rows(row,[0])


def test_local_rows_respects_nonzero_fill_and_declines_unknown_codec(shard_writer):
    row = shard_writer.write('fixture',np.zeros((6,64),dtype='float32'),t0=1,chunks=(1,64))
    p=Path(row['path'])/'data/zarr.json';meta=json.loads(p.read_text())
    meta['fill_value']=17.0;p.write_text(json.dumps(meta))
    np.testing.assert_array_equal(local_rows(row,[2]),np.full((1,64),17.0,dtype='float32'))
    meta['codecs'].insert(0,{'name':'transpose','configuration':{'order':[1,0]}});p.write_text(json.dumps(meta))
    assert local_rows(row,[2]) is None
