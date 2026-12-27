# casm_t2 operations

## Deployment

See the [systemd deployment guide](../deploy/systemd/README.md). Enable
user lingering to keep the units running after logout.

| unit | host | role |
|---|---|---|
| t2d | the primary node | the trigger daemon; owns the hella candidate ports |
| t2-inject | the primary node | scheduled live injections |
| t2-inject-report.timer | the primary node | daily recovery report |
| t2-inject-summary.timer | the primary node | daily injection summary figure to the injection Slack channel, 08:00 US Eastern (`casm_t2.apps.inject_summary_plot`, trailing 7 days) |

The second backend node runs no casm_t2 services; t2d commands its dump daemons
over TCP. Trigger/clustering config changes need `systemctl --user restart t2d`,
which costs the in-flight gulp. A restart also sets the daily dump counts, the
dump spacing and the storm lockout back to zero, so pick a time with no recent
trigger. Injection-only
YAML changes need only a `t2-inject` restart, after the current shot finishes.

### Outbound network from the correlator nodes

For networks that require a proxy, set http_proxy and https_proxy in
~/.config/environment.d/proxy.conf for the units that post to Slack.

## Configuration

Use [t2d.example.yaml](../config/t2d.example.yaml) for the service YAML and
[site.example.toml](../../../site.example.toml) for site paths.

The example listens on 127.0.0.1 in shadow mode with dumps off. For live
running, set `listen_host` to the address hella sends to,
`shadow: false` and `dumps_enabled: true`. Without `listen_host` t2d listens on
127.0.0.1. `max_batch_bytes` (16 MiB) caps what one hella connection may send:
a larger batch is dropped unparsed and logged (the first, then every 100th),
and t2d keeps running. A full hella batch (10,000 candidates) is under 1 MB.

`cluster` sets the DBSCAN axis scales. Clustering uses the beam positions on the sky. The link scale
on each axis is the beam FWHM on that axis, an alt/az-aligned ellipse from
`compute_beam_fwhm`, taken from the live weights product; the
`beam_fwhm_x_deg` / `beam_fwhm_y_deg` values here are the fallback for a product
with no ellipse. Two trials within one beam width of each other are one event.
`beam_scale` is the fallback for when the weights registry cannot name a
pointing table for the gulp, which is logged, and `sky_extent_deg` is then left
at 0 and nothing is tagged on it.

`coalesce_jobs` (8), `coalesce_max_s` (8.0) and `coalesce_s` (0.25) control when
a gulp flushes: all jobs in, plus a short quiet hold. A gulp that hits
`coalesce_max_s` with jobs still missing is dropped whole, not clustered and not
triggered, and recorded with `skipped: 1`. Do not raise `coalesce_max_s`: a dump
must reach its daemon before the daemon reads past the event (28 s behind the
ring writer). Requests already land 54-72 s after the event by the primary node clock,
of which about 48 s is the data-stamp offset (`docs/architecture.md`); the far
edge is about 76 s.

Watch the heartbeat's skipped-gulp and late-batch counters, and
`SELECT count(*) FROM gulp_stats WHERE skipped = 1` over the last hour. A rising
skipped count means a hella job is dying, so find the job before assuming the
sky was quiet.

`tiers` and `filters` (S/N thresholds, `beam_veto`, `max_nbeam`,
`max_sky_extent_deg`, `dm_floor`, `dm_floor_veto`) shape what counts as an
event. `max_sky_extent_deg` tags a cluster `rfi_wide` when its member beams span
more than that on the sky, and `occupancy.min_beams` tags a cluster when that
many beams have candidates near its peak. Both limits depend on the beam grid.
Through sidelobes and grating lobes, a bright point source lights many beams of
a narrow-beam grid: on the 36-antenna, 512-beam grid it lights a median 9 beams
at S/N 20 and up to 54 at S/N 100, spanning up to 36 deg. The example
configuration (`min_beams 56`, `max_sky_extent_deg 36`) keeps every point
source up to S/N 100.
Recompute both after a new weights grid.
The DM-floor veto tags a cluster `dm_floor` when its lowest member DM sits at
hella's first trial (`max_dm_lo`, 20.6 for DM_MIN 20) with boxcar index at or
above `min_width`, which is a zero-DM impulse leaking up the bowtie. The tag
spreads to every cluster in the same gulp within the occupancy window of such a
cluster, DBSCAN splitting one impulse into fragments of which the higher-DM ones
would otherwise trigger. Tagged clusters are stored and never dumped.
`filters.record_rfi_extent: true` records the extent rule's verdict on every stored
cluster (`docs/architecture.md`, Decision chain) and changes no trigger. To see what the
rule would do, count per day the untagged clusters at S/N 14 and above, those that the
rule passes, and those that it passes from S/N 12:

    sqlite3 /path/to/t2.sqlite \
      "SELECT date(c.event_utc), sum(c.snr >= 14), sum(c.snr >= 14 AND NOT x.is_rfi),
              sum(NOT x.is_rfi)
         FROM rfi_extent x JOIN clusters c ON c.id = x.cluster_id
        WHERE c.tags = '' AND c.dm >= 20 GROUP BY 1 ORDER BY 1 DESC LIMIT 7;"

Then list the injections and the dumped clusters that it calls RFI, and look at each
one. A bright pulse can leave faint clusters at other DMs in its gulp. The rule calls
those RFI, which loses nothing as long as the pulse's brightest cluster passes:

    sqlite3 /path/to/t2.sqlite \
      "SELECT DISTINCT c.name, c.snr, c.dm, c.beam, c.tags, x.far_dm_trials, x.low_dm_snr
         FROM rfi_extent x JOIN clusters c ON c.id = x.cluster_id
         LEFT JOIN triggers t ON t.cluster_id = c.id AND t.action = 'triggered'
        WHERE x.is_rfi AND (c.tags LIKE '%injection%' OR t.id IS NOT NULL);"

`trigger.storm_lockout_s` is how long after the last lockout-clock restart a
blind trigger is refused. `trigger.storm_lockout_reset` says what restarts it:
`triggered` (shipped since 2026-09-22) restarts it only on a dump that went out,
so at most one blind dump per `storm_lockout_s`; `eligible` (the code default
and the rule before) restarts it on every trigger-eligible event, dumped or not,
so a storm costs one dump. `trigger` also holds `fast_path` (strict cluster-first
when false), the per-kind budgets, `disk_floor_gb`, and the voltage block: the tier path ships `enabled: false`;
`dm_windows` lists known-source voltage windows. The Crab ships enabled from
S/N 10 with `voltage: false` (intensity dump and card only, no voltages) and `width_caps` [[12, 5], [10, 3]]: any boxcar t2d keeps at S/N >= 12,
boxcar index <= 3 (8.4 ms) at S/N 10-12, where wider boxcars were RFI in a
15-day replay. A window hit also takes the intensity path with reason
`dm_window:<name>` (dump, card, T3 figure and #candidates post), exempt from the
tiers and the blind storm lockout; `intensity: false` keeps it voltage-only,
`voltage: false` keeps it intensity-only (both false is a config error; use
`enabled: false` to drop the window).
Also shipped, intensity-only, matched in list order: `sgr1935_bright` (DM 326.7-338.7,
S/N >= 50, `rfi_wide` allowed, no width cap: on the 36-antenna grid a point burst above
about S/N 150-200 spans more than 36 deg and is tagged `rfi_wide`; the onset is modelled,
not measured above S/N 30), `sgr1935` (same DM, S/N >= 10), `frb20180916b_bright`
(DM 342.8-354.8, same rules as `sgr1935_bright`) and `frb20180916b` (DM 342.8-354.8,
S/N >= 10). The two faint windows have `width_caps` [[14, 5], [10, 4]]. Since 2026-06-12
no stored cluster at S/N >= 40 in either DM range was anything but a tagged injection.
`frb20220912a`, `frb20201124a` and `frb20240114a` ship `enabled: false`; enable one
when an alert reports it active. In a 15-day replay of stored clusters (S/N >= 12)
the new DM ranges held 5 matches, all boxcar index 5 at S/N 12-14; the caps remove them.
`archive_root` (shipped `<events_root>`) moves each node's complete
window files to `<root>/<event>/voltages/stream_N/` on that node, with
`manifest_<host>.json`; the secondary node's streams 3-5 stay on the secondary node (t3-collect excludes
`voltages/stream_*` and pulls the manifests). Incomplete streams stay in `cand_dumps`. Nothing trims the event
tree. A window's own `min_spacing_s`/`daily_max` budget its voltage dumps
only. An intensity hit, including every hit of a `voltage: false` window, draws
on the shared `trigger.intensity` budget (60 s spacing, 300 per day); the window's
own caps are not read for it. The Crab window (1 s before, 3 s after the
sweep) is 4.5 s, about 56 GB. Its start is kept late because the ring reach
(~60 s by the host clock) binds there: worst case it asks for 57.7 s.
`triggers` rows of kind `voltage` carry `dm_window:<name>` in `detail`. `injection` sets cadence, parameter ranges, FIFO paths
and the scratch quota.

`dumps_enabled` false evaluates every trigger decision and writes it to
`triggers` with action `suppressed_commissioning`, but sends no dump command and
spools no trigger card. True arms the dump path. A YAML without `shadow` runs
in shadow mode, and one without `dumps_enabled` sends no dumps; t2d logs each
assumption at start. Both keys take an unquoted `true` or `false`: any other
value stops t2d with a configuration error.

`veto_widths` and `max_cands_per_gulp` are the storm defences. Watch what
they cost with

    sqlite3 /path/to/t2.sqlite \
      "SELECT date(gulp_utc), sum(n_cands), sum(n_vetoed), sum(n_shed)
         FROM gulp_stats GROUP BY 1 ORDER BY 1 DESC LIMIT 7;"

A nonzero `n_shed` outside a storm means the cap is too low. The daemon logs
the first shedding gulp and every 50th after it, with the count it shed down
to.

`n_cands` is the raw arrival count: `n_vetoed` is subtracted at parse time
(per batch, aggregated per gulp) and `n_shed` by the cap, so DBSCAN saw
`n_cands - n_vetoed - n_shed`. That figure is bounded by
`max_cands_per_gulp + 4 x 512`, whatever the storm looks like.

## Watchdog

t2d is a `Type=notify` unit: READY only once all eight ingest ports are bound,
and a 60 s heartbeat sending WATCHDOG=1 from the asyncio event loop.
`WatchdogSec=180` kills and restarts it after two missed beats. The failure mode
guarded against is the event loop wedging, which back-pressures the telescope
DAQ, and a restart costs only the in-flight gulp. `systemctl --user show t2d -p
WatchdogTimestamp` shows the last successful ping.

## Runbooks

Start the daemon in the foreground with a prepared YAML. It follows the
YAML's dump policy. Add `--shadow` to record decisions with dumps and
trigger cards disabled.

```bash
t2d /path/to/t2d.yaml
t2d /path/to/t2d.yaml --shadow
```

Smoke-test a dump path:

    t2-dump --stream 2 --last 5

then check the stream's dump directory on the owning node.

Replay a UTC slice offline for tuning or post-mortems. Reads the on-disk T1
files only and never dumps; the CSV loads straight into hiplot:

    t2-replay --from 2026-06-11T03:00:00 --to 2026-06-11T04:00:00 \
       --cands-dir /path/to/candidates --csv /tmp/clusters.csv

Live injection statistics use `redis-cli` to query `primary_host`. The password
is `REDIS_PW` in the file that the site value `medusa_cfg` names. To use another
file, set `redis_password_file` to a mode 600 file that holds only the password. For offline files, run `t2-frb-noise-fil`
with `--no_snr` and convert the result with `t2-convert-fil-to-dada`.

`t2-inject` starts only when the YAML sets `injection.enabled: true`; the
example YAML ships `false`. It reads the same `shadow` and `dumps_enabled` keys
as t2d. With `shadow: true` it posts nothing to Slack and requests no dump, and
with `dumps_enabled: false` it requests no replay dump. An omitted key takes the
safe value (shadow on, dumps off) and is logged at start. A value other than
`true` or `false` stops it with a configuration error.

Keep `Environment=NUMPY_MADVISE_HUGEPAGE=0` in the unit, as in the
[example](../deploy/systemd/t2-inject.service.example). The replay takes the setting from `t2-inject`. Without it
each replay makes the kernel compact memory, and `compact_stall` in `/proc/vmstat` rises by thousands.

One manual injection, then verify the ledger row appears, the cluster a
minute later is tagged `injection`, and no dump fires:

    t2-inject ~/.config/casm/t2d.yaml --once

Force one shot's parameters:

    t2-inject ~/.config/casm/t2d.yaml --once --beam 90 --dm 300 \
        --fwhm-ms 11.8 --inject-snr 20

`--fwhm-ms` is the width argument. `--sigma-ms` still works, converted as
FWHM = 2.355 sigma, and logs a deprecation line. `--inject-snr` is the injected
(true) S/N, the quantity the daemon samples. `--target-snr` is accepted and
means a hella-reported S/N, converted through the per-width `rec_per_true`
table. Either way the shot is clamped to `injection.reported_snr_cap` for its
width.

The narrowest injectable pulse is FWHM 2.47 ms:
`casm_t2.frb_noise_fil` renders with `sigma_samp = max(1.0, ...)` and
offers no argument to lower it, so a narrower request comes out at one sample of
sigma. Reachable trials are ibox 1 to 5; ibox 0 cannot be targeted (it shares a
1.0 ms kernel FWHM with ibox 1) and ibox 6 is vetoed by t2d. Narrow-end coverage
requires a change to the generator.

### Automated replay

The daemon's truth plot comes from the .fil pushed into the FIFO, so it shows
the pulse as generated. Intensity dumps tap upstream of the injection merge, so
they cannot show the pulse in the live stream. The replay closes that: dump the
injected stream around the shot, add the pulse where it should have arrived, and
render it. The replay is a reconstruction, not evidence that the live search
recovered the shot. The ledger's matched search cluster establishes recovery.

    injection:
      reconcile_wait_s: 180     # deadline from submission, not an extra sleep
      reconcile_poll_s: 5
      reconcile_health_s: 45
      match:
        dm_fraction: 0.02
        dm_floor: 5.0
        width_below_factor: 8.0
        width_above_factor: 4.0
        width_upper_floor_ms: 16.0
        any_width_snr_factor: 1.5
      replay:
        post: always            # always | daily | on_miss | never
        dump_anchor: recent_lead
        dump_lead_n: 5
        dump_before_lead_s: 11
        dump_after_lead_s: 8
        dump_pre_s: 3           # fallback when no shot is recovered
        dump_post_s: -15
        dump_sweep_margin_s: 2
        dump_max_ahead_s: 40
        dump_timeout_s: 90
        keep_dump: false
        on_miss: none           # status only for misses
        keep_dump_on_miss: true
        events_root: <events_root>
        command: t3-replay-injection
        clean: hella            # none: as recorded | hella: like the live chain
        sumthreshold: default   # with clean hella: the SumThreshold stage too
        mask_records: ''        # hella flag-record dir; '' = replay stays unmasked

`post` decides when the plot is rendered and posted: `always` every eligible
shot, `on_miss` only misses, `daily` every miss plus the first shot of each UTC
day, `never` nothing (and then no dump is requested at all). The example YAML
ships `never`. The dump is taken on every shot whenever posting is possible,
because it cannot be taken retrospectively. No dump is requested with
`shadow: true` or `dumps_enabled: false`. In `single` mode a shot with no plot still
gets its message, as text. `on_miss: none` skips rendering misses even with
`post: always`; their outcome is posted and raw dumps are retained. Replay
products accumulate under `events_root`; monitor that storage separately.
`clean: hella` (shipped since 2026-10-12) renders the beam through casm_t3's
offline replica of hella's flagging chain, with `sumthreshold: default` adding
the SumThreshold stage that went live the same day, so the Slack figure shows
roughly what the search saw rather than the beamformer output; `clean: none`
restores the as-recorded view. The archived `.fil` is always as recorded.

`mask_records` (default `''`, off) is hella's per-gulp flag-record directory
(casm_io `docs/hella_masks.md`, `<hella_masks>` on the node
that made the dump). When set, the replay command gets `--mask-records <dir>`.
If records cover the replay window for the injected beam, the Slack figure is
drawn with hella's recorded flags applied instead of the offline `clean`
replica, and both titles say "synthetic replay": the pulse is added to the dump
by `t3-replay-injection`, and the records describe the live stream that carried
the real injection. Without coverage the figure falls back to the `clean`
setting. Every replay command also gets `--raw-out <name>_raw.png`, the same
beam before hella flagging, kept in the event folder for offline use and not
posted to #injections. `t3-replay-injection`
must be deployed before the injection scheduler restarts with this config,
because an older tool rejects `--raw-out`.

The lead is the recovered stamp minus `inject_utc` (`rec_lead_s`). With
`dump_anchor: recent_lead` the window is
`inject_utc + L - dump_before_lead_s` to
`inject_utc + L + dump_after_lead_s + dispersion_sweep_s(DM) + dump_sweep_margin_s`,
where `L` is the median lead of the last `dump_lead_n` recovered shots. With no
recovered shot, or `dump_anchor: inject_utc`, the window is
`inject_utc - dump_pre_s` to
`inject_utc - dump_post_s + dispersion_sweep_s(DM) + dump_sweep_margin_s`.

The lead follows the data stamp offset, so a fixed window goes stale.
Per-observation medians were -30 to -39 s in October (core SNAP drift, about
-0.4 s/day), -24 s after the primary node moved to NTP on 2026-10-30, and +8 s after the
2026-11-04 re-sync loaded a new telescope time. Within one observation, shots
scatter -5.4 to +4.5 s around the median. After a re-sync the dumps fail until
three of the last five recovered shots carry the new lead. Recovery matching
is not affected (a 180 s monotonic wait with no stamp arithmetic).

The window end may lie ahead of the request time. The daemon waits for data it
has not read, and it blocks its port until the end is read. The end is capped
at the request time plus `dump_max_ahead_s`. The daemon reads 28 s behind its
ring writer and replies after writing, so the reply comes about 28 s after the
end stamp arrives. The timeout is `max(dump_timeout_s, 2 x window)`.
A refused window gets the reply `Bad command`. The daemon log
`<log_dir>/bf_proc_cand_dump.log` then shows
`byte_offset[...] must be >= read_offset[...]`: the window started behind the
read pointer.

Timeline per shot, from the FIFO write:

| time | what |
| --- | --- |
| 0 s | ledger row, FIFO write, the sent line posts |
| ~20 s | the intensity dump completes |
| each 5 s | check new T1 reports and T2 rows; record a positive match early |
| 180 s maximum wait | no match becomes a miss only with usable output coverage; otherwise unconfirmed |
| after outcome and dump/plot work | replay and complete the Slack card; transport/rendering can delay delivery |

In `single` mode nothing posts at 0 s and the whole card appears at the end.

The arrival-window change went live on October 21 at 19:40:31 UTC (12:40:31 PDT)
with an approved injector-only restart, after shot 1672 completed. Startup logged
3366 s until the next scheduled shot, nominally 20:36:39 UTC. No test injection
was forced. T2 and the monitor kept their PIDs. The nullable evidence column was
added; checksums of the 1661 existing injection rows were unchanged. The first
new-policy live outcome remains to be checked after the scheduled shot.
Future deployments need an approved injector-only restart between shots.
The monitor already shows unknown outcome strings as unresolved and excludes
them from recovery fractions. No new raw-T1 database or ingestion service is used.

Every shot has a display name, `inj_YYYYMMDD_NNNN`, counting from 0001 each UTC
day. It is the ledger's `file_id` and appears in Slack, in the plot title and as
the archive directory name; the integer row id stays the primary key. The
counter reads the day's highest recorded name, so a restart continues the
sequence.

Archive layout, one directory per shot under `events_root`:

    inj_20260910_0002/inj_20260910_0002.png      the replay plot
    inj_20260910_0002/inj_20260910_0002_raw.png  the same beam before hella flagging
    inj_20260910_0002/inj_20260910_0002.json     the synthetic card (kind synthetic_replay)
    inj_20260910_0002/inj_20260910_0002.fil      the beam with the pulse added
    inj_20260910_0002/inj_20260910_0002.mask.npz hella's flags, only when records covered it

The replay figure's bottom row (gulp candidate histogram, beam against time,
sky) needs the gulp block t2d writes for injection gulps to
`injection.gulp_dir` (default `<injection_gulps>`,
14-day retention via `injection.gulp_keep_days`). t2d creates the directory on
its first write; the replay runs on the primary node, the same host, and reads it by the
matched cluster's id. A shot without a block (not recovered, or older than the
feature) is drawn with the legacy bottom row. `ls -t` of the directory after a
recovered shot should show `<utc_start>_g<gulp>_c<matched_cluster>.json`; a
failed write is logged by t2d as `injection gulp block for gulp ... failed`.

Cleanup deletes only this shot's own `.dada` files, selected by the window each
file covers (from its name and size) against the recorded
`dump_utc_start..dump_utc_stop`, and never the directory: `dump_dir` is the
per-stream directory T2's triggered dumps also write to. It deletes nothing if
the selection returns more than four files or if no window was recorded, and
logs every deletion by full path. Set `keep_dump: true` to keep them. The chain
is fail-soft: a failed dump, render or post leaves the injection and its ledger
row alone, and the shot is still reconciled.

### Injection messages in Slack

The daemon posts one Slack message per injection, and completes it in place.

In the default `sent_then_update` mode the sent line goes up the moment the
pulse hits the FIFO, so the channel shows a shot in flight:

    injection inj_20260910_0002 sent: beam 220, DM 300, FWHM 11.8 ms, injected S/N 25
    _awaiting recovery..._

About 100-110 s later that same message is updated: the awaiting tail goes,
and a bar coloured by outcome (green recovered, red missed, grey not fired)
appears under it carrying the result line and the replay plot inline.

    injection inj_20260910_0002 sent: beam 220, DM 300, FWHM 11.8 ms, injected S/N 25
    | recovered -> SNR 24.6 (ratio 0.99) | DM 299.8 (delta -0.2) | beam 220 | width 11.5 ms (ibox 4)
    | [replay plot]

The message `text` stays the plain sent line, so notifications and the channel
list read sensibly. The plot gets inside the bar by being uploaded without a
channel, `files.completeUploadExternal` with no `channel_id`, so the bot owns a
file that appears nowhere, then referenced from an image block by id. Sharing it
to a channel instead gives the picture its own message.

Four forms, most to least shown, with the one used named in the log:

| form | what the card ends up as | when |
| --- | --- | --- |
| inline | bar, result line, image | the intended shape |
| bar | bar and result line, no image | the upload failed |
| bar+thread | bar and result line, plot as a reply | the workspace refused the blocks |
| new message | the card posted fresh | the original could not be edited |

`bar+thread` matters because `slack_file` image blocks need the app permitted
to reference its own files; without that the update returns `invalid_blocks` and
the plot arrives under the same message instead.

Two other modes are selectable. `single` posts nothing at fire time and one
finished card once the outcome and the plot both exist, so the channel says
nothing for the first 100 s. `sent_then_edit` is the original two-step shape,
with the plot threaded rather than inline.

A run of consecutive misses (default 5, and each multiple after) posts one
attention message. The streak is read off the ledger, so restarts cannot
double-count it.

`injection.slack.enabled: false` turns posting off entirely: the daemon then
posts nothing. `shadow: true` does the same. The example YAML ships both.

    injection:
      slack:
        enabled: true           # posts only when shadow is false
        dry_run_dir: null       # set a path: write .txt files, no network
        channel: null           # overrides the dotfiles
        streak_every: 5         # attention message at each multiple

Token and channel come from the same dotfiles casm_t3 uses,
`<slack_token_file>` and `<slack_channel_file>`, plus an optional
`<injection_channel_file>` that overrides the channel when it
exists, so injection chatter can be kept out of the candidate channel.
Every Slack failure is logged and swallowed.

#### Backfill miss evidence without firing a shot

From the casm_t2 checkout, use the existing environment. The default is a
read-only dry run over existing misses. It reads one bounded log tail for the
whole batch. No FIFO, dump, replay, Slack call or observing command runs.

```bash
python -m casm_t2.inject_evidence --db /path/to/t2.sqlite --hours 720
```

After approval, add `--apply` to add four nullable columns and enrich those
same rows. It opens only an existing database, processes at most 1000 misses,
and uses conditional updates to avoid overwriting concurrent reconciliation.
Hours accepts 24, 48, 168 or 720. `--log` can select an offline log fixture.
Historical shots outside the tail have unavailable cap evidence, not proof
of no cap. Existing valid evidence is retained. No raw T1 rows are stored.

The automatic hook takes effect when the approved `t2-inject.service` restart
loads this code. Do not restart HELLA, t2d or observing for this feature.
Wait for an active injection's reconciliation and replay to finish first.
The injector's existing startup cadence guard remains unchanged.

#### Separate injection channel

The October 7 deployment uses `#injections`. Invite the existing bot there and
put its channel ID in `<injection_channel_file>`. Keep
`injection.slack.channel: null` so this file is used, and leave
`<slack_channel_file>` unchanged for on-sky candidates. No new token is needed.

Wait for the current shot's final Slack update/replay to finish before changing
the override: the ledger stores a message timestamp without a channel ID.
The override is read on each API request; channel-only changes need no restart.
For replay YAML changes, restart only `t2-inject.service` between shots. Startup
waits out the remaining configured cadence; it does not force an immediate shot.
Verify the next scheduled shot, replay and unchanged T2/T3/monitor service PIDs.
Old Slack messages remain in their original channel; ledger IDs, event paths
and the monitor's SQLite-based recovery history are unchanged.

To roll back, finish any current shot first, restore the previous override
(or remove the injection-only override to use the shared channel), restore the
previous replay settings, and restart only the injection scheduler.

Render the messages offline, with no token and no network:

    t2-inject-slack-preview --db /path/to/t2.sqlite \
        --out /tmp/inject_preview --ids 657,658,659

That writes, per shot, the sent text, the outcome text and a PNG card of each
(the colour bar is the attachment colour Slack would show), plus the daily
summary text and one figure: injected against recovered S/N with the 1:1 line
and misses hollow at zero, coloured by DM bin. With no `--ids` it takes a whole
UTC day (`--day`). `--web-base` sets the host the links point at.

The messages:

    injection 660 sent: beam 150, DM 300, FWHM 4.7 ms, injected S/N 28
    injection 671 sent: beam 90, DM 300, FWHM 11.8 ms, injected S/N 16 (IB sub off)
    recovered -> SNR 43.0 (ratio 1.54) | DM 299.8 (delta -0.2) | beam 150 | width 3.1 ms (ibox 2)

Incoherent-beam subtraction on is the standing state and says nothing; only the
other state is called out. The link goes to the shot's truth plot on the T3 web
app, or to the event page when the shot's cluster triggered a dump, that page
carrying the dump, the plot and the trigger audit. `injection.slack.web_base`
sets the base URL, defaulting to injection_web_base.

`ratio` is recovered over injected S/N. The October 21 matching correction
requires the exact injected global beam, shown as `beam 150`. It went live at
19:05 UTC after approved restarts of `t2-inject` and `t2d`. Existing records are
not rewritten. The formatter still supports different-beam historical matches
and their sky offsets; these do not establish single-beam injection recovery.
The width is the kernel FWHM for that trial, not `2**ibox` samples. The new
arrival matcher also checks peak DM and a liberal kernel-width range. It is
an operational association, not an absolute injection-gulp receipt.

`SlackPoster.post_summary` can post a top-level summary with optional figures
in its thread, using the same injection channel. The shipped
`t2-inject-report.timer` instead writes a local text report at 16:00 UTC; it does
not call this Slack helper. Enabling per-shot replay does not add daily Slack posts.

The injected S/N is the value the solver aimed at (`inject_snr`), falling back
to the generator's own matched-filter estimate (`est_snr`). Slack never quotes a
predicted reported S/N; that is `target_snr` in the ledger, where the cap logic
uses it.

A shot that resolves badly names the stage and what the evidence there was:

    NOT recovered: lost at T1: no matching report within 180 s after submission in beam 200 at DM 500.0 (+-10); width 1.47-47.10 ms
    NOT recovered: lost at T2: gulp 432 width-vetoed
    unconfirmed: T1 output stalled or unavailable for 60 s; no matching T2 cluster
    injection not fired: FIFO write failed

Recovered means the search found it, at any S/N. The trigger filters do not
make an outcome; `gate_trigger` still records whether the shot would also have
earned a dump. Separating a T1 miss from a T2 clustering miss reads hella's raw
candidate file, see `docs/architecture.md`.

The last line is injector plumbing rather than a pipeline miss: a grey bar, and
it never counts toward a miss streak.

Rows written before these columns existed still carry `est_snr`, so they show an
injected S/N and appear in the recovery figure.

## Voltage dumps (manual)

`casm-voltage-dump` commands the antenna-side casm_cand_dump daemons (control
port `voltage_control_base_port` + stream, streams 0-2 on the primary node and
3-5 on the secondary node). They belong to the Fourier
Space stack and know nothing about T2, so this works with t2d stopped, and it is
the only way to get voltages while `trigger.voltage` stays `enabled: false`.

    casm-voltage-dump --next 2                  # 2 s starting 5 s from now
    casm-voltage-dump --last 5                  # the 5 s ending 2 s ago
    casm-voltage-dump --streams 3,4 --next 10   # the secondary node only
    casm-voltage-dump --start 2026-07-31-18:00:00 --stop 2026-07-31-18:00:02

Use `--next` for anything long: the window is in the future, so ring depth
stops mattering. The daemons read up to 28 s behind the ring writer (`-d 28`, a
read delay) and can dump any window they have not read yet. Data stamps trail
the NTP-synchronized primary clock by about 32 s (2026-10-30, growing 0.45 s/day), so by
local time the reachable windows are about 33-61 s old; a younger window makes
the daemon wait for its data. `--last N` and `--next N` are host-clock windows:
`--last 5` asks for stamps that have not arrived yet and records the 5 s that
arrive next, not the last 5 s of sky. Use `--start/--stop` in stamp time for a
past window. The CLI's refusal of windows
starting more than 26 s back (`VOLTAGE_LOOKBACK_S`) is stricter than the
daemons; `dump_client.request_dump` reaches older windows. Relative
`--last`/`--next` times are finalized after disk checks, confirmation and directory
listings, immediately before concurrent dispatch. Explicit times remain fixed
and are rechecked then. The earlier printed window is labelled `preview`.

Dump length is limited by disk, not the ring. Voltage data is 2.0625 GB/s per
stream and the casm_t3 janitor holds each `stream_N` tree to 150 GB, oldest
first, about 72 s per stream. Beyond that the tail of a dump eats its own head.
The CLI refuses such a request and `--force` overrides it; move or label the
files as they land. The current janitor patrol includes `cand_dumps/stream_*`;
do not treat the original dump directory as a permanent archive.

Before sending, the CLI prints the window and the disk arithmetic and asks for
confirmation (`-y` skips it, `--dry-run` prints and sends nothing). 2 s across
all six streams is 12.4 GB per node. The disk guard is stricter than the raw
size: casm_cand_dump_disk wants room for all three streams a node hosts whether
or not they were commanded, so a 10 s dump of stream 3 alone needs 61.9 GB free
on the secondary node, not the 20.6 GB it writes. Under the guard it drops the dump, telling
the client nothing, so read the casm_cand_dump_disk log on the owning node. The
CLI also refuses outright if the dump would leave `<voltage_mount>` under 200 GB
free, the headroom the live recorders need (`--force` overrides that too).

All selected streams receive the same window concurrently. The recorder replies
`OK` after dump execution; the independent disk writer can still fail. Output
separates `request`, `recording` and `gather` status. A missing completion reply
is `uncertain`, because disconnecting does not cancel an accepted command.
No request is retried automatically. Check
`<voltage_dump_dir>/stream_N/` before any new trigger. Read
the files back with casm_io's `VoltageReader`;
`casm_io/examples/voltage_dumps.py` walks one end to end.

`--timeout` now bounds connection and sending only (default 5 seconds).
Completion waiting defaults to time remaining until the window ends, plus
one dump duration, plus 60 seconds for I/O. Thus `--next 20` normally allows
105 seconds for a completion reply. `--reply-timeout SECONDS` overrides this
budget; the Python `dump_voltages(..., reply_timeout=...)` option is equivalent.
These are client deadlines, not a measured disk-throughput guarantee.
The automatic T2 async client and intensity-dump defaults are unchanged.

Without `--gather`, an OK reply leaves disk recording explicitly unverified.
Missing replies or daemon refusals exit nonzero. With `--gather`, a lost reply
can be resolved by matching `DUMP_UTC_START/STOP`, stream identity, contiguous
`OBS_OFFSET` values and enough payload bytes for `DUMP_BYTES`. This uses
the `casm_io` header parser. It reads only headers and file sizes. Daemon
refusals, incomplete or mismatched recordings, and copy failures remain errors
in both CLI and Python.
An unreadable pre-trigger directory aborts before sending, so old files cannot
be mistaken for new arrivals. Gather gets its own duration-plus-60-second file
arrival budget even if completion replies consumed the earlier wait.

Offline planning example (no dump requests and no destination creation):

    casm-voltage-dump --next 20 --gather /path/to/capture --dry-run

### Gather an independent copy

    casm-voltage-dump --next 20 --yes --gather /path/to/capture

`--gather` copies local files and rsyncs remote files into `DIR/stream_N/`.
Since October 14, 2026 it makes no local symlinks. The Python `dump_voltages`
entry point uses the same copy behavior. Originals remain untouched. The CLI
checks destination space before triggering; on the live dump filesystem it
counts original dumps plus separate gathered copies and preserves the disk floor.
Twenty seconds across six streams requires about 248 GB at a separate destination.

Local copies are written to temporary files, checked for source changes and
size, then atomically published. Existing regular destination files are refused;
an old gather symlink to the exact same source can be replaced with a real copy.
Copy failure is reported and leaves the original untouched. A partially gathered
Python request now raises instead of reporting a complete result. Choosing the
live dump directory itself does not create a separate local archive.

Gathering can take much longer than recording. A time-limited transmitter test
can end once all requested raw files finish recording, while copying continues.
If a copy fails, recover the existing dump; do not trigger another capture merely
to retry copying. For long-term preservation, verify checksums, save observation
metadata and keep a second copy on another storage device.

## When misses pile up

`refused_daemon` rows (red on the web UI) mean T2's dump command arrived after
the daemon had read past the event (it reads 28 s behind the ring writer). T2
contributes under a second; the rest is hella's processing and the data-stamp
offset (`docs/architecture.md`). If misses become common the fix is upstream, a
longer read delay or shorter gulps in the backend config, not in this repo.

## Disk safety

The dump disks run close to full, so scarcity is enforced in the trigger path:
free-space floor on the receiving filesystem, daily caps, minimum spacing, one
dump per gulp. Every refusal lands in the `triggers` table with a reason. Fix
whatever is eating the disk before lifting a cap.
