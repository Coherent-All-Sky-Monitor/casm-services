"""tools/release.py: one release changes every place that names the version."""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, text=True, capture_output=True).stdout


def test_a_release_bumps_the_version_everywhere_and_tags_it(tmp_path, monkeypatch):
    package = tmp_path / "packages" / "demo"
    (package / "demo").mkdir(parents=True)
    (package / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n- Adds a thing.\n")
    (package / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1.0.0"\n')
    (package / "demo" / "__init__.py").write_text('"""Demo."""\n__version__ = "1.0.0"\n')
    (tmp_path / "uv.lock").write_text("")
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Demo")
    git(tmp_path, "config", "user.email", "demo@example.com")
    git(tmp_path, "config", "core.hooksPath", "/dev/null")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "start")
    monkeypatch.chdir(tmp_path)
    real_run = release.run
    monkeypatch.setattr(release, "run", lambda *a, **k: None if a[0] == "uv" else real_run(*a, **k))

    release.main(["demo", "1.1.0"])

    assert '__version__ = "1.1.0"' in (package / "demo" / "__init__.py").read_text()
    assert 'version = "1.1.0"' in (package / "pyproject.toml").read_text()
    assert "- Adds a thing." in git(tmp_path, "tag", "-l", "--format=%(contents)", "demo/v1.1.0")
    assert git(tmp_path, "status", "--porcelain") == ""
