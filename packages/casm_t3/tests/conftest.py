import pytest


@pytest.fixture(autouse=True)
def test_site(tmp_path, monkeypatch):
    monkeypatch.setenv("CASM_PRIMARY_HOST", "node-a")
    monkeypatch.setenv("CASM_SECONDARY_HOST", "node-b")
    monkeypatch.setenv("CASM_VOLTAGE_CONTROL_BASE_PORT", "41000")
    monkeypatch.setenv("CASM_INTENSITY_CONTROL_BASE_PORT", "42000")
    for key in ("cand_beam_dump_dir", "voltage_dump_dir", "voltage_mount", "t2_spool",
                "hella_masks", "weights_registry", "hella_cands_dir", "injection_gulps",
                "events_root", "beam_dir", "incoh_beam_dir", "slack_channel_file",
                "slack_token_file"):
        monkeypatch.setenv("CASM_" + key.upper(), str(tmp_path / key))
