import base64
import copy
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("casm_io")

from casm_alerts import config, db, parse, rules, sky
from casm_alerts.pipeline import Pipeline
from casm_alerts.slack import Outbox
from casm_t2 import weights_registry as wr

FIX = Path(__file__).parent / "fixtures"
CHIME = "gcn.notices.chime.frb"
EP = "gcn.notices.einstein_probe.wxt.alert"
NOW = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)


class NoRegistry:
    def pointings_for(self, utc):
        return None


def example(topic, name):
    return json.loads((FIX / topic / name).read_text())


def overhead(dec=37.0, utc=NOW):
    """RA now crossing the OVRO meridian, so (RA, dec) is high in the sky."""
    return wr.altaz_to_radec(89.0, 0.0, utc)[0], dec


def chime(snr=45.0, **kw):
    ra, dec = overhead()
    d = example(CHIME, "frb.detection.json") | {"snr": snr, "ra": ra, "dec": dec, "trigger_time": NOW.isoformat()}
    return d | kw


@pytest.fixture
def cfg():
    c = config.load(Path(__file__).parents[1] / "config/alerts.example.yaml")
    c["slack"] = c["slack"] | {"enabled": False}
    return c


@pytest.fixture
def pipe(cfg):
    con = db.connect(":memory:")
    p = Pipeline(cfg, con, Outbox(con, cfg["slack"]), registry=NoRegistry())
    p.n = 0

    def send(topic, d, age_h=0.01, **kw):
        p.n += 1
        value = d if isinstance(d, bytes) else json.dumps(d).encode()
        ts = NOW - timedelta(hours=age_h)
        return p.handle(topic, 0, kw.get("offset", p.n), int(ts.timestamp() * 1000), value, now=NOW)
    p.send = send
    p.posts = lambda: con.execute("SELECT kind, text, broadcast, status FROM posts ORDER BY id").fetchall()
    return p


@pytest.mark.parametrize("f", sorted(FIX.glob("*/*")), ids=lambda f: f"{f.parent.name}/{f.name}")
def test_every_real_and_published_notice_parses(f):
    a = parse.parse(f.parent.name, f.read_bytes())
    assert a.event_id and a.source
    if a.alert_type != "retraction":
        assert a.event_utc is not None and a.event_utc.tzinfo is not None


def test_utc_formats():
    want = datetime(2024, 9, 18, 7, 19, 3, 518831, tzinfo=timezone.utc)
    for t in ("2024-09-18 07:19:03.518831+00:00", "2024-09-18T07:19:03.518831Z", "2024-09-18T07:19:03.518831417Z",
              "2024-09-18T07:19:03.518831"):
        assert parse.parse_utc(t) == want
    assert parse.parse_utc("yesterday") is None and parse.parse_utc(None) is None


def test_chime_snr_cut(pipe):
    assert pipe.send(CHIME, chime(45, id="1"))["outcome"] == "post"
    assert pipe.send(CHIME, chime(30, id="2"))["outcome"] == "rejected"     # strictly above
    assert pipe.send(CHIME, chime(20, id="3", known_source="FRB 20231013B"))["outcome"] == "post"
    assert pipe.send(CHIME, chime(None, id="4"))["reason"] == "no S/N"
    assert "S/N 45.0" in pipe.posts()[0]["text"]


def test_altitude_cut(pipe):
    r = pipe.send(CHIME, chime(99, dec=-70.0))
    assert r["outcome"] == "rejected" and r["reason"].startswith("altitude -")


def test_altitude_is_at_event_time_not_now(pipe):
    ra, dec = overhead(dec=0.0)
    t = NOW - timedelta(hours=10)                        # the source was down ten hours ago
    assert pipe.send(CHIME, chime(99, ra=ra, dec=dec, trigger_time=t.isoformat()))["outcome"] == "rejected"


def test_retraction_goes_to_the_thread_and_the_channel(pipe):
    pipe.send(CHIME, chime(45, id="7"))
    r = {"alert_type": "retraction", "id": "7", "trigger_time": NOW.isoformat(), "update_message": "RFI"}
    assert pipe.send(CHIME, r)["outcome"] == "reply"
    last = pipe.posts()[-1]
    assert last["kind"] == "reply" and last["broadcast"] == 1 and "RETRACTED" in last["text"]
    assert pipe.send(CHIME, r)["outcome"] == "unchanged"
    assert pipe.send(CHIME, r | {"id": "8"})["outcome"] == "rejected"        # never posted, nothing to retract


def test_update_of_a_posted_event_is_a_reply_even_when_below_the_cut(pipe):
    pipe.send(CHIME, chime(45, id="7"))
    assert pipe.send(CHIME, chime(25, id="7", alert_type="update"))["outcome"] == "reply"


def test_event_that_passes_only_after_an_update_is_posted(pipe):
    assert pipe.send(CHIME, chime(25, id="7"))["outcome"] == "rejected"
    assert pipe.send(CHIME, chime(45, id="7", alert_type="update"))["outcome"] == "post"


def test_repeat_record_is_ignored(pipe):
    assert pipe.send(CHIME, chime(45), offset=500)["outcome"] == "post"
    assert pipe.send(CHIME, chime(45), offset=500) is None
    assert len(pipe.posts()) == 1


def test_old_notices_are_stored_not_posted(pipe):
    assert pipe.send(CHIME, chime(45), age_h=13)["outcome"] == "stale"
    assert pipe.posts() == []


SGR1935 = (293.73166, 21.89661)


def up(ra):
    """A time near NOW at which this RA is on the OVRO meridian."""
    return min((NOW + timedelta(minutes=10 * k) for k in range(144)),
               key=lambda t: -wr.radec_to_altaz(ra, SGR1935[1], t)[0])


def test_magnetar_xray_pings_and_is_copied(pipe):
    d = example(EP, sorted(p.name for p in (FIX / EP).iterdir())[0]) | {
        "ra": SGR1935[0] + 0.03, "dec": SGR1935[1], "trigger_time": up(SGR1935[0]).isoformat()}
    r = pipe.send(EP, d)
    assert r["outcome"] == "post" and "SGR 1935+2154" in r["reason"]
    main, cp = pipe.posts()
    assert main["kind"] == "main" and cp["kind"] == "copy" and main["text"].startswith("<!channel> ")


def test_frb_is_a_magnetar_only_at_galactic_dm(pipe):
    at = {"ra": SGR1935[0], "dec": SGR1935[1], "trigger_time": up(SGR1935[0]).isoformat(), "dm_gal_ne_2001_max": 500.0}
    assert "magnetar" in pipe.send(CHIME, chime(12, id="1", dm=332.7, **at))["reason"]
    assert pipe.send(CHIME, chime(12, id="2", dm=1400.0, **at))["outcome"] == "rejected"


def test_known_maxi_source_posts_only_for_a_magnetar(pipe):
    t = "gcn.notices.maxi.gsc.known"
    d = example(t, sorted(p.name for p in (FIX / t).iterdir())[0])
    ra, dec = overhead()
    r = pipe.send(t, d | {"id": "a", "ra": ra, "dec": dec, "trigger_time": NOW.isoformat()})
    assert r["outcome"] == "rejected" and "catalogued" in r["reason"]
    r = pipe.send(t, d | {"id": "b", "ra": SGR1935[0], "dec": SGR1935[1], "trigger_time": up(SGR1935[0]).isoformat()})
    assert r["outcome"] == "post"


def test_svom_instruments_share_one_thread_and_test_role_is_silent(pipe):
    ra, dec = overhead()

    def svom(inst, role=b'role="observation"'):
        t = f"gcn.notices.svom.voevent.{inst}"
        x = sorted((FIX / t).iterdir())[-1].read_bytes()
        import re
        x = re.sub(rb"<C1>[^<]*</C1>", b"<C1>%.4f</C1>" % ra, x)
        x = re.sub(rb"<C2>[^<]*</C2>", b"<C2>%.4f</C2>" % dec, x)
        x = re.sub(rb'(name="Alert_Seq_T0"[^>]*value=")[^"]*', rb"\g<1>2026-12-15T12:00:00Z", x)
        x = re.sub(rb'(name="Burst_Id"[^>]*value=")[^"]*', rb"\g<1>sbX", x)
        return t, x.replace(b'role="observation"', role)
    assert pipe.send(*svom("eclairs", b'role="test"'))["outcome"] == "test"
    assert pipe.send(*svom("eclairs"))["outcome"] == "post"
    assert pipe.send(*svom("mxt"))["outcome"] == "reply"


def test_upstream_text_cannot_ping(pipe):
    pipe.send(CHIME, chime(45, id="<!channel>", known_source="<!here> & co"))
    text = pipe.posts()[0]["text"]
    assert "<!" not in text and "&lt;!channel&gt;" in text


@pytest.mark.parametrize("bad", [b"", b"not json", b"[]", b"{}", b'{"id": "1", "ra": "x", "trigger_time": 5}', b"\xff\xfe"])
def test_bad_notices_are_stored_and_do_not_raise(pipe, bad):
    assert pipe.send(CHIME, bad)["outcome"] in ("parse_error", "rejected")
    assert pipe.con.execute("SELECT next_offset FROM offsets").fetchone()[0] == pipe.n + 1


def test_voevent_with_dtd_is_refused():
    with pytest.raises(parse.ParseError):
        parse.parse("gcn.notices.svom.voevent.grm", b'<!DOCTYPE x [<!ENTITY a "b">]><x/>')


# --- gravitational waves

def skymap_bytes(inside=None, level=5):
    """Multi-order map: uniform, or all probability within 10 deg of inside=(ra, dec)."""
    from astropy_healpix import healpix_to_lonlat
    n = 12 * 4 ** level
    ip = np.arange(n)
    dens = np.full(n, 1 / (4 * np.pi))
    if inside:
        lon, lat = healpix_to_lonlat(ip, 2 ** level, order="nested")
        near = sky.separation_deg(lon.deg, lat.deg, *inside) < 10
        dens = near / (near.sum() * 4 * np.pi / n)
    h = fits.BinTableHDU.from_columns([fits.Column("UNIQ", "K", array=ip + 4 * 4 ** level),
                                       fits.Column("PROBDENSITY", "D", array=dens)])
    b = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), h]).writeto(b)
    return b.getvalue()


def gw(sid="S261215ab", bns=0.0, far=1e-10, sig=True, inside=None, stage="PRELIMINARY"):
    d = example("igwn.gwalert", sorted(p.name for p in (FIX / "igwn.gwalert").iterdir())[-1])
    d = copy.deepcopy(d) | {"superevent_id": sid, "alert_type": stage}
    d["event"] |= {"time": NOW.isoformat(), "far": far, "significant": sig, "search": "AllSky",
                   "classification": {"BNS": bns, "NSBH": 0.0, "BBH": 1 - bns, "Terrestrial": 0.0},
                   "skymap": base64.b64encode(skymap_bytes(inside)).decode()}
    return d


def test_uniform_sky_map_fraction_matches_the_cap_area():
    v = sky.skymap_view(skymap_bytes(), NOW, 20.0)
    assert v.sky_fraction == pytest.approx((1 - np.sin(np.radians(20))) / 2, abs=0.01)
    assert v.area90_deg2 == pytest.approx(0.9 * 41253, rel=0.01)


def test_gw_rules(pipe):
    g, up_, down = "igwn.gwalert", overhead(), (overhead()[0], -80.0)
    assert pipe.send(g, gw("S261215aa", inside=up_))["outcome"] == "post"
    assert pipe.send(g, gw("S261215ab", inside=down))["outcome"] == "rejected"
    assert pipe.send(g, gw("S261215ac", bns=0.9, inside=down))["outcome"] == "post"
    assert pipe.send(g, gw("S261215ad", bns=0.9, far=1e-7))["outcome"] == "rejected"      # 3 per year
    assert pipe.send(g, gw("S261215ae", bns=0.9, sig=False))["outcome"] == "rejected"


@pytest.mark.parametrize("sid", ["MS261215ab", "TS261215ab", "GW-drill"])
def test_mock_gw_is_never_posted(pipe, sid):
    r = pipe.send("igwn.gwalert", gw(sid, bns=1.0, inside=overhead()))
    assert r["outcome"] == "test" and r["rule_pass"] == 1 and pipe.posts() == []
    assert len(r["raw"]) < 5000                              # the sky map is not stored


def test_combined_sky_map_is_not_stored(pipe):
    d = gw("MS261215ab") | {"external_coinc": {"combined_skymap": "A" * 900_000}}
    assert len(pipe.send("igwn.gwalert", d)["raw"]) < 5000


def test_mdc_search_with_a_real_looking_name_is_a_test(pipe):
    d = gw("S261215ab", bns=1.0)
    d["event"]["search"] = "MDC"
    assert pipe.send("igwn.gwalert", d)["outcome"] == "test"


def test_gw_reissue_is_quiet_and_retraction_is_not(pipe):
    g = "igwn.gwalert"
    assert pipe.send(g, gw(bns=0.9))["outcome"] == "post"
    assert pipe.send(g, gw(bns=0.9, stage="INITIAL"))["outcome"] == "unchanged"
    assert pipe.send(g, gw(bns=0.6, stage="UPDATE"))["outcome"] == "reply"
    assert pipe.send(g, {"superevent_id": "S261215ab", "alert_type": "RETRACTION", "event": None})["outcome"] == "reply"


# --- Slack outbox

@pytest.fixture
def live(cfg, pipe, tmp_path, monkeypatch):
    for n in ("tok", "alerts", "cands"):
        (tmp_path / n).write_text(n.upper())
    monkeypatch.setenv("CASM_SLACK_TOKEN_FILE", str(tmp_path / "tok"))
    cfg["slack"] |= {"enabled": True, "channel_file": str(tmp_path / "alerts"), "candidates_file": str(tmp_path / "cands")}
    sent, box = [], Outbox(pipe.con, cfg["slack"])
    pipe.out = box
    box.fail = False

    def fake(channel, text, thread_ts, broadcast):
        if box.fail:
            return False, "ConnectionError"
        sent.append((channel, thread_ts, broadcast))
        return True, f"ts{len(sent)}"
    monkeypatch.setattr(box, "_send", fake)
    return pipe, box, sent


def test_reply_waits_for_a_failed_main_post_then_threads(live):
    pipe, box, sent = live
    box.fail = True
    pipe.send(CHIME, chime(45, id="7"))
    pipe.send(CHIME, {"alert_type": "retraction", "id": "7", "trigger_time": NOW.isoformat()})
    box.flush()
    assert sent == [] and [p["status"] for p in pipe.posts()] == ["pending", "pending"]
    box.fail = False
    pipe.con.execute("UPDATE posts SET next_try=0")
    box.flush()
    assert sent == [("ALERTS", None, False), ("ALERTS", "ts1", True)]
    box.flush()
    assert len(sent) == 2


def test_posting_on_without_a_channel_refuses_to_start(cfg, tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("test")
    monkeypatch.setenv("CASM_SLACK_TOKEN_FILE", str(token))
    cfg["slack"] |= {"enabled": True, "channel_file": "/nonexistent"}
    with pytest.raises(SystemExit):
        Outbox(db.connect(":memory:"), cfg["slack"])


def test_event_decided_in_dry_run_is_posted_once_posting_is_on(cfg, pipe, tmp_path, monkeypatch):
    pipe.send(CHIME, chime(45, id="7"))
    (tmp_path / "c").write_text("C1")
    monkeypatch.setenv("CASM_SLACK_TOKEN_FILE", str(tmp_path / "c"))
    cfg["slack"] |= {"enabled": True, "channel_file": str(tmp_path / "c")}
    pipe.out = Outbox(pipe.con, cfg["slack"])
    assert pipe.send(CHIME, chime(46, id="7", alert_type="update"))["outcome"] == "post"


def test_rule_thresholds_come_from_the_config(cfg):
    a = parse.parse(CHIME, json.dumps(chime(45)).encode())
    cfg["rules"]["frb"]["min_snr"] = 50
    assert not rules.decide(a, sky.View(alt_deg=80, az_deg=0), cfg["rules"]).post
