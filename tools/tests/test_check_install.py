"""tools/check_install.py on a small installed package."""

import importlib.util
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("check_install", Path(__file__).parents[1] / "check_install.py")
check_install = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_install)


@pytest.mark.parametrize("line, bad", [
    ("import json", 0),
    ("import a_package_nobody_named", 1),
    ("raise SystemExit(2)", 1),
])
def test_a_module_that_does_not_import_is_reported(tmp_path, monkeypatch, line, bad):
    name = f"demo_{abs(hash(line))}"
    (tmp_path / name / "sub").mkdir(parents=True)
    (tmp_path / name / "__init__.py").touch()
    (tmp_path / name / "sub" / "__init__.py").touch()
    (tmp_path / name / "sub" / "deep.py").write_text(line + "\n")
    info = tmp_path / f"{name}-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1\n")
    (info / "top_level.txt").write_text(name + "\n")
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    found = check_install.failures(name)
    assert len(found) == bad
    assert all(f"import {name}.sub.deep: " in text for text in found)
