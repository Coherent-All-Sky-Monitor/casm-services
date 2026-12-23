# solar_bot and IB-subtracted beam dumps

## Restoring the incoherent beam

When `BFCORR_SUB_INCOH 1` indicates subtraction, the bot works on restored
coherent-beam (CB) data: it adds the IB back (CB + k IB, k = 1) and behaves as if the
data were never subtracted. Detection, the beam-pattern gate, the S/N floor and the
figures stay in the domain where they were validated (unsubtracted data, Aug 20 and
Oct 28-Nov 18).

The bot also logs how the same candidates look on the subtracted data. After about a
week of logs, decide how the bot should use subtracted data. Nothing logged here
changes a verdict, a figure or a post.

See [IB-subtracted parts](solar-bot.md#ib-subtracted-parts) for restoration and the check on k.

## What subtraction could give the bot

Subtraction removes each antenna's own power from the CB. Interference that reaches the
antennas without a common phase (no fixed direction) drops to about 0 in every CB. A
real burst stays positive in the Sun beam and goes negative in far beams (they hold
about 0.2 of the Sun-beam excess before subtraction, Aug 20). Coherent interference
from one direction (the 420-450 MHz radar on the horizon) survives subtraction.

First look, Nov 20 17:57-17:59 UTC broadband stripes, CB 27 and CB 57 (Sun beams), event
window mean significance (replay `n20` on 2026-11-20):

| event | restored CB 27 / 57 | subtracted CB 27 / 57 | subtracted peak pixel |
|---|---|---|---|
| 17:57:02 | 0.73 / 0.75 | -0.69 / -0.55 | 10.3 / 14.1 |
| 17:58:30 | 2.61 / 2.39 | 0.34 / 0.47 | 11.1 / 13.2 |
| 17:58:46 | 2.78 / 2.23 | 0.66 / -0.03 | 9.6 / 7.4 |
| 17:59:32 | 4.22 / 5.67 | 2.02 / 3.56 | 13.6 / 15.6 |

The window means fall, but single pixels at 7-16 sigma remain. One day, two beams, no
real burst: this does not yet say how a gate on subtracted data would behave.

## What is logged while subtraction is on

Only for CB streams restored from subtracted parts (`Block.sub_k` > 0):

- `detections.jsonl`, every candidate: `scores_sub` (the gate's window score on the
  subtracted CB, same window and sub-bands as `scores`) and `peak_sigma_sub` (the
  highest pixel significance in that window).
- `events_sub.jsonl`: every slow event a detector on the subtracted CBs would find (same
  thresholds, same channel mask, its own running-median background).

Cost: one more sub-band average and significance per CB per part, no extra read.

## Questions for the review after a week

1. Real bursts (figures judged by eye): Sun-beam and far-beam `scores_sub`. Is the
   far/Sun ratio clearly negative or near 0, against 0.2 restored?
2. Interference that passed or nearly passed the restored gate: do the subtracted far
   beams score like the Sun beam (rejectable), or does subtraction remove it outright?
3. `events_sub.jsonl` against `detections.jsonl`: events only one of the two finds.
4. Then choose: gate on `scores_sub`, detect on the subtracted data, or keep restoring.
   Any new rule needs a replay with all beams present (the archive keeps no far beams,
   so use raw parts on the primary node before the janitor removes them).

`tools/shadow_summary.py OBS_DIR` tabulates the logged values per candidate.
