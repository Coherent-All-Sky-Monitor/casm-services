"""Config loading, env overrides and medusa.cfg parsing."""

from __future__ import annotations

import os
import sys
from pathlib import Path
import pytest
import yaml

from casm_monitor.config import (
    KNOWN_KEYS,
    Settings,
    load_settings,
    medusa_endpoints,
    read_medusa_cfg,
    unknown_keys,
)


def test_beam_interpreter_override(tmp_path, monkeypatch):
    from casm_monitor.beams import config

    path = tmp_path / "beams.yaml"
    monkeypatch.setenv("CASM_MONITOR_BEAMS_CONFIG", str(path))
    assert config.load().python == sys.executable
    path.write_text(f"python: {tmp_path}/bin/python\n")
    assert config.load().python == str(tmp_path / "bin/python")


def test_ships_examples():
    folder = Path(__file__).resolve().parents[1] / "config"
    assert (folder / "monitor.example.yaml").is_file()
    assert (folder / "beams.example.yaml").is_file()
    for example in folder.glob("*.example.yaml"):
        assert "REDIS_PW" not in example.read_text()


def test_example_config_has_only_known_keys():
    example = Path(__file__).resolve().parents[1] / "config" / "monitor.example.yaml"
    assert unknown_keys(yaml.safe_load(example.read_text())) == []


def test_unknown_keys_are_reported_and_ignored(tmp_path, caplog):
    path = tmp_path / "monitor.yaml"
    path.write_text("hosts:\n  old_ssh: a.example\n  snap_gateway_ssh: gw\n"
                    "cadences:\n  obs: 7\n  hella_old: 600\n  gw: 7200\n"
                    "snap:\n  outrigger:\n    pol: true\n    ip: 192.0.2.1\n"
                    "shard_ttl_days:\n  any_stream: 2\nserch: {}\n")
    assert load_settings(path).cadence("obs") == 7.0
    assert "hosts.old_ssh, cadences.hella_old, snap.outrigger.pol, serch" in caplog.text


class Reads(dict):
    """A YAML section that records the keys it is asked for."""

    def __init__(self, known, seen, prefix=""):
        super().__init__({k: Reads(v, seen, f"{prefix}{k}.") for k, v in known.items() if v})
        self.seen, self.prefix = seen, prefix

    def __bool__(self):
        return True                      # load_settings reads "section or {}"

    def get(self, key, default=None):
        self.seen.add(self.prefix + str(key))
        return super().get(key, default)

    def __contains__(self, key):
        self.seen.add(self.prefix + str(key))
        return super().__contains__(key)

    def __getitem__(self, key):
        self.seen.add(self.prefix + str(key))
        return super().__getitem__(key)


def test_known_keys_are_the_keys_that_are_read(tmp_path, monkeypatch):
    """A setting that is renamed or added in one place only fails here."""
    known = {k: v for k, v in KNOWN_KEYS.items() if k != "cadences"}
    seen = set()
    raw = Reads(known, seen)
    # The blocks that must be complete to load; the rest falls back to defaults.
    for name in ("boards_csv", "inputs_csv"):
        (tmp_path / name).touch()
        dict.__setitem__(raw["snap"]["provisional_map"], name, str(tmp_path / name))
    dict.__setitem__(raw["snap"]["outrigger"], "ip", "192.0.2.1")
    for block in ("rewired", "reindexed"):
        dict.__setitem__(raw["snap"][block], "utc", "2026-01-01T00:00:00Z")
    path = tmp_path / "monitor.yaml"
    path.write_text("web: {}\n")
    monkeypatch.setattr(yaml, "safe_load", lambda _text: raw)
    load_settings(path)

    def names(known, prefix=""):
        for key, value in known.items():
            yield prefix + key
            yield from names(value or {}, f"{prefix}{key}.")
    # Asked for only to refuse them there: they belong one level down.
    misplaced = {"provisional_map", "rewired", "reindexed", "snap.boards_csv", "snap.inputs_csv"}
    assert seen - misplaced - {"cadences"} == set(names(known))


def test_load_site_defaults(synthetic_site, monkeypatch):
    monkeypatch.delenv("CASM_MONITOR_STORE_ROOT", raising=False)
    s = load_settings()
    assert s.store_root == synthetic_site / "monitor_store_root"
    assert s.vis_dir == synthetic_site / "vis_dir"
    assert s.hella_cands_dir == synthetic_site / "hella_cands_dir"
    assert s.t2_db == synthetic_site / "t2_db"
    assert s.registry_dir == synthetic_site / "weights_registry"
    assert s.deployed_weights_csv == synthetic_site / "deployed_weights_csv"
    assert s.kafka_bootstrap == "local.example:9092"
    assert s.snap_gateway_ssh == "gateway.example"
    assert s.cal_export_roots == (synthetic_site / "cal_export_roots",)
    assert not s.allow_upload and not s.cal_workspace_allow_upload
    assert s.cadence("sky") == 60.0
    assert s.db_path == s.store_root / "monitor.sqlite"


def test_site_precedence_and_missing_value(tmp_path, monkeypatch):
    from casm_io.site import SiteValueMissing

    config = tmp_path / "monitor.yaml"
    monkeypatch.setenv("CASM_VIS_DIR", str(tmp_path / "env"))
    assert load_settings(config).vis_dir == tmp_path / "env"
    config.write_text(f"vis:\n  dir: {tmp_path / 'yaml'}\n")
    assert load_settings(config).vis_dir == tmp_path / "yaml"
    monkeypatch.setenv("CASM_SITE_CONFIG", str(tmp_path / "missing.toml"))
    monkeypatch.delenv("CASM_MONITOR_STORE_ROOT", raising=False)
    with pytest.raises(SiteValueMissing, match="CASM_MONITOR_STORE_ROOT"):
        load_settings(config)


def test_env_config_path_and_overrides(tmp_path, monkeypatch):
    cfg = tmp_path / "m.yaml"
    cfg.write_text(
        "store_root: /tmp/does-not-matter\n"
        "web:\n  host: 127.0.0.1\n  port: 9\n"
        "cadences:\n  obs: 7\n"
        "shard_ttl_days:\n  demo: 2\n"
        "allow_upload: false\n"
    )
    monkeypatch.setenv("CASM_MONITOR_CONFIG", str(cfg))
    monkeypatch.setenv("CASM_MONITOR_STORE_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("CASM_MONITOR_WEB_PORT", "8099")
    monkeypatch.setenv("CASM_MONITOR_ALLOW_UPLOAD", "1")
    s = load_settings()
    assert s.config_path == cfg
    assert s.store_root == tmp_path / "store"
    assert s.web_port == 8099
    assert s.cadence("obs") == 7.0
    assert s.shard_ttl_s("demo") == 2 * 86400.0
    assert s.allow_upload is False  # environment cannot override a closed YAML gate


def test_missing_file_falls_back_to_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv("CASM_MONITOR_STORE_ROOT", raising=False)
    s = load_settings(tmp_path / "nope.yaml")
    assert s.config_path is None
    assert s.store_root == Settings().store_root


@pytest.mark.parametrize('requested,expected', [(None,900), (1,900), (899,900), (900,900), (3600,3600), (7200,7200)])
def test_snap_read_interval_floor(tmp_path, requested, expected):
    from casm_monitor.collectors.snapread import snap_read_interval_s
    from dataclasses import replace
    cfg = tmp_path/'cadence.yaml'
    cfg.write_text('snap: {}\n' if requested is None else f'snap:\n  read_interval_s: {requested}\n')
    settings = load_settings(cfg)
    assert settings.snap_read_interval_s == expected
    assert snap_read_interval_s(settings) == expected
    # Direct Settings callers receive the same scheduler floor.
    if requested is not None:
        assert snap_read_interval_s(replace(settings, snap_read_interval_s=requested)) == expected


def test_calibration_export_roots_and_independent_upload_gate(tmp_path, monkeypatch):
    config = tmp_path/'monitor.yaml'
    config.write_text('cal:\n  allow_upload: true\n  workspace_allow_upload: false\n  export_roots:\n    - /tmp/test-export-root\n')
    monkeypatch.delenv('CASM_MONITOR_ALLOW_UPLOAD', raising=False)
    monkeypatch.delenv('CASM_MONITOR_WORKSPACE_ALLOW_UPLOAD', raising=False)
    settings = load_settings(config)
    assert not settings.allow_upload and not settings.cal_workspace_allow_upload
    assert settings.cal_export_roots == (Path('/tmp/test-export-root'),)
    monkeypatch.setenv('CASM_MONITOR_WORKSPACE_ALLOW_UPLOAD','1')
    assert not load_settings(config).cal_workspace_allow_upload
    monkeypatch.setenv('CASM_MONITOR_WORKSPACE_ALLOW_UPLOAD','0')
    assert not load_settings(config).cal_workspace_allow_upload


@pytest.mark.parametrize('yaml_gate', [False, True])
@pytest.mark.parametrize('env_gate', [None, '0', '1'])
def test_upload_requires_both_configuration_and_environment(tmp_path, monkeypatch, yaml_gate, env_gate):
    config=tmp_path/'gates.yaml'
    config.write_text(f'cal:\n  allow_upload: {str(yaml_gate).lower()}\n  workspace_allow_upload: {str(yaml_gate).lower()}\n')
    for key in ('CASM_MONITOR_ALLOW_UPLOAD','CASM_MONITOR_WORKSPACE_ALLOW_UPLOAD'):
        monkeypatch.delenv(key, raising=False)
        if env_gate is not None: monkeypatch.setenv(key,env_gate)
    settings=load_settings(config)
    assert settings.allow_upload == (yaml_gate and env_gate=='1')
    assert settings.cal_workspace_allow_upload == (yaml_gate and env_gate=='1')


def test_read_medusa_cfg(tmp_path):
    p = tmp_path / "medusa.cfg"
    p.write_text(
        "# comment\nREDIS_HOST                local.example\nREDIS_PORT   6379\n"
        "REDIS_PW   sekrit\nLMC_PORT   40300\nKAFKA_PORT  9092\nSERVER_HOST local.example\n"
    )
    cfg = read_medusa_cfg(p)
    assert cfg["REDIS_HOST"] == "local.example"
    ep = medusa_endpoints(Settings(medusa_cfg=p))
    assert (ep.redis_host, ep.redis_port, ep.redis_password) == ("local.example", 6379, "sekrit")
    assert (ep.lmc_host, ep.lmc_port) == ("local.example", 40300)


@pytest.mark.site
@pytest.mark.skipif(os.getenv("CASM_SITE_TESTS") != "1", reason="requires local service configuration")
def test_no_secret_in_repo():
    """The redis password must never appear in a tracked file."""
    from casm_io.site import site_path
    needle = read_medusa_cfg(site_path("medusa_cfg")).get("REDIS_PW")
    if not needle:
        pytest.skip("No configured Redis password")
    repo = Path(__file__).resolve().parent.parent
    hits = []
    for sub in ("casm_monitor", "config", "deploy", "tests", "docs"):
        for path in (repo / sub).rglob("*"):
            if path.is_file() and path.suffix in {".py", ".yaml", ".yml", ".md", ".service", ".example", ".sh"}:
                if needle in path.read_text(errors="replace"):
                    hits.append(str(path))
    assert hits == []
