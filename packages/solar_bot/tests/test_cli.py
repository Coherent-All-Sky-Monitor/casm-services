"""solar-bot start hands the caller's site settings to the transient unit, and the
worker reads its Slack channel and proxy from them."""
import json
import os
import sys

import pytest

pytest.importorskip("casm_io")

from solar_bot import cli

CHANNEL = "C0123456789"
PROXY = "http://proxy.example:3128"


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A site file holding `text`, an observation binding and a plan."""
    for name in ("CASM_SOLAR_POST_CHANNEL", "CASM_HTTP_PROXY", "CASM_SOLAR_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CASM_BEAM_DIR", str(tmp_path / "cb"))
    monkeypatch.setenv("CASM_INCOH_BEAM_DIR", str(tmp_path / "ib"))
    state = tmp_path / "state"
    state.mkdir()
    (state / "binding.json").write_text(json.dumps({"utc_start": "2026-10-28-16:00:00", "origins": ["IB"]}))
    plan = tmp_path / "plan.json"
    plan.write_text("{}")

    def write(text=""):
        path = tmp_path / f"site{len(list(tmp_path.glob('site*.toml')))}.toml"
        path.write_text(text)
        monkeypatch.setenv("CASM_SITE_CONFIG", str(path))
        return path, ["--out-root", str(tmp_path / "out")], ["--janitor-state", str(state), "--plan", str(plan)]
    return write


def start(monkeypatch, global_args, args, *extra):
    monkeypatch.setattr(cli, "attach_check", lambda *a: {})
    calls = []
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kwargs: calls.append((cmd, kwargs)))
    assert cli.main([*global_args, "start", *args, *extra]) == 0
    (call,) = calls
    return call


def test_start_passes_the_site_settings_to_the_unit(site, monkeypatch):
    path, global_args, args = site(f'http_proxy = "{PROXY}"\n')
    cmd, _ = start(monkeypatch, global_args, args)
    options = cmd[:cmd.index(sys.executable)]
    assert f"--setenv=CASM_SITE_CONFIG={path.resolve()}" in options
    assert "--setenv=CASM_BEAM_DIR" in options
    # The worker reads the proxy from the site file itself.
    assert not any(PROXY in part or part.startswith(("--setenv=http", "--setenv=https")) for part in cmd)
    assert "--post" not in cmd


def test_start_needs_no_proxy_or_slack_settings_when_not_posting(site, monkeypatch):
    _, global_args, args = site()
    cmd, kwargs = start(monkeypatch, global_args, args)
    assert "--post" not in cmd and "CASM_SOLAR_POST_CHANNEL" not in kwargs["env"]


@pytest.mark.parametrize("how", ["--post-channel", "--post"])
def test_start_hands_the_channel_over_in_the_environment(site, monkeypatch, how):
    _, global_args, args = site(f'solar_post_channel = "{CHANNEL}"\n')
    extra = [how, CHANNEL] if how == "--post-channel" else [how]
    cmd, kwargs = start(monkeypatch, global_args, args, *extra, "--skip-saved")
    assert not any(CHANNEL in part for part in cmd)
    assert "--setenv=CASM_SOLAR_POST_CHANNEL" in cmd
    assert kwargs["env"]["CASM_SOLAR_POST_CHANNEL"] == CHANNEL
    worker = cmd[cmd.index("run"):]
    assert "--post" in worker and "--skip-saved" in worker and "--post-channel" not in worker


def test_post_without_a_configured_channel_stops(site, monkeypatch):
    _, global_args, args = site()
    with pytest.raises(SystemExit, match="solar_post_channel"):
        start(monkeypatch, global_args, args, "--post")


def run_worker(monkeypatch, global_args, args, *extra):
    made = {}

    class FakeLive:
        def __init__(self, state, plan, settings, notifier=None, skip_saved=False):
            made.update(notifier=notifier, skip_saved=skip_saved)

        def run(self, once=False):
            made["once"] = once

    monkeypatch.setattr(cli, "Live", FakeLive)
    monkeypatch.setattr(cli, "_notifier", lambda channel: channel)
    assert cli.main([*global_args, "run", *args, "--once", *extra]) == 0
    return made


def test_worker_reads_channel_and_proxy_from_its_environment(site, monkeypatch):
    _, global_args, args = site(f'http_proxy = "{PROXY}"\n')
    monkeypatch.setenv("CASM_SOLAR_POST_CHANNEL", CHANNEL)
    monkeypatch.setenv("https_proxy", "")
    monkeypatch.setenv("http_proxy", "")
    made = run_worker(monkeypatch, global_args, args, "--post", "--skip-saved")
    assert made == {"notifier": CHANNEL, "skip_saved": True, "once": True}
    assert os.environ["https_proxy"] == os.environ["http_proxy"] == PROXY


def test_worker_without_posting_ignores_channel_and_needs_no_proxy(site, monkeypatch):
    _, global_args, args = site()
    monkeypatch.setenv("CASM_SOLAR_POST_CHANNEL", CHANNEL)
    monkeypatch.setenv("https_proxy", "unchanged")
    assert run_worker(monkeypatch, global_args, args)["notifier"] is None
    assert os.environ["https_proxy"] == "unchanged"
    # An explicit channel still turns posting on in the foreground.
    assert run_worker(monkeypatch, global_args, args, "--post-channel", "C999")["notifier"] == "C999"
