"""casm-alerts: read GCN, decide, store, post. Runs until stopped."""
from __future__ import annotations

import argparse
import logging
import signal
import time
from datetime import datetime, timezone

from .. import config, db
from ..gcn import Feed
from ..pipeline import Pipeline
from ..slack import Outbox

logger = logging.getLogger("casm_alerts")
OPS_SILENT_S = 1800                      # tell the channel about a feed that stays silent this long


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=None, help="default: alerts_config in site.toml")
    ap.add_argument("--db", default=None, help="override the database path (for a trial run)")
    ap.add_argument("--run-s", type=float, default=None, help="stop after this many seconds (for a trial run)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("kafka").setLevel(logging.ERROR)
    cfg = config.load(args.config)
    con = db.connect(args.db or cfg["db"])
    out = Outbox(con, cfg["slack"])
    pipe, feed = Pipeline(cfg, con, out), Feed(cfg["gcn"], con)
    stop = []
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stop.append(1))
    logger.info("start; slack posting %s", "ON" if out.enabled else "off")

    t0, silent_s = time.time(), cfg["gcn"]["silent_s"]
    retry_at, pause, told = 0.0, 30.0, False
    while not stop and (args.run_s is None or time.time() - t0 < args.run_s):
        out.flush()
        quiet = time.time() - feed.last_beat
        if quiet > OPS_SILENT_S and not told:
            told = True
            _ops(con, out, f"GCN feed silent since {_utc(feed.last_beat)}; alerts from other observatories are "
                           "delayed until it returns (check the configured proxy)")
        if feed.consumer is None:
            if time.time() < retry_at:
                time.sleep(1)
                continue
            try:
                feed.connect()
                connected = time.time()
            except Exception as exc:  # noqa: BLE001
                logger.error("connect failed, next try in %.0f s: %s", pause, exc)
                feed.close()
                retry_at, pause = time.time() + pause, min(pause * 2, 900)
                continue
        try:
            for r in feed.poll():
                row = pipe.handle(r.topic, r.partition, r.offset, r.timestamp, r.value)
                if row:
                    logger.info("%s %s %s: %s (%s)", row.get("source") or r.topic, row.get("event_id"),
                                row.get("stage"), row["outcome"], row.get("reason"))
            if feed.last_beat > connected:
                pause = 30.0
                if told:
                    told = False
                    _ops(con, out, "GCN feed is back; notices from the gap are being read now")
            elif time.time() - connected > silent_s:
                raise TimeoutError(f"no heartbeat for {silent_s} s after connecting")
            if time.time() - feed.last_beat > silent_s and feed.last_beat > connected:
                raise TimeoutError(f"no heartbeat for {silent_s} s")
        except Exception as exc:  # noqa: BLE001 - reconnect, whatever happened
            logger.error("feed lost, reconnecting in %.0f s: %s: %s", pause, type(exc).__name__, exc)
            feed.close()
            retry_at, pause = time.time() + pause, min(pause * 2, 900)
    feed.close()
    con.close()
    logger.info("stopped")


def _ops(con, out, text) -> None:
    logger.warning(text)
    with con:
        out.queue("ops", "ops", text)


def _utc(t: float) -> str:
    return f"{datetime.fromtimestamp(t, timezone.utc):%Y-%m-%d %H:%M} UTC"


if __name__ == "__main__":
    main()
