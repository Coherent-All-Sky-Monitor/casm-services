"""solar-bot: run | offline | start | stop | status | test-post.

Nothing is posted unless --post (the channel ID in the site value
solar_post_channel) or --post-channel <Slack channel ID> is given; posting needs
the operator's explicit OK. Candidates always land in OUT/obs_<tag>/candidates.jsonl
and OUT/obs_<tag>/figures/. The site value http_proxy, when set, is the proxy for
every request the bot makes.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from casm_io.site import SiteValueMissing, site_file, site_path, site_value

from .config import Settings
from .live import Live, attach_check, obs_dir_name


def _unix(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=timezone.utc).timestamp()


def _notifier(channel: str | None):
    """Post as the solar-bot app (its own token file), never with the shared T3 token."""
    if not channel:
        return None
    token_file = site_path("solar_token_file")
    if not token_file.exists():
        sys.exit(f"posting needs the solar-bot token in {token_file} (see docs/solar-bot.md, Slack setup)")
    from casm_t3 import alerts
    return lambda png, caption: alerts.post_candidate(png, caption, channel=channel, token_file=token_file)


def post_channel(a: argparse.Namespace) -> str | None:
    """The Slack channel ID to post to, or None when posting is off."""
    if a.post_channel or not a.post:
        return a.post_channel
    try:
        return site_value("solar_post_channel")
    except SiteValueMissing:
        sys.exit("--post needs the channel ID: set solar_post_channel in site.toml or CASM_SOLAR_POST_CHANNEL")


def use_site_proxy() -> None:
    """Route this process's requests through the site proxy, when one is set."""
    try:
        proxy = site_value("http_proxy")
    except SiteValueMissing:
        return
    os.environ["https_proxy"] = os.environ["http_proxy"] = proxy


def site_env(environ=os.environ) -> list[str]:
    """systemd-run options that give a transient unit the caller's site settings.

    A user unit starts from the systemd user environment, not this shell, so the
    site file and any CASM_<KEY> overrides are passed on explicitly. Overrides go
    by name, so systemd-run copies their values and none appear in a command line.
    """
    names = sorted(key for key in environ if key.startswith("CASM_") and key != "CASM_SITE_CONFIG")
    return [f"--setenv=CASM_SITE_CONFIG={site_file().resolve()}", *(f"--setenv={name}" for name in names)]


def _units() -> list[str]:
    r = subprocess.run(["systemctl", "--user", "list-units", "--plain", "--no-legend", "--all", "casm-solar-bot-*"],
                       capture_output=True, text=True)
    return [line.split()[0] for line in (r.stdout or "").splitlines() if line.strip()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="solar-bot", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out-root", type=Path)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "start", "status"):
        p = sub.add_parser(name)
        p.add_argument("--janitor-state", type=Path, required=True, help="solar janitor state dir (binding.json)")
        p.add_argument("--plan", type=Path, required=True, help="solar janitor plan.json (beams, weights)")
        if name != "status":
            p.add_argument("--post", action="store_true",
                           help="post candidates to the Slack channel ID in the site value solar_post_channel")
            p.add_argument("--post-channel", help="Slack channel ID to post candidates to (default: never post)")
            p.add_argument("--skip-saved", action="store_true",
                           help="when posting: never post candidates saved before this start; only new ones post")
            p.add_argument("--exclude-radar-band", action="store_true",
                           help="leave the 418-452 MHz radar band out of detection, gate and S/N, so radar alone never "
                                "makes a candidate (default: full band)")
        if name == "run":
            p.add_argument("--once", action="store_true")
    o = sub.add_parser("offline", help="validation run over archived filterbanks")
    o.add_argument("--stream", action="append", required=True, metavar="NAME=PATH", help="e.g. IB=/x/a.fil, 'CB 68'=/x/b.fil")
    o.add_argument("--start", required=True, help="UTC, e.g. 2026-08-20T01:05:00")
    o.add_argument("--end", required=True)
    o.add_argument("--out", type=Path, required=True)
    o.add_argument("--weights", help="weights h5 live at the time: beam pointings and Sun response for the figures")
    o.add_argument("--gate", action="store_true", help="apply the live beam-pattern gate (needs --weights, >= 3 CB streams)")
    o.add_argument("--add-ib", type=float, metavar="K",
                   help="the CB files hold CB minus IB (raw part header BFCORR_SUB_INCOH 1): restore them as "
                        "CB + K x IB; K = INCOH_BEAM_DUMP_SCALE / BEAM_DUMP_SCALE of the raw parts. Needs the IB stream")
    sub.add_parser("stop")
    t = sub.add_parser("test-post", help="post one figure to check the Slack setup")
    t.add_argument("--post-channel", required=True, help="Slack channel ID (C...)")
    t.add_argument("--png", required=True)
    t.add_argument("--text", default="Test post")
    a = ap.parse_args(argv)
    s = Settings(out_root=a.out_root)
    if getattr(a, "exclude_radar_band", False):
        s.exclude_bands_mhz = (s.radar_band_mhz,)

    if a.cmd == "offline":
        from .offline import run_offline
        streams = dict(x.split("=", 1) for x in a.stream)
        res = run_offline(streams, _unix(a.start), _unix(a.end), s, a.out, weights=a.weights, gate=a.gate,
                          add_ib=a.add_ib)
        for r in res:
            print(json.dumps({k: r.get(k) for k in ("t_peak", "stream", "kind", "duration_s", "f_lo_mhz",
                                                     "f_hi_mhz", "peak_sigma", "verdict", "png")}))
        return 0
    if a.cmd == "test-post":
        use_site_proxy()
        ok = _notifier(a.post_channel)(a.png, a.text)
        print(json.dumps({"posted": bool(ok), "result": str(ok)}))
        return 0 if ok else 1
    if a.cmd == "stop":
        names = _units()
        for u in names:
            subprocess.run(["systemctl", "--user", "stop", u], capture_output=True)
        print(json.dumps({"stopped": names}))
        return 0
    binding = json.load(open(a.janitor_state / "binding.json"))
    tag = binding["utc_start"]
    a.out_root = site_path("solar_bot_dir", override=a.out_root)
    out = a.out_root / obs_dir_name(tag)
    if a.cmd == "status":
        def count(name):
            p = out / name
            return sum(1 for _ in open(p)) if p.exists() else 0
        state = json.load(open(out / "state.json")) if (out / "state.json").exists() else None
        print(json.dumps({"observation": tag, "units": _units(), "state": state,
                          "detections": count("detections.jsonl"), "candidates": count("candidates.jsonl"),
                          "out": str(out)}))
        return 0
    if a.cmd == "start":
        sub = attach_check(tag, sorted(binding["origins"]), s.dump_roots())        # stops here if CBs cannot be restored
        channel = post_channel(a)
        # The unit reads the channel from its environment, never from its command line.
        env = dict(os.environ, CASM_SOLAR_POST_CHANNEL=channel) if channel else dict(os.environ)
        unit = "casm-solar-bot-" + obs_dir_name(tag)[4:]
        repo = str(Path(__file__).resolve().parents[1])
        cmd = ["systemd-run", "--user", f"--unit={unit}", "--collect", "--property=Nice=15",
               "--property=IOSchedulingClass=best-effort", "--property=IOSchedulingPriority=7",
               f"--setenv=PYTHONPATH={repo}",
               "--setenv=OMP_NUM_THREADS=8", "--setenv=OPENBLAS_NUM_THREADS=8",
               "--setenv=MKL_NUM_THREADS=8", *site_env(env),
               sys.executable, "-m", "solar_bot.cli", "--out-root", str(a.out_root),
               "run", "--janitor-state", str(a.janitor_state.resolve()), "--plan", str(a.plan.resolve())]
        if channel:
            cmd += ["--post"] + (["--skip-saved"] if a.skip_saved else [])
        if a.exclude_radar_band:
            cmd += ["--exclude-radar-band"]
        subprocess.run(cmd, check=True, capture_output=True, env=env)
        print(json.dumps({"started": unit, "out": str(out), "posting": bool(channel),
                          "skip_saved": bool(channel and a.skip_saved),
                          "exclude_radar_band": a.exclude_radar_band, **sub,
                          "logs": f"journalctl --user -u {unit}"}))
        return 0
    use_site_proxy()
    Live(a.janitor_state, a.plan, s, notifier=_notifier(post_channel(a)), skip_saved=a.skip_saved).run(once=a.once)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
