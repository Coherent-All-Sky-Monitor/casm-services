#!/usr/bin/env python3
"""Fail if a file holds site details or an agent file is tracked.

Checks generic patterns only: private IPv4 addresses, home, mount and data
paths, disk device names, MAC addresses, AI attribution and agent instruction
files. Real host and site names live in the site store, never in this
repository. Addresses match inside identifiers too, followed by "_" or a letter.

    python tools/site_guard.py            # every tracked file
    python tools/site_guard.py FILE ...   # only these files (pre-commit)

A line that must keep a match carries the marker "site-guard: allow".
Binary files are listed as not scanned; check them by eye.
"""

import re
import subprocess
import sys
from pathlib import Path

PATTERNS = {
    # A digit, or a digit and a dot, on either side makes it part of a longer number.
    "private IPv4": re.compile(
        r"(?<!\d)(?<!\d\.)(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3}(?!\.?\d)"
    ),
    "home path": re.compile(r"/home/[\w.-]+"),  # site-guard: allow
    "mount path": re.compile(r"/mnt/"),  # site-guard: allow
    # An absolute data path; relative paths and URL paths do not count.
    "data path": re.compile(r"(?<![\w.~-])/data/"),  # site-guard: allow
    # A letter or digit on either side makes it part of a longer word.
    "disk name": re.compile(r"(?<![A-Za-z0-9])(?:nvme\d+(?:n\d+)?|hdd\d+|ssd\d+)(?![a-z0-9])|/dev/sd[a-z]"),
    # AI co-author lines, session trailers and tool links. A human co-author is fine.
    "AI attribution": re.compile(
        r"co-authored-by:[^\n]*(?:claude|anthropic|openai|chatgpt|codex|copilot)"  # site-guard: allow
        r"|claude-session|claude\.ai/|noreply@anthropic|generated with \[?claude",  # site-guard: allow
        re.IGNORECASE,
    ),
    # A hex digit on either side makes it part of a longer hex string.
    "MAC address": re.compile(
        r"(?<![0-9a-f])[0-9a-f]{2}([:-])(?:[0-9a-f]{2}\1){4}[0-9a-f]{2}(?![0-9a-f])", re.IGNORECASE
    ),
}
AGENT_FILES = re.compile(
    r"(^|/)(CLAUDE(\.local)?\.md|AGENTS\.md|GEMINI\.md|\.claude/|\.codex/|\.cursor/|\.aider)"
)
ALLOW = "site-guard: allow"


def tracked_files():
    out = subprocess.run(["git", "ls-files", "-z"], capture_output=True)
    if out.returncode:
        sys.exit(f"site_guard: git ls-files failed: {out.stderr.decode().strip()}")
    return [name for name in out.stdout.decode().split("\0") if name]


def scan(path):
    """Return (line number, label, match) for each hit in one file, or None for a binary file."""
    try:
        data = Path(path).read_bytes()
    except (FileNotFoundError, IsADirectoryError):
        return []
    if b"\0" in data[:8192]:
        return None
    hits = []
    for number, line in enumerate(data.decode(errors="replace").splitlines(), 1):
        if ALLOW in line:
            continue
        for label, pattern in PATTERNS.items():
            for match in pattern.finditer(line):
                hits.append((number, label, match.group(0)))
    return hits


def main(argv):
    files = argv or tracked_files()
    failed = skipped = 0
    for path in files:
        if AGENT_FILES.search(path):
            print(f"{path}: agent file, keep it untracked")
            failed += 1
        hits = scan(path)
        if hits is None:
            print(f"{path}: binary, not scanned")
            skipped += 1
            continue
        for number, label, text in hits:
            print(f"{path}:{number}: {label}: {text}")
            failed += 1
    if skipped:
        print(f"site_guard: {skipped} binary file(s) not scanned; check them by eye.")
    if failed:
        print(f"site_guard: {failed} finding(s). Move site details to the site store.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
