#!/usr/bin/env python3
"""Release one package: date its changelog, bump its version, tag it.

    python tools/release.py PKG X.Y.Z

Moves the "## [Unreleased]" bullets under "## [X.Y.Z] - <today>", sets
version = "X.Y.Z" in packages/PKG/pyproject.toml and in any __version__ line,
refreshes uv.lock, commits these files and creates the annotated tag PKG/vX.Y.Z with the changelog
section as its message. Nothing is pushed.
"""

import datetime
import re
import subprocess
import sys
from pathlib import Path


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def stop(message):
    sys.exit(f"release: {message}")


def split_unreleased(text):
    """Return (text before the Unreleased heading, its body, the rest)."""
    match = re.search(r"^## \[Unreleased\][^\n]*\n", text, re.M)
    if not match:
        stop("no '## [Unreleased]' heading in the changelog")
    end = re.search(r"^## ", text[match.end():], re.M)
    body_end = match.end() + end.start() if end else len(text)
    return text[:match.start()], text[match.end():body_end], text[body_end:]


def main(argv):
    if len(argv) != 2:
        stop("usage: release.py PKG X.Y.Z")
    package, version = argv
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        stop(f"version must look like 1.2.3, got {version!r}")
    root = Path("packages") / package
    changelog, pyproject = root / "CHANGELOG.md", root / "pyproject.toml"
    if not changelog.exists() or not pyproject.exists():
        stop(f"{root} needs both CHANGELOG.md and pyproject.toml")
    tag = f"{package}/v{version}"
    if run("git", "tag", "--list", tag, capture_output=True).stdout.strip():
        stop(f"tag {tag} already exists")
    if run("git", "status", "--porcelain", capture_output=True).stdout.strip():
        stop("commit or drop your changes first; the release commit holds only the release")

    head, body, rest = split_unreleased(changelog.read_text())
    if not re.search(r"^\s*[-*] ", body, re.M):
        stop(f"nothing under '## [Unreleased]' in {changelog}")
    text = pyproject.read_text()
    current = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    if not current:
        stop(f"no static version in {pyproject}")
    old = tuple(int(x) for x in re.findall(r"\d+", current.group(1))[:3])
    if tuple(int(x) for x in version.split(".")) <= old:
        stop(f"{version} is not above the current version {current.group(1)}")

    today = datetime.date.today().isoformat()
    section = f"## [{version}] - {today}\n{body.rstrip()}\n"
    changelog.write_text(f"{head}## [Unreleased]\n\n{section}\n{rest}")
    pyproject.write_text(text[:current.start(1)] + version + text[current.end(1):])

    changed = [changelog, pyproject]
    for source in root.rglob("__init__.py"):
        code = source.read_text()
        new = re.sub(r'^__version__ = "[^"]*"', f'__version__ = "{version}"', code, flags=re.M)
        if new != code:
            source.write_text(new)
            changed.append(source)

    run("uv", "lock")
    run("git", "add", "uv.lock", *map(str, changed))
    run("git", "commit", "-q", "-m", f"{package}: release {version}")
    notes = f"{package} {version}\n\n{body.strip()}\n"
    run("git", "tag", "-a", tag, "-F", "-", input=notes)
    print(f"Tagged {tag}. Check it with 'git show {tag}'. Nothing was pushed.")


if __name__ == "__main__":
    main(sys.argv[1:])
