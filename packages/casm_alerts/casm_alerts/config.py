from __future__ import annotations

import os
from pathlib import Path

from casm_io.site import site_path

import yaml


def load(path: str | Path | None = None) -> dict:
    source = site_path("alerts_config", override=path)
    cfg = yaml.safe_load(source.read_text())
    for key in ("db", "slack.channel_file", "slack.candidates_file", "gcn.credentials", "gcn.proxy"):
        value = cfg
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                raise ValueError(f"{source} is missing {key}")
            value = value[part]
    return cfg


def first_word(path: str) -> str | None:
    """First word of a one-line dotfile (Slack token, channel ID), or None."""
    try:
        return Path(os.path.expanduser(path)).read_text().split()[0]
    except (OSError, IndexError):
        return None
