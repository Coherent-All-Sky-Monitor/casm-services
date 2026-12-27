#!/usr/bin/env python
"""Daily zenith SEFD of the CASM pol1 antennas from the Cas A and Cyg A transits, posted to Slack.

Method (casm-wiki evidence/2026-12-04/sefd-sun-dec01-04.md, "beam-corrected zenith SEFD"):
for each source, take the last two complete transits. For each baseline and channel, fit over
a window of +-HALF_WINDOW_H on the transit
    C(t) = a * B(t) * fringe(source) + b * fringe(other source) + c * fringe(Sun, if up) + static
where C is the coherence V_ij / sqrt(V_ii V_jj) and B is the Gaussian primary beam. The power is the
mean over channels of Re(a_day1 * conj(a_day2)): noise and the static drift of one day do not add
to it. sqrt(SEFD_i SEFD_j) = S / sqrt(power); per-antenna values from a log least-squares solve
on the baselines with a north-south length of MIN_NS_M or more.

The value of a report is thus the geometric mean of the two days of the two transits.
"""
import argparse, csv, json, logging, os, sys, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

from casm_io.site import site_path, site_value
import numpy as np

log = logging.getLogger("sefd_daily")

# ---- configuration -------------------------------------------------------------------------
BAND_MHZ = (452.0, 462.0)
SITE = dict(lat=37.2343, lon=-118.2834, height=1183.0)
FWHM_NS_DEG, FWHM_EW_DEG = 90.0, 48.0          # Gaussian power beam: north-south assumed, east-west measured 2026-12-04
HALF_WINDOW_H = 2.0
MIN_NS_M = 4.0                                  # shorter north-south baselines carry extra correlated signal
MIN_INTEGRATIONS = 70                           # of about 105 in a 4 h window
SETTLE_MIN = 20                                 # wait after the end of a window before it is used
SOURCES = {                                     # name: (label, RA deg, Dec deg, flux at 400 MHz in Jy, spectral index)
    "casa": ("Cas A", 350.850, 58.815, 3400.0, -0.77),
    "cyga": ("Cyg A", 299.868, 40.734, 4800.0, -0.80),
}
SLACK_API = "https://slack.com/api"
C_LIGHT = 299792458.0


# ---- sky -----------------------------------------------------------------------------------
def sky(tu):
    """ENU unit vectors, altitude and beam angles of the sources and the Sun at unix times tu."""
    from astropy.coordinates import get_sun, SkyCoord, EarthLocation, AltAz
    from astropy.time import Time
    import astropy.units as u
    site = EarthLocation(lat=SITE["lat"] * u.deg, lon=SITE["lon"] * u.deg, height=SITE["height"] * u.m)
    tt = Time(np.atleast_1d(tu), format="unix"); fr = AltAz(obstime=tt, location=site)
    out = {}
    for k in list(SOURCES) + ["sun"]:
        c = get_sun(tt) if k == "sun" else SkyCoord(SOURCES[k][1] * u.deg, SOURCES[k][2] * u.deg)
        a = c.transform_to(fr)
        enu = np.stack([np.cos(a.alt.rad) * np.sin(a.az.rad), np.cos(a.alt.rad) * np.cos(a.az.rad), np.sin(a.alt.rad)], 1)
        out[k] = dict(alt=a.alt.deg, enu=enu, ew=np.rad2deg(np.arcsin(-enu[:, 0])), ns=np.rad2deg(np.arcsin(enu[:, 1])))
    return out


def last_transits(key, now, n=2):
    """Unix times of the last n upper transits whose window is complete at time now."""
    t = np.arange(now - 80 * 3600, now, 60.0); alt = sky(t)[key]["alt"]
    pk = [i for i in range(1, len(t) - 1) if alt[i] >= alt[i - 1] and alt[i] > alt[i + 1] and alt[i] > 20]
    ok = [t[i] for i in pk if t[i] + HALF_WINDOW_H * 3600 + SETTLE_MIN * 60 < now]
    return ok[-n:]


# ---- data ----------------------------------------------------------------------------------
def packet_indices():
    return [int(i) for i in site_value("sefd_inputs").split(",")]


def load_layout():
    return {int(r["packet_idx"]): r for r in csv.DictReader(open(site_path("layout_csv"))) if r["pos_type"] == "antenna"}


def check_inputs(inputs, lay):
    """Refuse a sefd_inputs list that the fit cannot use.

    Two inputs at one position make a baseline of zero length. The source, the
    other source and the static term are then the same, and the fit is singular.
    """
    unknown = [i for i in inputs if i not in lay]
    if unknown:
        raise ValueError(f"sefd_inputs {unknown} have no antenna in the layout")
    pols = {}
    for i in inputs:
        pols.setdefault(lay[i].get("pol", ""), []).append(i)
    if len(pols) > 1:
        raise ValueError(f"sefd_inputs must have one polarization, not {pols}")
    seen = {}
    for i in inputs:
        position = tuple(float(lay[i][c]) for c in "xyz")
        if position in seen:
            raise ValueError(f"sefd_inputs {seen[position]} and {i} have the same position")
        seen[position] = i


def file_inputs(inputs, lay):
    """Where the visibility files hold the inputs: vis_index, or packet_idx in a layout without it."""
    return [int(lay[i].get("vis_index") or i) for i in inputs]


def read_window(t0, t1, lay):
    inputs = file_inputs(packet_indices(), lay)
    from casm_io.correlator import read_visibilities, load_format
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    r = read_visibilities(iso(t0), iso(t1), data_dir=str(site_path("vis_dir")), fmt=load_format("layout_64ant"), inputs=inputs,
                          freq_range_mhz=BAND_MHZ, verbose=False)
    return r.vis, np.asarray(r.freq_mhz, float), np.asarray(r.time_unix, float)


def fit_window(key, ttr, lay):
    """Fit one transit. Returns dict(a=(nch,nbl) complex amplitude, auto_db=(n,), nint, nuis) or None."""
    inputs = packet_indices()
    n = len(inputs); kk = lambda i, j: i * n - i * (i - 1) // 2 + (j - i)
    try:
        V, f, tu = read_window(ttr - HALF_WINDOW_H * 3600, ttr + HALF_WINDOW_H * 3600, lay)
    except Exception as exc:                                     # no data for this window
        log.warning("%s: read failed for transit %s: %s", key, datetime.fromtimestamp(ttr, timezone.utc), exc); return None
    auto = np.stack([np.abs(V[:, :, kk(i, i)]) for i in range(n)], -1)                      # (nt, nch, n)
    good_t = np.isfinite(auto).all((1, 2)) & (np.median(auto, 1) > 0).all(1)
    if good_t.sum() < MIN_INTEGRATIONS:
        log.warning("%s: only %d good integrations at transit %s", key, good_t.sum(), datetime.fromtimestamp(ttr, timezone.utc)); return None
    V, tu, auto = V[good_t], tu[good_t], auto[good_t]
    pairs = [(x, y) for x in range(n) for y in range(x + 1, n)]
    pos = np.array([[float(lay[a]["x"]), float(lay[a]["y"]), float(lay[a]["z"])] for a in inputs]); bl = np.array([pos[x] - pos[y] for x, y in pairs])
    with np.errstate(divide="ignore", invalid="ignore"):
        C = np.stack([V[:, :, kk(x, y)] / np.sqrt(auto[:, :, x] * auto[:, :, y]) for x, y in pairs], -1)
    C = np.nan_to_num(C).astype(np.complex128)
    s = sky(tu); fhz = f * 1e6
    steer = lambda k: np.exp(-2j * np.pi * fhz[None, :, None] * (s[k]["enu"] @ bl.T)[:, None, :] / C_LIGHT)   # (nt, nch, nbl)
    beam = np.exp(-4 * np.log(2) * ((s[key]["ns"] / FWHM_NS_DEG) ** 2 + (s[key]["ew"] / FWHM_EW_DEG) ** 2))
    cols = [beam[:, None, None] * steer(key)]; nuis = []
    for k in SOURCES:
        if k != key and s[k]["alt"].max() > 5: cols.append(steer(k)); nuis.append(k)
    if s["sun"]["alt"].max() > 2: cols.append(steer("sun")); nuis.append("sun")
    cols.append(np.ones_like(cols[0])); nuis.append("static")
    M = np.stack(cols, -1)
    G = np.einsum("tcbk,tcbl->cbkl", M.conj(), M); rhs = np.einsum("tcbk,tcb->cbk", M.conj(), C)
    a = np.einsum("cbkl,cbl->cbk", np.linalg.inv(G), rhs)[..., 0]
    return dict(a=a, auto_db=10 * np.log10(np.median(auto, (0, 1))), nint=int(good_t.sum()), nuis=nuis, bl=bl, f=f,
                beam_mean=float(beam.mean()), sun_alt_max=float(s["sun"]["alt"].max()))


def chan_ok(a):
    p = np.abs(a) ** 2; md = np.median(p, 0)
    return np.abs(p - md) < 5 * 1.4826 * np.median(np.abs(p - md), 0) + 1e-15


def solve_source(key, now, lay):
    """SEFD of one source from its last two complete transits."""
    inputs = packet_indices()
    lab, _, _, s400, alpha = SOURCES[key]; tr = last_transits(key, now)
    res = dict(source=key, label=lab, ok=False, transits=[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M") for t in tr])
    fits = [fit_window(key, t, lay) for t in tr]
    if len(fits) < 2 or any(x is None for x in fits):
        res["reason"] = "no complete data for the last two transits"; return res
    a1, a2 = fits[0]["a"], fits[1]["a"]; g = chan_ok(a1) & chan_ok(a2); bl = fits[0]["bl"]; n = len(inputs)
    z = np.nanmean(np.where(g, a1 * np.conj(a2), np.nan), 0); P = z.real
    P1 = np.nanmean(np.where(g, np.abs(a1) ** 2, np.nan), 0)
    flux = s400 * (float(np.mean(fits[0]["f"])) / 400.0) ** alpha
    long = np.abs(bl[:, 1]) >= MIN_NS_M; ok = long & (P > 0)
    pairs = [(x, y) for x in range(n) for y in range(x + 1, n)]
    A = np.zeros((len(pairs), n))
    for r, (x, y) in enumerate(pairs): A[r, x] = A[r, y] = 0.5
    seen = A[ok].sum(0) > 0
    xs, *_ = np.linalg.lstsq(A[ok][:, seen], 0.5 * np.log(P[ok]), rcond=None)
    sefd = np.full(n, np.nan); sefd[seen] = flux * 1e-6 / np.exp(xs)
    pair = flux * 1e-6 / np.sqrt(P[ok])
    res.update(ok=True, flux_jy=flux, sefd_mjy=sefd.tolist(), median_mjy=float(np.nanmedian(sefd)), pair_median_mjy=float(np.median(pair)),
               pair_16_84=[float(v) for v in np.percentile(pair, [16, 84])], n_baselines=int(ok.sum()), n_long=int(long.sum()),
               phase_rms_deg=float(np.rad2deg(np.std(np.angle(z[long])))), cross_over_single=float(np.median(P[long] / P1[long])),
               nint=[fits[0]["nint"], fits[1]["nint"]], nuisance=fits[1]["nuis"], beam_mean=fits[1]["beam_mean"],
               sun_alt_max=fits[1]["sun_alt_max"], auto_db=fits[1]["auto_db"].tolist())
    res["quality"] = "ok" if (res["n_baselines"] >= 0.6 * res["n_long"] and res["phase_rms_deg"] < 50) else "poor"
    return res


# ---- products ------------------------------------------------------------------------------
def write_history(run, results, lay):
    inputs = packet_indices()
    out = site_path("sefd_dir")
    out.mkdir(parents=True, exist_ok=True)
    ant = out / "history_antennas.csv"; summ = out / "history_summary.csv"
    new = not ant.exists()
    with ant.open("a") as fh:
        if new: fh.write("run_utc,source,transit_1_utc,transit_2_utc,input,antenna,station,sefd_zenith_mjy,auto_db\n")
        for r in results:
            if not r["ok"]: continue
            for k, i in enumerate(inputs):
                fh.write(f"{run},{r['source']},{r['transits'][0]},{r['transits'][1]},{i},{lay[i]['antenna']},{lay[i]['row']}{lay[i]['col']},{r['sefd_mjy'][k]:.3f},{r['auto_db'][k]:.2f}\n")
    new = not summ.exists()
    with summ.open("a") as fh:
        if new: fh.write("run_utc,source,transit_1_utc,transit_2_utc,median_mjy,pair_median_mjy,n_baselines,phase_rms_deg,cross_over_single,quality,nuisance\n")
        for r in results:
            if not r["ok"]: continue
            fh.write(f"{run},{r['source']},{r['transits'][0]},{r['transits'][1]},{r['median_mjy']:.3f},{r['pair_median_mjy']:.3f},{r['n_baselines']},{r['phase_rms_deg']:.1f},{r['cross_over_single']:.2f},{r['quality']},{'+'.join(r['nuisance'])}\n")


def previous(source, before_transit):
    """Per-input SEFD and autos of the last earlier report of this source: {input: (sefd, auto)}."""
    p = site_path("sefd_dir") / "history_antennas.csv"
    if not p.exists(): return {}
    rows = [r for r in csv.DictReader(p.open()) if r["source"] == source and r["transit_2_utc"] < before_transit]
    if not rows: return {}
    last = max(r["transit_2_utc"] for r in rows)
    return {int(r["input"]): (float(r["sefd_zenith_mjy"]), float(r["auto_db"])) for r in rows if r["transit_2_utc"] == last}


def make_figure(run, results, lay, path):
    inputs = packet_indices()
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt, matplotlib.dates as md
    col = {"casa": "#b9770e", "cyga": "#7d3c98"}; mk = {"casa": "o", "cyga": "s"}
    good = [r for r in results if r["ok"]]
    fig, ax = plt.subplots(1, 2, figsize=(15, 5.6), gridspec_kw=dict(width_ratios=[1.7, 1]))
    if good:
        ref = np.nanmean([np.log(np.array(r["sefd_mjy"])) for r in good], 0); o = np.argsort(ref); x = np.arange(len(o))
        for off, r in zip((-0.14, 0.14), good):
            v = np.array(r["sefd_mjy"]); k = r["source"]
            ax[0].plot(x + off, v[o], mk[k], color=col[k], ms=7, label=f"{r['label']}, transits {r['transits'][0][5:]} and {r['transits'][1][5:]} UTC: median {r['median_mjy']:.1f} MJy")
            pv = previous(k, r["transits"][1])
            if pv: ax[0].plot(x + off, [pv.get(inputs[i], (np.nan,))[0] for i in o], mk[k], color=col[k], mfc="none", ms=7, alpha=0.6, label=f"{r['label']}, report before")
        ax[0].set_xticks(x); ax[0].set_xticklabels([f"{lay[inputs[i]]['antenna']}\n{lay[inputs[i]]['row']}{lay[inputs[i]]['col']}" for i in o], fontsize=8)
    ax[0].set_yscale("log"); ax[0].set_yticks([0.5, 1, 2, 5, 10]); ax[0].set_yticklabels(["0.5", "1", "2", "5", "10"])
    ax[0].set_ylabel("SEFD at zenith (MJy), one polarization"); ax[0].set_xlabel("antenna / station"); ax[0].grid(axis="y", which="both", alpha=0.25); ax[0].legend(fontsize=8, loc="upper left")
    ax[0].set_title(f"Per-antenna SEFD at zenith, pol1, {BAND_MHZ[0]:.0f}-{BAND_MHZ[1]:.0f} MHz, beam corrected", fontsize=10)
    p = site_path("sefd_dir") / "history_summary.csv"
    if p.exists():
        rows = list(csv.DictReader(p.open()))
        for k in SOURCES:
            rr = {r["transit_2_utc"]: r for r in rows if r["source"] == k}                     # one point for each transit
            if not rr: continue
            t = [datetime.strptime(q, "%Y-%m-%d %H:%M") for q in sorted(rr)]
            ax[1].plot(t, [float(rr[q]["median_mjy"]) for q in sorted(rr)], mk[k] + "-", color=col[k], ms=5, lw=1, label=f"{SOURCES[k][0]}, median of the antennas")
            ax[1].plot(t, [float(rr[q]["pair_median_mjy"]) for q in sorted(rr)], mk[k] + "--", color=col[k], mfc="none", ms=5, lw=0.8, label=f"{SOURCES[k][0]}, median of the baseline pairs")
        ax[1].xaxis.set_major_locator(md.AutoDateLocator(minticks=3, maxticks=8)); ax[1].xaxis.set_major_formatter(md.DateFormatter("%b %d"))
    ax[1].set_ylabel("SEFD at zenith (MJy)"); ax[1].set_xlabel("UTC date of the second transit"); ax[1].grid(alpha=0.25); ax[1].legend(fontsize=8); ax[1].set_ylim(bottom=0)
    ax[1].set_title("History of the medians", fontsize=10)
    fig.suptitle(f"CASM daily SEFD from Cas A and Cyg A, report of {run} UTC", fontsize=12)
    fig.tight_layout(); fig.savefig(path, dpi=130); plt.close(fig)


def make_text(run, results, lay):
    inputs = packet_indices()
    L = [f"*CASM daily SEFD* (zenith, one polarization, pol1, {len(inputs)} antennas, {BAND_MHZ[0]:.0f}-{BAND_MHZ[1]:.0f} MHz, beam corrected)"]
    for r in results:
        if not r["ok"]:
            L.append(f"- *{r['label']}*: no value ({r['reason']}; transits {', '.join(r['transits']) or 'none'})"); continue
        note = "" if r["quality"] == "ok" else "  :warning: poor fit, do not use"
        sun = ", Sun up (fitted and removed)" if "sun" in r["nuisance"] else ""
        L.append(f"- *{r['label']}*: median *{r['median_mjy']:.1f} MJy* per antenna, {r['pair_median_mjy']:.1f} MJy per baseline pair "
                 f"(transits {r['transits'][0][5:]} and {r['transits'][1][5:]} UTC{sun}; {r['n_baselines']}/{r['n_long']} baselines, day-to-day phase rms {r['phase_rms_deg']:.0f} deg){note}")
    good = [r for r in results if r["ok"]]
    if good:
        ref = np.exp(np.nanmean([np.log(np.array(r["sefd_mjy"])) for r in good], 0)); o = np.argsort(ref)
        nm = lambda i: f"{lay[inputs[i]]['row']}{lay[inputs[i]]['col']} {ref[i]:.1f}"
        L.append(f"- Best: {', '.join(nm(i) for i in o[:3])} MJy. Worst: {', '.join(nm(i) for i in o[::-1][:3])} MJy.")
        ch = []
        for r in good:
            pv = previous(r["source"], r["transits"][1])
            for k, i in enumerate(inputs):
                if i in pv:
                    d = r["auto_db"][k] - pv[i][1]
                    if abs(d) >= 2: ch.append(f"{lay[i]['row']}{lay[i]['col']} autocorrelation {d:+.1f} dB ({r['label']} window)")
        if ch: L.append("- Changes since the report before: " + "; ".join(sorted(set(ch))) + ".")
    L.append("_Each value is the product of two transits, so it is a mean of the two days. Per-antenna values are good to a factor 1.5; the medians are better. "
             "Method: casm-wiki `sefd-daily-bot.md`._")
    return "\n".join(L)


# ---- Slack ---------------------------------------------------------------------------------
def slack_post(text, png):
    """Text to the primary channel (fallback: shared channel), then the figure in the thread. Returns the channel used."""
    import requests
    primary = site_value("sefd_channel")
    primary_id = site_path("sefd_channel_file")
    fallback_id = site_path("slack_channel_file")
    tok = site_path("slack_token_file").read_text().split()[0]; H = {"Authorization": f"Bearer {tok}"}
    first = lambda p: (p.read_text().split() or [None])[0] if p.exists() else None
    targets = [(first(primary_id) or primary, "#" + primary, ""), (first(fallback_id), "the fallback channel", f"\n_(Posted here: the bot is not a member of #{primary}.)_")]
    for ch, name, extra in targets:
        if not ch: continue
        d = requests.post(f"{SLACK_API}/chat.postMessage", headers=H, json={"channel": ch, "text": text + extra, "unfurl_links": False}, timeout=20).json()
        if d.get("ok"): break
        log.warning("slack post to %s failed: %s", name, d.get("error"))
    else:
        raise RuntimeError("no Slack channel accepted the message")
    cid, ts = d["channel"], d["ts"]; log.info("posted the text to %s (%s)", name, cid)
    if name == "#" + primary and not primary_id.exists(): primary_id.write_text(cid + "\n")
    d1 = requests.get(f"{SLACK_API}/files.getUploadURLExternal", headers=H, params={"filename": png.name, "length": png.stat().st_size}, timeout=20).json()
    if not d1.get("ok"): raise RuntimeError(f"getUploadURLExternal: {d1.get('error')}")
    with png.open("rb") as fh: requests.post(d1["upload_url"], files={"file": fh}, timeout=60).raise_for_status()
    d3 = requests.post(f"{SLACK_API}/files.completeUploadExternal", headers=H, json={"files": [{"id": d1["file_id"], "title": png.stem}], "channel_id": cid, "thread_ts": ts}, timeout=20).json()
    if not d3.get("ok"): raise RuntimeError(f"completeUploadExternal: {d3.get('error')}")
    return name


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--no-slack", action="store_true", help="compute and write the products, do not post")
    ap.add_argument("--now", help="UTC time to run as (YYYY-MM-DDTHH:MM), for tests and back-fill")
    ap.add_argument("--no-history", action="store_true", help="do not append to the history files")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    now = datetime.strptime(a.now, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).timestamp() if a.now else time.time()
    run = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M"); lay = load_layout()
    check_inputs(packet_indices(), lay)
    results = [solve_source(k, now, lay) for k in SOURCES]
    for r in results: log.info("%s", {k: v for k, v in r.items() if k not in ("sefd_mjy", "auto_db")})
    out = site_path("sefd_dir")
    out.mkdir(parents=True, exist_ok=True); stem = out / ("sefd_daily_" + run.replace(" ", "_").replace(":", "").replace("-", ""))
    text = make_text(run, results, lay)                       # before the history is written: "report before" must not be this one
    png = stem.with_suffix(".png"); 
    if not a.no_history: write_history(run, results, lay)
    make_figure(run, results, lay, png)
    stem.with_suffix(".json").write_text(json.dumps(dict(run_utc=run, results=results), indent=1))
    print(text)
    if not a.no_slack:
        log.info("posted to %s", slack_post(text, png))
    return 0 if any(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
