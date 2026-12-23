# solar_bot

Finds solar radio bursts in the CASM 1 ms beam dumps while the solar run records,
and writes one zoomed dynamic spectrum per burst in the August 2026 solar-watch
style. Posting to Slack is off unless `--post` or `--post-channel` is given.

## What it reads

The bot follows the observation that the solar janitor is bound to
(`<state>/binding.json`), and the beams and weights in the janitor plan
(`plan.json`). It reads each raw dump part once the next part exists, with
`casm_io.filterbank.beam_dump.open_dump_part`. Nothing is converted to a
filterbank for detection, and nothing on the raw disk is written or deleted. The first
run starts at the newest closed part. Parts while the Sun is below 5 deg are
skipped, and so is each observation's first part (4.6 min, `skip_first_parts`): after
the 2026-10-29 20:59 UTC restart it held block-shaped transients with sharp edges at
512-channel boundaries (421.9 and 437.5 MHz) that passed the beam gate in CB 184. A
missing part resets the background.

### IB-subtracted parts

When bfcorr runs with `--sub_incoh`, every part header reads `BFCORR_SUB_INCOH 1` and
each CB sample holds CB minus IB. The IB dump stays unsubtracted. The bot restores
each CB before anything else uses it:

    CB_restored = CB + k * IB,   k = INCOH_BEAM_DUMP_SCALE / BEAM_DUMP_SCALE

1. bfcorr subtracts the IB ring sample from the CB sample with coefficient 1, at
   the same channel and time index (`Beamformer.cu` `output_transpose`).
2. Each dump writer divides its ring samples by its own scale (`casm_beam_dump -s`).
3. CB part k and IB part k start on the same sample, so they add sample by sample.

Both scales are 1024 in observation `2026-11-19-20:07:22`, so k = 1. The check on
part 300 of that observation (six beams, 25 M samples each): CB x 1024 is an exact
integer in every sample, the restored CB is never negative (minimum 28-34 counts
against a mean of about 158), and the restored off-Sun CB/IB channel ratio has a
median of 0.991-1.011. The CB and IB downsampling factors must be equal; when they
differ, or the IB part is missing, the part is skipped as a bad part
(`bad_parts.jsonl`).

The bot finds the state by itself on every observation. When it attaches (`run`,
and `start` before it launches the unit) it reads the newest CB part header and
prints `ib_subtraction` on or off, with k. If subtraction is on and the janitor
binding has no IB family, it stops with a plain message. Each part's status in
`state.json` ends with `IB subtraction on` or `off`, and every part is restored
from its own header, so a restart with or without subtraction needs no setting.

A CB block in which more than 5 % of the channels have a negative time mean
(`max_negative_channels`) holds CB minus IB that was not restored. An unsubtracted
beam never has a negative channel mean. That stream is left out of the block and
logged in `skipped_streams.jsonl`, so it cannot make a figure with blank bands.

## Detection

Per stream (each dumped CB beam and the IB), per part (274.9 s):

1. Slow product: 16.8 ms x 0.98 MHz (16 samples x 32 channels), masked mean.
   The channel mask flags channels whose relative std is more than 4x the running
   median along frequency (casm-wiki `event-figures.md`, rule a). Detection uses
   the full band by default. The 418-452 MHz radiolocation transmitter
   (frequency-hopping 1-2 ms trains every ~12 s in every beam, pulses filling
   421-450 MHz, up to S/N 270 in a Sun beam) can make candidates, so every
   detection logs `peak_sigma_outside_radar_band`: the top stream's strongest
   pixel outside 418-452 MHz over the event time. `start --exclude-radar-band`
   leaves the band out of events, gate scores and peak S/N, so radar alone never
   makes a candidate. Figures always show the full band.
2. Background: running median of 30 s block medians over 9 blocks (4.5 min),
   carried over from the previous part. Significance uses a median absolute deviation estimate.
3. Slow events: pixels above 6 sigma, closed with a 3 x 3 element, labelled.
   An event needs at least 3 rows and 8 sub-bands, and a core of at least 3
   consecutive hit rows in at least 8 sub-bands. The core rule stops 1-2 ms
   pulses (the 420-450 MHz radiolocation band) from chaining into a "burst".
4. Fast events (1 ms x 5.9 MHz) run on the IB and on the CB beams holding the
   Sun: 8 sigma, 2 to 100 ms, at least 2 sub-bands.
5. A single slow event that lasts 200 s or more (`max_event_s`) is logged in
   `long_events.jsonl` and dropped. Every such event in the live data came from
   interference pulses chained across a whole part. A level step cannot make one:
   the centred running median takes up any step longer than half its window. The
   longest known burst groups last about 65 s.
6. Slow events in any stream within 10 s of each other form one candidate. 1 ms
   events outside every burst form spike-only candidates; they never change a
   burst's time, band or peak.

A candidate is a `burst` when it has a slow event, else a `spike` (1 ms only).
The bot does not classify bursts or fit drift rates; the figure is the product.
Spike-only candidates are logged without a figure or a post
(`figure_spikes=True` changes that).

## Beam-pattern gate

The predicted Sun response R of each dumped beam comes from the exact array
factor of the live weights (`bf_weights_generator.plot_transit.array_factor_response`),
cached per UTC day.

While a CB beam holds the Sun (R >= 0.3), a candidate passes only when:

- the brightest CB beam over the event window holds the Sun and has its own
  detection,
- at least 2 far beams (R < 0.05) exist, their median score is at most 0.5 of the
  top beam, and fewer than 2 of them reach 0.8 of it.

Real bursts leak into far beams at about the IB level. On Aug 20 at 16:09 the
nine off-Sun beams had a median excess of 0.20 of CB 68, the highest 0.56; at
20:30 the null CB 13 had 0.21 of CB 449 (casm-wiki `null-beam-spectral-check-1609.md`).
Interference that reaches every beam alike sits near 1. Scores are mean
significance over the event window, which tracks fractional excess for beams of
equal bandwidth and time.

An IB event that the Sun beam does not see is rejected: a solar burst is stronger
in the Sun beam than in the IB (Aug 20 storm: CB/IB = 3.9x).

When no CB beam holds the Sun (after the CB windows, about 15:35 PDT this week,
or with no CB data), IB events are logged and never posted (default,
`ib_only_posts=False`, so no weak plots reach Slack). With
`ib_only_posts=True` an IB event passes only when it is obvious: its strongest
slow-branch piece reaches 20 sigma, its slow pieces together span at least 40 MHz
and 0.1 s, and no CB beam pointing away from the Sun detects it. Burst pieces
drift, so the band is taken over all pieces: on Aug 20 at 23:40 each piece covered
18 to 36 MHz and together 391-484 MHz. The width rule removes the 476-482 MHz band
and the 420-450 MHz pulses.

## Output

`OUT/obs_<tag>/` (default `OUT=<solar_bot_dir>`):

- `detections.jsonl`: every candidate with verdict, reason, scores, response.
- `candidates.jsonl`: the ones that pass, with figure path and caption.
- `figures/candidate_<YYYYmmddTHHMMSS>_<stream>.png`
- `state.json`, `gaps.jsonl`, `sun_response_<day>.npz`.
- `bad_parts.jsonl` (parts not read, with the error), `skipped_streams.jsonl`
  (unrestored CB minus IB blocks), `long_events.jsonl` (slow events of 200 s or more).
- While subtraction is on, a shadow log of the subtracted CBs that changes nothing:
  `scores_sub` and `peak_sigma_sub` in each detection, and `events_sub.jsonl`. Plan and
  review questions: `docs/ib-subtraction.md`; summary: `python tools/shadow_summary.py OUT/obs_<tag>`.

The figure follows the August pack style: single panel, native channels, dB above
a per-channel background, inferno,
flickering channels grey; the 418-452 MHz band is drawn like any other. A channel
with a background of zero or less is also grey; `bg_nonpositive_channels` in
`candidates.jsonl` counts them and is 0 on restored or unsubtracted data. Every figure uses one colour scale, -0.36 to +1.45 dB (the
Aug 20 01:12 IB figure), so colours compare across posts and weak
events do not turn the background pink. Bursts above +1.45 dB saturate. Its
title is the casm-candidate header, three centred lines with wide spacing:

```
Solar burst candidate   2026-08-20 16:09:34.364 UTC
Peak S/N = 84.9
beam 68: alt 24.8°  az 99.3°
```

For the IB the third line is `incoherent beam   Sun: alt X  az Y`. The beam
position comes from the weights live at the event time (`casm_t2.weights_registry`),
or from `--weights` offline; with neither it says `pointing unknown`. RA/Dec,
band, the Sun response and the gate reason are in `candidates.jsonl`.

Under the bottom right corner: the plotted resolution, `10.5 ms x 30.5 kHz`.
Peak S/N is the strongest single pixel at the detection binning, 16.8 ms x 0.98 MHz
(`sigma_binning` in `candidates.jsonl`). It is
not the band-averaged S/N of the August event packs, which is higher for broadband
bursts (Aug 20 16:09: 162.9 sigma band-mean at 30.4 ms, 84.9 here).

Every figure has the same resolution, 10.5 ms x 30.5 kHz (10 native samples per
time bin, native channels), close to the 11.5 ms of the chosen Aug 20 01:12 figure;
5.2 ms looked grainy. The time range fits the event: its length plus a quarter of
it each side (at least 1 s), between 4 and 60 s, centred on the event. The x axis
is Pacific local time (PDT or PST for the date), with tenths of a second on short
windows. Each candidate gets a casm-candidates style ID (UTC date + 4 letters, e.g.
`261028abcd`), used in the title, the figure file name and the post line
`*261028abcd*: solar burst, 107.7σ, CB 183, 2026-10-28 20:41:37 UTC · 13:41:37 PDT`.

## Commands

```bash
S=/path/to/janitor-state
P=/path/to/plan.json
solar-bot start  --janitor-state "$S" --plan "$P"      # transient user unit casm-solar-bot-<tag>
solar-bot status --janitor-state "$S" --plan "$P"
solar-bot stop                                     # stops every casm-solar-bot-* unit
solar-bot run    --janitor-state "$S" --plan "$P" --once   # one part, foreground
```

`start` runs at Nice 15, IO class best-effort at priority 7, and 8 BLAS threads.
A part with 11 CB beams and the IB takes about 27 s against 275 s of data.
`--post` turns posting on to the channel ID in the site value
`solar_post_channel` (through `casm_t3.alerts.post_candidate`), and
`--post-channel <Slack channel ID>` names the channel on the command line.
`start` hands the channel to the unit in its environment, not its command line.
Never post without the operator's OK. Only
candidates with peak S/N >= 20 are posted (`min_post_snr`; 40 from 2026-10-28, lowered to 20
on 2026-10-30: in live data no gate-passed burst fell between 20 and 40, while 40 blocked
the confirmed Aug 20 20:30 storm, S/N 38.3); weaker
ones keep their figure and log entry. At most 10 posts go out in any rolling hour
(`max_posts_per_hour`). Extra candidates wait
and post later, oldest burst first. The queue is `candidates.jsonl` minus
`posts.jsonl`, so a restart neither loses nor repeats a post.

The bot saves candidates while posting is off too, and turning posting on would post
them all. To turn posting on after a pause with only new candidates, add `--skip-saved`
to `start` (with `--post` or `--post-channel`). It marks every saved candidate as skipped in
`posts.jsonl` (`"skipped": true`), prints how many, and later restarts keep the marks.
Skipped rows do not count toward the hourly limit. Use it once, at the start that turns
posting on.

`validation/2026-11-23/scripts/plot_events.py` draws bot-style figures of any streams
around a rejected event from the raw parts (the live bot plots only candidates).

After a Medusa restart the observation tag changes. Rebind the janitor (this makes
a new state directory), then `solar-bot stop` and `solar-bot start` with the new
state directory. The bot reads the binding only when it starts.

Replay an archived IB and CB filterbank with the weights HDF5 for the saved
observation. This example restores CB samples from files with a scale ratio
of 1. Use the ratio from your dump headers.

```bash
solar-bot offline --stream IB=/path/to/ib.fil --stream "CB 0=/path/to/cb.fil" \
    --start 2026-08-20T16:00:00 --end 2026-08-20T16:30:00 --out /path/to/replay \
    --weights /path/to/weights.h5 --add-ib 1
```

`--weights` (the h5 live at the time) gives the figures the beam pointings and
the Sun response. `--gate` also applies the live beam-pattern gate; it needs the
Sun beam and at least 2 far beams among the streams. Without `--gate` every
candidate is `ungated`. The solar janitor archives each CB only for its own Sun
window, so archived days hold no far beams and cannot be gated offline.

For an interval with suitable CB coverage, provide all three beams in
addition to the IB and use their actual slot numbers in the stream labels.

```bash
solar-bot offline --stream IB=/path/to/ib.fil --stream "CB 0=/path/to/sun.fil" \
    --stream "CB 1=/path/to/far-1.fil" --stream "CB 2=/path/to/far-2.fil" \
    --start 2026-08-20T16:00:00 --end 2026-08-20T16:30:00 --out /path/to/gated \
    --weights /path/to/weights.h5 --gate
```

Filterbanks carry no subtraction flag. When the raw parts they came from read
`BFCORR_SUB_INCOH 1` (solar fils from observation `2026-11-19-20:07:22` on), pass
`--add-ib K` with K = `INCOH_BEAM_DUMP_SCALE / BEAM_DUMP_SCALE` of those parts and
the IB stream; every CB stream is then restored as CB + K x IB on the shared sample
grid. Without it, those CB streams are left out (`skipped_streams.jsonl`).

## Slack setup

The bot posts as its own Slack app, `solar-bot`, never with the shared T3 token
(`<slack_token_file>`).

1. https://api.slack.com/apps, Create New App, From scratch, name `solar-bot`,
   your workspace.
2. OAuth & Permissions, Bot Token Scopes: `chat:write`, `files:write`.
3. Install to Workspace; copy the Bot User OAuth Token (`xoxb-...`).
4. Save the token in a private file with mode 600. Set solar_token_file in site.toml to its path.
5. In Slack, create the channel and run `/invite @solar-bot` in it.
6. Channel ID: open the channel, click its name, the ID (`C...`) is at the bottom
   of the About tab.
7. `solar-bot test-post --post-channel C... --png <a figure>` posts one figure.
8. Set solar_post_channel in site.toml to the channel ID, then
   `solar-bot start --janitor-state /path/to/state --plan /path/to/plan.json --post`.

When site.toml sets http_proxy, `run` and `test-post` send every request through
it (`https_proxy`/`http_proxy` in their own environment). Without it they use the
environment they start with.

Run the detector and CLI tests from the workspace root.

```bash
python -m pytest -q packages/solar_bot/tests
```

## Dependencies

- `casm_io` supplies `open_dump_part`.
- `bf_weights_generator` (array factor), `casm_vis_analysis` (Sun altitude),
  `casm_t2` (weights registry, coordinates), `casm_t3` only for posting.
