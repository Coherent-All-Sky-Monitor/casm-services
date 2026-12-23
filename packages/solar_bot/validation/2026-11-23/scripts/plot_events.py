"""Bot-style figures of chosen streams around an event, from raw dump parts on the primary correlator (read-only).

Subtracted CBs are restored (CB + k IB) exactly as the bot does; same figure code, colour
scale and resolution. For looking at rejected events, which the live bot never plots.
Usage: python plot_events.py OUT_DIR TAG PART T_PEAK_UTC HALF_WINDOW_S FAMILIES STREAM [STREAM ...]
  e.g. ... /out 2026-11-19-20:07:22 1261 2026-11-23T20:27:05.6 20 beam_0-63,beam_128-191,beam_Incoherent "CB 136" IB
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

from solar_bot import reduce
from solar_bot.config import Settings
from solar_bot.engine import Engine
from solar_bot.sources import part_blocks

out, tag, k, t_peak, half, fams = sys.argv[1:7]
streams = sys.argv[7:]
k, half = int(k), float(half)
tp = datetime.fromisoformat(t_peak).replace(tzinfo=timezone.utc).timestamp()
s = Settings(out_root=Path(out))
root = s.dump_roots()


def path(fam, i):
    return root["IB" if fam == "beam_Incoherent" else "CB"] / f"{fam}_{tag}.dat.{i}"


fams = fams.split(",")
blocks = part_blocks({f: path(f, k) for f in fams}, {f: [path(f, k - 1), path(f, k), path(f, k + 1)] for f in fams},
                     s.slow_t, s.fast_f)
eng = Engine(s, Path(out), gate_enabled=False, pointing=lambda *a: ("", {}))
stamp = datetime.fromtimestamp(tp, timezone.utc).strftime("%Y%m%dT%H%M%S")
for name in streams:
    b = blocks[name]
    slow = b.slow()
    p = dict(slow=slow, flicker=reduce.variability_mask(slow, s.mask_nmed, s.mask_thresh))
    header = [f"{name}   {datetime.fromtimestamp(tp, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC",
              "IB restored" if b.sub_k else "as dumped", "diagnostic figure, not a candidate"]
    r = eng._figure(b, p, tp - half, tp + half, tp, name, header, f"{stamp}_{name.replace(' ', '')}")
    print(r.get("png"), r.get("bg_nonpositive_channels"))
