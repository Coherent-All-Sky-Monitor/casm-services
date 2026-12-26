"""Injection file formats and live statistics, with no external services."""

import subprocess
import sys

import numpy as np
import pytest

from casm_t2 import frb_noise_fil
from casm_t2.apps import inject_daemon


def test_injection_module_commands(tmp_path, monkeypatch):
    commands = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        assert kwargs["check"] and "cwd" not in kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout="INJECTED_SNR_ESTIMATE 21.375  method=canonical")

    monkeypatch.setattr(subprocess, "run", run)
    dada, snr = inject_daemon.make_injection_files(15, 8, 2, 7, tmp_path, "shot")
    assert (dada, snr) == (tmp_path / "shot.dada", 21.375)
    generate, convert = commands
    assert generate[:3] == [sys.executable, "-m", "casm_t2.frb_noise_fil"]
    assert convert[:3] == [sys.executable, "-m", "casm_t2.convert_fil_to_dada"]
    assert convert[convert.index("--input") + 1] == generate[generate.index("--output") + 1]
    assert convert[convert.index("--hdr_injbeam") + 1] == "7"


def test_dada_gulps_match_generated_counts(tmp_path):
    fil = frb_noise_fil.gen_filterbank(
        duration_samps=32, DM=0, with_noise=False, output_fname_base=tmp_path / "pulse.fil")
    dada = tmp_path / "pulse.dada"
    subprocess.run(
        [sys.executable, "-m", "casm_t2.convert_fil_to_dada", "--input", fil, "--output", dada,
         "--nchan", "3072", "--nbeam", "1", "--ibeam", "0", "--gulp_samps", "16", "--hdr_injbeam", "7"],
        cwd=tmp_path, check=True)
    header = dada.read_bytes()[:4096].rstrip(b"\0").splitlines()
    assert b"INJ_BEAM 7" in header and b"NBIT 16" in header
    assert b"FILE_SIZE 196608" in header and b"RESOLUTION 98304" in header
    counts = np.frombuffer(fil.read_bytes().split(b"HEADER_END", 1)[1], dtype=np.uint8)
    gulps = np.fromfile(dada, dtype=np.float16, offset=4096).reshape(2, 3072, 16)
    np.testing.assert_array_equal(gulps, counts.reshape(2, 16, 3072).transpose(0, 2, 1))


def test_redis_password_stays_out_of_arguments_and_cache(tmp_path, monkeypatch):
    secret = tmp_path / "password"
    secret.write_text("synthetic-password\n")
    monkeypatch.setenv("CASM_REDIS_PASSWORD_FILE", str(secret))
    cache = tmp_path / "stats.json"

    def run(cmd, **kwargs):
        assert cmd[:4] == ["redis-cli", "-h", "node-a", "get"]
        assert "synthetic-password" not in cmd
        assert kwargs["env"]["REDISCLI_AUTH"] == "synthetic-password"
        return subprocess.CompletedProcess(cmd, 0, stdout="128" if cmd[-1].endswith("_mean") else "20")

    monkeypatch.setattr(subprocess, "run", run)
    assert frb_noise_fil.query_live_noise_std(7, cache_path=cache)[:2] == (128, 20)
    assert "synthetic-password" not in cache.read_text()
    secret.unlink()
    assert frb_noise_fil.query_live_noise_std(7, cache_path=cache)[:2] == (128, 20)


def test_redis_password_comes_from_medusa_cfg_without_a_password_file(tmp_path, monkeypatch):
    cfg = tmp_path / "medusa.cfg"
    cfg.write_text("# settings\nREDIS_PORT   6379\n#REDIS_PW  old\nREDIS_PW     synthetic-password\n")
    monkeypatch.setenv("CASM_MEDUSA_CFG", str(cfg))
    assert frb_noise_fil._redis_password() == "synthetic-password"

    secret = tmp_path / "password"
    secret.write_text("other-password\n")
    monkeypatch.setenv("CASM_REDIS_PASSWORD_FILE", str(secret))
    assert frb_noise_fil._redis_password() == "other-password"


def test_medusa_cfg_without_a_password_names_the_file(tmp_path, monkeypatch):
    cfg = tmp_path / "medusa.cfg"
    cfg.write_text("REDIS_PORT 6379\n")
    monkeypatch.setenv("CASM_MEDUSA_CFG", str(cfg))
    with pytest.raises(ValueError, match="no REDIS_PW in .*medusa.cfg"):
        frb_noise_fil._redis_password()
