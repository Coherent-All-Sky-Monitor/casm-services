"""T1 stream monitoring: are all eight Hella streams alive, and what did they find.

Two sources, both read-only from this module's point of view:

* the Hella gulp ledger (:mod:`casm_monitor.hella_log`), one row per gulp per
  stream tailed out of ``bf_proc_hella.log``. This is the only source that
  knows a stream ran at all;
* the ``cand_bins`` table written by the search collector, which only holds
  rows for gulps that emitted candidates.

A gulp present in the ledger with no ``cand_bins`` row is an EMPTY gulp, the
normal healthy state. A time bin with no ledger row is "no gulp recorded",
which is the condition worth alarming on.

The two sources carry different clocks: ``cand_bins.gulp_ts`` is the data clock
(``utc_start + samp * tsamp``), the ledger timestamp is the log wall clock when
the gulp finished. They are never matched gulp to gulp, only counted per bin.
"""
from __future__ import annotations

import gzip
import io
import hashlib
import json
import math
import os
import re
import sqlite3
import statistics
import threading
import tempfile
import time
from collections import OrderedDict
from typing import Literal
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from casm_io.site import site_value

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import Response, FileResponse

from ..collectors.search import DM_EDGES, WIDTH_EDGES
from .. import hella_log
from ..util import iso
from . import json_parts
from .movie_transport import etag_matches, not_modified
from .pictures import PICTURES
from .search import window

MAX_ROWS = 700000
BATCH_ROWS = 8192
QUERY_BUDGET_S = 8.0
TIME_BINS = 480
N_STREAMS = hella_log.N_STREAMS
REFRESH_S = 300
CACHE_TTL_S = 300
# The Overview activity strip follows the live streams more closely.
ACTIVITY_TTL_S = 120
LOCAL_TZ = "America/Los_Angeles"
# Gzip replies kept per cached result: 8 results x 4 variants x 512 KiB caps
# the cache at 16 MiB; a 24 h view encodes to about 90 KB.
REPLY_CACHE_MAX_BYTES = 512 * 1024
# Liveness thresholds on the age of a stream's newest ledger gulp.
OK_AGE_S = 60.0
LATE_AGE_S = 600.0

EMPTY_COLOR = "#f5f7f9"
MISSING_COLOR = "#cbd2da"
CAP_COLOR = "#c53030"
FG = "#30343b"
SPINE = "#68717c"
TITLE = "#20252b"
HIST_COLOR = "#456a9a"

_PLOT_LOCK = threading.Lock()


def node_of(stream: int) -> str:
    return site_value("primary_label" if stream < 4 else "secondary_label")


def _bin_index(stamp: float, start: float, end: float) -> int:
    return min(TIME_BINS - 1, max(0, int((stamp - start) / (end - start) * TIME_BINS)))


def _histogram_batch(rows, column, width):
    """Decode stored integer histograms together without changing their bins."""
    values = np.asarray(json.loads('[' + ','.join(row[column] for row in rows) + ']'), dtype=np.int64)
    if values.shape != (len(rows), width):
        raise ValueError("Stored histogram shape differs from collector contract")
    return values


def _read_timeout():
    return HTTPException(503, "Search history could not finish loading within its time limit. "
                        "Retry or select a shorter interval. No partial counts were plotted.",
                        headers={"Retry-After": "30"})


def stream_rows(ledger_db, cand_counts_last_hour, *, end: float, read_unix=None):
    """Per-stream liveness from the ledger, with the hour's empty fraction.

    Age is measured against the last log read, not wall clock: between ticks
    every stream's wall-clock age grows with the tick interval, which would
    read as "late" on a healthy array.
    """
    hour_start = end - 3600.0
    reference = end if read_unix is None else read_unix
    last = hella_log.read_last_gulps(ledger_db, end)
    walls: dict[int, list[float]] = {k: [] for k in range(N_STREAMS)}
    gulps = [0] * N_STREAMS
    caps = [0] * N_STREAMS
    for stamp, stream, wall_s, cap_hit in hella_log.read_gulps(ledger_db, hour_start, end):
        if not 0 <= stream < N_STREAMS:
            continue
        gulps[stream] += 1
        caps[stream] += int(cap_hit or 0)
        if wall_s is not None:
            walls[stream].append(float(wall_s))
    rows = []
    for stream in range(N_STREAMS):
        newest = last.get(stream)
        age = None if newest is None else max(0.0, reference - newest)
        if age is None:
            status = "unknown"
        elif age < OK_AGE_S:
            status = "ok"
        elif age < LATE_AGE_S:
            status = "late"
        else:
            status = "silent"
        # cand_bins only has rows for gulps that emitted; the rest were empty.
        emitted = min(gulps[stream], cand_counts_last_hour.get(stream, 0))
        rows.append({
            "stream": stream, "node": node_of(stream),
            "last_gulp_unix": newest, "last_gulp_age_s": age,
            "gulps_last_hour": gulps[stream],
            "expected_gulps_per_hour": hella_log.EXPECTED_GULPS_PER_HOUR,
            "empty_fraction_last_hour": (None if not gulps[stream]
                                         else (gulps[stream] - emitted) / gulps[stream]),
            "cap_hits_last_hour": caps[stream],
            "median_wall_s_last_hour": (statistics.median(walls[stream]) if walls[stream] else None),
            "status": status,
        })
    return rows


def build_t1(reader, *, t0=None, t1=None, ledger_db=None, activity_only=False):
    end_arg = str(time.time()) if t1 is None else t1
    start, end = window(t0, end_arg)
    if t0 is None:
        start = end - 86400
    if not math.isfinite(start) or not math.isfinite(end) or end - start > 7 * 86400:
        raise HTTPException(400, "T1 windows must be finite and at most seven days")
    edges = np.linspace(start, end, TIME_BINS + 1)
    beam = None if activity_only else np.zeros((TIME_BINS, 512), dtype=np.int64)
    dm = None if activity_only else np.zeros((TIME_BINS, len(DM_EDGES) - 1), dtype=np.int64)
    widths = None if activity_only else np.zeros(len(WIDTH_EDGES) - 1, dtype=np.int64)
    cands = np.zeros((TIME_BINS, N_STREAMS), dtype=np.int64)
    cand_bin_rows = np.zeros((TIME_BINS, N_STREAMS), dtype=np.int64)
    result = {"status": "unavailable", "t0": iso(start), "t1": iso(end),
              "source": str(reader.db_path), "source_table": "cand_bins", "row_budget": MAX_ROWS,
              "refresh_s": REFRESH_S}

    # -- ledger: gulps and cap hits per bin -----------------------------
    gulps = np.zeros((TIME_BINS, N_STREAMS), dtype=np.int64)
    cap_hits = np.zeros((TIME_BINS, N_STREAMS), dtype=np.int64)
    ledger_rows = hella_log.read_gulps(ledger_db, start, end)
    if ledger_rows:
        # _bin_index for every row at once: same float expression, truncation and clip.
        stamps = np.fromiter((r[0] for r in ledger_rows), dtype=np.float64, count=len(ledger_rows))
        streams = np.fromiter((r[1] for r in ledger_rows), dtype=np.int64, count=len(ledger_rows))
        capped = np.fromiter((int(r[3] or 0) for r in ledger_rows), dtype=np.int64, count=len(ledger_rows))
        keep = (streams >= 0) & (streams < N_STREAMS)
        indices = np.clip(((stamps[keep] - start) / (end - start) * TIME_BINS).astype(np.int64), 0, TIME_BINS - 1)
        np.add.at(gulps, (indices, streams[keep]), 1)
        np.add.at(cap_hits, (indices, streams[keep]), capped[keep])
    info = hella_log.ledger_info(ledger_db)
    tick = info["last_tick_unix"]
    result["ledger"] = {"status": info["status"], "rows_in_window": len(ledger_rows),
                        "newest_unix": info["newest_unix"], "log_path": info["log_path"],
                        "watermark_offset": info["watermark_offset"],
                        "last_tick_unix": tick,
                        "read_age_s": None if tick is None else max(0.0, time.time() - tick)}

    # -- candidate bins --------------------------------------------------
    n_rows = 0
    deadline = time.monotonic() + QUERY_BUDGET_S
    first = last = None
    hour_counts: dict[int, int] = {}
    try:
        connection = sqlite3.connect(Path(reader.db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            columns = "gulp_ts, job, n" if activity_only else "gulp_ts, job, n, dm_hist, width_hist, beam_counts"
            cursor = connection.execute(f"SELECT {columns} FROM cand_bins "
                                        "WHERE gulp_ts >= ? AND gulp_ts <= ? ORDER BY gulp_ts DESC LIMIT ?",
                                        (start, end, MAX_ROWS + 1))
            while rows := cursor.fetchmany(min(BATCH_ROWS, MAX_ROWS - n_rows + 1)):
                if n_rows + len(rows) > MAX_ROWS:
                    raise HTTPException(422, "Search interval exceeds the record limit. Select a shorter interval. "
                                        "No partial counts were plotted.")
                if time.monotonic() > deadline:
                    raise _read_timeout()
                stamps = np.fromiter((r[0] for r in rows), dtype=np.float64, count=len(rows))
                streams = np.fromiter((r[1] for r in rows), dtype=np.int64, count=len(rows))
                counts = np.fromiter((r[2] for r in rows), dtype=np.int64, count=len(rows))
                if np.any((streams < 0) | (streams >= N_STREAMS)):
                    raise ValueError("Invalid stored stream index")
                indices = np.clip(((stamps - start) / (end - start) * TIME_BINS).astype(np.int64),
                                  0, TIME_BINS - 1)
                # add.at sums repeated indices exactly, including streams in
                # the same time bin. Integer counts never pass through floats.
                if not activity_only:
                    d = _histogram_batch(rows, 3, dm.shape[1])
                    w = _histogram_batch(rows, 4, widths.size)
                    b = _histogram_batch(rows, 5, 64)
                    np.add.at(dm, indices, d)
                    widths += w.sum(axis=0)
                    np.add.at(beam.reshape(TIME_BINS, N_STREAMS, 64), (indices, streams), b)
                np.add.at(cands, (indices, streams), counts)
                np.add.at(cand_bin_rows, (indices, streams), 1)
                n_rows += len(rows)
                first = float(stamps.min()) if first is None else min(first, float(stamps.min()))
                last = float(stamps.max()) if last is None else max(last, float(stamps.max()))
            hour_counts = {int(s): int(c) for s, c in connection.execute(
                "SELECT job, count(*) FROM cand_bins WHERE gulp_ts >= ? AND gulp_ts <= ? GROUP BY job",
                (end - 3600.0, end))}
        finally:
            connection.close()
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        if isinstance(exc, sqlite3.OperationalError) and str(exc) == "interrupted":
            raise _read_timeout() from exc
        result["reason"] = f"Search-bin evidence unavailable: {exc}"
        result["streams"] = stream_rows(ledger_db, {}, end=end, read_unix=tick)
        return result

    # A bin is quiet when streams ran there but nothing was emitted.
    quiet = (gulps.sum(axis=1) > 0) & (cand_bin_rows.sum(axis=1) == 0)
    result.update(status="ok" if n_rows else "empty",
                  n_bin_rows=n_rows, n_candidates=int(cands.sum()),
                  first_data_utc=iso(first) if first is not None else None,
                  last_data_utc=iso(last) if last is not None else None,
                  time_edges_unix=edges.tolist(), time_bin_seconds=(end - start) / TIME_BINS,
                  streams=stream_rows(ledger_db, hour_counts, end=end, read_unix=tick),
                  activity={"gulps": gulps.tolist(), "cands": cands.tolist(),
                            "gulps_with_cands": cand_bin_rows.tolist(),
                            "cap_hits": cap_hits.tolist()},
                  quiet_bins=quiet.tolist())
    if activity_only:
        # These distributions were not read. Never publish fabricated zero counts.
        result['activity_only'] = True
    else:
        result.update(beam_time_counts=beam.tolist(), dm_time_counts=dm.tolist(),
                      dm_edges=DM_EDGES, width_edges=WIDTH_EDGES,
                      dm_counts=dm.sum(axis=0).tolist(), width_counts=widths.tolist(),
                      width_units="Hella width index, not FWHM")
    return result


def _style(ax) -> None:
    ax.set_facecolor("white")
    ax.tick_params(colors=FG, labelsize=9, width=.6, length=3)
    ax.xaxis.label.set_color(FG)
    ax.yaxis.label.set_color(FG)
    ax.title.set_color(TITLE)
    for spine in ax.spines.values():
        spine.set_color(SPINE)
        spine.set_linewidth(.6)


def _time_axis(ax, data, mdates, zone, *, compact=False) -> None:
    ax.xaxis_date()
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(tz=zone, minticks=4 if compact else 7, maxticks=7 if compact else 11))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d\n%H:%M", tz=zone))
    ax.set_xlabel("Time (UTC)" if data.get("time_tz") == "UTC" else "Time (OVRO local · PDT/PST)")
    ax.grid(axis="x", color="#6b7682", linewidth=.35, alpha=.25)


def _blank(ax, message: str) -> None:
    ax.text(.5, .5, message, color=FG, ha="center", va="center", fontsize=10, transform=ax.transAxes)
    ax.set_xticks([])
    ax.set_yticks([])


def render_t1(data, *, compact=False, hover=None):
    """Render unchanged PNG pixels; optionally export the final axes geometry.

    Bounds use top-left image coordinates, normalized to the entire PNG. Read
    them after savefig so constrained layout and its output DPI are accounted for.
    Counts stay in the existing response arrays, not a second numeric payload.
    """
    from matplotlib import rc_context
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import LinearSegmentedColormap, ListedColormap, LogNorm
    from matplotlib.patches import Patch
    from matplotlib.ticker import MaxNLocator, StrMethodFormatter
    import matplotlib.dates as mdates

    zone = ZoneInfo(data.get("time_tz", "America/Los_Angeles"))
    bin_seconds = data.get("time_bin_seconds", 180.0)
    interval = f"{bin_seconds / 60:g} min" if bin_seconds >= 60 else f"{bin_seconds:g} s"
    count_colors = LinearSegmentedColormap.from_list(
        "candidate_counts", ["#ded3ee", "#b39bce", "#8a65ad", "#60378a", "#39135f"])
    with _PLOT_LOCK, rc_context({"font.family": "DejaVu Sans", "font.size": 9,
                                "axes.titlesize": 11, "axes.labelsize": 10,
                                "text.color": FG, "axes.labelcolor": FG,
                                "xtick.color": FG, "ytick.color": FG}):
        fig = Figure(figsize=(9, 3.8) if compact else (13, 12.5), layout="constrained", facecolor="white")
        FigureCanvasAgg(fig)
        grid = fig.add_gridspec(1 if compact else 4, 2, height_ratios=[1] if compact else [1.6, 2.4, 2.0, 1.4],
                                width_ratios=[1, .05])
        act_ax = fig.add_subplot(grid[0, 0])
        act_cax = fig.add_subplot(grid[0, 1])
        beam_ax = dm_ax = width_ax = dmhist_ax = beam_cax = dm_cax = None
        if not compact:
            beam_ax = fig.add_subplot(grid[1, 0])
            beam_cax = fig.add_subplot(grid[1, 1])
            dm_ax = fig.add_subplot(grid[2, 0])
            dm_cax = fig.add_subplot(grid[2, 1])
            hist = grid[3, :].subgridspec(1, 2)
            width_ax = fig.add_subplot(hist[0, 0])
            dmhist_ax = fig.add_subplot(hist[0, 1])
        for ax in ((act_ax,) if compact else (act_ax, beam_ax, dm_ax, width_ax, dmhist_ax)):
            _style(ax)
        for cax in ((act_cax,) if compact else (act_cax, beam_cax, dm_cax)):
            cax.set_axis_off()

        has_time = "time_edges_unix" in data
        times = (mdates.date2num([datetime.fromtimestamp(t, timezone.utc)
                                  for t in data["time_edges_unix"]]) if has_time else None)
        streams = data.get("streams") or []
        ledger_live = any(row["last_gulp_unix"] is not None for row in streams)
        gulps = np.asarray(data["activity"]["gulps"], dtype=float) if has_time else None
        if has_time:
            counts = np.asarray(data["activity"]["cands"], dtype=float)
            beams = np.asarray(data.get("beam_time_counts", [[0]]), dtype=float).T
            # Display DM >= 10; retain the original low-DM bucket in the API.
            values = np.asarray(data.get("dm_time_counts", [[0, 0]]), dtype=float)[:, 1:]
            count_max = max(2, counts.max(), beams.max(), values.max())
            count_ticks = [1.0]
            for tick in 10.0 ** np.arange(1, math.floor(math.log10(count_max)) + 1):
                if (math.log10(count_max / tick) / math.log10(count_max) >= .12
                        and math.log10(tick / count_ticks[-1]) / math.log10(count_max) >= .12):
                    count_ticks.append(tick)
            count_ticks.append(count_max)
            count_norm = LogNorm(vmin=1, vmax=count_max)
        for ax in ((act_ax,) if compact else (act_ax, beam_ax, dm_ax)):
            ax.set_facecolor(MISSING_COLOR)

        # -- 1: gulp activity --------------------------------------------
        if not has_time:
            _blank(act_ax, "No Hella log ledger yet" if not ledger_live
                   else "Search evidence unavailable")
        else:
            activity = data["activity"]
            caps = np.asarray(activity["cap_hits"], dtype=np.int64)
            edges_y = np.arange(N_STREAMS + 1)
            act_ax.pcolormesh(times, edges_y,
                              np.ma.masked_where((gulps.T <= 0) | (counts.T > 0), gulps.T),
                              cmap=ListedColormap([EMPTY_COLOR]))
            image = act_ax.pcolormesh(times, edges_y, np.ma.masked_less_equal(counts.T, 0),
                                      cmap=count_colors, norm=count_norm)
            for stream in range(N_STREAMS):
                act_ax.pcolormesh(times, [stream + .82, stream + 1],
                                  np.ma.masked_less_equal(caps[:, stream][None, :], 0),
                                  cmap=ListedColormap([CAP_COLOR]))
            act_ax.axhline(4, color=SPINE, linewidth=.9)
            act_ax.set_yticks(np.arange(N_STREAMS) + .5)
            act_ax.set_yticklabels([str(k) for k in range(N_STREAMS)])
            act_ax.set_ylabel("Stream ID")
            # Pad clears the legend strip drawn just above the axes.
            act_ax.set_title(f"Candidates per stream · 1 gulp ≈ {hella_log.GULP_S:g} s", pad=42)
            _time_axis(act_ax, data, mdates, zone, compact=compact)
            bar = fig.colorbar(image, cax=act_cax, ticks=count_ticks,
                               format=StrMethodFormatter("{x:,.0f}"),
                               label=f"candidates per stream\nper {interval} (log scale)")
            act_cax.set_axis_on()
            bar.ax.yaxis.label.set_color(FG)
            bar.ax.tick_params(colors=FG, labelsize=8)
            bar.outline.set_edgecolor(SPINE)
            act_ax.legend(handles=[Patch(facecolor=MISSING_COLOR, edgecolor=SPINE, label="no gulp recorded"),
                                   Patch(facecolor=EMPTY_COLOR, edgecolor=SPINE,
                                         label="zero candidates; gulp recorded"),
                                   Patch(facecolor=CAP_COLOR, edgecolor=SPINE, label="cap hit (red strip)")],
                          loc="lower left", bbox_to_anchor=(0, 1.02), ncol=4, fontsize=7.5,
                          frameon=False, labelcolor=FG)

        if compact:
            if has_time:
                act_ax.set_xlim(times[0], times[-1])
                act_cax.minorticks_off()
            output = io.BytesIO()
            fig.savefig(output, format="png", dpi=150, facecolor=fig.get_facecolor())
            return output.getvalue()

        # -- 3/4/5: candidates -------------------------------------------
        if not has_time:
            _blank(beam_ax, "No candidates recorded in this interval\n"
                            "streams may still be alive, see the panels above")
            for ax in (dm_ax, width_ax, dmhist_ax):
                _blank(ax, "No candidates recorded in this interval")
        else:
            beam_gulps = np.repeat(gulps.T, hella_log.BEAMS_PER_STREAM, axis=0)
            beam_ax.pcolormesh(times, np.arange(513),
                               np.ma.masked_where((beam_gulps <= 0) | (beams > 0), beam_gulps),
                               cmap=ListedColormap([EMPTY_COLOR]))
            image = beam_ax.pcolormesh(times, np.arange(513), np.ma.masked_less_equal(beams, 0),
                                       cmap=count_colors, norm=count_norm)
            bar = fig.colorbar(image, cax=beam_cax, ticks=count_ticks,
                               format=StrMethodFormatter("{x:,.0f}"),
                               label=f"candidates per beam\nper {interval} (log scale)")
            beam_cax.set_axis_on()
            bar.ax.yaxis.label.set_color(FG)
            bar.ax.tick_params(colors=FG, labelsize=8)
            bar.outline.set_edgecolor(SPINE)
            for k in range(1, N_STREAMS):
                beam_ax.axhline(64 * k, color=SPINE, linewidth=.5)
                beam_ax.text(times[-1], 64 * k - 32, f"stream {k - 1} ", color=FG,
                             ha="right", va="center", fontsize=7,
                             bbox=dict(facecolor="white", alpha=.85, edgecolor="none", pad=1))
            beam_ax.text(times[-1], 64 * N_STREAMS - 32, f"stream {N_STREAMS - 1} ",
                         color=FG, ha="right", va="center", fontsize=7,
                         bbox=dict(facecolor="white", alpha=.85, edgecolor="none", pad=1))
            beam_ax.set(title="Beam occupancy", ylabel="Beam index", ylim=(0, 512))
            beam_ax.set_yticks(np.arange(0,513,64))
            _time_axis(beam_ax, data, mdates, zone)

            edges_dm = np.asarray(data["dm_edges"], dtype=float)[1:]
            dm_gulps = np.broadcast_to(gulps.sum(axis=1), values.T.shape)
            dm_ax.pcolormesh(times, edges_dm,
                             np.ma.masked_where((dm_gulps <= 0) | (values.T > 0), dm_gulps),
                             cmap=ListedColormap([EMPTY_COLOR]))
            image = dm_ax.pcolormesh(times, edges_dm,
                                     np.ma.masked_less_equal(values.T, 0),
                                     cmap=count_colors,
                                     norm=count_norm)
            bar = fig.colorbar(image, cax=dm_cax, ticks=count_ticks,
                               format=StrMethodFormatter("{x:,.0f}"),
                               label=f"candidates per DM bin\nper {interval} (log scale)")
            dm_cax.set_axis_on()
            bar.ax.yaxis.label.set_color(FG)
            bar.ax.tick_params(colors=FG, labelsize=8)
            bar.outline.set_edgecolor(SPINE)
            dm_ax.set_yscale("log")
            dm_ax.set(title="DM over time", ylabel="DM (pc cm⁻³)",
                      ylim=(10, 1000))
            _time_axis(dm_ax, data, mdates, zone)

            # Current Hella trials use indices 0–6; spare bins stay in the API.
            width_counts = np.asarray(data["width_counts"], dtype=float)[:7]
            width_ax.bar(np.arange(len(width_counts)), width_counts, color=HIST_COLOR, width=.82)
            width_ax.set(title="Width distribution", xlabel="Hella width index",
                         ylabel="Candidates", xlim=(-.5, 6.5))
            width_ax.set_xticks(np.arange(7))
            dm_counts = np.asarray(data["dm_counts"], dtype=float)[1:]
            dmhist_ax.stairs(dm_counts, edges_dm, fill=True, color=HIST_COLOR)
            dmhist_ax.set_xscale("log")
            dmhist_ax.set(title="DM distribution", xlabel="DM (pc cm⁻³)", ylabel="Candidates",
                          xlim=(10, 1000))
            dm_ax.set_yticks([10,30,100,300,1000])
            dm_ax.yaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
            dmhist_ax.set_xticks([10,30,100,300,1000])
            dmhist_ax.xaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
            dmhist_ax.minorticks_off()
            for ax in (width_ax,dmhist_ax):
                ax.set_axisbelow(True)
                ax.grid(axis="y", color="#d7dce2", linewidth=.5, linestyle="--")
                ax.yaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
                ax.ticklabel_format(axis="y", style="sci", scilimits=(-3,4), useMathText=True)

        if has_time:
            for cax in (act_cax, beam_cax, dm_cax):
                cax.minorticks_off()
            for ax in (act_ax, beam_ax, dm_ax):
                ax.set_xlim(times[0], times[-1])
        bounds = [datetime.fromisoformat(data[k].replace("Z", "+00:00")).astimezone(zone)
                  .strftime("%Y-%m-%d %H:%M") for k in ("t0", "t1")]
        label = "UTC" if data.get("time_tz") == "UTC" else "OVRO local"
        fig.suptitle(f"Search (T1) · Hella · {bounds[0]} to {bounds[1]} {label}",
                     color=TITLE, fontsize=13)
        # Keep the renderer at the PNG's DPI after savefig. Scientific-notation
        # offsets store display coordinates; measuring at the restored default
        # DPI would move their boxes into the preceding panel.
        fig.set_dpi(150)
        output = io.BytesIO()
        fig.savefig(output, format="png", dpi=150, facecolor=fig.get_facecolor())
        if hover is not None:
            panels = []
            if has_time:
                for kind, ax, cax in (("stream", act_ax, act_cax), ("beam", beam_ax, beam_cax),
                                      ("dm_time", dm_ax, dm_cax), ("width", width_ax, None),
                                      ("dm_hist", dmhist_ax, None)):
                    box = ax.get_position()
                    xlim = list(ax.get_xlim())
                    if kind in ("stream", "beam", "dm_time"):
                        xlim = [data["time_edges_unix"][0], data["time_edges_unix"][-1]]
                    # Only tick text is erased by the browser's range overlay.
                    # Titles, axis labels, legends and colourbars stay unchanged.
                    tick_boxes = []
                    renderer = fig.canvas.get_renderer()
                    texts = [ax.xaxis.get_offset_text(), ax.yaxis.get_offset_text()]
                    for axis in (ax.xaxis, ax.yaxis):
                        lo, hi = sorted(axis.get_view_interval())
                        texts.extend(t.label1 for t in axis.get_major_ticks() if lo <= t.get_loc() <= hi)
                    for text in texts:
                        if text.get_visible() and text.get_text():
                            bb = text.get_window_extent(renderer).transformed(fig.transFigure.inverted())
                            tick_boxes.append([bb.x0, 1 - bb.y1, bb.width, bb.height])
                    # A client can split the original PNG without another render
                    # or download. Include titles, legends, labels and colourbars.
                    from matplotlib.transforms import Bbox
                    boxes = [a.get_tightbbox(renderer) for a in (ax, cax) if a is not None]
                    frame = Bbox.union(boxes).transformed(fig.transFigure.inverted())
                    pad_x, pad_y = 4 / fig.bbox.width, 4 / fig.bbox.height
                    left = max(0, min([frame.x0, *[b[0] for b in tick_boxes]]) - pad_x)
                    bottom = max(0, min([frame.y0, *[1-b[1]-b[3] for b in tick_boxes]]) - pad_y)
                    right = min(1, max([frame.x1, *[b[0]+b[2] for b in tick_boxes]]) + pad_x)
                    top = min(1, max([frame.y1, *[1-b[1] for b in tick_boxes]]) + pad_y)
                    panels.append({"kind": kind, "bounds": [box.x0, 1 - box.y1, box.width, box.height],
                                   "frame": [left, 1 - top, right - left, top - bottom],
                                   "xlim": xlim, "ylim": list(ax.get_ylim()),
                                   "xscale": ax.get_xscale(), "yscale": ax.get_yscale(),
                                   "tick_boxes": tick_boxes})
            hover.update(version=1, panels=panels)
            if has_time:
                hover["count_max"] = float(count_max)
                hover["count_palette"] = np.round(count_colors(np.linspace(0, 1, 256))[:, :3] * 255).astype(int).tolist()
                hover["colors"] = dict(missing=MISSING_COLOR, empty=EMPTY_COLOR, cap=CAP_COLOR,
                                       histogram=HIST_COLOR, foreground=FG, spine=SPINE)
        return output.getvalue()


def build_router(reader, settings):
    router = APIRouter(prefix="/api/t1", tags=["t1"])
    cache = OrderedDict()
    lock = threading.Lock()
    history_lock = threading.Lock()
    activity_lock = threading.Lock()
    plot_lock = threading.Lock()
    # Simultaneous first requests for one reply wait for a single encode.
    encode_lock = threading.Lock()
    ledger_db = hella_log.ledger_path(settings.observation_cache_root)

    def saved(key):
        with lock:
            kept = cache.get(key)
            if kept is None or time.monotonic() - kept[0] >= (ACTIVITY_TTL_S if key[3] else CACHE_TTL_S):
                return None
            cache.move_to_end(key)
            return kept

    def build(key):
        t0, t1, time_tz, activity_only = key
        result = build_t1(reader, t0=t0, t1=t1, ledger_db=ledger_db, activity_only=activity_only)
        result["time_tz"] = time_tz
        # Third item: gzip replies of this result, by plot variant and keys.
        # Fourth: plots prepared for a visitor, written to disk with the first reply.
        return time.monotonic(), result, {}, {}

    def keep(key, built):
        with lock:
            cache[key] = built
            cache.move_to_end(key)
            while len(cache) > 8:
                cache.popitem(last=False)
        return built

    def entry(t0, t1, time_tz, activity_only=False):
        # Short in-process cache: JSON and PNG requests for one view share a build.
        key = (t0, t1, time_tz, activity_only)
        kept = saved(key)
        if kept is None:
            # Compact activity reads must not wait for full distribution histories.
            with activity_lock if activity_only else history_lock:
                kept = saved(key) or keep(key, build(key))
        return kept

    def get(t0, t1, time_tz, activity_only=False):
        return entry(t0, t1, time_tz, activity_only)[1]

    @router.get("")
    def overview(request: Request, t0: str | None = None, t1: str | None = None,
                 compact: bool = False,
                 activity_only: bool = False,
                 time_tz: Literal["America/Los_Angeles", "UTC"] = "America/Los_Angeles"):
        if activity_only and not compact:
            raise HTTPException(400, "Activity-only data requires the compact plot")
        _, data, replies, held = entry(t0, t1, time_tz, activity_only)
        for name in list(held):
            content = held.get(name)
            if content is not None:
                write_product(name, content)
                held.pop(name, None)
        # A view whose plot exists needs no render, so it does not wait behind
        # another view's. The full view stores its hover last.
        done = "activity_plot_url" in data if compact else "plot_hover" in data
        if done or not settings.observation_cache_root:
            reply = dict(data)
        else:
            with plot_lock:
                reply = with_plot(data, compact)
        encoded, etag = encode(reply, replies)
        # A page polling an unchanged view downloads nothing.
        headers = {"ETag": etag, "Cache-Control": "private,no-cache"}
        if etag_matches(request, etag):
            return not_modified(etag, headers["Cache-Control"])
        return json_parts.gzip_reply(request, encoded, headers)

    def encode(reply, replies):
        # Keys are only ever added to a cached result, so its key list fixes
        # the reply text: at most four variants per result.
        variant = tuple(reply)
        with lock:
            sent = replies.get(variant)
        if sent is None:
            with encode_lock:
                with lock:
                    sent = replies.get(variant)
                if sent is None:
                    # The text FastAPI would send, encoded once per variant instead of per request.
                    encoded = gzip.compress(json_parts.dumps(jsonable_encoder(reply)).encode(),
                                            compresslevel=3, mtime=0)
                    sent = encoded, f'W/"{hashlib.sha256(encoded).hexdigest()[:32]}"'
                    if len(encoded) <= REPLY_CACHE_MAX_BYTES:
                        with lock:
                            replies[variant] = sent
        return sent

    def prepare(activity_only):
        """Rebuild the rolling 24 h view the pages open with. Until it is
        complete, requests get the previous one."""
        key = (None, None, LOCAL_TZ, activity_only)
        with activity_lock if activity_only else history_lock:
            built = build(key)
        _, data, replies, held = built
        with plot_lock:
            reply = with_plot(data, activity_only, held)
        encode(reply, replies)
        keep(key, built)

    def product_root():
        artifact_root = Path(settings.observation_cache_root).resolve()
        root = (artifact_root / "t1_products").resolve()
        if not root.is_relative_to(artifact_root):
            raise HTTPException(403, "T1 artifact directory escapes preview root")
        return root

    def write_product(filename, content):
        root = product_root()
        root.mkdir(parents=True, exist_ok=True)
        path = root / filename
        if not path.exists():
            # Publish a complete image atomically; a same-hash replacement
            # has identical bytes and does not change product identity.
            with tempfile.NamedTemporaryFile(dir=root, suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)

    def with_plot(data, compact, held=None):
        """``held`` keeps the image in memory: a plot nobody asks for leaves no file."""
        plot_key = "activity_plot_url" if compact else "plot_url"
        if settings.observation_cache_root and plot_key not in data:
            hover = None if compact else {}
            content = render_t1(data, compact=compact, hover=hover)
            digest = hashlib.sha256(content).hexdigest()
            if held is None:
                write_product(f"{digest}.png", content)
            else:
                held[f"{digest}.png"] = content
                PICTURES.submit(content)
            data[plot_key] = f"/api/t1/products/{digest}.png"
            if hover is not None:
                data["plot_hover"] = dict(hover, plot_url=data[plot_key])
        # A simultaneous compact/full request can add the other plot URL. Keep
        # that cache mutation separate from this response's JSON serialization.
        return dict(data)

    @router.get("/status")
    def live_status():
        now = time.time()
        info = hella_log.ledger_info(ledger_db)
        rows = stream_rows(ledger_db, {}, end=now, read_unix=info.get("last_tick_unix"))
        fields = ("stream", "node", "status", "last_gulp_unix", "last_gulp_age_s", "cap_hits_last_hour",
                  "gulps_last_hour", "expected_gulps_per_hour")
        return {"checked_utc": iso(now), "ledger": info,
                "streams": [{key:row[key] for key in fields} for row in rows]}

    @router.get("/configuration")
    def search_configuration():
        from .hella_config import configuration
        return configuration(reader)

    @router.get("/products/{filename}")
    def product(filename: str):
        if not settings.observation_cache_root or not re.fullmatch(r"[0-9a-f]{64}\.png", filename):
            raise HTTPException(404, "T1 product not found")
        root = (Path(settings.observation_cache_root).resolve() / "t1_products").resolve()
        path = (root / filename).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise HTTPException(404, "T1 product not found")
        return FileResponse(path, media_type="image/png",
                            headers={"Cache-Control": "private,max-age=31536000,immutable"})

    @router.get("/plot.png")
    def plot(t0: str | None = None, t1: str | None = None,
             time_tz: Literal["America/Los_Angeles", "UTC"] = "America/Los_Angeles"):
        return Response(render_t1(get(t0, t1, time_tz)), media_type="image/png",
                        headers={"Content-Disposition": 'inline; filename="casm-t1.png"'})

    router.prepare = prepare
    return router
