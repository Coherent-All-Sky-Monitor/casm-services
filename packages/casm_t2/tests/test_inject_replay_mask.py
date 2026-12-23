"""Replay command with hella's mask records, and the raw replay figure in the Slack thread.

Nothing here runs the replay tool or opens a socket.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from casm_t2 import inject_replay as ir, inject_slack
from casm_t2.apps import inject_daemon as dd


def _cfg(tmp_path, **kw):
    return ir.replay_cfg({"replay": {"events_root": str(tmp_path), **kw}})


# --- config and command ------------------------------------------------------------

def test_mask_records_defaults_to_off_and_the_shipped_config_names_the_live_dir():
    import yaml
    assert ir.replay_cfg({})["mask_records"] == ""
    with open("config/t2d.example.yaml") as fh:
        icfg = yaml.safe_load(fh)["injection"]
    assert icfg["replay"]["mask_records"] == "/path/to/hella_masks"


def test_every_command_gets_a_raw_out_beside_the_png(tmp_path):
    cmd = ir.build_command(667, "/dumps/x", _cfg(tmp_path), label="inj_20261013_0001")
    d = tmp_path / "inj_20261013_0001"
    assert cmd[cmd.index("--out") + 1] == str(d / "inj_20261013_0001.png")
    assert cmd[cmd.index("--raw-out") + 1] == str(d / "inj_20261013_0001_raw.png")
    assert "--mask-records" not in cmd


def test_mask_records_are_passed_when_set(tmp_path):
    cmd = ir.build_command(667, "/dumps/x", _cfg(tmp_path, mask_records="/path/to/hella_masks"))
    assert cmd[cmd.index("--mask-records") + 1] == "/path/to/hella_masks"
    assert "--raw-out" in cmd and "--clean" not in cmd          # the other flags are untouched


def test_card_only_commands_send_both_pngs_to_scratch(tmp_path):
    cmd = ir.build_command(670, "/d", _cfg(tmp_path), label="inj_x", card_only=True)
    d = tmp_path / "inj_x"
    assert cmd[cmd.index("--out") + 1] == str(d / "_scratch_inj_x.png")
    assert cmd[cmd.index("--raw-out") + 1] == str(d / "_scratch_inj_x_raw.png")
    assert "--fil" not in cmd


def test_replay_paths_name_the_raw_png(tmp_path):
    paths = ir.replay_paths(5, _cfg(tmp_path), "inj_a")
    assert paths["raw_png"] == tmp_path / "inj_a" / "inj_a_raw.png"


def test_raw_png_path_is_none_until_the_file_exists(tmp_path):
    cfg = _cfg(tmp_path)
    assert ir.raw_png_path(5, cfg, "inj_a") is None
    p = ir.replay_paths(5, cfg, "inj_a")["raw_png"]
    p.parent.mkdir(parents=True)
    p.write_bytes(b"png")
    assert ir.raw_png_path(5, cfg, "inj_a") == p


# --- do_replay posts only the masked figure --------------------------------------------

class FakePoster:
    """Records the order of posts; the main post gives the shot a ts."""

    def __init__(self, mode, main_ts="9.9"):
        self.mode, self.main_ts = mode, main_ts
        self.calls = []

    def post_injection(self, row, png):
        self.calls.append(("main", str(png)))
        return self.main_ts

    def post_replay(self, row, png, caption):
        self.calls.append(("main", str(png)))
        return bool(self.main_ts)


@pytest.fixture
def shot(conn, tmp_path, monkeypatch):
    # a fresh schema has no slack_ts column (a comma is missing in db.SCHEMA); production has it
    if "slack_ts" not in {r[1] for r in conn.execute("PRAGMA table_info(injections)")}:
        conn.execute("ALTER TABLE injections ADD COLUMN slack_ts TEXT")
    conn.execute("INSERT INTO injections (id, inject_utc, stream, beam, dm, amp, sigma_ms, file_id,"
                 " created_utc, outcome, slack_ts) VALUES (7, '2026-10-13T20:00:00.000+00:00', 1, 100,"
                 " 300.0, 5.0, 5.0, 'inj_20261013_0007', '2026-10-13T20:00:00.000+00:00',"
                 " 'recovered', '5.5')")
    conn.commit()
    cfg = {"injection": {"replay": {"post": "always", "events_root": str(tmp_path / "EVENTS")}},
           "db": ":memory:"}
    paths = ir.replay_paths(7, ir.replay_cfg(cfg["injection"]), "inj_20261013_0007")
    paths["dir"].mkdir(parents=True)

    def fake_run(inj_id, dump_arg, rcfg, **kw):
        paths["png"].write_bytes(b"png")
        paths["raw_png"].write_bytes(b"raw")
        return paths["png"]
    monkeypatch.setattr(ir, "run_replay", fake_run)
    monkeypatch.setattr(ir, "cleanup_dump", lambda *a, **k: 0)
    return SimpleNamespace(conn=conn, cfg=cfg, paths=paths)


@pytest.mark.parametrize("mode", [inject_slack.MODE_SENT_THEN_UPDATE, inject_slack.MODE_SINGLE,
                                  inject_slack.MODE_SENT_THEN_EDIT])
def test_replay_posts_only_the_masked_figure(shot, mode):
    poster = FakePoster(mode)
    png = dd.do_replay(shot.conn, shot.cfg, poster, 7, "/dumps/stream_1")
    assert png == shot.paths["png"]
    assert [c[0] for c in poster.calls] == ["main"]
    assert shot.paths["raw_png"].exists()          # the raw view stays in the event folder
    assert not hasattr(inject_slack.SlackPoster, "post_replay_raw")
