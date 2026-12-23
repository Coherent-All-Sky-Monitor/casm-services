"""Deliver the outbox to Slack. Uses the bot token that the T3 poster uses."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from casm_io.site import site_path

import requests

from .config import first_word

logger = logging.getLogger(__name__)
GIVE_UP_AFTER = 12                       # attempts; the backoff reaches 30 min, about 4 h in all


class Outbox:
    def __init__(self, con, cfg: dict):
        self.con, self.cfg = con, cfg
        self.enabled = bool(cfg["enabled"])
        self.channel = {"main": first_word(cfg["channel_file"]), "copy": first_word(cfg["candidates_file"])}
        if self.enabled:
            token_file = site_path("slack_token_file")
            if not (first_word(token_file) and self.channel["main"]):
                raise SystemExit(f"slack.enabled is true but {token_file} or {cfg['channel_file']} is missing")

    def queue(self, event_key: str, kind: str, text: str, broadcast: bool = False) -> None:
        """Add a post inside the caller's transaction."""
        self.con.execute(
            "INSERT INTO posts (event_key, kind, text, broadcast, status, created_utc) VALUES (?,?,?,?,?,?)",
            (event_key, kind, text, int(broadcast), "pending" if self.enabled else "dry_run", _now()))
        if not self.enabled:
            logger.info("not posted (slack.enabled false), %s:\n%s", kind, text)

    def flush(self) -> None:
        """Try every pending post that is due. Never raises."""
        if not self.enabled:
            return
        rows = self.con.execute("SELECT * FROM posts WHERE status='pending' AND next_try<=? ORDER BY id",
                                (time.time(),)).fetchall()
        for r in rows:
            main = None
            if r["kind"] == "reply":
                main = self.con.execute("SELECT status, ts FROM posts WHERE event_key=? AND kind='main' "
                                        "ORDER BY id DESC LIMIT 1", (r["event_key"],)).fetchone()
                if main and main["status"] == "pending":
                    continue             # the thread does not exist yet
            chan = self.channel["copy" if r["kind"] == "copy" else "main"]
            ok, val = self._send(chan, r["text"], main["ts"] if main else None, bool(r["broadcast"]))
            n = r["attempts"] + 1
            if ok:
                self.con.execute("UPDATE posts SET status='sent', sent_utc=?, channel=?, ts=?, attempts=? WHERE id=?",
                                 (_now(), chan, val, n, r["id"]))
            else:
                logger.error("slack post %d failed (attempt %d): %s", r["id"], n, val)
                self.con.execute("UPDATE posts SET status=?, attempts=?, next_try=?, error=? WHERE id=?",
                                 ("failed" if n >= GIVE_UP_AFTER else "pending", n,
                                  time.time() + min(30 * 2 ** (n - 1), 1800), val, r["id"]))
            self.con.commit()

    @staticmethod
    def _send(channel, text, thread_ts, broadcast) -> tuple[bool, str]:
        if not channel:
            return False, "no channel configured"
        body = {"channel": channel, "text": text, "unfurl_links": False, "unfurl_media": False}
        if thread_ts:
            body |= {"thread_ts": thread_ts, "reply_broadcast": broadcast}
        try:
            token = first_word(site_path("slack_token_file"))
            r = requests.post("https://slack.com/api/chat.postMessage", json=body, timeout=15,
                              headers={"Authorization": f"Bearer {token}"})
            d = r.json()
        except Exception as exc:  # noqa: BLE001
            return False, type(exc).__name__
        return (True, d.get("ts", "")) if d.get("ok") else (False, str(d.get("error")))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
