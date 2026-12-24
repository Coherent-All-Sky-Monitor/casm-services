"""Known-source voltage windows: a voltage dump for a cluster in a source's DM
window whose peak beam points near the source, at any tier.

The matcher is pure (policy.voltage_window_refusal); the daemon tests drive
real batches through t2d with every network call replaced.
"""

from pathlib import Path

import pytest
import yaml

from casm_t2 import beams, policy
from casm_t2.apps import t2d

CRAB = {"name": "crab", "dm_lo": 55.5, "dm_hi": 58.0, "min_snr": 10.0,
        "ra_deg": 83.633, "dec_deg": 22.014, "radius_deg": 20.0, "min_alt_deg": 15.0,
        "allow_tags": ["occupancy", "dm_floor"], "min_spacing_s": 0, "daily_max": 10}
NO_SKY = {k: v for k, v in CRAB.items() if k not in ("ra_deg", "dec_deg", "radius_deg")}
UP = (60.0, 240.0)          # source alt/az used by the sky tests


def refusal(w=None, dm=56.7, snr=15.0, tags=(), beam=(61.0, 241.0), src=UP, leak=False,
            width=1):
    return policy.voltage_window_refusal(w or policy.VoltageWindow.from_config(CRAB),
                                         dm, snr, list(tags), beam, src, floor_leak=leak,
                                         width_idx=width)


# ------------------------------------------------------------------ matcher

def test_matching_cluster_qualifies():
    assert refusal() is None


@pytest.mark.parametrize("kw,why", [
    ({"dm": 55.4}, "dm"), ({"dm": 58.1}, "dm"), ({"snr": 9.9}, "snr"),
    ({"tags": ["rfi_wide"]}, "tag:rfi_wide"), ({"tags": ["injection"]}, "tag:injection"),
    ({"leak": True}, "dm_floor_leak"), ({"beam": None}, "sky_unknown"),
    ({"src": None}, "sky_unknown"),
])
def test_refusals(kw, why):
    assert refusal(**kw) == why


CAPS = [[12.0, 5], [10.0, 3]]


@pytest.mark.parametrize("snr,width,why", [
    (11.9, 0, None), (11.9, 3, None), (11.9, 4, "width:4>3"),
    (12.0, 4, None), (12.0, 5, None), (25.0, 6, "width:6>5"),
])
def test_width_caps_depend_on_snr(snr, width, why):
    capped = policy.VoltageWindow.from_config({**CRAB, "width_caps": CAPS})
    assert refusal(capped, snr=snr, width=width) == why


def test_no_caps_means_no_width_limit():
    assert refusal(width=6) is None


def test_negative_cap_is_rejected():
    with pytest.raises(ValueError):
        policy.VoltageWindow.from_config({**CRAB, "width_caps": [[10.0, -1]]})


def test_allowed_tags_match_by_prefix():
    assert refusal(tags=["occupancy:20", "dm_floor"]) is None


def test_source_below_min_alt_is_refused():
    assert refusal(src=(14.0, 240.0), beam=(14.0, 240.0)) == "source_alt:14.0"


def test_separation_limit():
    assert refusal(beam=(80.0, 240.0)) is None          # 20 deg
    assert refusal(beam=(81.0, 240.0)).startswith("sep:21.0")


def test_window_without_sky_ignores_pointing():
    w = policy.VoltageWindow.from_config(NO_SKY)
    assert refusal(w, beam=None, src=None) is None


def test_separation_geometry():
    assert policy.altaz_separation_deg(30.0, 10.0, 30.0, 10.0) == pytest.approx(0.0)
    assert policy.altaz_separation_deg(90.0, 0.0, 0.0, 123.0) == pytest.approx(90.0)
    assert policy.altaz_separation_deg(0.0, 350.0, 0.0, 10.0) == pytest.approx(20.0)


@pytest.mark.parametrize("bad", [{"dm_lo": 58.0, "dm_hi": 55.5},
                                 {"ra_deg": None}, {"radius_deg": None, "dec_deg": None}])
def test_config_validation(bad):
    with pytest.raises(ValueError):
        policy.VoltageWindow.from_config({**CRAB, **bad})


def test_shipped_crab_window():
    cfg = yaml.safe_load(Path(__file__).resolve().parents[1]
                         .joinpath("config/t2d.example.yaml").read_text())
    (w,) = [policy.VoltageWindow.from_config(d)
            for d in cfg["trigger"]["voltage"]["dm_windows"] if d["name"] == "crab"]
    assert (w.name, w.dm_lo, w.dm_hi, w.min_snr, w.radius_deg) == ("crab", 55.5, 58.0, 10.0, 20.0)
    assert w.width_caps == ((12.0, 5), (10.0, 3))
    assert set(w.allow_tags) == {"occupancy", "dm_floor"}
    assert (w.voltage, w.intensity) == (False, True)
    assert cfg["trigger"]["voltage"]["enabled"] is False


def test_shipped_known_source_windows():
    """SGR 1935+2154 and R3 ship intensity-only; only their bright windows take rfi_wide."""
    cfg = yaml.safe_load(Path(__file__).resolve().parents[1]
                         .joinpath("config/t2d.example.yaml").read_text())
    entries = cfg["trigger"]["voltage"]["dm_windows"]
    live = [policy.VoltageWindow.from_config(d) for d in entries if d.get("enabled", True)]
    assert [w.name for w in live] == ["crab", "sgr1935_bright", "sgr1935",
                                      "frb20180916b_bright", "frb20180916b"]
    assert all((w.voltage, w.intensity) == (False, True) for w in live)
    assert [w.name for w in live if "rfi_wide" in w.allow_tags] == ["sgr1935_bright",
                                                                    "frb20180916b_bright"]
    sgr = (60.0, 200.0)
    for bright, faint, dm in ((live[1], live[2], 332.7), (live[3], live[4], 348.8)):
        assert (bright.dm_lo, bright.dm_hi) == (faint.dm_lo, faint.dm_hi)
        assert (bright.ra_deg, bright.dec_deg) == (faint.ra_deg, faint.dec_deg)
        assert bright.min_snr == 50.0 and bright.width_caps == ()
        # A bright burst tagged rfi_wide qualifies, also at a wide boxcar; the
        # faint window refuses the tag, and the bright one refuses S/N 49.
        assert policy.voltage_window_refusal(bright, dm, 400.0, ["rfi_wide", "occupancy:90"],
                                             sgr, sgr, width_idx=6) is None
        assert policy.voltage_window_refusal(bright, dm, 49.0, ["rfi_wide"], sgr, sgr,
                                             width_idx=3) == "snr"
        assert policy.voltage_window_refusal(faint, dm, 20.0, ["rfi_wide"], sgr, sgr,
                                             width_idx=3) == "tag:rfi_wide"
    faint = live[2]
    # The replayed junk (boxcar index 5 at S/N 12-14) fails the faint caps.
    assert policy.voltage_window_refusal(faint, 327.3, 12.9, [], sgr, sgr,
                                         width_idx=5) == "width:5>4"
    off = {d["name"] for d in entries if not d.get("enabled", True)}
    assert off == {"frb20220912a", "frb20201124a", "frb20240114a"}
    for d in entries:
        policy.VoltageWindow.from_config(d)


def test_voltage_and_intensity_both_off_is_rejected():
    with pytest.raises(ValueError):
        policy.VoltageWindow.from_config({**CRAB, "voltage": False, "intensity": False})


# ------------------------------------------------------------------ daemon

def windowed(daemon, monkeypatch, window=NO_SKY, voltage=None, **cfg):
    """A daemon with one voltage window and every dump endpoint faked.

    Returns (daemon, calls); calls records ("voltage"|"intensity", start, stop)
    in request order.
    """
    vcfg = {"enabled": False, "dm_windows": [window], **(voltage or {})}
    d = daemon(trigger={"fast_path": False, "voltage": vcfg,
                        "intensity": {"min_spacing_s": 0, "daily_max": 100}},
               context={"delay_s": 0.0}, **cfg)
    d.dumps_enabled = True
    d.disk.refusal = lambda host, path: None
    calls = []

    async def fake_voltage(start, stop, timeout=30.0):
        calls.append(("voltage", start, stop))
        return {f"{h}:{p}": "OK" for h, p in beams.voltage_endpoints()}

    async def fake_intensity(host, port, start, stop):
        calls.append(("intensity", start, stop))
        return "OK"

    async def no_card(*args, **kwargs):
        pass
    monkeypatch.setattr(t2d, "request_voltage_dump_async", fake_voltage)
    monkeypatch.setattr(t2d, "request_dump_async", fake_intensity)
    monkeypatch.setattr(d, "_delayed_card", no_card)
    return d, calls


def pulse(make_cand, snr, dm=56.6, beam=351, width=1, n=5):
    return [make_cand(snr=snr - 0.2 * i, beam=beam, width=width, samp=5000 + i,
                      dm=dm + 0.01 * i, dm_idx=109) for i in range(n)]


def voltage_rows(d):
    return d.conn.execute("SELECT candname, action, detail, dump_utc_start, dump_utc_stop"
                          " FROM triggers WHERE kind = 'voltage'").fetchall()


def kinds(calls):
    return sorted(c[0] for c in calls)


def test_below_storage_floor_is_stored_and_dumped(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch)
    ingest(d, pulse(make_cand, snr=10.8))
    assert kinds(calls) == ["intensity", "voltage"]
    (reason,) = [r[0] for r in d.conn.execute(
        "SELECT detail FROM triggers WHERE kind = 'intensity'")]
    assert reason.startswith("dm_window:crab")
    (row,) = voltage_rows(d)
    assert row[1] == "triggered" and row[2].startswith("dm_window:crab;")
    tier = d.conn.execute("SELECT tier FROM clusters WHERE name = ?", (row[0],)).fetchone()[0]
    assert tier == "-"


def test_intensity_off_dumps_voltages_only(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch, window={**NO_SKY, "intensity": False})
    ingest(d, pulse(make_cand, snr=13.0))
    assert kinds(calls) == ["voltage"]


def test_voltage_off_dumps_intensity_only(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch, window={**NO_SKY, "voltage": False})
    ingest(d, pulse(make_cand, snr=10.8))
    assert kinds(calls) == ["intensity"]
    assert voltage_rows(d) == []
    (reason,) = [r[0] for r in d.conn.execute(
        "SELECT detail FROM triggers WHERE kind = 'intensity'")]
    assert reason.startswith("dm_window:crab")


def test_window_hit_beats_a_brighter_blind_cluster(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch)
    blind = [make_cand(snr=40.0 - i, beam=10, width=1, samp=60000 + i, dm=300.0 + i,
                       dm_idx=400 + i) for i in range(5)]
    ingest(d, blind + pulse(make_cand, snr=13.0, beam=351))
    rows = dict(d.conn.execute("SELECT action, detail FROM triggers WHERE kind = 'intensity'"
                               " AND action != 'suppressed'").fetchall())
    assert list(rows.values())[0].startswith("dm_window:crab")


def test_window_spans_pre_sweep_and_post(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch)
    ingest(d, pulse(make_cand, snr=13.0))
    (_, start, stop), = [c for c in calls if c[0] == "voltage"]
    span = (stop - start).total_seconds()
    sweep = t2d.timing.dispersion_sweep_s(56.6)
    assert span == pytest.approx(1.0 + sweep + 2 * t2d.timing.TSAMP_S + 1.0, abs=1e-3)


@pytest.mark.parametrize("snr,width,fires", [(11.0, 5, False), (11.0, 2, True), (13.0, 5, True)])
def test_width_caps_in_the_daemon(daemon, ingest, make_cand, monkeypatch, snr, width, fires):
    d, calls = windowed(daemon, monkeypatch, window={**NO_SKY, "width_caps": [[12.0, 5], [10.0, 3]]})
    ingest(d, pulse(make_cand, snr=snr, width=width))
    assert ("voltage" in [c[0] for c in calls]) is fires


def test_outside_dm_window_is_not_dumped(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch)
    ingest(d, pulse(make_cand, snr=13.0, dm=120.0))
    assert calls == [] and voltage_rows(d) == []


def test_tier_voltage_does_not_double_fire(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch, voltage={"enabled": True, "tier": "B",
                                                      "min_spacing_s": 0, "daily_max": 5})
    ingest(d, pulse(make_cand, snr=25.0))
    k = [c[0] for c in calls]
    assert k.count("voltage") == 1 and k.count("intensity") == 1
    assert len(voltage_rows(d)) == 1


def test_window_request_is_dispatched_before_the_intensity_dump(
        daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch)
    order = []
    real = d._dispatch_voltage_windows

    def spy(*args):
        order.append("voltage_dispatch")
        real(*args)

    async def fake_intensity(host, port, start, stop):
        order.append("intensity")
        return "OK"
    monkeypatch.setattr(d, "_dispatch_voltage_windows", spy)
    monkeypatch.setattr(t2d, "request_dump_async", fake_intensity)
    ingest(d, pulse(make_cand, snr=25.0))
    assert order == ["voltage_dispatch", "intensity"]


def test_one_dump_per_window_per_gulp(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch)
    ingest(d, pulse(make_cand, snr=13.0, beam=351)
           + [make_cand(snr=12.0, beam=10, width=1, samp=90000, dm=57.0, dm_idx=110)])
    assert [c[0] for c in calls].count("voltage") == 1
    actions = sorted(r[1] for r in voltage_rows(d))
    assert actions == ["suppressed", "triggered"]


def test_budget_refusal_is_recorded(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch, window={**NO_SKY, "min_spacing_s": 600})
    ingest(d, pulse(make_cand, snr=13.0), gulp=3)
    ingest(d, pulse(make_cand, snr=13.0), gulp=4)
    assert [c[0] for c in calls].count("voltage") == 1
    assert sorted(r[1] for r in voltage_rows(d)) == ["refused", "triggered"]


def test_shadow_records_without_requesting(daemon, ingest, make_cand, monkeypatch):
    d, calls = windowed(daemon, monkeypatch)
    d.dumps_enabled = False
    ingest(d, pulse(make_cand, snr=13.0))
    assert calls == []
    assert [r[1] for r in voltage_rows(d)] == ["suppressed_commissioning"]


@pytest.mark.parametrize("beam_altaz,fires", [((62.0, 241.0), True), ((20.0, 60.0), False)])
def test_peak_beam_must_point_near_the_source(daemon, ingest, make_cand, monkeypatch,
                                             beam_altaz, fires):
    d, calls = windowed(daemon, monkeypatch, window=CRAB)
    monkeypatch.setattr(d, "_sky", lambda utc, beam, radec=True, sun=False:
                        {"alt_deg": beam_altaz[0], "az_deg": beam_altaz[1]})
    monkeypatch.setattr(t2d.weights_registry, "radec_to_altaz", lambda ra, dec, utc: UP)
    ingest(d, pulse(make_cand, snr=13.0))
    assert ("voltage" in [c[0] for c in calls]) is fires


def test_inherited_dm_floor_fires_but_a_floor_leak_does_not(daemon, ingest, make_cand,
                                                           monkeypatch):
    filt = {"beam_veto": [], "max_nbeam": 32, "dm_floor": 20.0,
            "dm_floor_veto": {"max_dm_lo": 20.6, "min_width": 4}}
    d, calls = windowed(daemon, monkeypatch, filters=filt,
                        occupancy={"min_beams": 0, "window_samp": 256})
    # zero-DM impulse in another beam 0.18 s earlier, as on 2026-10-19
    impulse = [make_cand(snr=21.0, beam=322, width=5, samp=4830 + i, dm=20.5 + 2 * i,
                         dm_idx=1 + i) for i in range(6)]
    ingest(d, impulse + pulse(make_cand, snr=18.0, beam=410))
    tags = dict(d.conn.execute("SELECT beam, tags FROM clusters").fetchall())
    assert "dm_floor" in tags[410] and "dm_floor" in tags[322]
    assert [c[0] for c in calls].count("voltage") == 1
    (row,) = [r for r in voltage_rows(d) if r[1] == "triggered"]
    beam = d.conn.execute("SELECT beam FROM clusters WHERE name = ?", (row[0],)).fetchone()[0]
    assert beam == 410
