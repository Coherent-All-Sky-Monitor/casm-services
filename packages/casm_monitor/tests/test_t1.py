"""T1 page: stream liveness from the gulp ledger, candidates from cand_bins."""
import json
import time
from types import SimpleNamespace

import pytest

from casm_monitor import hella_log
from casm_monitor.collectors.search import DM_EDGES, WIDTH_EDGES, ensure_tables
from casm_monitor.store import Store
from casm_monitor.web import t1

NOW = 1_780_000_000.0
SPAN = 86400.0


def make_ledger(path, *, end=NOW, silent_stream=4, silent_for_s=1200.0, cap_stream=None,
                tick_unix=None):
    """Eight live streams at the 8.59 s cadence; one stopped ``silent_for_s`` ago."""
    ledger = hella_log.HellaLogLedger(path, path.parent / "absent.log")
    connection = ledger.connect()
    rows = []
    for stream in range(8):
        newest = end - (silent_for_s if stream == silent_stream else 5.0)
        for index in range(420):
            stamp = newest - index * hella_log.GULP_S
            cap = 1 if (cap_stream == stream and index == 0) else 0
            rows.append((stamp, stream, 5.6, 0.12, 0.52, 3.7, 1.03, 0.17, cap, None, 472))
    connection.executemany("INSERT INTO gulps (ts_unix, stream, wall_s, read_s, flag_s, dedisp_s, "
                           "smooth_s, peak_s, cap_hit, beams_processed, blanked) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    ledger._set_watermark(connection, {"offset": 1234, "inode": 7, "size": 1234,
                                       "last_tick_unix": end if tick_unix is None else tick_unix,
                                       "log_path": "/example/logs/bf_proc_hella.log"})
    connection.commit()
    ledger.close()
    return path


def add_cand_bins(store, entries):
    ensure_tables(store)
    for stamp, stream, n in entries:
        dm = [0, n] + [0] * (len(DM_EDGES) - 3)
        width = [n] + [0] * (len(WIDTH_EDGES) - 2)
        beam = [n] + [0] * 63
        store.execute("INSERT INTO cand_bins VALUES (?,?,?,?,?,?,?,?,?)",
                      (stamp, stream, n, "[]", json.dumps(dm), json.dumps(width),
                       json.dumps(beam), 15, 0))


@pytest.fixture
def payload(tmp_path):
    store = Store(tmp_path / "monitor.sqlite")
    ledger_db = make_ledger(tmp_path / "hella_gulps.sqlite", cap_stream=2)
    add_cand_bins(store, [(NOW - 100.0, 0, 120), (NOW - 108.6, 0, 80)])
    data = t1.build_t1(store, t0=str(NOW - SPAN), t1=str(NOW), ledger_db=ledger_db)
    store.close()
    return data


def test_stream_liveness_and_empty_gulps(payload):
    streams = payload["streams"]
    assert [row["stream"] for row in streams] == list(range(8))
    assert [row["node"] for row in streams] == ["local"] * 4 + ["remote"] * 4
    assert [row["status"] for row in streams] == ["ok"] * 4 + ["silent"] + ["ok"] * 3
    assert streams[4]["last_gulp_age_s"] == pytest.approx(1200.0)
    assert streams[0]["gulps_last_hour"] == 419
    assert streams[0]["expected_gulps_per_hour"] == pytest.approx(3600 / 8.59)
    assert streams[0]["median_wall_s_last_hour"] == pytest.approx(5.6)
    # Two of stream 0's gulps emitted candidates, the rest were empty.
    assert streams[0]["empty_fraction_last_hour"] == pytest.approx((419 - 2) / 419)
    assert streams[1]["empty_fraction_last_hour"] == 1.0
    assert streams[2]["cap_hits_last_hour"] == 1
    assert sum(row["cap_hits_last_hour"] for row in streams) == 1


@pytest.mark.parametrize('large_counts', [False, True])
def test_hover_geometry_matches_final_png_and_preserves_pixels(payload, monkeypatch, large_counts):
    import io
    import numpy as np
    from PIL import Image
    from matplotlib.figure import Figure

    if large_counts:
        payload['width_counts'] = [n * 10000 for n in payload['width_counts']]
        payload['dm_counts'] = [n * 10000 for n in payload['dm_counts']]
    expected = t1.render_t1(payload)
    positions = []
    save = Figure.savefig

    def capture(fig, *args, **kwargs):
        result = save(fig, *args, **kwargs)
        positions.extend(ax.get_position().bounds for ax in fig.axes)
        return result

    monkeypatch.setattr(Figure, 'savefig', capture)
    hover = {}
    png = t1.render_t1(payload, hover=hover)
    assert np.array_equal(np.asarray(Image.open(io.BytesIO(png))),
                          np.asarray(Image.open(io.BytesIO(expected))))
    assert hover['version'] == 1
    assert [p['kind'] for p in hover['panels']] == ['stream', 'beam', 'dm_time', 'width', 'dm_hist']
    for panel, axis in zip(hover['panels'], [0, 2, 4, 6, 7]):
        x, y, w, h = positions[axis]
        assert panel['bounds'] == pytest.approx([x, 1-y-h, w, h])
        assert 0 <= x < x+w <= 1 and 0 <= y < y+h <= 1
        l, t, fw, fh = panel['frame']
        assert 0 <= l < l+fw <= 1 and 0 <= t < t+fh <= 1
        assert l < x and l+fw > x+w
        assert t < 1-y-h and t+fh > 1-y
        for tx, ty, tw, th in panel['tick_boxes']:
            assert l <= tx and tx+tw <= l+fw
            assert t <= ty and ty+th <= t+fh
    assert hover['panels'][0]['xlim'] == payload['time_edges_unix'][::t1.TIME_BINS]
    assert hover['panels'][2]['yscale'] == 'log'
    assert hover['panels'][2]['ylim'] == [10, 1000]
    assert hover['panels'][4]['xscale'] == 'log'
    assert hover['panels'][3]['xlim'] == [-.5, 6.5]
    assert all(p['tick_boxes'] for p in hover['panels'])
    assert len(hover['count_palette']) == 256
    assert hover['count_palette'][0] == [222, 211, 238]
    assert hover['count_palette'][-1] == [57, 19, 95]
    assert hover['count_max'] >= 2
    # Histogram crops must not contain the purple waterfall above them,
    # including when scientific-notation offset labels are present.
    pixels = np.asarray(Image.open(io.BytesIO(png)).convert('RGB')).astype(int)
    height, width = pixels.shape[:2]
    dm_bottom = sum(hover['panels'][2]['bounds'][1::2])
    for panel in hover['panels'][3:]:
        l, top, w, h = panel['frame']
        assert top > dm_bottom
        crop = pixels[int(top*height):int((top+h)*height), int(l*width):int((l+w)*width)]
        purple = (crop[..., 0] > crop[..., 1]+10) & (crop[..., 2] > crop[..., 0]+10)
        assert not purple.any()


def test_unavailable_evidence_has_no_hover_cells():
    hover = {}
    data = {'t0': '2026-10-14T00:00:00Z', 't1': '2026-10-15T00:00:00Z'}
    assert t1.render_t1(data, hover=hover).startswith(b'\x89PNG')
    assert hover == {'version': 1, 'panels': []}


def test_api_pins_hover_to_immutable_image(payload, tmp_path, monkeypatch):
    import hashlib
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.config import Settings

    monkeypatch.setattr(t1, 'build_t1', lambda *a, **kw: dict(payload))
    app = FastAPI()
    app.include_router(t1.build_router(None, Settings(observation_cache_root=tmp_path)))
    with TestClient(app) as client:
        compact = client.get('/api/t1?compact=true').json()
        assert 'plot_hover' not in compact
        data = client.get('/api/t1').json()
        assert data['plot_hover']['plot_url'] == data['plot_url']
        image = client.get(data['plot_url'])
        assert hashlib.sha256(image.content).hexdigest() in data['plot_url']
        assert len(data['plot_hover']['panels']) == 5
        assert client.get('/api/t1').json()['plot_hover'] == data['plot_hover']


def test_age_is_measured_from_the_last_log_read(tmp_path):
    store = Store(tmp_path / "monitor.sqlite")
    ensure_tables(store)
    # The ledger was read 300 s ago; a stream whose newest gulp was 5 s before
    # that read is healthy, not 305 s "late".
    ledger_db = make_ledger(tmp_path / "hella_gulps.sqlite", tick_unix=NOW - 300.0)
    data = t1.build_t1(store, t0=str(NOW - SPAN), t1=str(NOW), ledger_db=ledger_db)
    streams = data["streams"]
    assert streams[0]["last_gulp_age_s"] == 0.0 and streams[0]["status"] == "ok"
    assert streams[4]["last_gulp_age_s"] == pytest.approx(900.0)
    assert streams[4]["status"] == "silent"
    assert data["ledger"]["last_tick_unix"] == NOW - 300.0
    assert data["ledger"]["read_age_s"] > 0
    store.close()


def test_ledger_block_and_activity_states(payload):
    ledger = payload["ledger"]
    assert ledger["status"] == "ok" and ledger["rows_in_window"] == 8 * 420
    assert ledger["watermark_offset"] == 1234 and ledger["last_tick_unix"] == NOW
    assert ledger["log_path"].endswith("bf_proc_hella.log")
    gulps = payload["activity"]["gulps"]
    cands = payload["activity"]["cands"]
    emitting = payload["activity"]["gulps_with_cands"]
    caps = payload["activity"]["cap_hits"]
    assert len(gulps) == t1.TIME_BINS and len(gulps[0]) == 8
    assert payload["time_bin_seconds"] == pytest.approx(180.0)
    assert sum(sum(bin_) for bin_ in gulps) == 8 * 420
    assert sum(sum(bin_) for bin_ in cands) == 200 and payload["n_candidates"] == 200
    assert sum(sum(bin_) for bin_ in caps) == 1
    # The last bin holds both candidate gulps on stream 0.
    last = t1.TIME_BINS - 1
    assert cands[last][0] == 200 and gulps[last][0] > 0
    assert emitting[last][0] == 2 and sum(sum(bin_) for bin_ in emitting) == 2
    assert emitting[last][0] < gulps[last][0]
    assert payload["quiet_bins"][last] is False
    # Bins where streams ran but emitted nothing are quiet, not missing.
    quiet = [i for i, flag in enumerate(payload["quiet_bins"]) if flag]
    assert quiet and last not in quiet
    assert all(sum(gulps[i]) > 0 for i in quiet)


def test_histograms_and_removed_fields(payload):
    assert payload["status"] == "ok" and payload["n_bin_rows"] == 2
    assert sum(payload["width_counts"]) == 200
    assert payload["dm_counts"][1] == 200 and payload["dm_counts"][0] == 0
    assert len(payload["dm_time_counts"][0]) == len(DM_EDGES) - 1
    assert len(payload["beam_time_counts"][0]) == 512
    assert payload["refresh_s"] == 300
    for gone in ("log", "per_job_counts", "per_job_peak_per_gulp", "observed_instance_gulps",
                 "cap_fraction", "skipped_beams", "raw_peak_cap", "display_dm_max",
                 "display_note", "coverage_note", "note"):
        assert gone not in payload


def test_activity_only_keeps_exact_counts_without_reading_distributions(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.config import Settings
    store = Store(tmp_path / 'monitor.sqlite')
    ledger = make_ledger(tmp_path / 'hella_gulps.sqlite', cap_stream=2)
    add_cand_bins(store, [(NOW-100, 0, 120), (NOW-101, 1, 80), (NOW-4000, 2, 15)])
    full = t1.build_t1(store, t0=str(NOW-SPAN), t1=str(NOW), ledger_db=ledger)
    def forbidden(*args, **kwargs):
        raise AssertionError('Activity plots must not decode candidate distributions')
    monkeypatch.setattr(t1, '_histogram_batch', forbidden)
    short = t1.build_t1(store, t0=str(NOW-SPAN), t1=str(NOW), ledger_db=ledger, activity_only=True)
    for key in ('activity', 'quiet_bins', 'n_candidates', 'n_bin_rows', 'time_edges_unix', 'streams'):
        assert short[key] == full[key]
    assert short['activity_only']
    assert not {'beam_time_counts', 'dm_time_counts', 'dm_counts', 'width_counts'} & short.keys()
    # The compact panel still plots all stream counts and cap strips.
    assert t1.render_t1(short, compact=True).startswith(b'\x89PNG')
    app = FastAPI()
    app.include_router(t1.build_router(store, Settings(observation_cache_root=tmp_path)))
    with TestClient(app) as client:
        url = f'/api/t1?activity_only=true&t0={NOW-SPAN}&t1={NOW}'
        assert client.get(url).status_code == 400
        response = client.get(url+'&compact=true')
        assert response.status_code == 200
        assert response.json()['activity'] == full['activity']
        assert response.json()['activity_plot_url']
    store.close()


def test_low_dm_bin_is_hidden_without_changing_evidence(payload, monkeypatch):
    from copy import deepcopy
    from matplotlib.figure import Figure
    data=deepcopy(payload)
    data['dm_time_counts'][-1][0]=9999
    data['dm_counts'][0]=9999
    before=deepcopy(data)
    figures=[]
    save=Figure.savefig
    def inspect(fig,*args,**kwargs):
        figures.append(fig)
        return save(fig,*args,**kwargs)
    monkeypatch.setattr(Figure,'savefig',inspect)
    t1.render_t1(data)
    axes=figures[-1].axes
    mesh=axes[4].collections[1]
    assert mesh.get_array().compressed().sum()==200
    assert mesh.norm.vmax==200
    hist=axes[7].patches[0].get_data()
    assert hist.values[0]==200 and hist.values.sum()==200
    assert list(hist.edges)==DM_EDGES[1:]
    assert data['dm_counts'][0]==data['dm_time_counts'][-1][0]==9999
    assert data==before


def test_render_full_payload(payload, monkeypatch):
    from matplotlib.figure import Figure

    captured = []
    save = Figure.savefig

    def inspect(fig, *args, **kwargs):
        captured.append(fig)
        return save(fig, *args, **kwargs)

    monkeypatch.setattr(Figure, "savefig", inspect)
    for zone in ("America/Los_Angeles", "UTC"):
        assert t1.render_t1({**payload, "time_tz": zone}).startswith(b"\x89PNG")
        axes = captured[-1].axes
        # activity, activity cbar, beam, beam cbar, DM, DM cbar, width, DM hist
        assert axes[0].get_xlabel() == ("Time (UTC)" if zone == "UTC" else "Time (OVRO local · PDT/PST)")
        assert axes[0].get_ylabel() == "Stream ID"
        assert axes[2].get_ylabel() == "Beam index"
        assert axes[4].get_yscale() == axes[7].get_xscale() == "log"
        assert axes[6].get_yscale() == axes[7].get_yscale() == "linear"
        assert axes[4].get_ylim() == axes[7].get_xlim() == (10, 1000)
        assert axes[6].get_xlim() == (-.5, 6.5)
        assert "1 gulp ≈ 8.59 s" in axes[0].get_title()
        assert axes[1].get_ylabel() == "candidates per stream\nper 3 min (log scale)"
        assert axes[5].get_ylabel() == "candidates per DM bin\nper 3 min (log scale)"
        assert axes[0].collections[1].get_array().compressed().sum() == 200
        assert axes[4].collections[1].get_array().compressed().sum() == 200
        from matplotlib.colors import to_rgba

        for index in (0, 2, 4):
            assert axes[index].get_facecolor() == to_rgba(t1.MISSING_COLOR)
            assert axes[index].collections[0].cmap(0) == to_rgba(t1.EMPTY_COLOR)
            assert axes[index].collections[1].norm is axes[0].collections[1].norm
            assert axes[index].collections[1].cmap is axes[0].collections[1].cmap
            assert axes[index].collections[1].norm.vmax == 200
            assert list(axes[index + 1].get_yticks()) == [1, 10, 100, 200]
        assert all("healthy" not in text.get_text() for text in axes[0].get_legend().get_texts())

    assert t1.render_t1({**payload, "time_bin_seconds": 7.5}).startswith(b"\x89PNG")
    axes = captured[-1].axes
    assert axes[1].get_ylabel() == "candidates per stream\nper 7.5 s (log scale)"
    assert axes[3].get_ylabel() == "candidates per beam\nper 7.5 s (log scale)"
    assert axes[5].get_ylabel() == "candidates per DM bin\nper 7.5 s (log scale)"

    from copy import deepcopy

    near_decade = deepcopy(payload)
    near_decade["activity"]["cands"][-1][0] = 10001
    assert t1.render_t1(near_decade).startswith(b"\x89PNG")
    figure = captured[-1]
    for index in (1, 3, 5):
        axis = figure.axes[index]
        assert list(axis.get_yticks()) == [1, 10, 100, 1000, 10001]
        assert axis.get_yticklabels()[-1].get_text() == "10,001"
        boxes = [label.get_window_extent(figure.canvas.get_renderer())
                 for label in axis.get_yticklabels()]
        assert all(lower.y1 + 4 < upper.y0 for lower, upper in zip(boxes, boxes[1:]))


def test_white_figure_axes_counts_and_style_isolation(payload, monkeypatch):
    import io
    from copy import deepcopy
    from PIL import Image
    from matplotlib import rc_context, rcParams
    from matplotlib.colors import to_rgba
    from matplotlib.figure import Figure

    before = deepcopy(payload)
    captured = []
    save = Figure.savefig
    def inspect(fig,*args,**kwargs):
        captured.append(fig)
        return save(fig,*args,**kwargs)
    monkeypatch.setattr(Figure,'savefig',inspect)
    with rc_context({'text.color':'white','axes.labelcolor':'white','font.size':18}):
        content=t1.render_t1(payload)
        assert rcParams['text.color']=='white' and rcParams['font.size']==18
    assert payload==before
    fig=captured[-1]
    assert fig.get_facecolor()==to_rgba('white')
    assert fig._suptitle.get_text().startswith('Search (T1) · Hella')
    assert Image.open(io.BytesIO(content)).convert('RGB').getpixel((0,0))==(255,255,255)
    axes=fig.axes
    assert axes[6].get_facecolor()==axes[7].get_facecolor()==to_rgba('white')
    # Ordered counts get darker on white; caps and missing/zero retain their colours.
    import numpy as np
    cmap=axes[0].collections[1].cmap
    assert cmap(0.)==to_rgba('#ded3ee')
    assert cmap(1.)==to_rgba('#39135f')
    rgb=cmap(np.linspace(0,1,256))[:,:3]
    linear=np.where(rgb<=.04045,rgb/12.92,((rgb+.055)/1.055)**2.4)
    assert np.all(np.diff(linear @ [0.2126,0.7152,0.0722])<0)
    assert all(p.get_facecolor()==to_rgba('#456a9a') for ax in axes[6:8] for p in ax.patches)
    assert axes[0].collections[2].cmap(0.)==to_rgba('#c53030')
    assert list(axes[2].get_yticks())==list(range(0,513,64))
    assert list(axes[4].get_yticks())==[10,30,100,300,1000]
    assert list(axes[6].get_xticks())==list(range(7))
    assert len(axes[6].patches)==7
    assert list(axes[7].get_xticks())==[10,30,100,300,1000]
    assert axes[6].get_ylabel()=='Candidates'
    assert axes[7].get_ylabel()=='Candidates'
    assert axes[6].get_xlabel()=='Hella width index'
    assert axes[7].get_xlabel()=='DM (pc cm⁻³)'
    for index in (0,2,4):
        assert axes[index].collections[1].get_array().compressed().sum()==200
        assert axes[index].get_xlim()==axes[0].get_xlim()
    assert sum(p.get_height() for p in axes[6].patches)==200
    assert axes[7].patches[0].get_data().values.sum()==200
    assert sum(mesh.get_array().compressed().sum() for mesh in axes[0].collections[2:])==1
    # savefig temporarily uses 150 dpi; redraw at the restored figure dpi
    # before comparing artist bounds with the current canvas dimensions.
    fig.canvas.draw()
    renderer=fig.canvas.get_renderer()
    for ax in axes:
        for labels,direction in ((ax.get_xticklabels(),'x'),(ax.get_yticklabels(),'y')):
            boxes=[label.get_window_extent(renderer) for label in labels if label.get_visible() and label.get_text()]
            boxes.sort(key=lambda b:getattr(b,direction+'0'))
            assert all(getattr(a,direction+'1')+2<getattr(b,direction+'0') for a,b in zip(boxes,boxes[1:]))
    for ax in axes:
        if not ax.axison:
            continue
        for label in [ax.title,ax.xaxis.label,ax.yaxis.label]:
            if label.get_text():
                box=label.get_window_extent(renderer)
                assert box.x0>=0 and box.y0>=0 and box.x1<=fig.bbox.width and box.y1<=fig.bbox.height


def test_spare_width_bins_remain_in_evidence_only(payload, monkeypatch):
    from copy import deepcopy
    from matplotlib.figure import Figure

    data = deepcopy(payload)
    data["width_counts"][7:] = [9999, 8888]
    before = deepcopy(data)
    figures = []
    save = Figure.savefig

    def inspect(fig, *args, **kwargs):
        figures.append(fig)
        return save(fig, *args, **kwargs)

    monkeypatch.setattr(Figure, "savefig", inspect)
    t1.render_t1(data)
    axis = figures[-1].axes[6]
    assert [p.get_height() for p in axis.patches] == data["width_counts"][:7]
    assert axis.get_ylim()[1] < 9999
    assert data == before


def test_empty_ledger_and_empty_cand_bins(tmp_path):
    store = Store(tmp_path / "monitor.sqlite")
    ensure_tables(store)
    empty = t1.build_t1(store, t0=str(NOW - SPAN), t1=str(NOW),
                        ledger_db=tmp_path / "absent.sqlite")
    assert empty["status"] == "empty" and empty["ledger"]["status"] == "missing_log"
    assert all(row["status"] == "unknown" for row in empty["streams"])
    assert not any(empty["quiet_bins"])
    assert t1.render_t1(empty).startswith(b"\x89PNG")

    ledger_db = make_ledger(tmp_path / "hella_gulps.sqlite")
    quiet = t1.build_t1(store, t0=str(NOW - SPAN), t1=str(NOW), ledger_db=ledger_db)
    assert quiet["status"] == "empty" and quiet["n_candidates"] == 0
    assert any(quiet["quiet_bins"])
    assert t1.render_t1(quiet).startswith(b"\x89PNG")
    store.close()


def test_compact_activity_uses_the_full_plot_count_scale(payload, monkeypatch):
    import io
    from PIL import Image
    from matplotlib.figure import Figure
    captured=[]
    save=Figure.savefig
    def inspect(fig,*args,**kwargs):
        captured.append(fig)
        return save(fig,*args,**kwargs)
    monkeypatch.setattr(Figure,'savefig',inspect)
    t1.render_t1(payload)
    full=captured[-1]
    png=t1.render_t1(payload,compact=True)
    compact=captured[-1]
    assert len(compact.axes)==2
    assert Image.open(io.BytesIO(png)).size==(1350,570)
    a,b=full.axes[0],compact.axes[0]
    assert (a.collections[1].get_array()==b.collections[1].get_array()).all()
    assert a.collections[1].norm.vmin==b.collections[1].norm.vmin
    assert a.collections[1].norm.vmax==b.collections[1].norm.vmax
    assert a.collections[1].cmap(.5)==b.collections[1].cmap(.5)
    assert a.get_ylabel()==b.get_ylabel()=='Stream ID'
    assert sum(mesh.get_array().compressed().sum() for mesh in b.collections[2:])==1


def test_live_status_does_not_render_or_read_candidate_arrays(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.config import Settings
    def forbidden(*args, **kwargs):
        raise AssertionError('Live status must not build or render the history plots')
    monkeypatch.setattr(t1,'build_t1',forbidden)
    monkeypatch.setattr(t1,'render_t1',forbidden)
    app=FastAPI()
    app.include_router(t1.build_router(None,Settings(observation_cache_root=tmp_path)))
    with TestClient(app) as client:
        payload=client.get('/api/t1/status').json()
    assert len(payload['streams'])==8
    assert all(s['status']=='unknown' for s in payload['streams'])
    assert payload['ledger']['last_tick_unix'] is None
    assert all('empty_fraction_last_hour' not in s for s in payload['streams'])


def test_missing_cand_bins_table_still_reports_streams(tmp_path):
    store = Store(tmp_path / "monitor.sqlite")
    ledger_db = make_ledger(tmp_path / "hella_gulps.sqlite")
    data = t1.build_t1(store, t0=str(NOW - SPAN), t1=str(NOW), ledger_db=ledger_db)
    assert data["status"] == "unavailable" and "n_candidates" not in data
    assert [row["status"] for row in data["streams"]][4] == "silent"
    assert t1.render_t1(data).startswith(b"\x89PNG")
    store.close()


def test_row_budget_rejects_partial_counts(tmp_path, monkeypatch):
    store = Store(tmp_path / "monitor.sqlite")
    add_cand_bins(store, [(NOW - 100.0, 0, 120), (NOW - 108.6, 0, 80)])
    monkeypatch.setattr(t1, "MAX_ROWS", 1)
    with pytest.raises(t1.HTTPException) as caught:
        t1.build_t1(store, t0=str(NOW - SPAN), t1=str(NOW), ledger_db=tmp_path / "absent.sqlite")
    assert caught.value.status_code == 422
    assert 'No partial counts' in caught.value.detail
    store.close()


def test_batched_counts_match_scalar_reduction_across_full_week(tmp_path, monkeypatch):
    import numpy as np
    store = Store(tmp_path / 'monitor.sqlite')
    ensure_tables(store)
    start = NOW - 7 * SPAN
    monkeypatch.setattr(t1, 'BATCH_ROWS', 17)
    expected_beams = np.zeros((t1.TIME_BINS, 512), dtype=np.int64)
    expected_dm = np.zeros((t1.TIME_BINS, len(DM_EDGES)-1), dtype=np.int64)
    expected_width = np.zeros(len(WIDTH_EDGES)-1, dtype=np.int64)
    expected_counts = np.zeros((t1.TIME_BINS, 8), dtype=np.int64)
    expected_rows = expected_counts.copy()
    entries = []
    # Every local day, repeated output-bin indices, both window endpoints,
    # all streams and all beam/histogram columns. Include an integer that
    # cannot be represented exactly in float64.
    for i in range(1201):
        stamp = start + (NOW-start)*i/1200
        stream = i % 8
        n = 2**53+1 if i == 100 else i+1
        d = [0]*(len(DM_EDGES)-1);d[i % len(d)] = n
        w = [0]*(len(WIDTH_EDGES)-1);w[i % len(w)] = n
        b = [0]*64;b[i % 64] = n
        entries.append((stamp, stream, n, '[]', json.dumps(d), json.dumps(w), json.dumps(b), 15, 0))
        index = min(t1.TIME_BINS-1, int((stamp-start)/(NOW-start)*t1.TIME_BINS))
        expected_beams[index,stream*64:(stream+1)*64] += b
        expected_dm[index] += d
        expected_width += w
        expected_counts[index,stream] += n
        expected_rows[index,stream] += 1
    store.executemany('INSERT INTO cand_bins VALUES (?,?,?,?,?,?,?,?,?)', entries)
    data = t1.build_t1(store, t0=str(start), t1=str(NOW))
    assert data['status'] == 'ok' and not data.get('truncated')
    assert data['n_bin_rows'] == len(entries)
    assert data['n_candidates'] == sum(e[2] for e in entries)
    for got, expected in ((data['beam_time_counts'],expected_beams),
                          (data['dm_time_counts'],expected_dm),
                          (data['width_counts'],expected_width),
                          (data['dm_counts'],expected_dm.sum(axis=0)),
                          (data['activity']['cands'],expected_counts),
                          (data['activity']['gulps_with_cands'],expected_rows)):
        np.testing.assert_array_equal(got, expected)
    store.close()


def test_read_timeout_is_not_cached_as_missing_history(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.config import Settings
    store = Store(tmp_path / 'monitor.sqlite')
    add_cand_bins(store, [(NOW-100,0,120), (NOW-6*SPAN,7,80)])
    app = FastAPI()
    app.include_router(t1.build_router(store,Settings()))
    params = dict(t0=str(NOW-7*SPAN),t1=str(NOW))
    with TestClient(app) as client:
        monkeypatch.setattr(t1,'QUERY_BUDGET_S',-1)
        failed = client.get('/api/t1',params=params)
        assert failed.status_code == 503
        assert failed.headers['Retry-After'] == '30'
        assert 'No partial counts' in failed.json()['detail']
        monkeypatch.setattr(t1,'QUERY_BUDGET_S',8)
        recovered = client.get('/api/t1',params=params)
        assert recovered.status_code == 200
        assert recovered.json()['status'] == 'ok'
        assert recovered.json()['n_candidates'] == 200
        assert recovered.json()['n_bin_rows'] == 2
    store.close()


def test_batched_histograms_reject_ragged_rows(tmp_path):
    store = Store(tmp_path / 'monitor.sqlite')
    add_cand_bins(store, [(NOW-100,0,120),(NOW-200,1,80)])
    store.execute("UPDATE cand_bins SET beam_counts='[1,2]' WHERE job=1")
    data = t1.build_t1(store,t0=str(NOW-SPAN),t1=str(NOW))
    assert data['status'] == 'unavailable'
    assert 'n_candidates' not in data
    store.close()


def test_ledger_bins_match_scalar_reduction(tmp_path):
    import random
    import numpy as np
    store = Store(tmp_path / 'monitor.sqlite')
    ensure_tables(store)
    ledger = hella_log.HellaLogLedger(tmp_path / 'hella_gulps.sqlite', tmp_path / 'absent.log')
    connection = ledger.connect()
    start, end = NOW - SPAN, NOW
    rng = random.Random(4)
    # Both endpoints, a bin edge, out-of-range streams and repeated cap hits.
    stamps = [start, end, start + SPAN / t1.TIME_BINS, end - 1e-6] + [rng.uniform(start, end) for _ in range(3000)]
    rows = [(stamp, rng.choice([-1, 0, 3, 7, 8]) if n % 7 == 0 else n % 8, 5.6, None, None, None, None, None,
             rng.choice([0, 0, 1, 2]), None, 0) for n, stamp in enumerate(stamps)]
    connection.executemany("INSERT INTO gulps (ts_unix, stream, wall_s, read_s, flag_s, dedisp_s, smooth_s, "
                           "peak_s, cap_hit, beams_processed, blanked) VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    connection.commit()
    ledger.close()
    gulps = np.zeros((t1.TIME_BINS, 8), dtype=np.int64)
    caps = gulps.copy()
    for stamp, stream, _wall, cap in hella_log.read_gulps(tmp_path / 'hella_gulps.sqlite', start, end):
        if 0 <= stream < 8:
            gulps[t1._bin_index(stamp, start, end), stream] += 1
            caps[t1._bin_index(stamp, start, end), stream] += int(cap or 0)
    data = t1.build_t1(store, t0=str(start), t1=str(end), ledger_db=tmp_path / 'hella_gulps.sqlite')
    np.testing.assert_array_equal(data['activity']['gulps'], gulps)
    np.testing.assert_array_equal(data['activity']['cap_hits'], caps)
    assert gulps.sum() > 2000 and caps.sum() > 500
    store.close()


def test_api_reply_is_encoded_once_and_matches_jsonresponse(payload, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from casm_monitor.config import Settings

    builds, renders, encodes = [], [], []
    monkeypatch.setattr(t1, 'build_t1', lambda *a, **kw: builds.append(1) or json.loads(json.dumps(payload)))
    render = t1.render_t1
    monkeypatch.setattr(t1, 'render_t1', lambda *a, **kw: renders.append(1) or render(*a, **kw))
    encoder = t1.jsonable_encoder
    monkeypatch.setattr(t1, 'jsonable_encoder', lambda value: encodes.append(1) or encoder(value))
    app = FastAPI()
    app.include_router(t1.build_router(None, Settings(observation_cache_root=tmp_path)))
    with TestClient(app) as client:
        first = client.get('/api/t1', headers={'accept-encoding': 'gzip'})
        assert first.headers['content-encoding'] == 'gzip' and first.headers['content-type'] == 'application/json'
        raw = client.get('/api/t1', headers={'accept-encoding': 'identity'})
        assert 'content-encoding' not in raw.headers
        data = raw.json()
        assert raw.content == JSONResponse(data).body
        assert first.content == raw.content  # the client decodes gzip
        assert (len(builds), len(renders), len(encodes)) == (1, 1, 1)
        # A compact plot adds a key to the cached result; the full reply shows it, as before.
        compact = client.get('/api/t1?compact=true').json()
        assert compact['activity_plot_url'] and compact['plot_url'] == data['plot_url']
        again = client.get('/api/t1')
        assert again.json() == dict(data, activity_plot_url=compact['activity_plot_url'])
        assert again.content == JSONResponse(again.json()).body
        # Both plots exist now, so compact and full replies share one text.
        assert again.content == client.get('/api/t1?compact=true').content
        assert (len(builds), len(renders), len(encodes)) == (1, 2, 2)
        # An expired result is rebuilt and its replies encoded again. Only t1
        # sees the advanced clock; the event loop keeps the real one.
        clock = time.monotonic() + t1.CACHE_TTL_S + 1
        monkeypatch.setattr(t1, 'time', SimpleNamespace(time=time.time, monotonic=lambda: clock))
        rebuilt = client.get('/api/t1')
        assert rebuilt.content == JSONResponse(rebuilt.json()).body
        assert (len(builds), len(renders), len(encodes)) == (2, 3, 3)
    # The new render has the same PNG. Its hover geometry can differ in the
    # last bits when another worker thread renders it (Matplotlib text
    # extents), so it is compared with a tolerance far below one pixel.
    fresh = rebuilt.json()
    assert fresh['plot_url'] == data['plot_url'] == fresh['plot_hover']['plot_url']
    assert {k: v for k, v in fresh.items() if k != 'plot_hover'} == {k: v for k, v in data.items() if k != 'plot_hover'}
    assert_close(fresh['plot_hover'], data['plot_hover'])


def assert_close(got, expected, path='hover'):
    import math
    if isinstance(expected, dict):
        assert list(got) == list(expected), path
        for key in expected:
            assert_close(got[key], expected[key], f'{path}.{key}')
    elif isinstance(expected, list):
        assert len(got) == len(expected), path
        for n, (a, b) in enumerate(zip(got, expected)):
            assert_close(a, b, f'{path}[{n}]')
    elif isinstance(expected, float):
        assert math.isclose(got, expected, rel_tol=0, abs_tol=1e-12), (path, got, expected)
    else:
        assert got == expected, path


def test_plotted_reply_does_not_wait_for_another_render(payload, tmp_path, monkeypatch):
    import threading
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.config import Settings

    monkeypatch.setattr(t1, 'build_t1', lambda *a, **kw: json.loads(json.dumps(payload)))
    render = t1.render_t1
    started, release = threading.Event(), threading.Event()

    def slow(data, compact=False, hover=None):
        if data['t0'] != payload['t0']:
            started.set()
            assert release.wait(30)
        return render(data, compact=compact, hover=hover)
    monkeypatch.setattr(t1, 'render_t1', slow)
    app = FastAPI()
    app.include_router(t1.build_router(None, Settings(observation_cache_root=tmp_path)))
    with TestClient(app) as client:
        assert client.get('/api/t1').status_code == 200
        other = dict(payload, t0='2026-01-01T00:00:00Z')
        monkeypatch.setattr(t1, 'build_t1', lambda *a, **kw: json.loads(json.dumps(other)))
        blocked = threading.Thread(target=client.get, args=('/api/t1?t0=1',))
        blocked.start()
        assert started.wait(30)
        try:
            # The first view is already plotted: served while the other view renders.
            assert client.get('/api/t1').status_code == 200
        finally:
            release.set()
            blocked.join(30)


def test_oversized_reply_is_not_kept(payload, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.config import Settings

    monkeypatch.setattr(t1, 'build_t1', lambda *a, **kw: json.loads(json.dumps(payload)))
    monkeypatch.setattr(t1, 'REPLY_CACHE_MAX_BYTES', 100)
    encodes = []
    encoder = t1.jsonable_encoder
    monkeypatch.setattr(t1, 'jsonable_encoder', lambda value: encodes.append(1) or encoder(value))
    app = FastAPI()
    app.include_router(t1.build_router(None, Settings(observation_cache_root=tmp_path)))
    with TestClient(app) as client:
        replies = [client.get('/api/t1').content for _ in range(3)]
    assert replies[0] == replies[1] == replies[2] and len(encodes) == 3


def test_simultaneous_first_requests_encode_once(payload, tmp_path, monkeypatch):
    import threading
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.config import Settings

    monkeypatch.setattr(t1, 'build_t1', lambda *a, **kw: json.loads(json.dumps(payload)))
    encoder = t1.jsonable_encoder
    entered, second = threading.Event(), threading.Event()
    encodes = []

    def slow(value):
        encodes.append(1)
        if len(encodes) == 1:
            entered.set()
            second.wait(1.5)  # a second encode arrives here unless the first excludes it
        else:
            second.set()
        return encoder(value)
    monkeypatch.setattr(t1, 'jsonable_encoder', slow)
    app = FastAPI()
    app.include_router(t1.build_router(None, Settings(observation_cache_root=tmp_path)))
    with TestClient(app) as client:
        replies = []
        first = threading.Thread(target=lambda: replies.append(client.get('/api/t1').content))
        first.start()
        assert entered.wait(30)
        # The plot exists now; this request reaches the encode step at once.
        replies.append(client.get('/api/t1').content)
        first.join(30)
    assert len(encodes) == 1 and replies[0] == replies[1]
