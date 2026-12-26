"""Source commit of an installed release."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def release_commit() -> str | None:
    """The casm-services commit this environment was built from, 12 hex digits.

    Read from ``RELEASE.json``, which the release builder writes at the root of
    the environment. None when there is no such file, as in a git checkout.
    """
    try:
        record = json.loads((Path(sys.prefix) / "RELEASE.json").read_text())
        return record["sources"]["casm-services"][:12]
    except (OSError, ValueError, KeyError, TypeError):
        return None
