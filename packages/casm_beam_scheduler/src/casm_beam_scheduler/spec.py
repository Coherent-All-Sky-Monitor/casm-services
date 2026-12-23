"""
JSON spec parsing and validation for the tracking-beam scheduler.

The spec is the single source of truth. A user lists only the beams they care
about (tracking or stationary); the remaining slots up to ``n_beams`` (512) are
auto-filled (see :mod:`casm_beam_scheduler.fill`). A user beam may carry its own
``calibration`` path or ``{pol}`` template, which replaces the top-level one, and
its own ``inactive_antennas``, added to the top-level list for that beam only.
Example::

    {
      "layout_csv": "/path/to/layout.csv",
      "freq_config": "layout_64ant",
      "calibration": null,
      "scale": 8064,
      "cadence_sec": 60,
      "start_utc": "now",
      "duration_sec": 7200,
      "lookahead_sec": 120,
      "n_beams": 512,
      "beams": [
        {"track": {"ra_deg": 53.247, "dec_deg": 54.579}, "name": "B0329"},
        {"track": {"source": "crab"}, "name": "Crab"},
        {"stationary": {"alt_deg": 90, "az_deg": 0}, "name": "zenith"},
        {"track": {"source": "crab"}, "name": "Crab_calB", "calibration": "/path/cal_B.h5"},
        {"track": {"source": "crab"}, "name": "Crab_sub", "inactive_antennas": [38, 40]}
      ],
      "fill": {"mode": "grid", "spacing_deg": 4, "alt_min_deg": 30, "alt_max_deg": 90},
      "output": {"upload": true, "streams": [0,1,2,3,4,5], "save_dir": "/path/to/tracking_weights"}
    }
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from bf_weights_generator.make_cal_and_weights import pol_path
from bf_weights_generator.weights_dada import N_SUBBANDS

# Defaults
DEFAULT_N_BEAMS = 512
DEFAULT_CADENCE_SEC = 60.0
DEFAULT_LOOKAHEAD_SEC = 120.0
# CB DADA SCALE for bfcorr beamformer scale factor 8: 32 * (127 / 8)**2.
DEFAULT_SCALE = 8064
DEFAULT_DURATION_SEC = 3600.0
DEFAULT_FREQ_CONFIG = "layout_64ant"
DEFAULT_STREAMS = tuple(range(N_SUBBANDS))

_VALID_FREQ_CONFIGS = {"layout_64ant", "layout_32ant"}
_VALID_FILL_MODES = {"grid", "zero", "from_weights"}


class SpecError(ValueError):
    """Raised when a tracking spec is malformed."""


@dataclass
class BeamSpec:
    """One user-specified beam (tracking a source, or fixed alt/az)."""

    kind: str                       # "track" | "stationary"
    name: str = ""
    index: Optional[int] = None     # explicit beam slot; auto-assigned if None
    # tracking
    ra_deg: Optional[float] = None
    dec_deg: Optional[float] = None
    source: Optional[str] = None    # named source (resolved to ra/dec at load)
    # stationary
    alt_deg: Optional[float] = None
    az_deg: Optional[float] = None
    # None uses the top-level calibration.
    calibration: Optional[str] = None
    # antenna IDs excluded for this beam only, on top of the top-level list
    inactive_antennas: List[int] = field(default_factory=list)

    @property
    def is_tracking(self) -> bool:
        return self.kind == "track"


@dataclass
class FillSpec:
    """How to populate the beams the user did not specify."""

    mode: str = "grid"              # grid | zero | from_weights
    spacing_deg: float = 4.0
    alt_min_deg: float = 30.0
    alt_max_deg: float = 90.0
    elliptical: bool = True         # auto elliptical spacing from array positions
    path: Optional[str] = None      # required for mode="from_weights"


@dataclass
class OutputSpec:
    """Where snapshots go."""

    upload: bool = False
    streams: List[int] = field(default_factory=lambda: list(DEFAULT_STREAMS))
    save_dir: Optional[str] = None


@dataclass
class TrackingSpec:
    """Fully-parsed, validated tracking-beam spec."""

    layout_csv: str
    beams: List[BeamSpec]
    fill: FillSpec
    output: OutputSpec
    freq_config: str = DEFAULT_FREQ_CONFIG
    calibration: Optional[str] = None
    inactive_antennas: List[int] = field(default_factory=list)
    scale: int = DEFAULT_SCALE
    cadence_sec: float = DEFAULT_CADENCE_SEC
    start_utc: str = "now"
    duration_sec: float = DEFAULT_DURATION_SEC
    lookahead_sec: float = DEFAULT_LOOKAHEAD_SEC
    n_beams: int = DEFAULT_N_BEAMS

    @property
    def n_specified(self) -> int:
        return len(self.beams)

    @property
    def n_fill(self) -> int:
        return self.n_beams - len(self.beams)

    @property
    def tracking_indices(self) -> List[int]:
        """Beam indices that move with time (need recompute each cadence)."""
        return [b.index for b in self.beams if b.is_tracking]

    def beam_inactive(self, beam: BeamSpec) -> Tuple[int, ...]:
        """Inactive antenna IDs for one beam: top-level list plus the beam's own."""
        return tuple(sorted(set(self.inactive_antennas) | set(beam.inactive_antennas)))

    @property
    def beam_overrides(self) -> Dict[Tuple[Optional[str], Tuple[int, ...]], List[int]]:
        """Override beams grouped by (cal path or None for the top-level cal, inactive IDs).

        Beams with neither a cal override nor extra inactive antennas are left out.
        """
        base = tuple(sorted(set(self.inactive_antennas)))
        groups: Dict[Tuple[Optional[str], Tuple[int, ...]], List[int]] = {}
        for b in self.beams:
            inactive = self.beam_inactive(b)
            if b.calibration is None and inactive == base:
                continue
            groups.setdefault((b.calibration, inactive), []).append(b.index)
        return groups

    @property
    def calibration_overrides(self) -> Dict[str, List[int]]:
        """Per-beam calibration overrides grouped by file: {cal path: [beam indices]}."""
        groups: Dict[str, List[int]] = {}
        for b in self.beams:
            if b.calibration is not None:
                groups.setdefault(b.calibration, []).append(b.index)
        return groups

    @classmethod
    def from_dict(cls, d: dict, *, resolve_sources: bool = True) -> "TrackingSpec":
        return _build_spec(d, resolve_sources=resolve_sources)


def load_spec(path, *, resolve_sources: bool = True) -> TrackingSpec:
    """Load and validate a tracking spec from a JSON file."""
    path = Path(path)
    if not path.exists():
        raise SpecError(f"Spec file not found: {path}")
    with open(path) as f:
        try:
            d = json.load(f)
        except json.JSONDecodeError as e:
            raise SpecError(f"Invalid JSON in {path}: {e}") from e
    return _build_spec(d, resolve_sources=resolve_sources)


def _beam_label(name: str, pos: int) -> str:
    """Prefix for beam-level errors: the beam's name and its position in ``beams``."""
    return f"beam '{name}' (beams[{pos}])" if name else f"beam beams[{pos}]"


def calibration_pols(path: str, active_pols: List[int]) -> List[Optional[int]]:
    if active_pols and (len(active_pols) > 1 or "{pol}" in str(path)):
        return active_pols
    return [None]


def _check_calibration(cal, active_pols, label="") -> None:
    if cal is None:
        return
    if not isinstance(cal, str) or not cal:
        raise SpecError(f"{label}calibration must be a file path string, got {cal!r}")
    for pol in calibration_pols(cal, active_pols):
        try:
            path = pol_path(cal, pol)
        except ValueError as exc:
            raise SpecError(f"{label}{exc}") from exc
        if not Path(path).is_file():
            suffix = "" if pol is None else f" (pol {pol})"
            raise SpecError(f"{label}calibration file not found: {path}{suffix}")


def _parse_beam_inactive(entry: dict, label: str) -> List[int]:
    """Validate a beam's optional ``inactive_antennas`` (a list of int antenna IDs)."""
    ids = entry.get("inactive_antennas", [])
    if not isinstance(ids, list) or not all(isinstance(a, int) and not isinstance(a, bool) for a in ids):
        raise SpecError(f"{label}: inactive_antennas must be a list of int antenna IDs, got {ids!r}")
    return sorted(set(ids))


def _layout_antenna_ids(layout_csv: str) -> Tuple[List[int], set]:
    """(sorted wired antenna IDs, set of active antenna IDs) of the layout."""
    # Imported lazily: only specs with inactive antennas need the layout here.
    from .snapshot import array_config_for
    cfg = array_config_for(layout_csv, [])
    return (sorted({int(a) for a in cfg.antenna_ids if a >= 0}),
            {int(a) for a in cfg.active_antenna_ids})


def _check_inactive(layout_csv: str, global_inactive: List[int], beams: List[BeamSpec]) -> None:
    """Inactive IDs (top-level and per-beam) must be wired antennas in the layout and
    leave >= 1 active antenna. The layout is read once, and only if some list is non-empty."""
    todo = [(pos, b) for pos, b in enumerate(beams) if b.inactive_antennas]
    if not global_inactive and not todo:
        return
    layout_ids, active_ids = _layout_antenna_ids(layout_csv)
    listing = f"(layout antennas: {layout_ids})"
    unknown = sorted(set(global_inactive) - set(layout_ids))
    if unknown:
        raise SpecError(f"inactive_antennas {unknown} are not in the layout {layout_csv} {listing}")
    if global_inactive and not active_ids - set(global_inactive):
        raise SpecError(f"inactive_antennas {sorted(set(global_inactive))} leave no active antenna")
    for pos, b in todo:
        label = _beam_label(b.name, pos)
        unknown = sorted(set(b.inactive_antennas) - set(layout_ids))
        if unknown:
            raise SpecError(f"{label}: inactive_antennas {unknown} are not in the layout "
                            f"{layout_csv} {listing}")
        inactive = sorted(set(global_inactive) | set(b.inactive_antennas))
        if not active_ids - set(inactive):
            raise SpecError(f"{label}: inactive_antennas {inactive} leave no active antenna")


def _parse_beam(entry: dict, pos: int, *, resolve_sources: bool) -> BeamSpec:
    if not isinstance(entry, dict):
        raise SpecError(f"Each beam must be an object, got {type(entry).__name__}")
    name = entry.get("name", "")
    index = entry.get("index")
    if index is not None and (not isinstance(index, int) or isinstance(index, bool) or index < 0):
        raise SpecError(f"{_beam_label(name, pos)}: index must be a non-negative integer, got {index!r}")

    has_track = "track" in entry
    has_stat = "stationary" in entry
    if has_track == has_stat:
        raise SpecError(
            f"{_beam_label(name, pos)}: must have exactly one of 'track' or 'stationary' "
            f"(got track={has_track}, stationary={has_stat})"
        )

    if has_track:
        t = entry["track"] or {}
        src = t.get("source")
        ra, dec = t.get("ra_deg"), t.get("dec_deg")
        if src is not None:
            if resolve_sources:
                # Imported lazily so spec parsing does not require astropy.
                from .sources import resolve_source
                ra, dec = resolve_source(src)
            if not name:
                name = str(src)
        elif ra is None or dec is None:
            raise SpecError(
                f"{_beam_label(name, pos)}: track must provide either 'source' or both "
                f"'ra_deg' and 'dec_deg'"
            )
        label = _beam_label(name, pos)
        return BeamSpec(kind="track", name=name, index=index,
                        ra_deg=ra, dec_deg=dec, source=src,
                        calibration=entry.get("calibration"),
                        inactive_antennas=_parse_beam_inactive(entry, label))
    else:
        s = entry["stationary"] or {}
        alt, az = s.get("alt_deg"), s.get("az_deg")
        if alt is None or az is None:
            raise SpecError(f"{_beam_label(name, pos)}: stationary must provide 'alt_deg' and 'az_deg'")
        label = _beam_label(name, pos)
        return BeamSpec(kind="stationary", name=name, index=index,
                        alt_deg=float(alt), az_deg=float(az),
                        calibration=entry.get("calibration"),
                        inactive_antennas=_parse_beam_inactive(entry, label))


def _assign_indices(beams: List[BeamSpec], n_beams: int) -> None:
    """Assign beam slots in place: respect explicit indices, fill the rest in order."""
    explicit = [b.index for b in beams if b.index is not None]
    dup = sorted({i for i in explicit if explicit.count(i) > 1})
    if dup:
        holders = "; ".join(
            f"index {i}: " + ", ".join(_beam_label(b.name, pos) for pos, b in enumerate(beams)
                                       if b.index == i)
            for i in dup)
        raise SpecError(f"duplicate beam indices: {holders}")
    for pos, b in enumerate(beams):
        if b.index is not None and b.index >= n_beams:
            raise SpecError(f"{_beam_label(b.name, pos)}: index {b.index} out of range "
                            f"0-{n_beams - 1} (n_beams={n_beams})")
    used = set(explicit)
    free = (i for i in range(n_beams) if i not in used)
    for b in beams:
        if b.index is None:
            try:
                b.index = next(free)
            except StopIteration:
                raise SpecError(f"more beams than slots (n_beams={n_beams})")


def _build_spec(d: dict, *, resolve_sources: bool) -> TrackingSpec:
    if "layout_csv" not in d:
        raise SpecError("spec missing required field 'layout_csv'")
    layout_csv = d["layout_csv"]
    if not Path(layout_csv).exists():
        raise SpecError(f"layout_csv not found: {layout_csv}")

    freq_config = d.get("freq_config", DEFAULT_FREQ_CONFIG)
    if freq_config not in _VALID_FREQ_CONFIGS:
        raise SpecError(
            f"freq_config must be one of {sorted(_VALID_FREQ_CONFIGS)}, got {freq_config!r}"
        )

    calibration = d.get("calibration")
    if isinstance(calibration, Path):
        calibration = str(calibration)

    inactive_antennas = d.get("inactive_antennas", [])
    if not isinstance(inactive_antennas, list) or not all(
            isinstance(a, int) and not isinstance(a, bool) for a in inactive_antennas):
        raise SpecError(f"inactive_antennas must be a list of int antenna IDs, got {inactive_antennas!r}")

    scale = int(d.get("scale", DEFAULT_SCALE))
    if scale <= 0:
        raise SpecError(f"scale must be positive, got {scale}")

    n_beams = int(d.get("n_beams", DEFAULT_N_BEAMS))
    if n_beams <= 0:
        raise SpecError(f"n_beams must be positive, got {n_beams}")

    cadence_sec = float(d.get("cadence_sec", DEFAULT_CADENCE_SEC))
    if cadence_sec <= 0:
        raise SpecError(f"cadence_sec must be positive, got {cadence_sec}")
    duration_sec = float(d.get("duration_sec", DEFAULT_DURATION_SEC))
    lookahead_sec = float(d.get("lookahead_sec", DEFAULT_LOOKAHEAD_SEC))

    beams_in = d.get("beams", [])
    if not isinstance(beams_in, list):
        raise SpecError("'beams' must be a list")
    beams = [_parse_beam(b, pos, resolve_sources=resolve_sources)
             for pos, b in enumerate(beams_in)]
    if len(beams) > n_beams:
        raise SpecError(f"{len(beams)} beams specified but n_beams={n_beams}")
    _assign_indices(beams, n_beams)
    _check_inactive(layout_csv, inactive_antennas, beams)
    if calibration is not None or any(b.calibration is not None for b in beams):
        from .snapshot import array_config_for

        pols = array_config_for(layout_csv, inactive_antennas).active_pols
        _check_calibration(calibration, pols)
        for pos, b in enumerate(beams):
            _check_calibration(b.calibration, pols, f"{_beam_label(b.name, pos)}: ")

    fd = d.get("fill", {}) or {}
    fill = FillSpec(
        mode=fd.get("mode", "grid"),
        spacing_deg=float(fd.get("spacing_deg", 4.0)),
        alt_min_deg=float(fd.get("alt_min_deg", 30.0)),
        alt_max_deg=float(fd.get("alt_max_deg", 90.0)),
        elliptical=bool(fd.get("elliptical", True)),
        path=fd.get("path"),
    )
    if fill.mode not in _VALID_FILL_MODES:
        raise SpecError(f"fill.mode must be one of {sorted(_VALID_FILL_MODES)}, got {fill.mode!r}")
    if fill.mode == "from_weights":
        if not fill.path:
            raise SpecError("fill.mode='from_weights' requires fill.path")
        if not Path(fill.path).exists():
            raise SpecError(f"fill.path not found: {fill.path}")

    od = d.get("output", {}) or {}
    streams = list(od.get("streams", DEFAULT_STREAMS))
    if not all(isinstance(s, int) and s >= 0 for s in streams):
        raise SpecError(f"output.streams must be non-negative integers, got {streams!r}")
    if len(set(streams)) != len(streams):
        raise SpecError(f"output.streams contains duplicates: {streams!r}")
    unknown = [s for s in streams if s not in DEFAULT_STREAMS]
    if unknown:
        raise SpecError(
            f"output.streams contains unknown stream id(s) {unknown}; "
            f"valid: {list(DEFAULT_STREAMS)}"
        )
    output = OutputSpec(
        upload=bool(od.get("upload", False)),
        streams=streams,
        save_dir=od.get("save_dir"),
    )

    return TrackingSpec(
        layout_csv=layout_csv,
        beams=beams,
        fill=fill,
        output=output,
        freq_config=freq_config,
        calibration=calibration,
        inactive_antennas=inactive_antennas,
        scale=scale,
        cadence_sec=cadence_sec,
        start_utc=d.get("start_utc", "now"),
        duration_sec=duration_sec,
        lookahead_sec=lookahead_sec,
        n_beams=n_beams,
    )
