"""t2d sends nothing unless its YAML says so: an omitted `shadow` or
`dumps_enabled` takes the safe value and is logged, and a non-boolean stops t2d."""

import pytest

from casm_t2 import run_mode
from casm_t2.apps import t2d


def test_omitted_keys_take_the_safe_values():
    assert (run_mode.flag({}, "shadow"), run_mode.flag({}, "dumps_enabled")) == (True, False)
    assert run_mode.assumptions({}) == ["shadow is not set in t2d.yaml: assuming shadow: true",
                                        "dumps_enabled is not set in t2d.yaml: assuming dumps_enabled: false"]
    cfg = {"shadow": False, "dumps_enabled": True}
    assert (run_mode.flag(cfg, "shadow"), run_mode.flag(cfg, "dumps_enabled")) == (False, True)
    assert run_mode.assumptions(cfg) == []


@pytest.mark.parametrize("value", ["false", "true", 0, 1, None])
def test_a_non_boolean_is_a_config_error(value):
    with pytest.raises(ValueError, match="dumps_enabled in t2d.yaml must be true or false"):
        run_mode.flag({"dumps_enabled": value}, "dumps_enabled")


def test_daemon_without_dumps_enabled_sends_no_dumps(daemon):
    cfg = dict(daemon().cfg)
    del cfg["dumps_enabled"]
    assert t2d.T2Daemon(cfg, shadow=False).dumps_enabled is False


class FakeDaemon:
    made = []

    def __init__(self, cfg, shadow):
        self.cfg, self.shadow = cfg, shadow
        self.dumps_enabled = run_mode.flag(cfg, "dumps_enabled")
        self.t2d_commit, self.voltage_enabled, self.veto_widths, self.max_cands_per_gulp = "x", False, set(), 0
        self.voltage_windows = []
        FakeDaemon.made.append(self)

    async def serve(self):
        pass


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Run t2d.main on a YAML holding `text`; returns the daemon it built."""
    monkeypatch.setattr(t2d, "T2Daemon", FakeDaemon)
    monkeypatch.setattr(t2d.logsetup, "setup", lambda log_file: None)
    monkeypatch.setenv("CASM_T2D_LOG", str(tmp_path / "t2d.log"))

    def run(text, *args):
        cfg = tmp_path / "t2d.yaml"
        cfg.write_text(text)
        FakeDaemon.made.clear()
        t2d.main([str(cfg), *args])
        (made,) = FakeDaemon.made
        return made
    return run


def test_main_assumes_shadow_and_no_dumps_and_says_so(start, caplog):
    with caplog.at_level("WARNING", logger="t2d"):
        made = start("ports: [40001]\n")
    assert (made.shadow, made.dumps_enabled) == (True, False)
    assert "assuming shadow: true" in caplog.text and "assuming dumps_enabled: false" in caplog.text


def test_main_follows_explicit_keys(start, caplog):
    with caplog.at_level("WARNING", logger="t2d"):
        made = start("shadow: false\ndumps_enabled: true\n")
    assert (made.shadow, made.dumps_enabled) == (False, True)
    assert "assuming" not in caplog.text
    assert start("shadow: false\ndumps_enabled: true\n", "--shadow").shadow is True


@pytest.mark.parametrize("text", ['shadow: "false"\n', "dumps_enabled: yes please\n"])
def test_main_stops_on_a_non_boolean(start, text):
    with pytest.raises(SystemExit, match="must be true or false"):
        start(text)
    assert FakeDaemon.made == []
