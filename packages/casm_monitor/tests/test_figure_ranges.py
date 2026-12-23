"""Artist export contracts: no new estimators, no changes to the saved PNG."""
import base64
import io
import json

import numpy as np
import pytest
from PIL import Image

pytest.importorskip("casm_vis_analysis")

from casm_monitor.web.figure_ranges import figure_ranges
from casm_monitor.web.science import ScienceRequest, draw_views


def png(fig):
    out=io.BytesIO()
    fig.savefig(out,dpi=130,bbox_inches='tight',facecolor='#ffffff')
    return np.asarray(Image.open(out))


def test_inserted_gap_has_no_finite_real_or_imaginary_component():
    from casm_monitor.web.science import _gap_phase
    data, times = _gap_phase(np.ones((2, 1, 4), dtype='complex64'), [0., 1000.])
    assert len(times) > 2
    assert not np.isfinite(data[1:-1].real).any()
    assert not np.isfinite(data[1:-1].imag).any()


@pytest.mark.parametrize('kind', ['phase_waterfall','amplitude_waterfall','real_waterfall','imag_waterfall',
                                  'phase_spectrum','amplitude_spectrum','real_spectrum','imag_spectrum','autos'])
def test_artist_export_preserves_pixels_shapes_and_axis_geometry(kind):
    import matplotlib.pyplot as plt
    stamps=np.array([1792080000.,1792080137.438953472,1792081000.])
    freq=np.array([450.,440.,430.,420.])
    z=(np.arange(12).reshape(3,1,4)+1j).astype('complex64')
    z[1,0,2]=np.nan
    req=ScienceRequest(pairs=[(8,18)],t0=stamps[0],t1=stamps[-1],kind=kind,reference='raw')
    fig=draw_views(req,z,stamps,freq,['Saved baseline'])[0]
    before=png(fig)
    nav=figure_ranges(fig,time_origin=stamps[0],time_tz=req.time_tz)
    after=png(fig)
    assert np.array_equal(before,after)
    assert abs(nav['width']-after.shape[1])<=1 and abs(nav['height']-after.shape[0])<=1
    assert len(nav['panels'])==1
    panel=nav['panels'][0]
    left,top,width,height=panel['bounds']
    assert 0<left<left+width<1 and 0<top<top+height<1
    assert panel['tick_boxes']
    json.dumps(nav,allow_nan=False)
    if kind.endswith('waterfall'):
        assert panel['time']==dict(origin=stamps[0],scale=3600)
        mesh=panel['meshes'][0]
        assert np.all(np.diff(mesh['x'])>0) and np.all(np.diff(mesh['y'])<0)
        pixels=np.asarray(Image.open(io.BytesIO(base64.b64decode(mesh['src'].split(',')[1]))))
        assert pixels.shape==(len(mesh['y'])-1,len(mesh['x'])-1,4)
        # Gap cells survive as the original plot's missing-data colour.
        assert np.any(np.all(pixels[:,:,:3]==[29,35,43],axis=2))
    else:
        assert panel['lines'][0]['x']==freq.tolist()
        assert panel['time'] is None
        if kind=='phase_spectrum':
            assert panel['lines'][0]['marker'] and not panel['lines'][0]['connected']
    plt.close(fig)


def test_normalized_waterfall_exports_date_axes_log_bandpass_and_line_gaps():
    import matplotlib.pyplot as plt
    stamps=np.array([1792080000.,1792080137.438953472,1792081000.])
    z=np.full((3,1,4),1+2j,dtype='complex64')
    req=ScienceRequest(pairs=[(8,18)],t0=stamps[0],t1=stamps[-1],kind='amplitude_waterfall',
                       amplitude_normalization='channel_mean',reference='raw')
    fig=draw_views(req,z,stamps,np.array([450.,440.,430.,420.]),['Saved baseline'])[0]
    nav=figure_ranges(fig,time_origin=stamps[0],time_tz=req.time_tz)
    assert len(nav['panels'])==3
    assert nav['panels'][0]['time']==dict(origin=0,scale=86400)
    assert nav['panels'][1]['yscale']=='log'
    assert None in nav['panels'][2]['lines'][0]['y']
    json.dumps(nav,allow_nan=False)
    plt.close(fig)
