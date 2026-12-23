"""Shared fixtures. Every test store lives under tmp_path; never /mnt."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest
from astropy.utils import data, iers

if importlib.util.find_spec("casm_io") is None:
    # casm_monitor imports casm_io, which CI cannot install. Report each test
    # module as skipped instead of an import error.
    class _NeedsCasmIo(pytest.Module):
        def collect(self):
            pytest.skip("needs casm_io from casm-software")

    def pytest_pycollect_makemodule(module_path, parent):
        return _NeedsCasmIo.from_parent(parent, path=module_path)
else:
    from casm_io.site import site_file
    from casm_monitor.config import Settings
    from casm_monitor.store import ShardWriter, Store

    SITE_CONFIG = site_file()

SITE_ENV = {key: os.environ[key] for key in ("CASM_IB_GENERATOR_SCRIPT", "CASM_MEDUSA_CFG") if key in os.environ}


@pytest.fixture(autouse=True)
def testclient_is_loopback(request, monkeypatch):
    """Serve TestClient's default host name "testserver" as loopback, except in
    tests marked production_hosts."""
    if request.node.get_closest_marker("production_hosts") is None:
        from casm_monitor.web import host_guard
        monkeypatch.setattr(host_guard, "LOOPBACK_HOSTS", host_guard.LOOPBACK_HOSTS | {"testserver"})


@pytest.fixture(scope="session", autouse=True)
def offline_astropy():
    with data.conf.set_temp("allow_internet", False), iers.conf.set_temp("auto_download", False):
        yield


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        store_root=tmp_path / "store",
        snap_layout_csv=tmp_path / "layout.csv",
        snap_map_csv=tmp_path / "snap_map.csv",
        disks=(str(tmp_path / "data"),),
        web_host="127.0.0.1",
        web_port=8061,
        cadences={"obs": 30.0, "services": 30.0, "sky": 60.0, "disks": 300.0, "store": 300.0},
        shard_ttl_days={"demo": 1.0},
    )


@pytest.fixture
def store(settings: Settings) -> Store:
    st = Store(settings.db_path, store_root=settings.store_root)
    yield st
    st.close()


@pytest.fixture
def shard_writer(store: Store, settings: Settings) -> ShardWriter:
    return ShardWriter(store, settings.shards_root)


@pytest.fixture
def write_vis_file():
    """Writer of a sparse one-integration ``layout_64ant`` correlator file
    (128 inputs, 3072 channels): auto of file input k is k in the first
    ``channels`` channels, every other value 0. ``header`` adds the 4096-byte
    header the recording discovery needs."""
    import numpy as np

    def write(path: Path, *, header: bool = False, channels: int = 32) -> None:
        from casm_io.correlator.baselines import triu_flat_index

        nsig, nchan = 128, 3072
        nbl = nsig * (nsig + 1) // 2
        offset = 4096 if header else 0
        with open(path, "wb") as fh:
            if header:
                text = ("HDR_SIZE 4096\nNCHAN 3072\nNBASELINE 8256\nCORR_DUMP_DUMPS_PER_FILE 32\n"
                        "TSAMP 137438953.472\nFREQ_START 484.375\nCHANBW -0.030517578125\n")
                fh.write(text.encode().ljust(offset, b"\0"))
            fh.truncate(offset + nchan * nbl * 2 * 4)  # sparse: only written pages use disk
        data = np.memmap(path, dtype=np.int32, mode="r+", offset=offset, shape=(nchan, nbl, 2))
        autos = [triu_flat_index(nsig, k, k) for k in range(nsig)]
        data[:channels, autos, 0] = np.arange(nsig, dtype=np.int32)[None, :]
        data.flush()
        del data

    return write


@pytest.fixture(scope="session", autouse=True)
def synthetic_site(tmp_path_factory):
    import json
    from tests.rebuild import build

    root = tmp_path_factory.mktemp("monitor")
    keys = ("monitor_store_root vis_dir hella_cands_dir t2_db candidates_dir events_root weights_registry "
            "deployed_weights_csv medusa_cfg snap_map_csv layout_csv layout_dir ib_generator_script "
            "cal_export_roots campaign_root beams_root beam_dir incoh_beam_dir wiki_dir evidence_roots "
            "hella_log hella_executable snap_named_inputs t2_config t2_spool").split()
    values = {key: str(root / key) for key in keys}
    values.update(primary_label="local", secondary_label="remote",
                  primary_host="local.example", secondary_host="remote.example", snap_gateway="gateway.example",
                  kafka_broker="local.example:9092", monitor_disks=str(root / "data"),
                  hella_config_dir="/example/hella")
    site = root / "site.toml"
    site.write_text("".join(f"{key} = {json.dumps(value)}\n" for key, value in values.items()))
    with pytest.MonkeyPatch.context() as patch:
        for key in values:
            patch.delenv("CASM_" + key.upper(), raising=False)
        patch.setenv("CASM_SITE_CONFIG", str(site))
        patch.setenv("CASM_MONITOR_CONFIG", str(root / "empty.yaml"))
        patch.setenv("CASM_MONITOR_BEAMS_CONFIG", str(root / "beams.yaml"))
        build(root)
        yield root


@pytest.fixture(autouse=True)
def installed_site(request, monkeypatch):
    if request.node.get_closest_marker("site"):
        monkeypatch.setenv("CASM_SITE_CONFIG", str(SITE_CONFIG))
        for key, value in SITE_ENV.items():
            monkeypatch.setenv(key, value)
