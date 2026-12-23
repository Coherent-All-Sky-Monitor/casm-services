#!/usr/bin/env python3
"""Fail if a package changed and its CHANGELOG.md says nothing new.

A package passes when its files are unchanged against BASE, or when its
changelog gained a bullet under "## [Unreleased]" or a new release heading.
Edits to CHANGELOG.md alone do not need a bullet.

    python tools/changelog_check.py [BASE]    # BASE defaults to main
"""

import subprocess
import sys
from pathlib import Path


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    if result.returncode:
        sys.exit(f"changelog_check: git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def unreleased_bullets(text):
    bullets, inside = set(), False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line.startswith("## [Unreleased]")
        elif inside and line.lstrip().startswith(("- ", "* ")):
            bullets.add(line.strip())
    return bullets


def release_headings(text):
    return {line.strip() for line in text.splitlines()
            if line.startswith("## [") and not line.startswith("## [Unreleased]")}


def file_at(commit, path):
    result = subprocess.run(["git", "show", f"{commit}:{path}"], capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else ""


def main(argv):
    base = git("merge-base", argv[0] if argv else "main", "HEAD").strip()
    missing = []
    for package in sorted(p for p in Path("packages").iterdir() if p.is_dir()):
        changelog = package / "CHANGELOG.md"
        changed = [f for f in git("diff", "--name-only", base, "--", str(package)).splitlines()
                   if f != str(changelog)]
        if not changed:
            continue
        now = changelog.read_text() if changelog.exists() else ""
        before = file_at(base, changelog)
        if unreleased_bullets(now) - unreleased_bullets(before):
            continue
        if release_headings(now) - release_headings(before):
            continue
        missing.append(package.name)
        print(f"{package.name}: {len(changed)} file(s) changed, no new bullet under "
              f"## [Unreleased] in {changelog}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
