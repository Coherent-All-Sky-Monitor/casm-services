"""t3_commit when casm_t3 runs from an installed release, which is not a git checkout."""

import json

import pytest

pytest.importorskip("casm_io")

from casm_t2 import release
from casm_t3 import event_archive

SHA = "099a3e4647b6b6b6b995d3cffc3d3fc03e747b9b"


def test_a_release_names_its_source_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(release.sys, "prefix", str(tmp_path))
    (tmp_path / "RELEASE.json").write_text(json.dumps({"sources": {"casm-services": SHA}}))
    assert event_archive.source_version() == SHA[:12]
