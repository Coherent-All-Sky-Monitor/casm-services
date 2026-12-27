"""Kafka bandpass row -> correlator input mapping.

The producers publish ``nsig x npol`` signal rows per record and nothing in the
message says which correlator input a row is. The source formula
(``BlockFormatAntenna.cpp:148-154``) does not reproduce the deployed layout,
but the measured one does (``docs/notes/kafka-bandpass-schema.md``):

    c = corr_input(packet_idx)             (visibility-file index, 0-127)
    row = 2 * (c mod 64) + (c div 64)      (signal c mod 64, pol c div 64)

Below file index 64 this is ``row = 2 * packet_idx``. Above it the inputs
fill the odd rows: file index 70-81 are rows 13-35. In two live frames each
of 72 rows matched its own input's autocorrelation best (shape correlation
0.70-0.98, margin 0.015-0.55).

:func:`formula_row`/:func:`formula_mapping` are this PRIMARY mapping: every
wired input gets a row unconditionally, with no correlation, no vis file and
no acceptance gate involved. The shape-correlation machinery below
(:func:`validate_rows`/:func:`validate_row_map`) is now a VALIDATION that runs
daily and on every ``obs_restart`` (``KafkaBandpassCollector._maybe_row_map``):
it cross-correlates each formula row's measured bandpass shape against the
autocorrelation of its own wired input (read with casm_io from the newest
COMPLETE visibility file) and flags the row ``"mismatch"`` if some OTHER
input's autocorrelation is a better match -- a red flag for the operator, not
a fallback to "unmapped". A row that has never been validated (or the
validation was inapplicable, e.g. the vis file was unavailable) reports
``"formula"``; one that has been checked and agrees reports
``"formula+verified"``.

Everything here is read-only outside the store: the layout CSVs and the
visibility files are opened for reading, never written.

Shape metric used by the validation (checked live on 2026-09-08: every wired
input's argmax already lands on itself, i.e. 24/24 verified):

1. band-limit to 400-480 MHz (the part of the band with real signal),
2. log10 of the power, minus its own median (a per-input gain is not an
   identity),
3. subtract the common bandpass -- the median shape of the ``COMMON_MODE_N``
   strongest spectra on each side. Without this step every input correlates
   with every other above 0.9; with it the correct assignment wins by
   0.1-0.5. There is no longer an acceptance floor/margin that blocks the
   mapping -- the scores are kept only for ``/api/snaps/mapping``.

Then Pearson correlation over the band, argmax per row.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import time
from pathlib import Path
from casm_io.site import site_path
from typing import Any, Iterable, Sequence

import numpy as np

from ..store import ShardReader, Store

log = logging.getLogger("casm_monitor.collect.rowmap")

# Correlator frequency axis (layout_64ant, descending). The Kafka records carry
# their own ``freq``/``bw`` headers, but those disagree with the correlator by
# ~0.3 MHz on subband 0, so the axis below (casm_io's) is the authority and the
# Kafka ``offset`` header only says which 512-channel block a record fills.
NCHAN = 3072
FREQ_TOP_MHZ = 484.375
CHAN_BW_MHZ = 93.75 / 3072.0

BAND_LO_MHZ = 400.0
BAND_HI_MHZ = 480.0
COMMON_MODE_N = 12

# One integration of the layout_64ant format: 3072 channels x 8256 baselines x
# 8 B (verified against the live files, historical visibility reads), 32 per
# file, plus the 4096-byte header the correlator has written since March 4.
VIS_INTEGRATION_BYTES = 3072 * 8256 * 8
VIS_INTEGRATIONS_PER_FILE = 32
VIS_HEADER_BYTES = 4096
VIS_FULL_FILE_BYTES = VIS_INTEGRATION_BYTES * VIS_INTEGRATIONS_PER_FILE
# A file that reached its full size a moment ago may still be being closed and
# flushed; the validation only ever reads one that has been still this long.
VIS_MIN_AGE_S = 300.0

# Correlations this weak (or a flat/NaN spectrum) say nothing about which input
# a row belongs to, so they leave the row plainly ``formula`` instead of
# accusing it of a mismatch.
MIN_VALID_CORR = 0.3

SNAP_MAP_CSV: Path | None = None
LAYOUT_CSV: Path | None = None


def layout_csv(path=None) -> Path:
    return site_path("layout_csv", override=path or LAYOUT_CSV)


def freq_axis_mhz(nchan: int = NCHAN) -> np.ndarray:
    """Descending channel frequencies, same convention as casm_io."""
    return FREQ_TOP_MHZ - np.arange(nchan, dtype=np.float64) * CHAN_BW_MHZ


# -- layout -------------------------------------------------------------
def read_layout(path: str | os.PathLike[str] | None = None) -> list[dict[str, str]]:
    """The layout CSV as plain dicts (re-read on every call, it is small).

    ``antenna_layouts/current`` is a symlink, so ``casm-layout apply`` swapping
    it is picked up without a restart.
    """
    with open(layout_csv(path), newline="") as fh:
        return list(csv.DictReader(fh))


def read_snap_map(path: str | os.PathLike[str] | None = None) -> list[dict[str, str]]:
    """chassis/slot/feng_id/snap_ip of the antenna boards."""
    with open(site_path("snap_map_csv", override=path or SNAP_MAP_CSV), newline="") as fh:
        return list(csv.DictReader(fh))


def _int(value: Any, default: int | None = None) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def carried(row: dict[str, str]) -> bool:
    """Whether a layout row's input is in the visibility cache and the Kafka
    row map. A layout with a ``state`` column (written from the board map):
    every input of an ``up`` board, antenna or not, since a sending board
    streams all twelve. Other layouts: ``functional = 1``."""
    if "state" in row:
        return str(row.get("state") or "up").strip() == "up"
    return _int(row.get("functional"), 0) == 1


def wired_inputs(layout: Iterable[dict[str, str]]) -> list[int]:
    """Sorted packet_idx of every input :func:`carried` (``functional = 1``,
    or every input of an ``up`` board on a board-map layout)."""
    return sorted({idx for row in layout if (idx := _int(row.get("packet_idx"))) is not None and carried(row)})


NO_LAYOUT = "No layout for the rebuilt array yet: antenna numbers and positions are not assigned."


NO_READER_RULE = ("The calibration readers do not apply the correlator input rule yet: after the "
                  "rebuild they would read inputs 64 and above two inputs off. Set "
                  "cal.readers_use_corr_input once casm_vis_analysis and bf_weights_generator apply it.")


def rebuild_ts(settings: Any) -> float | None:
    """``snap.rewired`` (unix s), with or without a provisional map: data
    before it are other antennas under the same ids."""
    ts = getattr(settings, "snap_rewired_ts", None)
    return None if ts is None else float(ts)


def after_rewire(settings: Any, t1: float) -> bool:
    """True when ``t1`` (unix s) is at or after ``snap.rewired`` and
    antenna-numbered work on it cannot run: a provisional map has no antenna
    numbers, and without ``cal.readers_use_corr_input`` the calibration
    readers take packet_idx as the file index."""
    ts = rebuild_ts(settings)
    if ts is None or float(t1) < ts:
        return False
    provisional = getattr(settings, "snap_provisional_inputs_csv", None) is not None
    return provisional or not getattr(settings, "cal_readers_use_corr_input", False)


def index_ts(settings: Any) -> float | None:
    """Start (unix s) of the current input indexing and of all monitor data:
    the later of ``snap.rewired`` and ``snap.reindexed``. No page shows data
    before it; data keyed by packet_idx or file index before it are other
    inputs under the same numbers."""
    stamps = [getattr(settings, key, None) for key in ("snap_rewired_ts", "snap_reindexed_ts")]
    stamps = [float(t) for t in stamps if t is not None]
    return max(stamps) if stamps else None


def index_floor(settings: Any) -> float:
    """:func:`index_ts`, or -inf without one."""
    ts = index_ts(settings)
    return float("-inf") if ts is None else ts


def reindexed_last(settings: Any) -> bool:
    """True when the index boundary is the F-engine id change, not the rebuild."""
    ts, rebuilt = index_ts(settings), rebuild_ts(settings)
    return ts is not None and (rebuilt is None or ts > rebuilt)


# Shard meta key naming the index boundary a visibility shard was written under.
INDEX_EPOCH = "index_epoch"


def epoch_stamp(settings: Any) -> dict[str, float]:
    """Meta added to every visibility shard and the latest mirror."""
    ts = index_ts(settings)
    return {} if ts is None else {INDEX_EPOCH: ts}


def epoch_sql(settings: Any) -> tuple[str, tuple[float, ...]]:
    """SQL condition (with a leading AND) for visibility and Kafka shards:
    with :func:`index_ts` set, only shards whose meta names it. Older shards
    and shards written on another input map are never shown."""
    ts = index_ts(settings)
    if ts is None:
        return "", ()
    return f" AND json_extract(meta, '$.{INDEX_EPOCH}') = ?", (ts,)


def shard_in_epoch(settings: Any, shard: dict[str, Any]) -> bool:
    """:func:`epoch_sql` for one listed shard row (``meta`` already a dict)."""
    ts = index_ts(settings)
    return ts is None or (shard.get("meta") or {}).get(INDEX_EPOCH) == ts


def epoch_tag_sql(settings: Any) -> tuple[str, tuple[float, ...]]:
    """:func:`epoch_sql` for packet-tagged scalars (``tags`` column)."""
    ts = index_ts(settings)
    if ts is None:
        return "", ()
    return f" AND json_extract(tags, '$.{INDEX_EPOCH}') = ?", (ts,)


class EpochShardReader(ShardReader):
    """Shards usable under the current input map (visibility and Kafka
    streams): with :func:`index_ts` set, only those whose meta names it
    (:func:`shard_in_epoch`)."""

    def __init__(self, store: Store, settings: Any) -> None:
        super().__init__(store)
        self.settings = settings

    def list(self, stream=None, *, t0=None, t1=None, limit=None):
        if index_ts(self.settings) is None:
            return super().list(stream, t0=t0, t1=t1, limit=limit)
        rows = [r for r in super().list(stream, t0=t0, t1=t1) if shard_in_epoch(self.settings, r)]
        return rows[:limit] if limit else rows


def mirror_in_epoch(settings: Any, frame: dict[str, Any]) -> bool:
    """The latest-integration mirror follows the shard rule: written under
    :func:`index_ts`."""
    ts = index_ts(settings)
    return ts is None or frame.get(INDEX_EPOCH) == ts


def rewire_refusal(settings: Any) -> str:
    """Why :func:`after_rewire` refuses."""
    if getattr(settings, "snap_provisional_inputs_csv", None) is not None:
        return NO_LAYOUT
    return NO_READER_RULE


NO_CAL = "No calibration for the rebuilt array yet: the deployed gains belong to the old antennas. Use Raw."


def stamp_pt_utc(ts: float) -> str:
    """``2026-12-18 22:22 PST, 2026-12-19 06:22 UTC``."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    local = datetime.fromtimestamp(ts, ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d %H:%M %Z")
    return f"{local}, {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(ts))}"


def origin_text(settings: Any) -> str:
    """``Monitor data start at the F-engine ID change, <PT>, <UTC>.``"""
    event = "the F-engine ID change" if reindexed_last(settings) else "the rebuild"
    return f"Monitor data start at {event}, {stamp_pt_utc(index_ts(settings))}."


def rebuild_refusal(settings: Any) -> str:
    """Refusal for an explicit window that starts before :func:`index_ts`."""
    return f"{origin_text(settings)} Choose a later window."


def window_after_rewire(settings: Any, start: float, end: float, *, explicit: bool = True) -> float:
    """Start of a window allowed while :func:`index_ts` is set: a chosen
    window must lie wholly after it (``ValueError`` otherwise); a defaulted
    start moves to it."""
    ts = index_ts(settings)
    if ts is None or float(start) >= ts:
        return float(start)
    if explicit or float(end) <= ts:
        raise ValueError(rebuild_refusal(settings))
    return ts


def before_rewire(settings: Any, t0: float) -> bool:
    """True when a window starting at ``t0`` (unix s) begins before
    :func:`index_ts`."""
    ts = index_ts(settings)
    return ts is not None and float(t0) < ts


# Set by :func:`configure_array`: ``layout`` is the provisional input map
# (``None`` keeps :data:`LAYOUT_CSV`), ``dated`` its dated entry, ``shared``
# the array layout, ``rebuilt`` :func:`rebuild_ts`, ``index`` the
# :func:`index_ts` of the process settings, ``origin`` its name and
# ``refusal`` :func:`rebuild_refusal`. Read with ``.get``.
ARRAY = {"layout": None, "dated": None}


def array_layout(settings: Any = None) -> Path:
    """Per-input layout of Visibilities and Kafka rows: the provisional input
    map when ``snap.provisional_map`` is set (the SNAP page's file), else
    :data:`LAYOUT_CSV` resolved at call time. Calibration, deploy and weights
    read ``settings.layout_csv`` instead."""
    if settings is not None:
        return layout_csv(getattr(settings, "snap_provisional_inputs_csv", None) or LAYOUT_CSV
                          or getattr(settings, "snap_layout_csv", None))
    return layout_csv(ARRAY["layout"] or LAYOUT_CSV or ARRAY.get("shared"))


def configure_array(settings: Any) -> None:
    """Record this process's origin (:func:`index_ts`) and, with a provisional
    input map, make it the array layout as a dated layout from the origin."""
    ARRAY["index"] = index_ts(settings)
    ARRAY["origin"] = None
    ARRAY["refusal"] = None
    if ARRAY["index"] is not None:
        ARRAY["origin"] = "the F-engine ID change" if reindexed_last(settings) else "the rebuild"
        ARRAY["refusal"] = rebuild_refusal(settings)
    ARRAY["rebuilt"] = rebuild_ts(settings)
    ARRAY["shared"] = getattr(settings, "snap_layout_csv", None)
    path = getattr(settings, "snap_provisional_inputs_csv", None)
    if path is None:
        ARRAY["layout"] = None
        ARRAY["dated"] = None
        return
    ts = ARRAY["index"]
    found = re.search(r"\d{4}-\d{2}-\d{2}", Path(path).name)
    date = time.strftime("%Y-%m-%d", time.gmtime(ts)) if ts is not None else found[0] if found else None
    ARRAY["layout"] = Path(path)
    # ``start`` is the exact boundary (unix s); ``date`` is for display.
    ARRAY["dated"] = None if date is None else {
        "id": Path(path).name, "date": date, "path": str(Path(path).resolve()), "provisional": True,
        **({"start": float(ts)} if ts is not None else {})}


# -- stations and positions of a provisional map ---------------------------
def is_provisional(row: dict[str, str]) -> bool:
    """A provisional-map row: a blank ``antenna`` and an integer ``antenna_id``."""
    return _int(row.get("antenna")) is None and _int(row.get("antenna_id")) is not None


def layout_describes_rebuild(path: Path, rebuilt: float | None) -> bool:
    """Whether the array layout is dated on or after the rebuild. The date is
    the one in its file name; a layout without one does not count."""
    found = re.search(r"\d{4}-\d{2}-\d{2}", path.resolve().name)
    return bool(found) and (rebuilt is None or found[0] >= time.strftime("%Y-%m-%d", time.gmtime(rebuilt)))


def station_layout(settings: Any = None) -> Path | None:
    """The array layout behind a provisional map, when it describes the
    current array. Without ``settings``: of :func:`configure_array`."""
    if settings is not None:
        provisional = getattr(settings, "snap_provisional_inputs_csv", None)
        shared, rebuilt = getattr(settings, "snap_layout_csv", None), rebuild_ts(settings)
    else:
        provisional, shared, rebuilt = ARRAY.get("layout"), ARRAY.get("shared"), ARRAY.get("rebuilt")
    if provisional is None or shared is None or not Path(shared).is_file():
        return None
    return Path(shared) if layout_describes_rebuild(Path(shared), rebuilt) else None


def read_inputs(path: str | os.PathLike[str] | None = None, settings: Any = None) -> list[dict[str, str]]:
    """:func:`read_layout`, with the stations of a provisional map taken from
    the array layout.

    The provisional map says which inputs exist; its element names are a guess
    from the ADC order. The array layout holds the measured station,
    polarization and position of each board input, so where it describes the
    current array it is the only source of them: an input it does not list has
    no station."""
    rows = read_layout(path)
    layout = station_layout(settings) if any(is_provisional(row) for row in rows) else None
    if layout is None:
        return rows

    def key(row):
        return (row.get("snap_ip") or "").strip(), _int(row.get("adc")), _int(row.get("packet_idx"))

    stations = {key(row): row for row in read_layout(layout) if _int(row.get("functional"), 0) == 1}
    return [with_station(row, stations.get(key(row)), layout.resolve().name) if is_provisional(row) else row
            for row in rows]


def with_station(row: dict[str, str], station: dict[str, str] | None, source: str) -> dict[str, str]:
    """``row`` with the station, polarization and position of an array layout row."""
    if station is None:
        return {**row, "row": "", "col": "", "pol": "", "input_label": "", "map_source": "", "x": "", "y": "", "z": ""}
    name = f"{(station.get('row') or '').strip()}{(station.get('col') or '').strip()}"
    pol = {0: "P1", 1: "P2"}.get(_int(station.get("pol")), "")
    return {**row, "row": station.get("row", ""), "col": station.get("col", ""), "pol": pol,
            "input_label": f"{name} {pol}".strip(), "map_source": source,
            **{axis: station.get(axis, "") for axis in "xyz"}}


def layout_version(path: str | os.PathLike[str]) -> tuple:
    """Identity of a layout file and of the array layout its stations come from."""
    files = [Path(path).resolve()]
    stations = station_layout()
    if stations is not None:
        files.append(stations.resolve())
    return tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) for f in files)


# -- SNAP input -> visibility-file input ----------------------------------
# The correlator keeps 64 of the receiver's 66 antennas (128 of 132 inputs):
# packet_idx 64-65 (F5 ADC 4-5) and 130-131 are dropped and the inputs above
# 65 shift down by two. Measured by matching visibility autos to per-board ADC
# spectra; every packet_idx -> visibility index conversion goes through here.
CORR_INPUTS = 128
_DROPPED = (64, 65)


def corr_input(packet_idx: int) -> int | None:
    """Visibility-file input index of a SNAP input, ``None`` if not correlated."""
    p = int(packet_idx)
    if p < 0 or p in _DROPPED:
        return None
    c = p if p < _DROPPED[0] else p - len(_DROPPED)
    return c if c < CORR_INPUTS else None


def layout_corr_input(row: dict[str, str]) -> int | None:
    """``corr_input`` column if the layout has one, else :func:`corr_input`."""
    if "corr_input" in row:
        return _int(row.get("corr_input"))
    p = _int(row.get("packet_idx"))
    return None if p is None else corr_input(p)


# -- the primary mapping (formula, no correlation involved) -------------
SIGNALS = 64  # Kafka signals per pol: file index c is signal c mod 64, pol c div 64


def formula_row(packet_idx: int) -> int | None:
    """The measured primary mapping (module docstring); ``None`` for an
    input the correlator drops."""
    c = corr_input(packet_idx)
    return None if c is None else 2 * (c % SIGNALS) + c // SIGNALS


NO_KAFKA_ROW = "not correlated: no Kafka row"


def kafka_row(packet_idx: int) -> int | None:
    """Kafka row of a SNAP input (:func:`formula_row`)."""
    return formula_row(packet_idx)


def row_packet_idx(row: int) -> int | None:
    """Inverse of :func:`formula_row`."""
    row = int(row)
    if row < 0 or row >= 2 * SIGNALS:
        return None
    c = row // 2 + SIGNALS * (row % 2)
    p = c if c < _DROPPED[0] else c + len(_DROPPED)
    return p if corr_input(p) == c else None


def formula_mapping(layout: Iterable[dict[str, str]]) -> dict[int, dict[str, Any]]:
    """The unconditional primary mapping: every wired, correlated input gets a
    row, with ``status: "formula"`` until a validation pass overlays a checked
    result. An input the correlator drops has no row."""
    out = {}
    for idx in wired_inputs(layout):
        row = formula_row(idx)
        if row is None:
            continue
        out[row] = {"packet_idx": int(idx), "corr": None, "runner_up": None, "status": "formula"}
    return out


# -- visibilities -------------------------------------------------------
def newest_complete_observation(
    vis_dir: str | os.PathLike[str],
    *,
    full_size: int | None = None,
    min_age_s: float = VIS_MIN_AGE_S,
    now: float | None = None,
) -> tuple[str, int]:
    """(obs base string, index of the newest COMPLETE file) for the live obs.

    "Complete" is an absolute test, not a relative one: the file must have the
    FULL size of a finished file (32 integrations, with or without the 4096-byte
    header) and must not have been written to for ``min_age_s``. The previous rule selected the largest file, which could select an
    unfinished file when it was the only one in the observation. Reading
    a partially written integration produces an invalid input bandpass.
    """
    vis_dir = Path(vis_dir)
    t = time.time() if now is None else now
    expected = (
        {int(full_size)}
        if full_size is not None
        else {VIS_FULL_FILE_BYTES, VIS_FULL_FILE_BYTES + VIS_HEADER_BYTES}
    )
    files: dict[str, list[int]] = {}
    for path in vis_dir.glob("*.dat.*"):
        base, _, tail = path.name.rpartition(".dat.")
        idx = _int(tail)
        if idx is None:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        files.setdefault(base, [])
        if stat.st_size in expected and t - stat.st_mtime > float(min_age_s):
            files[base].append(idx)
    if not files:
        raise RuntimeError(f"no visibility files in {vis_dir}")
    obs = max(files)  # base strings sort chronologically
    complete = files[obs]
    if not complete:
        raise RuntimeError(
            f"observation {obs} has no file that is both full size "
            f"({sorted(expected)} B) and older than {min_age_s:.0f} s"
        )
    return obs, max(complete)


# Inputs per visibility read in read_input_autos (memory scales with group size squared).
AUTO_READ_GROUP = 8


def read_input_autos(
    vis_dir: str | os.PathLike[str],
    obs: str,
    file_index: int,
    inputs: Sequence[int],
) -> tuple[np.ndarray, np.ndarray]:
    """Time-averaged autocorrelation amplitude per input, (n_inputs, nchan).

    Reuses ``casm_io`` (never a hand-rolled reader) with the canonical
    ``layout_64ant`` format and ``freq_order='descending'`` made explicit.
    """
    from casm_io.correlator.baselines import triu_flat_index
    from casm_io.correlator.formats import load_format
    from casm_io.correlator.reader import VisibilityReader

    ordered = sorted(int(i) for i in inputs)
    reader = VisibilityReader(str(vis_dir), obs, fmt=load_format("layout_64ant"))
    autos, freq_mhz = [], None
    # Small input groups: a read holds every baseline of its inputs for the
    # whole file, so all inputs at once needs about 8 GB at 84 inputs.
    for start in range(0, len(ordered), AUTO_READ_GROUP):
        group = ordered[start:start + AUTO_READ_GROUP]
        result = reader.read(
            nfiles=1,
            skip_nfiles=int(file_index),
            inputs=group,
            freq_order="descending",
            verbose=False,
        )
        vis = result["vis"]
        n = len(group)
        autos.extend(np.abs(vis[:, :, triu_flat_index(n, i, i)]).mean(axis=0) for i in range(n))
        freq_mhz = result["freq_mhz"]
        del result, vis
    return np.stack(autos).astype(np.float64), np.asarray(freq_mhz, dtype=np.float64)


# -- the shape metric ---------------------------------------------------
def _degenerate(spectrum: np.ndarray, mask: np.ndarray) -> bool:
    """True for a spectrum with no usable shape: NaN/inf, non-positive, or flat."""
    band = np.asarray(spectrum, dtype=np.float64)[mask]
    if band.size == 0 or not np.isfinite(band).all() or not (band > 0).all():
        return True
    return float(np.std(np.log10(band))) <= 0.0



def band_mask(freq_mhz: np.ndarray) -> np.ndarray:
    """Channels used for the match: the 400-480 MHz part of the band."""
    return (np.asarray(freq_mhz) >= BAND_LO_MHZ) & (np.asarray(freq_mhz) <= BAND_HI_MHZ)


def shape_matrix(power: np.ndarray, mask: np.ndarray, common_n: int = COMMON_MODE_N) -> np.ndarray:
    """Median-normalised log10 shapes with the common bandpass removed."""
    p = np.asarray(power, dtype=np.float64)[:, mask]
    logp = np.log10(np.maximum(p, 1e-12))
    x = logp - np.median(logp, axis=1, keepdims=True)
    if common_n > 0 and x.shape[0] > 1:
        strongest = np.argsort(logp.mean(axis=1))[-min(common_n, x.shape[0]):]
        x = x - np.median(x[strongest], axis=0, keepdims=True)
    return x


def correlation_matrix(
    rows_power: np.ndarray,
    autos: np.ndarray,
    mask: np.ndarray,
    common_n: int = COMMON_MODE_N,
) -> np.ndarray:
    """(n_rows, n_inputs) Pearson correlation of the two shape sets."""
    R = shape_matrix(rows_power, mask, common_n)
    A = shape_matrix(autos, mask, common_n)
    R = R - R.mean(axis=1, keepdims=True)
    A = A - A.mean(axis=1, keepdims=True)
    R /= np.linalg.norm(R, axis=1, keepdims=True) + 1e-30
    A /= np.linalg.norm(A, axis=1, keepdims=True) + 1e-30
    return R @ A.T


def validate_rows(
    rows: Sequence[int],
    rows_power: np.ndarray,
    inputs: Sequence[int],
    autos: np.ndarray,
    freq_mhz: np.ndarray,
    *,
    common_n: int = COMMON_MODE_N,
) -> dict[int, dict[str, Any]]:
    """Validate the formula assignment for every populated row that is some
    wired input's formula row (:func:`formula_row`).

    This never assigns or rejects a mapping -- the formula already did that
    unconditionally. It only checks whether the row's measured bandpass shape
    best correlates with ITS OWN expected input's autocorrelation
    (``"formula+verified"``) or with some other input's (``"mismatch"``, a red
    flag for the operator). A row that is not any wired input's formula row
    (e.g. an unpopulated pol-1 row, or an unwired ADC) is skipped -- it is not
    part of the mapping at all.
    """
    mask = band_mask(freq_mhz)
    corr = correlation_matrix(rows_power, autos, mask, common_n)
    input_index = {int(p): j for j, p in enumerate(inputs)}
    out: dict[int, dict[str, Any]] = {}
    for k, row in enumerate(rows):
        expected = row_packet_idx(row)
        if expected is None or expected not in input_index:
            continue
        j = input_index[expected]
        scores = corr[k]
        own_score = float(scores[j])
        # A degenerate row or input (all-NaN, zero, flat, or simply not
        # correlating with anything) carries no evidence either way. Calling
        # that a "mismatch" would put a red flag on the operator's card for a
        # dead feed, so such a row stays plainly "formula": unverified, not accused.
        degenerate = (_degenerate(rows_power[k], mask) or _degenerate(autos[j], mask)
                      or not np.isfinite(scores).any())
        if not degenerate:
            finite = scores[np.isfinite(scores)]
            degenerate = finite.size == 0 or float(np.max(finite)) < MIN_VALID_CORR
        if degenerate:
            out[int(row)] = {
                "packet_idx": expected,
                "corr": round(own_score, 4) if np.isfinite(own_score) else None,
                "runner_up": None,
                "status": "formula",
                "unverified_reason": f"degenerate spectrum or corr < {MIN_VALID_CORR:.2f}",
            }
            continue
        order = np.argsort(scores)
        best = int(order[-1])
        best_score = float(scores[best])
        verified = best == j
        if verified:
            runner = float(scores[order[-2]]) if scores.size > 1 else float("-inf")
            runner_up = round(runner, 4) if np.isfinite(runner) else None
        else:
            # Report the score of whichever OTHER input beat the expected
            # pairing, so the mismatch is legible in the API/table.
            runner_up = round(best_score, 4)
        out[int(row)] = {
            "packet_idx": expected,
            "corr": round(own_score, 4),
            "runner_up": runner_up,
            "status": "formula+verified" if verified else "mismatch",
        }
    return out


def checked_pairs(layout: Sequence[dict[str, str]]) -> list[tuple[int, int]]:
    """Sorted ``(file index, packet_idx)`` of the inputs a validation checks.
    Autos are read at each input's visibility index; an input the correlator
    drops has no row and is not checked."""
    wired = set(wired_inputs(layout))
    return sorted(
        {
            (c, p)
            for row in layout
            if (p := _int(row.get("packet_idx"))) in wired
            and (c := layout_corr_input(row)) is not None
            and kafka_row(p) is not None
        }
    )


def validate_row_map(
    rows: Sequence[int],
    rows_power: np.ndarray,
    vis_dir: str | os.PathLike[str],
    *,
    layout_path: str | os.PathLike[str] | None = None,
) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    """Validate the formula mapping against the newest complete visibility
    file. Raises if there is no wired input or no usable vis file -- the
    caller (``KafkaBandpassCollector._maybe_row_map``) treats that as "leave
    the existing 'formula'/'formula+verified'/'mismatch' status alone and try
    again next cadence".

    ``layout_path`` defaults to ``rowmap.LAYOUT_CSV`` resolved AT CALL TIME
    (not bound into the signature), so a test's ``monkeypatch.setattr(rowmap,
    "LAYOUT_CSV", ...)`` is honoured.
    """
    layout_path = layout_csv(layout_path)
    layout = read_layout(layout_path)
    wired = set(wired_inputs(layout))
    pairs = checked_pairs(layout)
    if not pairs:
        raise RuntimeError(f"no wired inputs in {layout_path}")
    inputs = [p for _, p in pairs]
    obs, file_index = newest_complete_observation(vis_dir)
    started = time.time()
    autos, freq_mhz = read_input_autos(vis_dir, obs, file_index, [c for c, _ in pairs])
    mapping = validate_rows(rows, rows_power, inputs, autos, freq_mhz)
    source = {
        "obs": obs,
        "file_index": file_index,
        "n_inputs": len(inputs),
        "layout": str(Path(layout_path).resolve()),
        "common_mode_n": COMMON_MODE_N,
        "band_mhz": [BAND_LO_MHZ, BAND_HI_MHZ],
        "read_s": round(time.time() - started, 2),
    }
    if wired - set(inputs):
        source["unchecked"] = sorted(wired - set(inputs))
    return mapping, source


# -- persistence --------------------------------------------------------
def save_row_map(
    store: Store,
    mapping: dict[int, dict[str, Any]],
    source: dict[str, Any],
    *,
    ts: float | None = None,
) -> None:
    t = time.time() if ts is None else ts
    payload = json.dumps(source, default=str)
    for row, item in sorted(mapping.items()):
        store.execute(
            "INSERT INTO kafka_row_map (row, packet_idx, corr, runner_up, status, ts, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(row) DO UPDATE SET "
            "packet_idx = excluded.packet_idx, corr = excluded.corr, "
            "runner_up = excluded.runner_up, status = excluded.status, "
            "ts = excluded.ts, source = excluded.source",
            (
                int(row),
                None if item.get("packet_idx") is None else int(item["packet_idx"]),
                item.get("corr"),
                item.get("runner_up"),
                item.get("status", "unmapped"),
                t,
                payload,
            ),
        )


def purge_row_map(
    store: Store, layout_path: str | os.PathLike[str] | None = None
) -> list[int]:
    """Delete stored rows whose input is no longer wired; returns those rows.

    Without this a gated or removed feed keeps a stale validation row in the
    store for ever, and :func:`current_mapping` keeps exposing it as an
    assignable row.
    """
    layout_path = layout_csv(layout_path)
    try:
        wired = set(formula_mapping(read_layout(layout_path)))
    except OSError:
        # No readable layout: purging on that basis would delete everything.
        return []
    stale = sorted(row for row in load_row_map(store) if row not in wired)
    for row in stale:
        store.execute("DELETE FROM kafka_row_map WHERE row = ?", (int(row),))
    if stale:
        log.info("rowmap: purged %d row(s) no longer wired: %s", len(stale), stale)
    return stale


def load_row_map(store: Store) -> dict[int, dict[str, Any]]:
    """row -> {...} as stored; empty when the mapping has never been derived."""
    try:
        rows = store.query(
            "SELECT row, packet_idx, corr, runner_up, status, ts, source FROM kafka_row_map"
        )
    except Exception:  # table absent in an older store opened read-only
        return {}
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        try:
            source = json.loads(r["source"]) if r["source"] else {}
        except (TypeError, ValueError):
            source = {}
        out[int(r["row"])] = {
            "packet_idx": None if r["packet_idx"] is None else int(r["packet_idx"]),
            "corr": r["corr"],
            "runner_up": r["runner_up"],
            "status": r["status"],
            "ts": r["ts"],
            "source": source,
        }
    return out


def stored_layout_is(item: dict[str, Any], layout_path: str | os.PathLike[str]) -> bool:
    """True when a stored validation result was checked against ``layout_path``."""
    checked = (item.get("source") or {}).get("layout")
    return checked is not None and Path(checked) == Path(layout_path).resolve()


def current_mapping(
    store: Store, layout_path: str | os.PathLike[str] | None = None, *, since: float | None = None,
    same_layout: bool = False,
) -> dict[int, dict[str, Any]]:
    """The mapping the rest of the app should use: the unconditional formula
    assignment for every wired input, overlaid with whatever validation
    result (``"formula+verified"``/``"mismatch"``) has been persisted for that
    row. A row never in the store answers plain ``"formula"``.

    ``layout_path`` defaults to ``rowmap.LAYOUT_CSV`` resolved at call time
    (see :func:`validate_row_map`). Stored results older than ``since`` (unix
    s), or with ``same_layout`` checked against another layout file, are
    ignored: they checked other antennas."""
    layout_path = layout_csv(layout_path)
    try:
        layout = read_layout(layout_path)
    except OSError:
        layout = []
    out = formula_mapping(layout)
    stored = load_row_map(store)
    if since is not None:
        stored = {row: item for row, item in stored.items() if (item.get("ts") or 0.0) >= since}
    if same_layout:
        stored = {row: item for row, item in stored.items() if stored_layout_is(item, layout_path)}
    for row, item in stored.items():
        if row in out:
            # The formula's packet_idx is authoritative and never overridden
            # by the store: an old/stale validation row (in particular any
            # persisted from before this mapping was primary-by-formula, when
            # a rejected row's packet_idx was null) must not blank out a
            # correct formula assignment. Only the validation-derived fields
            # are overlaid.
            status = item.get("status")
            if status not in ("formula+verified", "mismatch"):
                # Either never validated, or a pre-M1 store still carrying
                # the old "mapped"/"unmapped" vocabulary (kept only until the
                # next daily/obs-restart validation overwrites it): treat
                # both the same as "never validated" rather than leaking the
                # legacy label into the API.
                status = "formula"
            out[row] = {
                **out[row],
                "corr": item.get("corr"),
                "runner_up": item.get("runner_up"),
                "status": status,
                "ts": item.get("ts"),
                "source": item.get("source"),
            }
        elif item.get("status") in ("formula+verified", "mismatch") and item.get("packet_idx") is not None:
            # A validation entry for a row the current layout no longer wires
            # as this row's formula input (e.g. a feed just gated): keep it
            # visible, just unlabelled by the formula. A pre-M1 store's
            # "mapped"/"unmapped" rows carry no formula-consistent packet_idx
            # any more (row = 2 * packet_idx may not even hold), so those are
            # simply dropped rather than leaking the old vocabulary.
            out[row] = item
    return out


def array_mapping(store: Store, settings: Any) -> dict[int, dict[str, Any]]:
    """:func:`current_mapping` of the array layout; with :func:`index_ts` set,
    validation results saved before it or checked against another layout
    file are ignored."""
    return current_mapping(store, array_layout(settings), since=index_ts(settings),
                           same_layout=index_ts(settings) is not None)


def assignment(mapping: dict[int, dict[str, Any]]) -> dict[int, int]:
    """row -> packet_idx for every row with a known input.

    The formula assignment is unconditional (a ``"mismatch"`` is a validation
    flag for the operator, not a rejection), so this includes every status
    except a bare ``packet_idx: null`` (never happens for a formula row, but
    kept for stale/legacy entries).
    """
    return {
        int(row): int(item["packet_idx"])
        for row, item in mapping.items()
        if item.get("packet_idx") is not None
    }
