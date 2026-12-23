import gzip
import json
from types import SimpleNamespace

import numpy as np

from casm_monitor.web.movie_transport import movie_response,pack


def test_shuffle_is_byte_exact_for_special_float_patterns_and_compression():
    words=np.array([0x7fc01234,0x80000000,0,0x7f800000,0xff800000,0x80000001,0x40812345]*1000,dtype='<u4')
    raw=pack({'version':1},words.view('<f4'),True)
    n=int.from_bytes(raw[:4],'little');meta=json.loads(raw[4:4+n]);assert meta['byte_shuffle']==4
    reconstructed=np.frombuffer(raw[4+n:],dtype='u1').reshape(4,-1).T.copy().tobytes()
    assert reconstructed==words.tobytes()
    response=movie_response(raw,SimpleNamespace(headers={'accept-encoding':'gzip'}))
    assert gzip.decompress(response.body)==raw
    for encoding in ('identity','gzip;q=0'):
        response=movie_response(raw,SimpleNamespace(headers={'accept-encoding':encoding}))
        assert response.body==raw and 'content-encoding' not in response.headers
