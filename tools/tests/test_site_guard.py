"""Tests for tools/site_guard.py on planted lines.

The addresses are joined from parts so that this file passes the guard.
"""

import os
import subprocess
import sys
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1] / "site_guard.py"
IP = ".".join(["10", "1", "2", "3"])
MAC = ":".join(["aa", "bb", "cc", "dd", "ee", "ff"])
HOME = "/".join(["", "home", "someone"])
DATA = "/".join(["", "data", "archive", "x.h5"])
DISK = "nv" + "me3"


def guard(tmp_path, text):
    path = tmp_path / "sample.txt"
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)
    return subprocess.run([sys.executable, str(GUARD), str(path)], capture_output=True, text=True)


def test_addresses_inside_identifiers_found(tmp_path):
    lines = [f"ip_{IP}_eth0", f"server at {IP}.", f"mac_{MAC}_port", f"addr{MAC.upper()}Port",
             f"HOME={HOME}"]
    result = guard(tmp_path, "\n".join(lines) + "\n")
    assert result.returncode == 1
    assert result.stdout.count(": private IPv4: ") == 2
    assert result.stdout.count(": MAC address: ") == 2
    assert result.stdout.count(": home path: ") == 1


def test_longer_numbers_not_found(tmp_path):
    lines = [f"version 1.{IP}", f"oid {IP}.4", f"1{IP}", f"{IP}456", f"hex 0{MAC}"]
    result = guard(tmp_path, "\n".join(lines) + "\n")
    assert result.returncode == 0, result.stdout


def test_data_paths_and_disks_found(tmp_path):
    lines = [f"path = '{DATA}'", f"on {DISK} spool", f"scratch_{DISK}_dir", "/dev/" + "sdb1", "hd" + "d3 mirror"]
    result = guard(tmp_path, "\n".join(lines) + "\n")
    assert result.returncode == 1
    assert result.stdout.count(": data path: ") == 1
    assert result.stdout.count(": disk name: ") == 4


def test_relative_data_and_urls_not_found(tmp_path):
    lines = ["../data" + "/x.h5", "/api/data" + "/products", "x/data.npz", "nvme driver", "hdd" + "s"]
    result = guard(tmp_path, "\n".join(lines) + "\n")
    assert result.returncode == 0, result.stdout


def test_binary_file_reported(tmp_path):
    result = guard(tmp_path, b"\0" + IP.encode())
    assert result.returncode == 0
    assert "sample.txt: binary, not scanned" in result.stdout
    assert "1 binary file(s) not scanned" in result.stdout


def test_git_failure_stops(tmp_path):
    env = dict(os.environ, GIT_DIR=str(tmp_path / "no-repo"))
    result = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True, env=env,
                            cwd=tmp_path)
    assert result.returncode == 1
    assert "git ls-files failed" in result.stderr


def test_ai_attribution_found(tmp_path):
    lines = [
        "Co-Authored-By: " + "Cl" + "aude <noreply@example.com>",
        "Claude" + "-Session: https://example.com/x",
        "Generated with [" + "Cl" + "aude Code](https://example.com)",
    ]
    result = guard(tmp_path, "\n".join(lines) + "\n")
    assert result.returncode == 1
    assert result.stdout.count(": AI attribution: ") == 3


def test_human_co_author_not_found(tmp_path):
    result = guard(tmp_path, "Co-authored-by: Someone <someone@example.com>\n")
    assert result.returncode == 0, result.stdout
