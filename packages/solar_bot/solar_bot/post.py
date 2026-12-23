"""Post candidate figures in time order, at most max_per_hour in any rolling hour.

Only candidates with peak S/N >= min_snr are posted; weaker ones stay in the log.
Candidates over the limit wait and go out later, oldest burst first. The queue is
candidates.jsonl minus posts.jsonl, so a restart neither loses nor repeats a post.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

MAX_ATTEMPTS = 3


class Poster:
    def __init__(self, out_dir: Path, send: Callable[[str, str], object], max_per_hour: int,
                 min_snr: float = 0.0):
        self.out, self.send, self.max, self.min_snr = Path(out_dir), send, max_per_hour, min_snr
        self.attempts: dict[str, int] = {}

    def _rows(self, name: str) -> list[dict]:
        p = self.out / name
        return [json.loads(x) for x in open(p)] if p.exists() else []

    def pending(self) -> list[dict]:
        done = {r["png"] for r in self._rows("posts.jsonl")}
        todo = [r for r in self._rows("candidates.jsonl")
                if r.get("verdict") == "candidate" and r.get("png") and r["png"] not in done
                and r.get("peak_sigma", 0.0) >= self.min_snr]
        return sorted(todo, key=lambda r: r["t_peak"])

    def skip_saved(self, now: float | None = None) -> int:
        """Mark every saved candidate not yet posted as handled, so only candidates found from now on post.

        The marks go to posts.jsonl, so later restarts keep them; they do not count toward the hourly limit."""
        now = time.time() if now is None else now
        done = {r["png"] for r in self._rows("posts.jsonl")}
        rows = [r for r in self._rows("candidates.jsonl") if r.get("png") and r["png"] not in done]
        with open(self.out / "posts.jsonl", "a") as f:
            for r in rows:
                f.write(json.dumps({"png": r["png"], "t_peak": r["t_peak"], "unix": now, "ok": False, "skipped": True,
                                    "result": "skipped: saved before posting was turned on",
                                    "utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")})
                        + "\n")
        return len(rows)

    def step(self, now: float | None = None) -> int:
        """Post what the hourly limit allows; returns the number posted."""
        now = time.time() if now is None else now
        recent = sum(now - r["unix"] < 3600 for r in self._rows("posts.jsonl") if not r.get("skipped"))
        sent = 0
        for r in self.pending()[:max(0, self.max - recent)]:
            ok = self.send(r["png"], r["caption"])
            self.attempts[r["png"]] = self.attempts.get(r["png"], 0) + 1
            if not ok and self.attempts[r["png"]] < MAX_ATTEMPTS:
                print(f"post failed, will retry: {r['png']}", file=sys.stderr, flush=True)
                break
            row = {"png": r["png"], "t_peak": r["t_peak"], "unix": now, "ok": bool(ok), "result": str(ok),
                   "utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")}
            with open(self.out / "posts.jsonl", "a") as f:
                f.write(json.dumps(row) + "\n")
            sent += bool(ok)
        return sent
