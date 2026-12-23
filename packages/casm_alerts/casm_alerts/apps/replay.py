"""casm-alerts-replay: run saved notices through the same code, and show the posts.

Never reads Kafka and never posts to Slack. Files are DIR/<topic>/<timestamp ms>_<partition>_<offset>.msg,
or DIR/<topic>/<anything>.json|xml, for which the event time stands in for the issue time.
"""
from __future__ import annotations

import argparse
import logging
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .. import config, db, parse
from ..pipeline import Pipeline
from ..slack import Outbox


def load(dirs) -> list[tuple]:
    out = []
    for f in sorted(p for d in dirs for p in Path(d).glob("*/*") if p.is_file()):
        topic, value = f.parent.name, f.read_bytes()
        m = re.fullmatch(r"(\d+)_(\d+)_(\d+)\.msg", f.name)
        if m:
            ts, part, off = map(int, m.groups())
        else:
            try:
                t = parse.parse(topic, value).event_utc
            except parse.ParseError:
                t = None
            ts, part, off = int((t or datetime(2000, 1, 1, tzinfo=timezone.utc)).timestamp() * 1000), -1, len(out)
        out.append((ts, topic, part, off, value))
    return sorted(out, key=lambda r: r[0])


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--config", default=None)
    ap.add_argument("--tests-as-real", action="store_true", help="treat mock and test notices as real, to see their posts")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    cfg = config.load(args.config)
    cfg["slack"]["enabled"] = False
    con = db.connect(":memory:")
    pipe = Pipeline(cfg, con, Outbox(con, cfg["slack"]))
    if args.tests_as_real:
        real = parse.parse
        def as_real(topic, value):
            a = real(topic, value)
            a.test = False
            return a
        parse.parse = as_real
    tally = Counter()
    for ts, topic, part, off, value in load(args.dirs):
        row = pipe.handle(topic, part, off, ts, value, now=datetime.fromtimestamp(ts / 1000, timezone.utc))
        if row is None:
            continue
        tally[row.get("source") or topic, row["outcome"]] += 1
        print(f"{row['issued_utc'][:19]}  {(row.get('source') or topic):22.22} {str(row.get('event_id')):14.14} "
              f"{str(row.get('stage')):18.18} {row['outcome']:11} {row.get('reason')}")
    print("\nTotals")
    for (src, outc), n in sorted(tally.items()):
        print(f"  {src:24} {outc:11} {n}")
    posts = con.execute("SELECT kind, text FROM posts ORDER BY id").fetchall()
    print(f"\n{len(posts)} Slack messages would have been sent")
    for p in posts:
        print(f"\n--- {p['kind']}\n{p['text']}")


if __name__ == "__main__":
    main()
