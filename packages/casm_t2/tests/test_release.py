"""The source commit read from a release's RELEASE.json."""

import json

from casm_t2 import release
from casm_t2.apps import t2d

SHA = "099a3e4647b6b6b6b995d3cffc3d3fc03e747b9b"


def test_a_release_names_its_source_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(release.sys, "prefix", str(tmp_path))
    (tmp_path / "RELEASE.json").write_text(json.dumps({"sources": {"casm-services": SHA}}))
    assert release.release_commit() == SHA[:12]
    assert t2d.source_version() == SHA[:12]


def test_without_a_usable_record_there_is_no_release_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(release.sys, "prefix", str(tmp_path))
    assert release.release_commit() is None
    (tmp_path / "RELEASE.json").write_text("{}")
    assert release.release_commit() is None
