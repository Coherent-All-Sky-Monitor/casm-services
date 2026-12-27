# casm_t3 operations

Use the [solar janitor runbook](solar-janitor.md) for observation-scoped
solar archiving. This page covers candidate events and mask retention.

## Deployment

Replace the executable, log and mask paths in the systemd user units under
deploy/systemd/. Set the secondary plotter's archive host and directory to
its own host and artifact staging directory. The collector reads artifacts_remote
and events_remote from site.toml. Include a trailing slash on each rsync source.
Set http_proxy and https_proxy in ~/.config/environment.d/proxy.conf if needed.

Run `loginctl enable-linger` once
per node or they die at logout.

| unit | host | role |
|---|---|---|
| t3-dump-plotter-primary | the primary node | plot local dumps; `--mask-records <dir>` applies hella's flags (below) |
| t3-dump-plotter-secondary | the secondary node | plot local dumps, stage artifacts; same flag |
| t3-collect | the primary node | pull the secondary node artifacts and events (the secondary node cannot ssh back); post candidates to Slack, clickable candidate ID -> casm_monitor `<candidate_web_base>/cands/<name>` (`--web-base`) |
| t3-weights-watch | the primary node | record beamformer weight loads on both nodes in the weights registry ([weights watch](weights-watch.md)) |
| t3-web | the primary node | Legacy candidate viewer. Use the Candidates tab in casm_monitor. |
| t3-janitor | the primary node | disk quota sweep of the dump trees across both nodes |
| t3-mask-janitor (timer, hourly) | the primary node | `t3-janitor --targets hella_masks --once`: age and quota sweep of hella's mask records on both nodes |

Both nodes run the same [release build](../../../README.md#deploy-a-release) at the
same path. The second node has no internet: copy the finished build across, to the
path it was made for, and compare the two folders. The second node needs its own
site.toml, with `primary_host` in it.

## Applications

Use the [site settings](../../../site.example.toml) for spool, artifact,
event and registry paths. The examples assume an active package environment.

| Application | Purpose | Example |
| --- | --- | --- |
| `t3-dump-plotter` | Read settled local dumps, apply saved hella masks and archive figures and event records. | `t3-dump-plotter --spool /path/to/spool --events-root /path/to/events --mask-records /path/to/records` |
| `t3-replot` | Render masked, raw or both views from a stored event folder. | `t3-replot --event-dir /path/to/event --view raw --out raw.png` |
| `t3-collect` | Pull staged artifacts and mirror event folders, then post completed candidate figures. | `t3-collect` |
| `t3-janitor` | Apply retention policies to dump trees or hella mask chunks. | `t3-janitor --once --dry-run --targets hella_masks` |
| `t3-solar-janitor` | Check an observation-scoped solar archive plan. | `t3-solar-janitor --plan /path/to/plan.json check-plan` |
| `t3-weights-watch` | Record beamformer reloads and fill missing beam geometry. | `t3-weights-watch --backfill-fwhm --dry-run` |
| `t3-replay-injection` | Reconstruct an injection from an existing dump and a ledger entry. | `t3-replay-injection --db /path/to/t2.sqlite --inject-id 1 --dump /path/to/dump.dada --out replay.png` |
| `t3-web` | Serve the legacy candidate viewer on 127.0.0.1 (`--host`, `--port`, default 8050). It serves loopback names and each `--allowed-host`. Labels are written only with `--allow-label-writes`, through a loopback address. | `t3-web --port 8050 --allow-label-writes` |

For a plotter without a persistent event archive, use
`t3-dump-plotter --spool /path/to/spool --events-root ''`.
See [weights watch](weights-watch.md) for replay and backfill, and the
[solar janitor guide](solar-janitor.md) for archive planning.

## Runbooks

Iterating on the candidate figure:

    t3-replot /path/to/card.json.done --out /tmp/test.png

re-renders offline from the on-disk dump, on the node that holds it.
When the dump is gone, or the card never had one (T2 backtest cards), it
renders from the archived single-beam filterbank instead: the card's own
`fil` if that file exists, else `<events-root>/<candname>/<candname>.fil`
(default root `<events_root>`). `--fil PATH` names the file
explicitly. `--events-root ''` turns the fallback off. A card with no
`dump_dir` is never looked up in the current directory.

    t3-replot /path/to/event/event.json --out /tmp/x.png

An archived event folder (schema 1 or 2) is re-rendered from its own `.fil`
and, for the masked view, its stored `<cand>.mask.npz`:

    t3-replot --event-dir /path/to/event --view both --out /tmp/x.png

`--view masked` draws hella's flags applied (`hella RFI flags unavailable
(<reason>)` on the raw beam when the folder has no mask, which is every schema-1
folder), `raw` the beam before flagging, `both` the two (`/tmp/x.png` and
`/tmp/x_raw.png`, the default). The card comes back from the summary and the
three CSVs, so the bottom row is the one posted. `--clean`, `--scrunch`,
`--sumthreshold`, `--fil` and `--dump-dir` do not apply with `--event-dir` (the
stored mask is hella's own flags), and a mask whose shape differs from the fil
is an error. The card-path options above are unchanged.

`--clean hella` (also on `t3-replay-injection`) first passes the cutout
through the deployed hella flagging stage (static 470-484 MHz mask,
per-gulp channel standardisation, 0.2 s common-mode fit, +-10 sigma clip;
architecture.md "Hella-like cleaning") so the panels show roughly what the
search saw. First used on inj_20261012_0009 (2026-10-12): the 442 MHz line
that dominates the recorded waterfall is down-weighted away, the masked
block is blank, the replayed peak S/N moved from 23.7 to 25.4 against
hella's 23.8.

`--scrunch T,F,SIGMA` (repeatable) replaces the deployed never-firing SCRUNCH
stage by real ones, hella semantics. Offline trial on inj_20261012_0012,
2026-10-12 (scratch scripts `bright_pulse.py`, `width_test.py`, `full_tf.py`;
figures in `<replay_dir>/`):
the RFI left by the deployed chain is one channel wide, 0.1-1 s long, 2-5
sigma per sample, at 401-437 MHz. `(1,1,5)` alone barely touches it.
`(1,1,5) (16,1,4) (1,16,4)` removes it but makes pulses brighter than
S/N ~250 undetectable (S/N 258 -> 14, 775 -> 6). `(1,1,5) (16,1,8) (1,16,8)`
removes 8 of the 9 hot channels, flags 0.03% of the band, and every pulse
from 1 to 60 ms FWHM and 6 to 250 counts stays above S/N 30 (bright ones are
reduced, e.g. 648 -> 33 at 26.6 ms, 100 counts). The `(1,16,8)` stage adds
nothing on this RFI; `(16,1,8)` does the work. Nothing of this is live.

`--sumthreshold default` (or `KEY=VAL,...`) adds the channel-neighbour
SumThreshold stage (architecture.md). Same trial, same day
(`st_compare.py`): zero hot channels left, 0.3-0.5 % of the band flagged,
6-10 channels blanked per gulp; dim pulses unchanged (6-15 counts within a
few percent of the deployed chain at every width 1-60 ms) and bright ones
13-15 % *above* the deployed chain (120 counts: 776 -> 898; 26.6 ms, 250
counts: 1447 -> 1650), because the RFI noise is gone and nothing broadband
is flagged. Combining it with `(1,1,5)` brings the amplitude cliff back
(400 counts: 2033 -> 248); do not. Report with figures:
`<replay_dir>/hella_cleaning_replay.html`.

Never re-queue cards to test plotting: the live plotter may delete the
dump after rendering, and a re-queued card can fire side effects.

The figure's bottom row depends on the card. Cards carrying a `gulp` block
(written by t2d from the card-gulp-block change on) get the gulp candidate
histogram, beam scatter and the red/grey sky. Older cards get the pre-v2
context-member panels under the new top rows. Both are expected.

Injection replays (`t3-replay-injection`) name the figure
`INJECTION: <file_id>`. Line 2 of the title is hella's recovered S/N at the
ledger DM. The injected parameters are written to the card JSON as
`injection.summary`, one line for the Slack thread, and never reach the title.

Render a masked replay, its raw companion and the reconstructed beam. Supply
the saved mask-record directory and a dump that covers the injection's
dispersion sweep. A truncated sweep yields a lower-limit S/N.

```bash
t3-replay-injection --db /path/to/t2.sqlite --inject-id 1 \
  --dump /path/to/dump.dada --out replay.png --raw-out replay-raw.png \
  --mask-records /path/to/records --clean hella --card-json replay.json --fil replay.fil
```

Render the same dump without adding the pulse.

```bash
t3-replay-injection --db /path/to/t2.sqlite --inject-id 1 \
  --dump /path/to/dump.dada --out control.png --no-pulse
```

For a dump from a different observation or an unmatched ledger shot, supply
`--event-utc` or `--event-offset-s`. Use `--local-beam` if the beam differs.
These overrides also accept explicit pulse parameters.

```bash
t3-replay-injection --db /path/to/t2.sqlite --inject-id 1 \
  --dump /path/to/dump.dada --out trial.png --event-offset-s 2 \
  --local-beam 0 --dm 100 --amp 8 --sigma-ms 2
```

A replay gets the v3 bottom row when t2d wrote a gulp block for the injection
gulp (casm_t2 `injection.gulp_dir`, CARD_SCHEMA.md "Injection gulp blocks").
`--gulp-dir` (default `<injection_gulps>`, on the primary node
where the replay runs) is searched for the matched cluster's gulp; the block
whose `reference` is the matched cluster (by id, else by observation, peak
sample and beam) is attached as `card["gulp"]` with the injection as the red
("triggered") group. A real event that triggered in the same gulp is drawn
grey as `also_triggerable`. dt_s is re-referenced when `--event-utc` differs
from the cluster peak. No block (unrecovered shot, shots before 2026-09-22, or
`--gulp-dir ''`) gives the legacy bottom row, as before.

`t3-replay-injection --mask-records DIR --raw-out PATH`: with hella's flag
records covering the replay window for the injected global beam (casm_io
`docs/hella_masks.md`), `--out` is drawn with the recorded flags applied and
`--raw-out` is the same beam before flagging. Titles end `synthetic replay; hella
RFI flags applied` and `synthetic replay; raw intensity, before hella RFI flagging`: the pulse
is added here, the records describe the live stream that carried the real
injection. The flags replace `--clean hella` for that figure. When nothing
covers the window, `--clean hella` keeps the offline replica path (title
`synthetic replay; offline replica of hella flagging`); with records asked for
and no `--clean`, the dump as recorded is labelled `hella RFI flags unavailable
(<reason>)`. `--raw-out` without records writes the raw figure. The card
JSON (`--card-json`) gains `kind: "synthetic_replay"`, `hella_mask` and
`replay.raw_plot`; the mask is stored next to `--fil` as `<name>.mask.npz`.
Both flags default to off, so existing invocations are unchanged except that
the card JSON carries `kind` and `hella_mask`. casm_t2's `injection.replay.
mask_records` passes `--mask-records` and always passes `--raw-out`, so deploy
this tool before restarting the injection scheduler with that config.

Retroactivity: anything baked into the PNG (layout, titles, framing)
applies from the next event onward, because dumps may already be gone.
Anything computed from the DB at page-render time: reasons, tables,
stats: is retroactive for free. Known-source dumps are kept on disk and
can always be re-rendered.

Candidate coordinates follow the deployed product identified in the weights
registry. Use `t3-weights-watch` to record reloads from the beamformer logs.

Janitor dry run before trusting a config change:

    t3-janitor --dry-run

prints would-deletes and touches nothing. Whatever the config says, the
janitor refuses to delete dumps of events labelled frb or pulsar.

Hella mask records (`--targets`, default `dumps`; `hella_masks` or
`dumps,hella_masks`). The `hella_masks` target holds the record chunks
hella writes under `--mask-root` (default `<hella_masks>`,
casm_io `docs/hella_masks.md`) to an age limit and a quota on each node, the secondary node
through the same ssh as the dump sweep, and never opens the T2 database:

    t3-janitor --targets hella_masks --dry-run     # prints would-deletes, touches nothing
    t3-janitor --targets hella_masks --once

| flag | default | meaning |
|---|---|---|
| `--mask-root` | `<hella_masks>` | `<root>/<UTC_START>/hmask_b<beam0>_g<first_gulp>_p<pid>.hmr` on each node (`_p<pid>` optional when parsing) |
| `--mask-max-age-h` | 24 | delete closed chunks older than this (file mtime) |
| `--mask-max-gb` | 100 | per-node quota; counts open and closed chunks, deletes closed ones oldest first |
| `--mask-pin-max-age-h` | 72 | a pending trigger card older than this stops pinning chunks |
| `--spool` | `<t2_spool>` | T2 spool whose pending cards pin chunks |

Rules. A closed `.hmr` goes by the age and quota rules. An open `.hmr.part` is
left alone while it is younger than twice `--mask-max-age-h` (a live writer
appends every gulp, so its mtime is fresh); past that it is an orphan, a warning
names it and it is deleted, unless a pending card pins it (then the warning says
so and it stays). The quota deletion credits what the age rule and the orphan
rule already remove. Pinned and live
open chunks stay under every rule, so a node can sit over quota while they alone
hold it; the log says so. An observation directory is removed once it holds no chunk
files and has not changed for 10 minutes (`rmdir` refuses a directory with
anything else in it). When the chunk listing or the spool scan for a node fails
(ssh down), nothing is deleted on that node in that pass.

Pins. A chunk is kept whatever its age or the quota when a pending trigger card
could still need it. Pending cards are the bare `*.json` files in the same
node's T2 spool; the plotter renames a processed card to `.json.done` or
`.json.failed`, which never pin. For each pending card the janitor finds the
observation (`gulp.utc_start`; for a card without a gulp block, the latest
observation started before its `dump_utc_start`) and the hella gulp
(`gulp.gulp`; else `(samp + 960) // 8192`). For every stream in that
observation it pins the chunk with the largest first gulp not above the card's
gulp, plus the two chunks before and the two after it. The card carries hella's
gulp counter, while chunk names use the absolute gulp (first sample divided by
the gulp length); the two agree only when the ring's `OBS_OFFSET` is 0 at attach.
The two neighbours on each side absorb an offset of up to two chunks (about
2 h). A card with no gulp number pins its whole observation. A card whose
observation cannot be found, or that cannot be read, pins every chunk on that
node. Confirm the offset against the first deployed records.

Install on the primary node (a deploy step, with the hella recording):

    cp /path/to/packages/casm_t3/deploy/systemd/t3-mask-janitor.{service,timer} ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable --now t3-mask-janitor.timer

The timer runs `t3-mask-janitor.service`, a one-shot with
`--targets hella_masks --once --mask-max-age-h 24 --mask-max-gb 100`, log
`<log_dir>/t3_mask_janitor.log`. It is independent of
`t3-janitor.service`, which keeps the default `dumps` target.

Per-event archive: `<events_root>/<candname>/` is a schema-2 folder
(casm_io `docs/t3_events.md`) on both nodes, with the secondary node's copy rsynced to the primary node
by t3-collect. The pull excludes `voltages/stream_*`: t2d moves known-source
voltage dumps into `<candname>/voltages/stream_N/` on the node that recorded
them (streams 0-2 on the primary node, 3-5 on the secondary node), and the data stay there. Each node's
`voltages/manifest_<host>.json` (host, path, files, bytes, state per stream)
is pulled, so the primary node's folder lists all six streams. Such a folder can hold only `voltages/` when the event made no
intensity trigger. Nothing trims the event tree; watch `<archive_mount>` by hand.

    <cand>.png            Slack figure: hella's flags applied, or the raw beam labelled unavailable
    <cand>_raw.png        the raw beam, labelled with the IB subtraction state
    <cand>.fil            the detection beam, float32, about 55 MB
    <cand>.mask.npz       hella's mask aligned to the fil (only when records covered the dump)
    <cand>.json           summary (schema 2), also in --plots-dir and the archive tree
    <cand>.t1.csv  <cand>.clusters.csv  <cand>.beams.csv
    <cand>.manifest.json  written last: size and sha256 of every file above
    .slack                posting marker written by t3-collect

The plotter ships the two PNGs, the JSON and, after them, the manifest to the
archive tree; the shipped manifest still names the files that stay on the node.
It is not under the janitor's quota, so watch <archive_mount> by hand. To turn the
archive off, run the plotter with `--events-root ''` (the bundle is then built
flat in `--plots-dir` without the fil, and the dump no longer waits for one).
The dump is deleted after plotting (`--delete-dumps`) only when the fil (archive
on), both PNGs, the summary and the manifest were written, and, when the Slack
figure has hella's flags applied, `<cand>.mask.npz` too (the figure cannot be
redrawn without its mask); otherwise the log says
`keeping the dump of <cand>: <what> not written` and the janitor ages it out. A card
that fails before any product is written removes its empty event folder; a folder that
holds files is never removed.

Hella mask in the figures (`--mask-records DIR`, default `''` = off). With the
records root of hella's `MASK_RECORD_DIR` (`<hella_masks>`)
the Slack figure has hella's recorded flags applied and `<cand>.mask.npz` is
stored; without usable records the Slack figure is the raw beam titled `hella RFI
flags unavailable (<reason>)` and the summary's `hella_mask` says why (reason
table: architecture.md, "Event folder and hella's flags"). Check after the first
events: `hella_mask.coverage` is 1.0, `hella_mask.gulps` is 1 to 3, and the log
has no `mask lookup failed`.

Set up on a new host. (1) Install a release build: the plotter imports
`casm_io.candidates.hella_mask` and `t3_event` at start, so it needs `casm_io`
1.1.0 or later. (2) The records root must exist on both
nodes before hella writes (`mkdir -p` on the primary node and the secondary node) and before the
plotters get the flag. (3) Restart the hella observation with `MASK_RECORD_DIR`
set, then both `t3-dump-plotter` units (the unit files in `deploy/systemd/`
carry `--mask-records <hella_masks>`; copy them to
`~/.config/systemd/user/` on their node and `daemon-reload`), then `t3-collect`,
then the injection scheduler. Until the records exist, plotters started with the
flag label every figure unavailable. To revert, drop the flag; no other state
changes.

One path on both nodes. The plotters' `--mask-records`, hella's `MASK_RECORD_DIR`
and the janitor's `--mask-root` must all be the same directory on the primary node and the secondary node
(`<hella_masks>`). A plotter pointed elsewhere labels every
figure unavailable; a janitor pointed elsewhere leaves the records unswept.

Slack alerts no-op silently until a bot token exists at
`<slack_token_file>`.

Schema-2 events (casm_io `docs/t3_events.md`) post in two steps. `t3-collect`
waits for `<candname>.manifest.json` in the candidate dir (the plotter writes it
last, and it must parse and agree with the PNG sizes on disk), posts
`<candname>.png` with the usual caption, then posts `<candname>_raw.png` as a
thread reply with the caption "raw intensity, before hella RFI flagging". The
`.slack` marker carries one line per post:

    posted <iso> ts=<ts> channel=<id> kind=main
    posted <iso> ts=<ts> channel=<id> kind=raw

A failed reply leaves only the `kind=main` line and is retried every cycle
without reposting the main figure. When the main post's ts did not resolve,
the raw figure is posted unthreaded with a caption naming the candidate and the
line says `kind=raw_unthreaded`. A raw figure older than `--max-age-h` gets a
`skipped stale` line instead. Schema-1 folders keep today's single
`posted <iso> ts=<ts>` line, no manifest wait and no raw post. The marker is
mirrored into the event dir with its full content after each post. A missing
manifest on a folder older than `--max-age-h` ends as `skipped stale`.
`alerts.post_candidate` gained `thread_ts` (passed to
`files.completeUploadExternal`); it still returns the message ts, `True` when
the ts did not resolve, `False` on failure.

New candidate captions link the candidate ID directly to its 8061 event page
and show the search S/N, DM, UTC event time and Pacific event time on one text
line. Pacific time uses `America/Los_Angeles`, choosing PST/PDT for the event
date. If the local date differs from UTC, both dates are shown. The separate
"Open in dashboard" label is omitted to save space; Slack may still wrap on a
narrow display. Readers need their usual SSH tunnel to localhost:8061.

After a caption or posting change, reload only `t3-collect` between posting
passes. Keep all `.slack` markers so already-posted events remain untouched. T2, plotters,
the monitor, weights and injection routing need no restart or change.

## Failure isolation

One bad candidate must never stop a polling loop. The plotter wraps each
card; a failure renames it `.failed` and the loop moves on. A plotter that is
restarted in the middle of a card keeps an event that is already complete. The web app
renders every page even when charting or astropy breaks: panels degrade
to absent rather than to a 500.
