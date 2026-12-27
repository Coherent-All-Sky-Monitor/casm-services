"""Settings loaded from ``~/.config/casm/monitor.yaml``.

YAML overrides site defaults for paths and hosts. A few keys can be
overridden by environment variables so that a test or a smoke run can point the
service at a scratch store without editing the file:

    CASM_MONITOR_CONFIG             path of the YAML file itself
    CASM_MONITOR_STORE_ROOT         store_root
    CASM_MONITOR_WEB_HOST           web.host
    CASM_MONITOR_WEB_PORT           web.port
    CASM_MONITOR_WEB_ALLOWED_HOSTS  web.allowed_hosts, comma separated
    CASM_MONITOR_ALLOW_UPLOAD       second permission gate ("1"/"true")

The Calibration tab's keys live under ``cal:`` (sources_enabled, window_half_min,
static_default, allow_upload). ``cal.allow_upload`` and the older top-level
``allow_upload`` mean the same thing; the ``cal`` section wins, and
CASM_MONITOR_ALLOW_UPLOAD must also be true. Both must be true for the weights
upload handler to run anything (casm-wiki
``decisions/2026-09-09-monitor-upload-button.md``).

Secrets are never stored in the repo: the redis password and the LMC port come
from medusa.cfg at runtime (:func:`read_medusa_cfg`); the site value ``lmc_port``
is used when medusa.cfg does not set ``LMC_PORT``.
"""

from __future__ import annotations

import logging
import os
from ipaddress import IPv4Address
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from casm_io.site import site_path, site_value

log = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "casm" / "monitor.yaml"
SNAP_MIN_READ_INTERVAL_S = 900.0

DEFAULT_CADENCES: dict[str, float] = {
    "obs": 30.0,
    "hella": 60.0,
    "hella_secondary": 600.0,
    "services": 30.0,
    "snap_gateway": 3600.0,
    "disks": 300.0,
    "gpus": 60.0,
    "weights": 120.0,
    "sky": 60.0,
    "vis": 30.0,
    # Not a collector cadence: the spacing the status strip grades the
    # visibility ITEMS against. One integration is 137.44 s and the newest one
    # is normally 2-3 integrations old (accumulation + the guard band + the
    # size/mtime stability poll), so three integrations is "fresh".
    "vis_integration": 3 * 137.438953472,
    "kafka_bp": 1.0,        # one poll per second inside the runner
    "kafka_bp_frame": 30.0,  # frame cadence used to grade the status strip
    "snapread": 60.0,
    "store": 300.0,
    # Visibilities server-rendered figures (matrix/spectra/autos PNGs).
    "figures": 1800.0,
}


# Per-stream shard TTLs in days. These are the PRODUCTION values, so a service
# started without a YAML file (or with one written before a stream existed) still
# expires its shards instead of keeping them for ever; the YAML's
# ``shard_ttl_days`` is merged on top, key by key.
DEFAULT_SHARD_TTL_DAYS: dict[str, float] = {
    "kafka_bp_full": 14.0,
    "kafka_bp_sub": 90.0,
    "vis_full": 3.0,
    "vis_avg8": 60.0,
}


# The keys load_settings reads. A dict lists the keys of a section, None takes any value.
KNOWN_KEYS: dict[str, Any] = {
    "store_root": None,
    "web": dict.fromkeys(("host", "port", "allowed_hosts")),
    "paths": dict.fromkeys(("vis_dir", "hella_cands_dir", "t2_db", "candidates_dir",
                            "candidate_annotations_root", "candidate_archive_root", "registry_dir",
                            "deployed_weights_csv", "medusa_cfg")),
    "kafka": dict.fromkeys(("bootstrap", "topics", "frame_timeout_s")),
    "hosts": dict.fromkeys(("secondary_ssh", "snap_gateway_ssh", "check_secondary")),
    "disks": None,
    "cadences": dict.fromkeys((*DEFAULT_CADENCES, "search")),
    "snap_gateway_min_interval_s": None,
    "snap": {
        "antenna_boards": {"from_csv": None},
        "outrigger": dict.fromkeys(("ip", "feng_id", "adc", "poll", "note")),
        "provisional_map": dict.fromkeys(("boards_csv", "inputs_csv", "note", "plank_order_note",
                                          "reference_pair")),
        "rewired": dict.fromkeys(("utc", "note")),
        "reindexed": dict.fromkeys(("utc", "note")),
        **dict.fromkeys(("snap_map_csv", "layout_csv", "relay_boards", "frequency_note",
                         "read_interval_s", "manual_min_interval_s", "per_board_timeout_s")),
    },
    "vis": dict.fromkeys(("dir", "cadence", "backfill_hours", "max_integrations_per_pass")),
    "shard_ttl_days": None,          # any stream name
    "cal": dict.fromkeys(("sources_enabled", "window_half_min", "static_default",
                          "ib_generator_script", "ib_generator_sha256", "allow_upload",
                          "workspace_allow_upload", "export_roots", "readers_use_corr_input")),
    "allow_upload": None,
}


def unknown_keys(raw: dict[str, Any], known: dict[str, Any] = KNOWN_KEYS, prefix: str = "") -> list[str]:
    """Keys of a loaded YAML that no setting reads, as dotted names."""
    found = []
    for key, value in raw.items():
        name = f"{prefix}{key}"
        if key not in known:
            found.append(name)
        elif known[key] is not None and isinstance(value, dict):
            found += unknown_keys(value, known[key], f"{name}.")
    return found


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Immutable service settings."""

    store_root: Path = field(default_factory=lambda: site_path("monitor_store_root"))
    observation_cache_root: Path | None = None
    web_host: str = "127.0.0.1"
    web_port: int = 8061
    # Host names the web app answers besides loopback, lower case, no port.
    web_allowed_hosts: tuple[str, ...] = ()
    vis_dir: Path = field(default_factory=lambda: site_path("vis_dir"))
    hella_cands_dir: Path = field(default_factory=lambda: site_path("hella_cands_dir"))
    t2_db: Path = field(default_factory=lambda: site_path("t2_db"))
    # Candidates tab (M5): T2/T3's plot/meta tree, same directory casm_t3's
    # web app reads (its ``CANDIDATES_DIR``).
    candidates_dir: Path = field(default_factory=lambda: site_path("candidates_dir"))
    # Durable human labels and retained training examples, never the T2 ledger.
    candidate_annotations_root: Path | None = None
    candidate_archive_root: Path = field(default_factory=lambda: site_path("events_root"))
    registry_dir: Path = field(default_factory=lambda: site_path("weights_registry"))
    deployed_weights_csv: Path = field(default_factory=lambda: site_path("deployed_weights_csv"))
    medusa_cfg: Path = field(default_factory=lambda: site_path("medusa_cfg"))
    kafka_bootstrap: str = field(default_factory=lambda: site_value("kafka_broker"))
    kafka_topics: tuple[str, ...] = ("casm_antenna_bp", "casm_antenna_ts", "casm_antenna_hg")
    # How long a bandpass frame waits for its six producers before it is
    # emitted incomplete. Must exceed the producer skew (~68 s measured
    # 2026-09-08); see casm_monitor.collectors.kafka_bp.
    kafka_frame_timeout_s: float = 150.0
    secondary_ssh: str = field(default_factory=lambda: site_value("secondary_host"))
    snap_gateway_ssh: str = field(default_factory=lambda: site_value("snap_gateway"))
    check_secondary: bool = False
    disks: tuple[str, ...] = field(default_factory=lambda: tuple(site_value("monitor_disks").split(os.pathsep)))
    cadences: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_CADENCES))
    snap_gateway_min_interval_s: float = 3600.0
    # SNAP board reads (the SNAP gateway). The antenna board list is never duplicated in
    # the YAML: it is read from ``snap_map_csv`` at runtime.
    snap_map_csv: Path = field(default_factory=lambda: site_path("snap_map_csv"))
    # Shared layout for the reader and board table:
    # the ``current`` symlink, never the stale antenna_layout_current.csv.
    snap_layout_csv: Path = field(default_factory=lambda: site_path("layout_csv"))
    snap_antenna_boards: tuple[str, ...] = ()  # empty = take them from the CSV
    # ``snap.provisional_map``: board inventory and per-input map used by the
    # SNAP reader and SNAPs page instead of snap_map_csv/snap_layout_csv.
    # Every other consumer keeps snap_layout_csv (``layout_csv``).
    snap_provisional_boards_csv: Path | None = None
    snap_provisional_inputs_csv: Path | None = None
    snap_provisional_note: str | None = None
    # One caveat line shown with the provisional note (``plank_order_note``).
    snap_provisional_order_note: str | None = None
    # Cross pair (packet_idx) the Overview draws when the map has no positions.
    snap_provisional_reference_pair: tuple[int, int] | None = None
    # Optional standalone receiver; not a member of the core timing/vis array.
    snap_outrigger_ip: str | None = None
    snap_outrigger_feng_id: int = 4
    snap_outrigger_adc: int = 7
    # Read only with ``poll: true``; otherwise never contacted and its saved
    # reads stay browsable on the SNAPs page.
    snap_outrigger_poll: bool = False
    snap_outrigger_note: str | None = None
    # ``snap.rewired``: saved spectra before this unix time come from a
    # different wiring, so SNAP views never join them to current labels.
    snap_rewired_ts: float | None = None
    snap_rewired_note: str | None = None
    # ``snap.reindexed``: F-engine ids changed at this unix time with the
    # wiring kept. Data keyed by packet or file index before it are other
    # inputs; SNAP spectra (keyed by board and ADC) are not split here.
    snap_reindexed_ts: float | None = None
    snap_reindexed_note: str | None = None
    # One line shown with the SNAP spectra (frequency-axis caveat).
    snap_frequency_note: str | None = None
    # PPS-only relays; none unless listed (each silent one costs a read timeout).
    snap_relay_boards: tuple[str, ...] = ()
    snap_read_interval_s: float = SNAP_MIN_READ_INTERVAL_S
    snap_manual_min_interval_s: float = 300.0
    snap_per_board_timeout_s: float = 60.0
    # Visibilities (M2). ``vis_dir`` above is the data directory; these two bound
    # the collector: how far back a first start backfills, and how many
    # integrations one pass may read (read 0.12 s each at 24 inputs, 0.24 to 0.28 s at 70).
    vis_backfill_hours: float = 12.0
    vis_max_per_pass: int = 64
    shard_ttl_days: dict[str, float] = field(
        default_factory=lambda: dict(DEFAULT_SHARD_TTL_DAYS)
    )
    # Calibration tab (M3). ``cal_sources_enabled`` is the ONLY gate on which
    # calibrator a build may solve on: the Sun is the only source the array is
    # sensitive enough to solve on today (operator 2026-09-08), the rest are
    # listed by the API as disabled until one config flag enables them.
    cal_sources_enabled: tuple[str, ...] = ("sun",)
    cal_window_half_min: float = 30.0
    # ``cal.readers_use_corr_input``: true only once casm_vis_analysis and
    # bf_weights_generator read packet_idx 64 and above at its correlator file
    # index (rowmap.corr_input). Until then calibration, diagnostics, transit
    # views and calibrated legacy views refuse data after ``snap.rewired``.
    cal_readers_use_corr_input: bool = False
    # Off-source window used to build the static template, as HH:MM-HH:MM on the
    # SAME UTC date as the solve (03:00 UTC is the local night before). This is
    # only a DEFAULT: the wiki wants the quiet window re-derived per epoch
    # (weights-verification.md, static-amplitude trap).
    cal_static_default: str = "03:00-03:30"
    # The IB (incoherent-beam) mask generator: a binary mask over the 132-slot
    # snap*12+adc vector, derived from a build's own CB weights. This is the
    # only script that may build one (casm-wiki weights-and-deploy.md step 6);
    # cal_build calls its ``main`` function, never hand-rolls the mask.
    cal_ib_generator_script: Path = field(default_factory=lambda: site_path("ib_generator_script"))
    # sha256 of the APPROVED contents of that script. cal_build refuses to run
    # a generator whose path is not the configured one or whose bytes are not
    # this hash: the script lives in a scratch directory anyone can edit, and
    # cal_build executes it in-process (2026-09-09 security review, finding 8).
    # An empty pin is not "no check": it is a refusal.
    cal_ib_generator_sha256: str = ""
    allow_upload: bool = False
    cal_workspace_allow_upload: bool = False
    cal_export_roots: tuple[Path, ...] = field(default_factory=lambda: tuple(
        Path(root).expanduser() for root in site_value("cal_export_roots").split(os.pathsep) if root
    ))
    config_path: Path | None = None

    # --- derived paths -------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.store_root / "monitor.sqlite"

    @property
    def shards_root(self) -> Path:
        return self.store_root / "shards"

    @property
    def jobs_root(self) -> Path:
        return self.store_root / "jobs"

    @property
    def cal_builds_root(self) -> Path:
        """Where cal_build jobs write their products (inside the store root)."""
        return self.store_root / "cal_builds"

    @property
    def layout_csv(self) -> Path:
        """The ONE antenna layout the whole service reads: the ``current``
        symlink (never the stale antenna_layout_current.csv). Same file the
        SNAPs tab and the cal driver use, so a ``casm-layout apply`` is picked
        up everywhere at once."""
        return self.snap_layout_csv

    @property
    def snap_map_provisional(self) -> bool:
        return self.snap_provisional_boards_csv is not None

    @property
    def snap_boards_csv(self) -> Path:
        """Board inventory of the SNAP reader and SNAPs page."""
        return self.snap_provisional_boards_csv or self.snap_map_csv

    @property
    def snap_inputs_csv(self) -> Path:
        """Per-input map of the SNAP reader and SNAPs page. Never used for
        Visibilities, Calibration, Kafka rows or weights (``layout_csv``)."""
        return self.snap_provisional_inputs_csv or self.snap_layout_csv

    def cadence(self, name: str, default: float = 60.0) -> float:
        return float(self.cadences.get(name, DEFAULT_CADENCES.get(name, default)))

    def shard_ttl_s(self, stream: str) -> float | None:
        days = self.shard_ttl_days.get(stream)
        return None if days is None else float(days) * 86400.0


def _config_relative(value: Any, config_file: Path) -> Path | None:
    """A path from the YAML; a relative one is relative to the YAML's directory."""
    if not value:
        return None
    path = Path(str(value))
    return path if path.is_absolute() else config_file.resolve().parent / path


def _reference_pair(value: Any) -> tuple[int, int] | None:
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in value)
            or value[0] == value[1]):
        raise ValueError("snap.provisional_map.reference_pair must be two different packet_idx integers")
    return int(value[0]), int(value[1])


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("SNAP notes must be strings")
    return value.strip() or None


def _utc_seconds(value: Any) -> float:
    """Unix seconds from an ISO-8601 UTC string (or a YAML timestamp)."""
    if isinstance(value, datetime):
        stamp = value
    else:
        try:
            stamp = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("snap.rewired.utc and snap.reindexed.utc must be ISO-8601, "
                             "e.g. 2026-01-01T00:00:00Z") from exc
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def _host_names(value: Any) -> tuple[str, ...]:
    """``web.allowed_hosts``: a list of host names, compared in lower case."""
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise ValueError("web.allowed_hosts must be a list of host names")
    return tuple(str(name).strip().lower() for name in value if str(name).strip())


def _strict_bool(section: dict[str, Any], key: str, name: str) -> bool:
    """A safety flag: absent is false; anything but a YAML boolean is an error."""
    value = section.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{name}.{key} must be true or false")
    return value


def _refuse_stray_snap_keys(raw: dict[str, Any], snap: dict[str, Any]) -> None:
    """Mis-indented provisional-map keys would silently turn the map off."""
    stray = [k for k in ("provisional_map", "rewired", "reindexed") if k in raw]
    stray += [f"snap.{k}" for k in ("boards_csv", "inputs_csv") if k in snap]
    if stray:
        raise ValueError(f"{', '.join(stray)} is mis-indented: it belongs under "
                         "snap.provisional_map (boards_csv, inputs_csv) or snap (provisional_map, rewired, "
                         "reindexed)")


def _provisional_map(snap: dict[str, Any], config_file: Path) -> dict[str, Any]:
    """``snap.provisional_map`` checked at load: when the key is present it must
    be a mapping naming two readable files. Absent key: ``{}``."""
    if "provisional_map" not in snap:
        return {}
    block = snap["provisional_map"]
    if not isinstance(block, dict) or not block:
        raise ValueError("snap.provisional_map must be a mapping with boards_csv and inputs_csv")
    for key in ("boards_csv", "inputs_csv"):
        value = block.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"snap.provisional_map.{key} must be a file path")
        path = _config_relative(value, config_file)
        if not path.is_file() or not os.access(path, os.R_OK):
            raise ValueError(f"snap.provisional_map.{key} {path} is not a readable file")
    return block


def config_path(explicit: str | os.PathLike[str] | None = None) -> Path:
    """Resolve which YAML file to load."""
    if explicit is not None:
        return Path(explicit)
    env = os.environ.get("CASM_MONITOR_CONFIG")
    if env:
        return Path(env)
    return DEFAULT_CONFIG_PATH


def load_settings(path: str | os.PathLike[str] | None = None) -> Settings:
    """Load settings from YAML, then apply environment overrides.

    A key that no setting reads (a typo, or an old name) is logged as a warning
    and ignored, so a service still starts with a newer or older file.
    Missing site values are resolved by Settings from the environment or site.toml.
    """
    p = config_path(path)
    raw: dict[str, Any] = {}
    if p.is_file():
        raw = yaml.safe_load(p.read_text()) or {}

    paths = raw.get("paths") or {}
    web = raw.get("web") or {}
    kafka = raw.get("kafka") or {}
    hosts = raw.get("hosts") or {}
    snap = raw.get("snap") or {}
    outrigger = snap.get("outrigger") or {}
    if not isinstance(outrigger, dict):
        raise ValueError("snap.outrigger must be a mapping")
    if outrigger:
        if not isinstance(outrigger.get('ip'), str):
            raise ValueError('snap.outrigger.ip must be an IPv4 address string')
        IPv4Address(outrigger['ip'])
        if (type(outrigger.get('feng_id', 4)) is not int or
                not 0 <= outrigger.get('feng_id', 4) < 11 or
                type(outrigger.get('adc', 7)) is not int or
                not 0 <= outrigger.get('adc', 7) < 12):
            raise ValueError("snap.outrigger requires feng_id 0–10 and adc 0–11")
        if not isinstance(outrigger.get('poll', False), bool):
            raise ValueError('snap.outrigger.poll must be true or false')
    _refuse_stray_snap_keys(raw, snap)
    provisional = _provisional_map(snap, p)
    rewired = snap.get("rewired") if "rewired" in snap else {}
    if not isinstance(rewired, dict) or ("rewired" in snap and rewired.get("utc") is None):
        raise ValueError("snap.rewired needs utc")
    if provisional and not rewired:
        raise ValueError("snap.provisional_map needs snap.rewired.utc (when the wiring changed)")
    reindexed = snap.get("reindexed") if "reindexed" in snap else {}
    if not isinstance(reindexed, dict) or ("reindexed" in snap and reindexed.get("utc") is None):
        raise ValueError("snap.reindexed needs utc")
    rewired_ts = _utc_seconds(rewired.get("utc")) if rewired else None
    reindexed_ts = _utc_seconds(reindexed.get("utc")) if reindexed else None
    if rewired_ts is not None and reindexed_ts is not None and reindexed_ts < rewired_ts:
        raise ValueError("snap.reindexed.utc is before snap.rewired.utc")
    vis = raw.get("vis") or {}
    cal = raw.get("cal") or {}
    # ``antenna_boards`` is either ``{from_csv: <path>}`` (the normal case: the
    # boards come from the SNAP map at runtime) or an explicit list of IPs used
    # to override it. Only the second form ends up in ``snap_antenna_boards``.
    snap_antenna_boards = snap.get("antenna_boards")
    if isinstance(snap_antenna_boards, dict):
        from_csv = snap_antenna_boards.get("from_csv")
        if from_csv:
            snap["snap_map_csv"] = from_csv
        snap_antenna_boards = ()
    elif snap_antenna_boards is None:
        snap_antenna_boards = ()
    cadences = dict(DEFAULT_CADENCES)
    cadences.update({str(k): float(v) for k, v in (raw.get("cadences") or {}).items()})
    # ``vis.cadence`` is the Visibilities section's own spelling of
    # ``cadences.vis``; whichever is present wins, the section last.
    if vis.get("cadence") is not None:
        cadences["vis"] = float(vis["cadence"])

    kw: dict[str, Any] = dict(
        web_host=str(web.get("host", Settings.web_host)),
        web_port=int(web.get("port", Settings.web_port)),
        web_allowed_hosts=_host_names(web.get("allowed_hosts") or ()),
        candidate_annotations_root=Path(paths["candidate_annotations_root"]) if paths.get("candidate_annotations_root") else None,
        kafka_topics=tuple(kafka.get("topics", Settings.kafka_topics)),
        kafka_frame_timeout_s=float(
            kafka.get("frame_timeout_s", Settings.kafka_frame_timeout_s)
        ),
        check_secondary=_as_bool(hosts.get("check_secondary", Settings.check_secondary)),
        cadences=cadences,
        # Clamped: the SNAP gateway is contacted at most once per hour, so a config that
        # asks for less is silently raised to the floor (the collector clamps
        # again in code and takes the slot with an atomic compare-and-set).
        snap_gateway_min_interval_s=max(
            float(raw.get("snap_gateway_min_interval_s", Settings.snap_gateway_min_interval_s)), 3600.0
        ),
        snap_antenna_boards=tuple(str(x) for x in snap_antenna_boards),
        snap_provisional_boards_csv=_config_relative(provisional.get("boards_csv"), p),
        snap_provisional_inputs_csv=_config_relative(provisional.get("inputs_csv"), p),
        snap_provisional_note=_optional_text(provisional.get("note")),
        snap_provisional_order_note=_optional_text(provisional.get("plank_order_note")),
        snap_provisional_reference_pair=_reference_pair(provisional.get("reference_pair")),
        snap_outrigger_ip=outrigger.get('ip'),
        snap_outrigger_feng_id=outrigger.get('feng_id', 4),
        snap_outrigger_adc=outrigger.get('adc', 7),
        snap_outrigger_poll=outrigger.get('poll', False),
        snap_outrigger_note=_optional_text(outrigger.get('note')),
        snap_rewired_ts=rewired_ts,
        snap_rewired_note=_optional_text(rewired.get("note")),
        snap_reindexed_ts=reindexed_ts,
        snap_reindexed_note=_optional_text(reindexed.get("note")),
        snap_frequency_note=_optional_text(snap.get("frequency_note")),
        snap_relay_boards=tuple(str(x) for x in snap.get("relay_boards", Settings.snap_relay_boards)),
        # Diagnostic reads have their own 15-minute floor, independent of the
        # slower connectivity probe (the collector applies the same floor).
        snap_read_interval_s=max(
            float(snap.get("read_interval_s", Settings.snap_read_interval_s)), SNAP_MIN_READ_INTERVAL_S
        ),
        snap_manual_min_interval_s=float(
            snap.get("manual_min_interval_s", Settings.snap_manual_min_interval_s)
        ),
        snap_per_board_timeout_s=float(
            snap.get("per_board_timeout_s", Settings.snap_per_board_timeout_s)
        ),
        vis_backfill_hours=max(0.0, float(vis.get("backfill_hours", Settings.vis_backfill_hours))),
        vis_max_per_pass=max(
            1, int(vis.get("max_integrations_per_pass", Settings.vis_max_per_pass))
        ),
        shard_ttl_days={
            **DEFAULT_SHARD_TTL_DAYS,
            **{str(k): float(v) for k, v in (raw.get("shard_ttl_days") or {}).items()},
        },
        cal_sources_enabled=tuple(
            str(x).strip().lower()
            for x in (cal.get("sources_enabled") or Settings.cal_sources_enabled)
        ),
        cal_window_half_min=float(cal.get("window_half_min", Settings.cal_window_half_min)),
        cal_readers_use_corr_input=_strict_bool(cal, "readers_use_corr_input", "cal"),
        cal_static_default=str(cal.get("static_default", Settings.cal_static_default)),
        cal_ib_generator_sha256=str(
            cal.get("ib_generator_sha256", Settings.cal_ib_generator_sha256)
        ).strip(),
        # ``cal.allow_upload`` is the M3 spelling; it takes precedence over
        # the older top-level key. The independent environment gate is below.
        allow_upload=_as_bool(
            cal.get("allow_upload", raw.get("allow_upload", Settings.allow_upload))
        ),
        cal_workspace_allow_upload=_as_bool(cal.get('workspace_allow_upload', False)),
        config_path=p if p.is_file() else None,
    )
    # Omit absent overrides so each field resolves its own site default.
    path_overrides = {
        "store_root": raw.get("store_root"),
        "vis_dir": vis.get("dir", paths.get("vis_dir")),
        "snap_map_csv": snap.get("snap_map_csv"),
        "snap_layout_csv": snap.get("layout_csv"),
        "cal_ib_generator_script": cal.get("ib_generator_script"),
    }
    for name in ("hella_cands_dir", "t2_db", "candidates_dir", "candidate_archive_root",
                 "registry_dir", "deployed_weights_csv", "medusa_cfg"):
        path_overrides[name] = paths.get(name)
    kw.update({name: Path(value).expanduser() for name, value in path_overrides.items() if value})
    if kafka.get("bootstrap"):
        kw["kafka_bootstrap"] = str(kafka["bootstrap"])
    for name in ("secondary_ssh", "snap_gateway_ssh"):
        if hosts.get(name):
            kw[name] = str(hosts[name])
    gateway = hosts.get("snap_gateway_ssh")
    ignored = [k for k in unknown_keys(raw) if k != f"cadences.{gateway}"]
    if ignored:
        log.warning("%s: no setting reads %s", p, ", ".join(ignored))
    if gateway and gateway in cadences and "snap_gateway" not in (raw.get("cadences") or {}):
        cadences["snap_gateway"] = cadences[gateway]
    if "disks" in raw:
        kw["disks"] = tuple(raw["disks"])
    if "export_roots" in cal:
        kw["cal_export_roots"] = tuple(Path(root).expanduser() for root in cal["export_roots"])
    if os.environ.get("CASM_MONITOR_STORE_ROOT"):
        kw["store_root"] = Path(os.environ["CASM_MONITOR_STORE_ROOT"])
    if os.environ.get("CASM_MONITOR_OBSERVATION_ROOT"):
        kw["observation_cache_root"] = Path(os.environ["CASM_MONITOR_OBSERVATION_ROOT"])
    if os.environ.get("CASM_MONITOR_CANDIDATE_ANNOTATIONS_ROOT"):
        kw["candidate_annotations_root"] = Path(os.environ["CASM_MONITOR_CANDIDATE_ANNOTATIONS_ROOT"])
    if os.environ.get("CASM_MONITOR_WEB_HOST"):
        kw["web_host"] = os.environ["CASM_MONITOR_WEB_HOST"]
    if os.environ.get("CASM_MONITOR_WEB_PORT"):
        kw["web_port"] = int(os.environ["CASM_MONITOR_WEB_PORT"])
    if os.environ.get("CASM_MONITOR_WEB_ALLOWED_HOSTS"):
        kw["web_allowed_hosts"] = _host_names(os.environ["CASM_MONITOR_WEB_ALLOWED_HOSTS"].split(","))
    kw['allow_upload'] = kw['allow_upload'] and _as_bool(os.environ.get('CASM_MONITOR_ALLOW_UPLOAD', '0'))
    kw['cal_workspace_allow_upload'] = kw['cal_workspace_allow_upload'] and _as_bool(os.environ.get('CASM_MONITOR_WORKSPACE_ALLOW_UPLOAD', '0'))

    return Settings(**kw)


def read_medusa_cfg(path: str | os.PathLike[str]) -> dict[str, str]:
    """Parse medusa.cfg (``KEY   value`` lines, ``#`` comments).

    Read-only: the file belongs to Fourier Space and is never written here.
    """
    out: dict[str, str] = {}
    p = Path(path)
    if not p.is_file():
        return out
    for line in p.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            out[parts[0]] = parts[1].strip()
    return out


@dataclass(frozen=True)
class MedusaEndpoints:
    """The handful of medusa.cfg values the collectors need."""

    redis_host: str = field(default_factory=lambda: site_value("primary_host"))
    redis_port: int = 6379
    redis_password: str | None = None
    lmc_host: str = field(default_factory=lambda: site_value("primary_host"))
    lmc_port: int = field(default_factory=lambda: int(site_value("lmc_port")))
    kafka_host: str = field(default_factory=lambda: site_value("primary_host"))
    kafka_port: int = 9092


def medusa_endpoints(settings: Settings) -> MedusaEndpoints:
    """Read redis/LMC/kafka endpoints out of medusa.cfg.

    The password is returned in memory only; it is never logged, never written
    to the store and never appears in the repo.
    """
    cfg = read_medusa_cfg(settings.medusa_cfg)
    return MedusaEndpoints(
        redis_host=site_value("primary_host", override=cfg.get("REDIS_HOST")),
        redis_port=int(cfg.get("REDIS_PORT", MedusaEndpoints.redis_port)),
        redis_password=cfg.get("REDIS_PW") or None,
        lmc_host=site_value("primary_host", override=cfg.get("SERVER_HOST")),
        lmc_port=int(site_value("lmc_port", override=cfg.get("LMC_PORT"))),
        kafka_host=site_value("primary_host", override=cfg.get("KAFKA_HOST")),
        kafka_port=int(cfg.get("KAFKA_PORT", MedusaEndpoints.kafka_port)),
    )
