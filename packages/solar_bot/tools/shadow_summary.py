"""Restored against IB-subtracted gate scores for every logged candidate of one bot run.

Usage: python tools/shadow_summary.py <solar_bot_dir>/obs_<tag> [--bursts]

Per candidate: verdict, top stream, peak S/N, then for the Sun beam (highest response)
and the far beams (response < 0.05) the restored score, the subtracted score, and the
far-median / Sun ratio of each. Ends with counts from events_sub.jsonl.
"""
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

R_FAR = 0.05


def main(obs: str, bursts_only: bool = False):
    obs = Path(obs)
    rows = [json.loads(x) for x in open(obs / "detections.jsonl")]
    rows = [r for r in rows if "scores_sub" in r and (not bursts_only or r["kind"] == "burst")]
    print(f"{len(rows)} candidates with subtracted scores")
    print("t_peak (UTC)        verdict   top     S/N   sun   restored sun/far-med (ratio)   subtracted sun/far-med (ratio)")
    for r in rows:
        resp = r.get("response") or {}
        if not resp:                                   # ungated offline run: no Sun response logged
            print(f"{r['t_peak'][:19]} {r['verdict'][:9]:9s} {r['stream']:7s} {r['peak_sigma']:6.1f} "
                  f"restored {r.get('scores')}  subtracted {r['scores_sub']}")
            continue
        sun = max(resp, key=resp.get)
        far = [k for k, v in resp.items() if v < R_FAR and k != sun]
        out = []
        for key in ("scores", "scores_sub"):
            sc = r.get(key, {})
            s, f = sc.get(sun, np.nan), np.median([sc[k] for k in far if k in sc]) if far else np.nan
            out.append(f"{s:6.2f} / {f:6.2f} ({f / s if s else np.nan:5.2f})")
        print(f"{r['t_peak'][:19]} {r['verdict'][:9]:9s} {r['stream']:7s} {r['peak_sigma']:6.1f} {sun:7s} "
              f"{out[0]}   {out[1]}")
    p = obs / "events_sub.jsonl"
    if p.exists():
        ev = [json.loads(x) for x in open(p)]
        print(f"\nevents_sub.jsonl: {len(ev)} events; per stream {dict(Counter(e['stream'] for e in ev))}")


if __name__ == "__main__":
    main(sys.argv[1], "--bursts" in sys.argv)
