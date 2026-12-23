"""Synthetic checks: reduction, detection, beam-pattern gate, live parts end to end, offline filterbank."""
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("casm_io")

from solar_bot import detect, gate, reduce
from solar_bot.config import Settings

TSAMP = 1.048576e-3
NCHAN, FOFF, FCH1 = 384, -0.24, 484.375        # 92 MHz in 384 channels keeps drift rates physical
NINNER, NDUMP = 512, 32                        # one part = 16384 samples = 17.2 s
TAG = "2026-10-28-16:00:00"
T0 = 1793203200.0                              # 2026-10-28 16:00:00 UTC
FREQS = FCH1 + FOFF * np.arange(NCHAN)


def burst(nt, t_c, drift=-400.0, width_s=0.06, amp=0.6):
    """Type III-like burst: arrives at FCH1 at t_c and drifts down at `drift` MHz/s. [nt, nchan]."""
    t = np.arange(nt)[:, None] * TSAMP
    tc = t_c + (FREQS[None, :] - FCH1) / drift
    return amp * np.exp(-0.5 * ((t - tc) / width_s) ** 2)


def noise(rng, *shape):
    return (1.0 + 0.2 * rng.standard_normal(shape)).astype(np.float32)


def settings(tmp_path, **kw):
    # This grid's 7.7 MHz sub-bands leave too few on each side of the 418-452 MHz exclusion for an
    # event (the real grid has 0.98 MHz); the exclusion has its own tests on finer sub-bands.
    kw = {"exclude_bands_mhz": (), **kw}
    return Settings(out_root=tmp_path / "out", roots={"CB": tmp_path / "cb", "IB": tmp_path / "ib"},
                    mask_nmed=31, **kw)


def test_variability_mask_flags_flicker_not_level():
    rng = np.random.default_rng(1)
    slow = noise(rng, 500, NCHAN)
    slow[:, 10] *= 5.0                                     # steady bright carrier: kept
    slow[::7, 20] += 30.0                                  # flickering channel: flagged
    bad = reduce.variability_mask(slow, nmed=31)
    assert bad[20] and not bad[10] and bad.sum() <= 3


def _dyn(x, s):
    slow = reduce.slow_from_array(x, s.slow_t)
    bad = reduce.variability_mask(slow, s.mask_nmed, s.mask_thresh)
    dyn = reduce.subbands(slow, bad, s.slow_f)
    z, _ = detect.significance(dyn, len(dyn), 600, s.blocks)
    return z, reduce.subband_freqs(FREQS, s.slow_f), bad


def test_drifting_burst_found(tmp_path):
    s = settings(tmp_path)
    rng = np.random.default_rng(2)
    x = noise(rng, 16384, NCHAN) + burst(16384, 8.0)
    z, fsub, _ = _dyn(x, s)
    ev = detect.find_events(z, T0, s.slow_t * TSAMP, fsub, stream="IB", kind="slow", zthr=s.z_slow,
                            min_rows=s.min_rows, min_subs=s.min_subbands)
    assert len(ev) == 1
    e = ev[0]
    assert abs(e["t_peak"] - (T0 + 8.0)) < 0.4 and e["f_hi"] - e["f_lo"] > 60 and detect.group_kind(ev) == "burst"


def test_noise_gives_no_events(tmp_path):
    s = settings(tmp_path)
    z, fsub, _ = _dyn(noise(np.random.default_rng(3), 16384, NCHAN), s)
    assert detect.find_events(z, T0, s.slow_t * TSAMP, fsub, stream="IB", kind="slow", zthr=s.z_slow,
                              min_rows=s.min_rows, min_subs=s.min_subbands) == []


def test_chained_short_pulses_are_not_a_slow_event(tmp_path):
    s = settings(tmp_path)
    x = noise(np.random.default_rng(7), 16384, NCHAN)
    for k in range(40):                                    # 2 ms, 20 MHz pulses every 30 ms
        i = 6000 + 29 * k
        x[i:i + 2, 150:233] += 4.0
    z, fsub, _ = _dyn(x, s)
    assert detect.find_events(z, T0, s.slow_t * TSAMP, fsub, stream="IB", kind="slow", zthr=s.z_slow,
                              min_rows=s.min_rows, min_subs=s.min_subbands) == []


def test_spike_found_in_fast_branch(tmp_path):
    s = settings(tmp_path)
    x = noise(np.random.default_rng(4), 16384, NCHAN)
    x[9000:9006, 100:300] += 1.5                           # 6 ms, 48 MHz
    fast = reduce.fast_from_array(x, np.zeros(NCHAN, bool), s.fast_f)
    zf, _ = detect.fast_significance(fast)
    ev = detect.find_events(zf, T0, TSAMP, reduce.subband_freqs(FREQS, s.fast_f), stream="IB", kind="fast",
                            zthr=s.z_fast, min_rows=s.min_fast_rows, min_subs=s.min_fast_subbands,
                            max_rows=s.max_fast_rows)
    assert len(ev) == 1 and detect.group_kind(ev) == "spike"


RESP = {"CB 69": 0.9, "CB 79": 0.01, "CB 97": 0.02}
IB_BURST = [dict(kind="slow", peak_z=60.0, f_lo=440.0, f_hi=470.0, t_start=0.0, t_end=2.0),
            dict(kind="slow", peak_z=25.0, f_lo=395.0, f_hi=420.0, t_start=1.0, t_end=3.0)]


@pytest.mark.parametrize("scores,detected,resp,ib_events,expect", [
    ({"CB 69": 20.0, "CB 79": 0.5, "CB 97": 0.3, "IB": 3.0}, {"CB 69", "IB"}, RESP, None, "candidate"),
    ({"CB 69": 20.0, "CB 79": 18.0, "CB 97": 19.0, "IB": 20.0}, {"CB 69", "CB 79", "CB 97", "IB"}, RESP, None, "rejected"),
    ({"CB 69": 2.0, "CB 79": 20.0, "CB 97": 0.3, "IB": 3.0}, {"CB 69", "CB 79"}, RESP, None, "rejected"),
    # real burst leaking into far beams at the Aug 20 16:09 level (median 0.2, one at 0.56): passes
    ({"CB 69": 20.0, "CB 79": 4.0, "CB 97": 11.2, "IB": 4.6}, {"CB 69", "IB"}, RESP, None, "candidate"),
    # IB-only event while the Sun beam sees nothing: rejected
    ({"CB 69": 1.8, "CB 79": 0.2, "CB 97": 0.1, "IB": 9.0}, {"IB"}, RESP, IB_BURST, "rejected"),
    # no coherent beam on the Sun, ib_only_posts on: an obvious IB burst passes, a narrowband one does not
    ({"CB 69": 0.1, "CB 79": 0.2, "IB": 9.0}, {"IB"}, {"CB 69": 0.1, "CB 79": 0.01}, IB_BURST, "candidate"),
    ({"IB": 9.0}, {"IB"}, {}, [{**IB_BURST[0], "f_lo": 476.0, "f_hi": 482.0}], "rejected"),
    ({"IB": 9.0}, {"IB"}, {}, [{**e, "peak_z": 12.0} for e in IB_BURST], "rejected"),
    ({"CB 69": 6.0, "CB 79": 7.0, "IB": 9.0}, {"IB", "CB 79"}, {"CB 69": 0.1, "CB 79": 0.01}, IB_BURST, "rejected"),
])
def test_gate(scores, detected, resp, ib_events, expect):
    res = gate.judge(scores, resp, Settings(ib_only_posts=True), detected, ib_events)
    assert res["verdict"] == expect, res["reason"]


def test_ib_only_posting_is_off_by_default():
    res = gate.judge({"IB": 9.0}, {"CB 69": 0.1}, Settings(), {"IB"}, IB_BURST)
    assert res["verdict"] == "rejected" and "posting is off" in res["reason"]


# ---- live: real-format dump parts on disk ---------------------------------------------
SUB = {"BFCORR_SUB_INCOH": 1, "BEAM_DUMP_SCALE": 1024, "INCOH_BEAM_DUMP_SCALE": 1024}


def _header(fam, k, beams, extra=None):
    t = T0 + k * NDUMP * NINNER * TSAMP
    sec = int(t)
    h = {"UTC_START": datetime.fromtimestamp(sec, timezone.utc).strftime("%Y-%m-%d-%H:%M:%S"),
         "PICOSECONDS": round((t - sec) * 1e12), "TSAMP": TSAMP * 1e6, "NCHAN": NCHAN,
         "FREQ_START": FCH1, "CHANBW": FOFF, **(extra or {})}
    if fam == "beam_Incoherent":
        h.update(INCOH_BEAM_DUMP_SAMPS_PER_DUMP=NINNER, INCOH_BEAM_DUMP_DOWNSAMP=1)
    else:
        h.update(BEAM_DUMP_LIST=",".join(map(str, beams)), FIRST_BEAM=64, LAST_BEAM=127,
                 BEAM_DUMP_SAMPS_PER_DUMP=NINNER, BEAM_DUMP_DOWNSAMP=1)
    return ("\n".join(f"{a} {b}" for a, b in h.items()) + "\n").encode().ljust(4096, b"\0")


def _write_parts(tmp_path, burst_in, nparts=3, subtracted=False):
    """Family beam_64-127 with beams 69, 79, 97 plus the IB; a burst in part 1 of the given streams.

    subtracted: CB parts hold CB - IB and every header reads BFCORR_SUB_INCOH 1 (scales 1024/1024).
    Returns the unsubtracted time series of part 1, {name: [nt, nchan]}."""
    rng = np.random.default_rng(5)
    (tmp_path / "cb").mkdir(exist_ok=True)
    (tmp_path / "ib").mkdir(exist_ok=True)
    nt = NDUMP * NINNER
    b = burst(nt, 9.0)
    truth = {}
    for k in range(nparts):
        series = {}
        for name in ("IB", "CB 69", "CB 79", "CB 97"):
            x = noise(rng, nt, NCHAN)
            series[name] = x + burst_in[name] * b if k == 1 and name in burst_in else x
        if k == 1:
            truth = {n: x.copy() for n, x in series.items()}
        for fam, beams, root in (("beam_64-127", [69, 79, 97], "cb"), ("beam_Incoherent", [0], "ib")):
            names = ["IB"] if fam == "beam_Incoherent" else [f"CB {x}" for x in beams]
            ts = [series[n] - series["IB"] if subtracted and n != "IB" else series[n] for n in names]
            d = np.stack([t.reshape(NDUMP, NINNER, NCHAN).transpose(0, 2, 1) for t in ts], axis=1)
            hdr = _header(fam, k, beams, SUB if subtracted else None)
            (tmp_path / root / f"{fam}_{TAG}.dat.{k}").write_bytes(hdr + d.astype(np.float32).tobytes())
    return truth


class FakeSun:
    def response(self, unix):
        return {69: 0.9, 79: 0.01, 97: 0.02}


def _live(tmp_path, families=("beam_64-127", "beam_Incoherent")):
    from solar_bot.live import Live
    js = tmp_path / "janitor"
    js.mkdir(exist_ok=True)
    (js / "binding.json").write_text(json.dumps({"utc_start": TAG, "origins": {f: T0 for f in families}}))
    (tmp_path / "plan.json").write_text(json.dumps({"dump_beams": [69, 79, 97], "weights_product": "x"}))
    live = Live(js, tmp_path / "plan.json", settings(tmp_path), sun=FakeSun(), altitude=lambda t: 40.0)
    live.engine.pointing = lambda t, stream, r: (f"{stream} pointing", {})
    live.last = 0                          # process part 1 (part 2 exists, so part 1 is closed)
    return live


def test_live_part_burst_in_sun_beam_becomes_candidate_with_figure(tmp_path):
    _write_parts(tmp_path, {"CB 69": 1.0, "IB": 0.15})
    live = _live(tmp_path)
    assert live.step().startswith("processed part 1")
    rows = [json.loads(x) for x in open(live.out / "candidates.jsonl")]
    assert len(rows) == 1
    r = rows[0]
    assert r["verdict"] == "candidate" and r["stream"] == "CB 69" and Path(r["png"]).exists()
    assert r["kind"] == "burst" and len(r["name"]) == 10 and r["name"].startswith("261028")
    assert r["caption"].startswith(f"*{r['name']}*: solar burst") and "UTC \u00b7" in r["caption"]
    assert Path(r["png"]).name == r["name"] + ".png"
    assert r["reason"] == "brightest in a Sun beam, far beams quiet"
    assert live.step() == "waiting"


def test_live_rfi_in_every_beam_is_rejected(tmp_path):
    _write_parts(tmp_path, {"CB 69": 1.0, "CB 79": 1.0, "CB 97": 1.0, "IB": 1.0})
    live = _live(tmp_path)
    live.step()
    det = [json.loads(x) for x in open(live.out / "detections.jsonl")]
    assert det and all(d["verdict"] == "rejected" for d in det)
    assert not (live.out / "candidates.jsonl").exists()


def test_offline_filterbank(tmp_path):
    from casm_io.filterbank.header import write_sigproc_header
    from solar_bot.offline import run_offline
    rng = np.random.default_rng(6)
    x = noise(rng, 40000, NCHAN) + burst(40000, 20.0)
    path = tmp_path / "ib.fil"
    with open(path, "wb") as f:
        write_sigproc_header(f, {"rawdatafile": "ib.fil", "source_name": "Sun", "machine_id": 0, "telescope_id": 0,
                                 "data_type": 1, "nchans": NCHAN, "fch1": FCH1, "foff": FOFF, "tsamp": TSAMP,
                                 "tstart": T0 / 86400.0 + 40587.0, "nbeams": 1, "ibeam": 0, "nbits": 32, "nifs": 1})
    with open(path, "ab") as f:
        x.astype(np.float32).tofile(f)
    res = run_offline({"IB": str(path)}, T0, T0 + 40000 * TSAMP, settings(tmp_path), tmp_path / "off")
    hits = [r for r in res if r["verdict"] == "ungated" and r["t_peak"].startswith("2026-10-28T16:00:2")]
    assert hits and all(Path(r["png"]).exists() for r in hits)


def test_poster_caps_per_hour_and_posts_the_rest_later_in_time_order(tmp_path):
    from solar_bot.post import Poster
    rows = [{"verdict": "candidate", "png": f"/x/{i:02d}.png", "caption": str(i), "peak_sigma": 50.0,
             "t_peak": f"2026-10-28T17:{59 - i:02d}:00.000Z"} for i in range(13)]
    rows.append({**rows[0], "png": "/x/weak.png", "peak_sigma": 39.0})
    with open(tmp_path / "candidates.jsonl", "w") as f:
        f.write("\n".join(json.dumps(r) for r in rows) + "\n")
    sent = []
    p = Poster(tmp_path, lambda png, cap: sent.append(png) or True, max_per_hour=10, min_snr=40.0)
    assert p.step(now=1000.0) == 10 and p.step(now=2000.0) == 0
    assert Poster(tmp_path, lambda png, cap: sent.append(png) or True, 10, 40.0).step(now=1000.0 + 3601) == 3
    assert "/x/weak.png" not in sent                                          # below the S/N floor
    order = [int(x[3:5]) for x in sent]
    assert order == sorted(order, reverse=True) and len(set(sent)) == 13     # oldest burst first, no repeats


def _engine_block(tmp_path, x, s, name="IB"):
    from solar_bot.engine import Block, Engine
    eng = Engine(s, tmp_path / "o", gate_enabled=False, pointing=lambda *a: ("", {}))
    blk = Block(name, T0, TSAMP, FREQS, slow=lambda: reduce.slow_from_array(x, s.slow_t),
                fast=lambda bad: reduce.fast_from_array(x, bad, s.fast_f),
                native=lambda a, b: (T0 + max(0, int((a - T0) / TSAMP)) * TSAMP,
                                     np.asarray(x[max(0, int((a - T0) / TSAMP)):int((b - T0) / TSAMP)])))
    return eng, blk


def test_radar_band_only_event_is_never_a_candidate_with_the_exclusion(tmp_path):
    s = Settings(out_root=tmp_path, mask_nmed=31, slow_f=4, exclude_bands_mhz=((418.0, 452.0),))   # 0.96 MHz sub-bands
    x = noise(np.random.default_rng(8), 16384, NCHAN)
    band = (FREQS > 425) & (FREQS < 445)
    x[8000:8060, band] += 1.0                                            # 60 ms, 20 MHz, inside 418-452
    eng, blk = _engine_block(tmp_path, x, s)
    assert [r for r in eng.process({"IB": blk}) if r["kind"] == "burst"] == []
    eng, blk = _engine_block(tmp_path, x, Settings(out_root=tmp_path, mask_nmed=31, slow_f=4))
    out = [r for r in eng.process({"IB": blk}) if r["kind"] == "burst"]  # default: full band, found
    assert out and all(r["peak_sigma_outside_radar_band"] is None or r["peak_sigma_outside_radar_band"] < 6 for r in out)


def test_broadband_burst_survives_and_its_figure_shows_the_full_band(tmp_path, monkeypatch):
    from solar_bot import figures
    seen = {}
    real = figures.dynamic_spectrum
    monkeypatch.setattr(figures, "dynamic_spectrum", lambda *a, **k: seen.update(bad=a[5]) or real(*a, **k))
    s = Settings(out_root=tmp_path, mask_nmed=31, slow_f=4)
    x = noise(np.random.default_rng(9), 16384, NCHAN) + burst(16384, 8.0)
    eng, blk = _engine_block(tmp_path, x, s)
    out = [r for r in eng.process({"IB": blk}) if r["kind"] == "burst"]
    assert len(out) == 1 and out[0]["f_lo_mhz"] < 418 and out[0]["f_hi_mhz"] > 452 and Path(out[0]["png"]).exists()
    inside = (FREQS >= 418) & (FREQS <= 452)
    assert not seen["bad"].any()                                          # no channel greyed, radar band included
    assert out[0]["bg_nonpositive_channels"] == 0 and out[0]["peak_sigma_outside_radar_band"] > 6


def _unix(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def test_long_chained_event_is_logged_not_a_candidate(tmp_path):
    s = Settings(out_root=tmp_path, mask_nmed=31, slow_f=4, max_event_s=2.0)    # guard scaled to the 17 s block
    x = noise(np.random.default_rng(11), 16384, NCHAN) + burst(16384, 12.0)
    sub = np.arange(288, 384).reshape(24, 4)                                 # 24 sub-bands, 392-415 MHz
    for r in range(120, 420):                                                # 5 s: an 8 sub-band stripe sweeps up
        p = abs((r // 4) % 32 - 16)                                          # and down; one connected event, each
        x[r * 16:(r + 1) * 16, sub[p:p + 8].ravel()] += 1.0                 # sub-band lit < half the time
    eng, blk = _engine_block(tmp_path, x, s)
    out = [r for r in eng.process({"IB": blk}) if r["kind"] == "burst"]
    assert len(out) == 1 and abs(_unix(out[0]["t_peak"]) - (T0 + 12.0)) < 0.5     # the burst stays, alone
    long = [json.loads(r) for r in open(tmp_path / "o" / "long_events.jsonl")]
    assert long and all(_unix(r["t_end"]) - _unix(r["t_start"]) >= 2.0 and _unix(r["t_start"]) < T0 + 3.0 for r in long)


def test_add_back_factor_from_headers():
    from solar_bot.sources import add_back_factor, sub_incoh
    cb = {"BEAM_DUMP_SCALE": "1024", "BEAM_DUMP_DOWNSAMP": "1", "BFCORR_SUB_INCOH": "1"}
    ib = {"INCOH_BEAM_DUMP_SCALE": "1024", "INCOH_BEAM_DUMP_DOWNSAMP": "1"}
    assert sub_incoh(cb) and not sub_incoh({}) and add_back_factor(cb, ib) == 1.0
    assert add_back_factor({**cb, "BEAM_DUMP_SCALE": "2048"}, ib) == 0.5
    with pytest.raises(ValueError):
        add_back_factor(cb, {**ib, "INCOH_BEAM_DUMP_DOWNSAMP": "4"})


def test_subtracted_parts_are_restored_exactly(tmp_path):
    from solar_bot.sources import part_blocks
    truth = _write_parts(tmp_path, {"CB 69": 1.0, "IB": 0.15}, subtracted=True)
    paths = {"beam_64-127": tmp_path / "cb" / f"beam_64-127_{TAG}.dat.1",
             "beam_Incoherent": tmp_path / "ib" / f"beam_Incoherent_{TAG}.dat.1"}
    neigh = {f: [p.with_suffix(".0"), p, p.with_suffix(".2")] for f, p in paths.items()}
    blocks = part_blocks(paths, neigh, 16, 64)
    for name in ("CB 69", "CB 79", "IB"):
        assert np.allclose(blocks[name].slow(), reduce.slow_from_array(truth[name], 16), atol=1e-5)
    nobad = np.zeros(NCHAN, bool)
    assert np.allclose(blocks["CB 69"].fast(nobad), reduce.fast_from_array(truth["CB 69"], nobad, 64), atol=1e-5)
    part = NDUMP * NINNER * TSAMP
    t_first, nat = blocks["CB 69"].native(T0 + part + 5.0, T0 + part + 7.0)
    i0 = int(round((t_first - T0) / TSAMP)) - NDUMP * NINNER
    assert len(nat) > 1000 and np.allclose(nat, truth["CB 69"][i0:i0 + len(nat)], atol=1e-5)


def test_live_subtracted_parts_give_the_same_candidate_and_a_valid_figure(tmp_path):
    _write_parts(tmp_path, {"CB 69": 1.0, "IB": 0.15}, subtracted=True)
    live = _live(tmp_path)
    assert live.step().startswith("processed part 1")
    rows = [json.loads(x) for x in open(live.out / "candidates.jsonl")]
    assert len(rows) == 1 and rows[0]["verdict"] == "candidate" and rows[0]["stream"] == "CB 69"
    assert rows[0]["bg_nonpositive_channels"] == 0 and Path(rows[0]["png"]).exists()
    assert live.subtraction["ib_subtraction"] == "on" and live.subtraction["k"] == 1.0
    assert json.loads((live.out / "state.json").read_text())["status"].endswith("IB subtraction on")
    # shadow log: the same window on the subtracted beams; the burst (1.0 in CB 69, 0.15 in the IB) stays
    assert set(rows[0]["scores_sub"]) == {"CB 69", "CB 79", "CB 97"} and rows[0]["peak_sigma_sub"]["CB 69"] > 6
    sub = [json.loads(x) for x in open(live.out / "events_sub.jsonl")]
    assert any(e["stream"] == "CB 69" for e in sub)


def test_attach_reports_subtraction_off_for_raw_parts(tmp_path):
    _write_parts(tmp_path, {"CB 69": 1.0, "IB": 0.15})
    live = _live(tmp_path)
    assert live.subtraction["ib_subtraction"] == "off"
    assert live.step().startswith("processed part 1")
    assert json.loads((live.out / "state.json").read_text())["status"].endswith("IB subtraction off")
    rows = [json.loads(x) for x in open(live.out / "detections.jsonl")]
    assert rows and not any("scores_sub" in r for r in rows) and not (live.out / "events_sub.jsonl").exists()


def test_subtracted_parts_without_ib_family_stop_at_attach(tmp_path):
    from solar_bot.sources import part_blocks
    _write_parts(tmp_path, {"CB 69": 1.0, "IB": 0.15}, subtracted=True)
    with pytest.raises(SystemExit, match="cannot be restored"):
        _live(tmp_path, families=("beam_64-127",))
    p = tmp_path / "cb" / f"beam_64-127_{TAG}.dat.1"                       # part level: no IB part given
    with pytest.raises(ValueError, match="no IB part"):
        part_blocks({"beam_64-127": p}, {"beam_64-127": [p, p, p]}, 16, 64)


def _fil(path, x):
    from casm_io.filterbank.header import write_sigproc_header
    with open(path, "wb") as f:
        write_sigproc_header(f, {"rawdatafile": path.name, "source_name": "Sun", "machine_id": 0, "telescope_id": 0,
                                 "data_type": 1, "nchans": NCHAN, "fch1": FCH1, "foff": FOFF, "tsamp": TSAMP,
                                 "tstart": T0 / 86400.0 + 40587.0, "nbeams": 1, "ibeam": 0, "nbits": 32, "nifs": 1})
    with open(path, "ab") as f:
        x.astype(np.float32).tofile(f)


def test_offline_subtracted_filterbank_restored_or_skipped(tmp_path):
    from solar_bot.offline import run_offline
    rng = np.random.default_rng(10)
    ib = noise(rng, 40000, NCHAN) + 0.15 * burst(40000, 20.0)
    cb = noise(rng, 40000, NCHAN) + burst(40000, 20.0)
    _fil(tmp_path / "ib.fil", ib)
    _fil(tmp_path / "cb.fil", cb - ib)
    streams = {"IB": str(tmp_path / "ib.fil"), "CB 69": str(tmp_path / "cb.fil")}
    raw = run_offline(streams, T0, T0 + 40000 * TSAMP, settings(tmp_path), tmp_path / "raw")
    assert all(r["stream"] == "IB" for r in raw)                            # CB minus IB is left out
    assert "not restored" in (tmp_path / "raw" / "skipped_streams.jsonl").read_text()
    res = run_offline(streams, T0, T0 + 40000 * TSAMP, settings(tmp_path), tmp_path / "fixed", add_ib=1.0)
    hits = [r for r in res if r["stream"] == "CB 69" and r.get("png")]
    assert hits and all(r["bg_nonpositive_channels"] == 0 for r in hits)
    with pytest.raises(ValueError):
        run_offline({"CB 69": str(tmp_path / "cb.fil")}, T0, T0 + 10, settings(tmp_path), tmp_path / "x", add_ib=1.0)


def test_first_part_of_an_observation_is_skipped(tmp_path):
    _write_parts(tmp_path, {"CB 69": 1.0, "IB": 0.15})
    live = _live(tmp_path)
    live.last = -1                         # part 0 next
    assert live.step() == "startup" and live.last == 0
    assert live.step().startswith("processed part 1")


def test_bad_part_is_skipped_not_fatal(tmp_path):
    _write_parts(tmp_path, {"CB 69": 1.0, "IB": 0.15})
    bad = tmp_path / "cb" / f"beam_64-127_{TAG}.dat.1"
    bad.write_bytes(b"UTC_START 2026-10-28-16:00:00\n".ljust(4096, b"\0"))     # header cut short
    live = _live(tmp_path)
    assert live.step() == "bad part" and live.last == 1
    assert (live.out / "bad_parts.jsonl").exists()


def test_skip_saved_posts_only_new_candidates(tmp_path):
    from solar_bot.post import Poster
    old = [{"verdict": "candidate", "png": f"/x/old{i}.png", "caption": "o", "peak_sigma": 50.0,
            "t_peak": f"2026-11-22T18:{i:02d}:00.000Z"} for i in range(12)]
    with open(tmp_path / "candidates.jsonl", "w") as f:
        f.write("\n".join(json.dumps(r) for r in old) + "\n")
    sent = []
    p = Poster(tmp_path, lambda png, cap: sent.append(png) or True, max_per_hour=10, min_snr=20.0)
    assert p.skip_saved(now=1000.0) == 12 and p.pending() == []
    new = {"verdict": "candidate", "png": "/x/new.png", "caption": "n", "peak_sigma": 30.0,
           "t_peak": "2026-11-23T18:00:00.000Z"}
    with open(tmp_path / "candidates.jsonl", "a") as f:
        f.write(json.dumps(new) + "\n")
    assert p.step(now=1010.0) == 1 and sent == ["/x/new.png"]           # skip marks use none of the hourly 10
    assert Poster(tmp_path, lambda png, cap: sent.append(png) or True, 10, 20.0).pending() == []   # kept after restart
