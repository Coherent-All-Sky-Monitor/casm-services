"""Daily injection summary figure for the injection Slack channel.

One figure over the trailing N days of the `injections` ledger (read-only):
row 1 histograms of injected DM, FWHM and injected S/N, stacked recovered and
missed; row 2 the recovery fraction in the same bins with 1 sigma Wilson
intervals; row 3 the recovered S/N, recovered over injected S/N and the DM
error of the recovered shots. Rows still waiting for reconciliation
(`outcome` NULL) and shots that never fired are left out.

    python -m casm_t2.apps.inject_summary_plot            # post
    python -m casm_t2.apps.inject_summary_plot --dry-run  # figure only

Run by `t2-inject-summary.timer`. The channel is the injection override
(`injection_channel_file`), the token the shared T3 one.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from casm_io.site import site_path

import numpy as np

logger = logging.getLogger("t2.inject_summary")

FWHM_PER_SIGMA = 2.355
REC, MISS = "#2a6fb0", "#d1495b"
OUTCOMES_COUNTED = ("recovered", "missed_t1", "missed_t2")


def wilson(k, n, z: float = 1.0):
    """Fraction k/n with its Wilson interval at z sigma."""
    k, n = np.asarray(k, float), np.asarray(n, float)
    with np.errstate(invalid="ignore", divide="ignore"):
        p = k / n
        c = (p + z * z / (2 * n)) / (1 + z * z / n)
        h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return p, c - h, c + h


def load(db_path: str, t0: datetime, t1: datetime):
    import pandas as pd
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        df = pd.read_sql(
            "SELECT inject_utc, beam, dm, sigma_ms, inject_snr, rec_snr, rec_dm,"
            " outcome, miss_reason_code FROM injections"
            " WHERE inject_utc >= ? AND inject_utc < ? ORDER BY inject_utc",
            con, params=[t0.isoformat(), t1.isoformat()])
    finally:
        con.close()
    other = df[~df.outcome.isin(OUTCOMES_COUNTED)]
    df = df[df.outcome.isin(OUTCOMES_COUNTED)].copy()
    df["fwhm"] = FWHM_PER_SIGMA * df.sigma_ms
    df["rec"] = df.outcome == "recovered"
    return df, other


def _log_ticks(lo, hi):
    cands = [0.3, 0.5, 1, 2, 3, 5, 10, 15, 20, 30, 40, 50, 70, 100, 150, 200]
    return [c for c in cands if lo <= c <= hi]


def make_figure(df, t0: datetime, t1: datetime, out: Path) -> dict:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import ScalarFormatter

    n, k = len(df), int(df.rec.sum())
    specs = [
        ("dm", "injected DM (pc cm$^{-3}$)",
         np.linspace(min(100.0, df.dm.min()), max(900.0, df.dm.max()), 9), False),
        ("fwhm", "injected FWHM (ms)",
         np.geomspace(min(2.5, df.fwhm.min()), max(30.0, df.fwhm.max()) * 1.001, 8), True),
        ("inject_snr", "injected S/N (analytic)",
         np.geomspace(min(12.0, df.inject_snr.min()),
                      max(42.0, df.inject_snr.max()) * 1.001, 8), True),
    ]
    fig, axs = plt.subplots(3, 3, figsize=(15, 12.5), constrained_layout=True)
    for j, (col, lab, bins, logx) in enumerate(specs):
        a = axs[0, j]
        a.hist([df[col][df.rec], df[col][~df.rec]], bins=bins, stacked=True,
               color=[REC, MISS], label=[f"recovered ({k})", f"missed ({n - k})"],
               edgecolor="white", lw=0.6)
        a.set_xlabel(lab)
        a.set_ylabel("injections")
        if j == 0:
            a.legend(frameon=False)
        b = axs[1, j]
        nt, _ = np.histogram(df[col], bins)
        kr, _ = np.histogram(df[col][df.rec], bins)
        p, lo, hi = wilson(kr, nt)
        x = np.sqrt(bins[1:] * bins[:-1]) if logx else 0.5 * (bins[1:] + bins[:-1])
        ok = nt > 0
        ymin = min(0.6, float(np.floor(np.nanmin(lo[ok]) * 10) / 10)) if ok.any() else 0.6
        b.errorbar(x[ok], p[ok], yerr=np.clip([p[ok] - lo[ok], hi[ok] - p[ok]], 0, None),
                   fmt="o", color=REC, capsize=3, ms=6)
        for xi, ki, ni in zip(x[ok], kr[ok], nt[ok]):
            b.annotate(f"{ki}/{ni}", (xi, ymin + 0.015 * (1.03 - ymin) / 0.43),
                       ha="center", fontsize=9, color="0.3")
        b.axhline(k / n, color="0.6", lw=0.8, ls="--")
        b.set_ylim(ymin, 1.03)
        b.set_xlabel(lab)
        b.set_ylabel("recovery fraction")
        for ax in (a, b):
            if logx:
                ax.set_xscale("log")
                ax.set_xticks(_log_ticks(bins[0], bins[-1]))
                ax.get_xaxis().set_major_formatter(ScalarFormatter())
                ax.minorticks_off()
            ax.set_xlim(bins[0], bins[-1])

    r = df[df.rec & df.rec_snr.notna()]
    stats = {"n": n, "recovered": k}
    if len(r):
        ratio, ddm = r.rec_snr / r.inject_snr, r.rec_dm - r.dm
        stats.update(ratio_median=float(ratio.median()), ddm_median=float(ddm.median()))
        a = axs[2, 0]
        a.hist(r.rec_snr, bins=np.geomspace(min(10.0, r.rec_snr.min()),
                                            r.rec_snr.max() * 1.01, 16),
               color=REC, edgecolor="white", lw=0.6)
        a.set_xscale("log")
        a.set_xticks(_log_ticks(8, r.rec_snr.max()))
        a.get_xaxis().set_major_formatter(ScalarFormatter())
        a.minorticks_off()
        a.set_xlabel("recovered S/N (hella)")
        a = axs[2, 1]
        a.hist(ratio, bins=20, color=REC, edgecolor="white", lw=0.6)
        a.axvline(ratio.median(), color="k", lw=1)
        a.set_xlabel(f"recovered / injected S/N   (median {ratio.median():.2f})")
        a = axs[2, 2]
        a.hist(ddm, bins=20, color=REC, edgecolor="white", lw=0.6)
        a.axvline(ddm.median(), color="k", lw=1)
        a.set_xlabel("recovered - injected DM (pc cm$^{-3}$)"
                     f"   (median {ddm.median():+.2f})")
        for a in axs[2]:
            a.set_ylabel("recovered injections")
    for ax in axs.flat:
        ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle(
        f"CASM injections {t0:%Y-%m-%d %H:%M} to {t1:%Y-%m-%d %H:%M} UTC:  "
        f"{k} of {n} recovered ({100 * k / n:.1f}%)\n"
        "error bars: 1$\\sigma$ Wilson interval; dashed line: overall fraction; "
        "labels: recovered/injected per bin", fontsize=13)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return stats


def caption(df, other, stats: dict, days: float, t1: datetime) -> str:
    n, k = stats["n"], stats["recovered"]
    last = df[df.inject_utc >= (t1 - timedelta(days=1)).isoformat()]
    line = (f"*Injection summary, last {days:g} days*: {k} of {n} recovered "
            f"({100 * k / n:.1f}%); last 24 h: {int(last.rec.sum())} of {len(last)}.")
    miss = df[~df.rec]
    if len(miss):
        reasons = miss.miss_reason_code.fillna("unlabelled").value_counts()
        line += " Misses: " + ", ".join(f"{c} `{r}`" for r, c in reasons.items()) + "."
    if len(other):
        line += f" Not counted: {len(other)} (not fired or not yet reconciled)."
    return line


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=float, default=7.0)
    ap.add_argument("--db")
    ap.add_argument("--out-dir")
    ap.add_argument("--channel", default=None, help="Slack channel ID; default the injection channel")
    ap.add_argument("--dry-run", action="store_true", help="write the figure, do not post")
    args = ap.parse_args(argv)
    args.db = site_path("t2_db", override=args.db)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    t1 = datetime.now(timezone.utc)
    t0 = t1 - timedelta(days=args.days)
    df, other = load(args.db, t0, t1)
    if df.empty:
        logger.warning("no reconciled injections between %s and %s; nothing posted", t0, t1)
        return 0
    out = site_path("injection_summaries", override=args.out_dir) / f"injection_summary_{t1:%Y%m%dT%H%M}.png"
    stats = make_figure(df, t0, t1, out)
    text = caption(df, other, stats, args.days, t1)
    logger.info("wrote %s", out)
    logger.info("caption: %s", text)
    if args.dry_run:
        return 0
    from casm_t2 import inject_slack
    from casm_t3 import alerts
    channel = args.channel or inject_slack.load_channel()
    if not channel:
        logger.error("no Slack channel configured; not posted")
        return 1
    ok = alerts.post_candidate(out, text, channel=channel)
    logger.info("slack post: %s", "ok" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
