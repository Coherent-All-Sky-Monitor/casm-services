"""One notice in, one database row and zero or more queued posts out."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from . import db, message, parse, rules, sky
from .slack import Outbox

logger = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, cfg: dict, con, outbox: Outbox, registry=None):
        self.cfg, self.con, self.out, self.registry = cfg, con, outbox, registry
        self.min_alt = cfg["rules"]["min_alt_deg"]

    def handle(self, topic: str, partition: int, offset: int, ts_ms: int, value: bytes,
               now: datetime | None = None) -> dict | None:
        """Process one Kafka record. Returns its database row, None for a repeat."""
        if self.con.execute("SELECT 1 FROM notices WHERE topic=? AND partition=? AND offset=?",
                            (topic, partition, offset)).fetchone():
            return None
        now = now or datetime.now(timezone.utc)
        issued = datetime.fromtimestamp(ts_ms / 1000, timezone.utc)
        row = {"topic": topic, "partition": partition, "offset": offset,
               "issued_utc": issued.isoformat(timespec="seconds"), "stored_utc": now.isoformat(timespec="seconds"),
               "raw": parse.strip_for_storage(topic, value)}
        try:
            with self.con:               # one transaction: notice, posts, read position
                try:
                    self._decide(row, parse.parse(topic, value), issued, now)
                except parse.ParseError as exc:
                    logger.error("unreadable notice %s[%d]@%d: %s", topic, partition, offset, exc)
                    row |= {"outcome": "parse_error", "reason": str(exc)[:300]}
                db.insert(self.con, "notices", row)
                self._advance(topic, partition, offset)
        except Exception as exc:  # noqa: BLE001 - one bad notice must not stop the feed
            logger.exception("notice %s[%d]@%d failed", topic, partition, offset)
            bare = {k: row[k] for k in ("topic", "partition", "offset", "issued_utc", "stored_utc", "raw")}
            row = bare | {"outcome": "parse_error", "reason": f"{type(exc).__name__}: {exc}"[:300]}
            with self.con:
                db.insert(self.con, "notices", row)
                self._advance(topic, partition, offset)
        return row

    def _advance(self, topic, partition, offset):
        self.con.execute("INSERT INTO offsets VALUES (?,?,?) ON CONFLICT (topic, partition) "
                         "DO UPDATE SET next_offset=excluded.next_offset", (topic, partition, offset + 1))

    def _view(self, a: parse.Alert) -> sky.View:
        if a.event_utc is None:
            return sky.View()
        if a.kind == "gw":
            if not a.skymap:
                return sky.View()
            try:
                return sky.skymap_view(a.skymap, a.event_utc, self.min_alt)
            except Exception as exc:  # noqa: BLE001 - the neutron-star rule works without a map
                logger.error("sky map of %s unreadable: %s", a.event_id, exc)
                return sky.View()
        return sky.locate(a.ra_deg, a.dec_deg, a.event_utc, self.registry) if a.ra_deg is not None else sky.View()

    def _decide(self, row: dict, a: parse.Alert, issued: datetime, now: datetime) -> None:
        v = self._view(a)
        d = rules.decide(a, v, self.cfg["rules"])
        row |= {
            "event_key": a.key, "source": a.source, "event_id": a.event_id, "alert_type": a.alert_type,
            "stage": a.stage, "test": int(a.test),
            "event_utc": a.event_utc.isoformat(timespec="milliseconds") if a.event_utc else None,
            "ra_deg": a.ra_deg, "dec_deg": a.dec_deg, "err_deg": a.err_deg, "snr": a.snr, "dm": a.dm,
            "known_source": a.known_source,
            "far_per_yr": a.far_hz * rules.SEC_PER_YR if a.far_hz is not None else None,
            "p_ns": rules.p_ns(a) if a.kind == "gw" else None,
            "alt_deg": v.alt_deg, "az_deg": v.az_deg, "beam": v.beam, "beam_sep_deg": v.beam_sep_deg,
            "sky_fraction": v.sky_fraction, "area90_deg2": v.area90_deg2,
            "rule_pass": int(d.post), "reason": d.reason}
        row["outcome"] = self._route(a, v, d, issued, now)

    def _route(self, a, v, d, issued, now) -> str:
        if a.test:
            return "test"
        # With posting on, only posts that went (or will go) to Slack count as posted.
        live = ("pending", "sent") if self.out.enabled else ("pending", "sent", "dry_run")
        prior = self.con.execute(
            f"SELECT kind, text FROM posts WHERE event_key=? AND status IN ({','.join('?' * len(live))}) ORDER BY id",
            (a.key, *live)).fetchall()
        if any(p["kind"] == "main" for p in prior):
            text = message.reply_text(a, v, d, self.min_alt)
            upgraded = d.magnetar and not any(p["kind"] == "copy" for p in prior)
            if not upgraded and any(_same_news(p["text"], text) for p in prior):
                return "unchanged"
            self.out.queue(a.key, "reply", text, broadcast=a.alert_type == "retraction" or bool(upgraded))
            if upgraded:
                self.out.queue(a.key, "copy", self._main_text(a, v, d, issued))
            elif a.alert_type == "retraction" and any(p["kind"] == "copy" for p in prior):
                self.out.queue(a.key, "copy", text)
            return "reply"
        if not d.post:
            return "rejected"
        if (now - issued).total_seconds() > 3600 * self.cfg["slack"]["max_age_h"]:
            return "stale"
        text = self._main_text(a, v, d, issued)
        self.out.queue(a.key, "main", text)
        if d.magnetar:
            self.out.queue(a.key, "copy", text)
        return "post"

    def _main_text(self, a, v, d, issued) -> str:
        delay = (issued - a.event_utc).total_seconds() if a.event_utc else None
        return message.main_text(a, v, d, self.min_alt, delay)


def _same_news(old: str, new: str) -> bool:
    """True when the new text only repeats an earlier post (LIGO reissues the same
    notice as it passes each human check)."""
    def facts(t):
        return [ln.split(" (alert ")[0].removeprefix("<!channel> ") for ln in t.splitlines()
                if not ln.startswith("Update from")]
    return facts(old) == facts(new)
