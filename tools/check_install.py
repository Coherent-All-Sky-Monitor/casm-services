"""Install one package alone, import all of it and ask each of its commands for --help.

    python3 tools/check_install.py casm_io

The tests run with every package and the test tools installed. A dependency that a
package forgot to name goes unnoticed there, and breaks `uv sync --package`.
The install goes to a temporary environment; `.venv` is not touched.
"""

import importlib
import os
import pkgutil
import subprocess
import sys
import tempfile
import tomllib
from importlib.metadata import distribution
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def failures(name: str) -> list[str]:
    """What does not work of the installed distribution ``name`` in this environment."""
    dist = distribution(name)
    modules, bad = dist.read_text("top_level.txt").split(), []
    for module in modules:
        try:
            package = importlib.import_module(module)
            for info in pkgutil.iter_modules(getattr(package, "__path__", []), module + "."):
                if info.name.rsplit(".", 1)[1] not in ("tests", "__main__"):
                    modules.append(info.name)
        except (Exception, SystemExit) as exc:
            bad.append(f"import {module}: {type(exc).__name__}: {exc}")
    for script in dist.entry_points.select(group="console_scripts"):
        run = subprocess.run([Path(sys.executable).with_name(script.name), "--help"],
                             capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        if run.returncode:
            bad.append(f"{script.name} --help: exit {run.returncode}\n{run.stderr}")
    return bad


def main() -> int:
    if sys.argv[1] == "--inside":
        bad = failures(sys.argv[2])
        print("\n".join(bad) or f"{sys.argv[2]}: every module imports, every command answers --help")
        return bool(bad)
    pyproject = ROOT / "packages" / sys.argv[1] / "pyproject.toml"
    name = tomllib.loads(pyproject.read_text())["project"]["name"]
    with tempfile.TemporaryDirectory() as env:
        environ = dict(os.environ, UV_PROJECT_ENVIRONMENT=env,
                       CASM_SITE_CONFIG=str(ROOT / "site.example.toml"))
        subprocess.run(["uv", "sync", "--quiet", "--frozen", "--no-dev", "--no-editable",
                        "--package", name],
                       cwd=ROOT, env=environ, check=True)
        return subprocess.run([Path(env, "bin", "python"), __file__, "--inside", name],
                              env=environ).returncode


if __name__ == "__main__":
    sys.exit(main())
