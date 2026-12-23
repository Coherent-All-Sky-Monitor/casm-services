"""Live hella (T1) search thresholds from <hella_config_dir>/hella_<job>.cfg.

Format is one ``KEY value`` per line, e.g.::

    OUTPUT BOTH
    OUTPUTPATH <hella_cands_dir>/cands_2026-09-04-16:42:39.dat.0
    DM_MIN 20
    SNR 15

Jobs 0-3 run locally. The collector reads their files at the normal cadence
and fetches files for jobs 4-7 from the remote node every 10 minutes over SSH
(failures are tolerated: the node may be unreachable and the rest of the strip
must stay live).

Each file is parsed on its own and keyed by the job id in its **filename**,
never by splitting a concatenation on a token: ``OUTPUT`` is a prefix of
``OUTPUT_BANDPASS`` and ``OUTPUTPATH``, and any token-splitting collapses the
eight jobs into one block as soon as a key order changes. The remote read
therefore ships the filenames along with the contents::

    ssh <remote_host> 'for f in <hella_config_dir>/hella_*.cfg; do echo "=== $f"; cat "$f"; done'

and the output is split on the ``=== `` marker lines. ``hella_config_dir`` is a
site value (site.toml or ``CASM_HELLA_CONFIG_DIR``); both nodes use the same
directory.
"""

from __future__ import annotations

import glob
import re
import shlex
from pathlib import Path
from typing import Any

from casm_io.site import SiteValueMissing, site_value

from ..util import run
from .base import Collector, CollectorContext

NUMERIC_KEYS = ("SNR", "DM_MIN", "DM_MAX", "WIDTH_MIN", "WIDTH_MAX", "NBEAM", "GULP")
MARKER = "=== "

_JOB_RE = re.compile(r"hella_(\d+)\.cfg$")


def secondary_cmd(config_dir: str) -> str:
    """Remote shell command printing each cfg file after a ``=== <path>`` marker line."""
    pattern = shlex.quote(config_dir.rstrip("/")) + "/hella_*.cfg"
    return f'for f in {pattern}; do echo "{MARKER}$f"; cat "$f"; done'


def parse_hella_cfg(text: str) -> dict[str, str]:
    """One cfg file -> ``{KEY: value}``."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            out[parts[0]] = parts[1].strip()
    return out


def job_id_for(filename: str, block: dict[str, str] | None = None) -> int | None:
    """Job id from the filename (authoritative), else from OUTPUTPATH's tail."""
    match = _JOB_RE.search(str(filename))
    if match:
        return int(match.group(1))
    path = (block or {}).get("OUTPUTPATH", "")
    tail = path.rsplit(".", 1)[-1] if "." in path else ""
    return int(tail) if tail.isdigit() else None


def parse_cfg_files(files: dict[str, str]) -> dict[int, dict[str, str]]:
    """``{filename: contents}`` -> ``{job: {KEY: value}}``, one parse per file."""
    out: dict[int, dict[str, str]] = {}
    for name, text in files.items():
        block = parse_hella_cfg(text)
        if not block:
            continue
        job = job_id_for(name, block)
        if job is None:
            continue
        out[job] = block
    return out


def split_marked(text: str) -> dict[str, str]:
    """Split ``=== <dir>/hella_N.cfg`` + contents into ``{filename: contents}``."""
    files: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith(MARKER):
            current = line[len(MARKER) :].strip()
            files.setdefault(current, [])
            continue
        if current is None:
            continue
        files[current].append(line)
    return {name: "\n".join(lines) for name, lines in files.items()}


def _summarise(values: list[Any]) -> Any:
    """One value if all jobs agree, else a comma-joined string of the set."""
    uniq = sorted({str(v) for v in values})
    if len(uniq) == 1:
        try:
            return float(uniq[0])
        except ValueError:
            return uniq[0]
    return ",".join(uniq)


class HellaCollector(Collector):
    """Read HELLA thresholds locally or over SSH."""

    default_cadence_s = 60.0
    timeout_s = 60.0

    def __init__(self, settings, node: str | None = None, cadence_s: float | None = None) -> None:
        self.node = site_value("primary_label", override=node)
        self.local = self.node == site_value("primary_label")
        self.name = "hella" if self.local else "hella_secondary"
        super().__init__(settings, cadence_s)

    def _read(self) -> dict[int, dict[str, str]]:
        config_dir = site_value("hella_config_dir")
        if self.local:
            paths = sorted(glob.glob(str(Path(config_dir) / "hella_*.cfg")))
            return parse_cfg_files({p: Path(p).read_text(errors="replace") for p in paths})
        host = self.settings.secondary_ssh
        rc, out, err = run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, secondary_cmd(config_dir)],
            timeout=30.0,
        )
        if rc != 0:
            raise RuntimeError(f"ssh {host} hella cfg read failed (rc={rc}): {err.strip()[:200]}")
        return parse_cfg_files(split_marked(out))

    def collect(self, ctx: CollectorContext) -> None:
        try:
            blocks = self._read()
        except (OSError, RuntimeError, SiteValueMissing) as exc:
            # A missing/unreachable node or an unset config dir is reported, not fatal.
            # For an unset site value keep the first sentence: the rest names the site file.
            error = str(exc).split(". ")[0] if isinstance(exc, SiteValueMissing) else str(exc)
            ctx.scalar(f"hella.{self.node}.n_jobs", 0)
            ctx.event(
                "hella_cfg_unavailable",
                severity="warn",
                subject=self.node,
                detail={"error": error},
            )
            return

        snrs: list[Any] = []
        dm_mins: list[Any] = []
        for job, block in sorted(blocks.items()):
            tags = {"node": self.node, "job": job}
            for key in NUMERIC_KEYS:
                if key in block:
                    try:
                        value: float | str = float(block[key])
                    except ValueError:
                        value = block[key]
                    ctx.scalar(f"hella.{key.lower()}", value, tags=tags)
            if "SNR" in block:
                snrs.append(block["SNR"])
            if "DM_MIN" in block:
                dm_mins.append(block["DM_MIN"])

        ctx.scalar(f"hella.{self.node}.n_jobs", len(blocks))
        ctx.scalar(f"hella.{self.node}.jobs", ",".join(str(j) for j in sorted(blocks)))
        if snrs:
            ctx.on_change(
                f"hella.{self.node}.snr",
                _summarise(snrs),
                kind="hella_threshold_change",
                severity="info",
                subject=f"{self.node} SNR",
            )
        if dm_mins:
            ctx.on_change(
                f"hella.{self.node}.dm_min",
                _summarise(dm_mins),
                kind="hella_threshold_change",
                severity="info",
                subject=f"{self.node} DM_MIN",
            )
