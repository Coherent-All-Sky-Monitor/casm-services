# casm_t2 architecture

## Data path

Eight hella jobs, one per 64-beam stream, jobs 0-3 on the first backend node
and 4-7 on the second, connect per gulp and send their candidate list. t2d
coalesces the batches, deduplicates and clusters, classifies, fires whatever
dumps survive the policy, and writes the decision chain to SQLite.

## Coalescing

A gulp is only a gulp once all eight jobs have reported. They finish seconds
apart, so the coalescer holds a (utc_start, gulp) key open until every expected
job has arrived and `coalesce_s` of quiet has passed. The wait is recorded in
`gulp_stats.coalesce_wait_ms` next to `n_jobs`.

If `coalesce_max_s` elapses first with jobs still missing, the gulp is dropped
whole: not clustered, not triggered, recorded with `skipped: 1` and the counts
that did arrive. Every per-gulp veto reasons about the whole sky, and the
fragment holding the bright beam need not hold the evidence against it. The row
still goes in so the gap stays visible in the duty cycle, and the heartbeat
counts skipped gulps; a rising count means a hella job is dying. Completeness is
read when the wait ends, not from which deadline fired, so a gulp whose batches
trickle in is complete rather than skipped.

A batch arriving after its key has flushed is still processed, as its own
fragment, and logged: a job that late means the vetoes did not see the whole sky.

`coalesce_max_s` ships at 8.0 s, one gulp length. The budget is not elastic.
Data time stamps (`UTC_START` + samples; voltages, beams and candidates alike)
follow the core SNAP packet counters, which have no external reference: on
2026-10-30 they ran about 32 s behind UTC and fall a further 0.45 s/day
(casm-wiki `conventions-data.md`). The Fourier Space TCS gives the antenna
(voltage) and beam areas one `UTC_START` aligned to the 32.768 us antenna grid,
so voltage, beam and candidate stamps share one frame and a window built from a
candidate stamp needs no clock correction. Both nodes follow the reference clock by NTP
since 2026-10-30. Host-clock
lags against stamps therefore include that offset. T2 receives a gulp a median
61 s after the gulp ends (about 48 s offset, about 14 s hella) and sends dumps
54-72 s after the event. Each casm_cand_dump reads its input ring up to 28 s
behind the ring writer (`-d`, a read delay, not a depth); both rings hold
34.4 s, and only data the daemon has not read can be dumped. The reachable
window and T2's lag move together with the drift. A dump command arriving after
the daemon has read past the event is refused (`Bad command`) and recorded as a
miss. T2's own latency is well under a second, against a budget it does not
control.

## Wire format

One preamble line, then one candidate per line:

    <gulp> <utc_start> <x> <tsamp_us>
    snr samp time_days width dm_idx dm beam

`beam` is global (0-511); a legacy 8-column variant still parses (wire.py).
Event times come from `utc_start` plus `samp` x tsamp, tsamp = 1.048576 ms, never
1.0 ms. The `time_days` column is not used (timing.py).

## Storm defences

DBSCAN cost is superlinear in candidate count and the coalescer feeds it all
eight jobs at once. A storm gulp of 80,000 trials takes 83-137 s of clustering
against an 8.7 s real-time budget, stalling ingest and back-pressuring the DAQ.
Two knobs shed load before clustering, both counted per gulp:

`veto_widths` drops whole boxcar-width indices at parse time, ahead of the fast
path and the trigger-card context. Index 6 (67 ms) is 97-98.6% of stored rows on
a quiet day, red-noise junk at DM >= 200. An empty list disables it. It discards
real data, so it defaults off in code and is turned on in the shipped config.

`max_cands_per_gulp` bounds what reaches DBSCAN, in two stages. Stage 1
gives each global beam a quota of its top `ceil(cap/64)` by S/N, which
handles RFI concentrated in a few beams and keeps the shed fair across the
sky. Stage 2 runs only if that still leaves more than the cap: keep the
global top `cap` by S/N, then add back every populated beam's top 4.

Stage 2 is not optional. Stage 1's allowance is quota x populated beams,
313 x 512 at the shipped cap, so a storm spread evenly over every beam passes
straight through it. The per-beam floor in stage 2 keeps the global truncation
safe: a plain global top-N would let a bright storm elsewhere evict a
single-beam FRB. Worst case kept is `cap + 4 x 512` ~ 22k.

## Clustering

DBSCAN, Euclidean metric, over scaled (samp, dm_idx, log2(width), x, y) where
(x, y) is the beam's position in degrees on a tangent plane about the zenith, x
East-West and y North-South, scaled by `beam_fwhm_x_deg` and `beam_fwhm_y_deg`.
An offset of exactly one scale on a single axis is a distance of exactly 1, so
eps 1.0 keeps its meaning; offsets on several axes add in quadrature.

Each cluster keeps its peak trial and the membership envelope: time, DM and beam
ranges, member count, distinct-beam count, and `sky_extent_deg`, the largest
pairwise great-circle separation of its member beams. Noise points survive as
singleton clusters, a lone bright pulse in one beam being what an FRB looks like.

Clustering is on sky position, not beam index: the deployed 512-beam grid is not
sky-ordered, consecutive indices being a median 16 deg apart against 3.1 deg for
true sky neighbours, and only 11% of a beam's six sky-nearest neighbours lie
within +-4 index. On the index, point sources spanning two adjacent sky beams
split, `n_beams` understated every footprint, and `rfi_wide` (n_beams > 32) could
not fire on broadband RFI lit across the whole sky. The metric is Euclidean
rather than cityblock because the sky pair is two coordinates of one physical
quantity: under L1 a cross-beam link costs `|dx| + |dy|`, up to sqrt(2) times the
real separation and dependent on how the pair lies against the projection axes.

The link scale on each axis is the beam's own FWHM, so two trials are linked
within one beam width of each other. The beam is an alt/az-aligned ellipse from
`bf_weights_generator.compute_beam_fwhm`, about 18 deg E-W by 4 deg N-S,
pointing independent. Being far wider E-W, one source lights a row of beams
rather than a circle, and an isotropic link would either split that row or merge
unrelated sky.

The pointing table and the ellipse come from the weights live at the gulp's own
time (`weights_registry.pointings_for`), fetched once per gulp and cached by
weights id. When the registry cannot name a single product for the time (no
event, a partial deploy, an unregistered payload), clustering falls back to the
beam-index axis and `beam_scale`, warns once, and leaves `sky_extent_deg` at 0 so
nothing is tagged on an unmeasured number.

Sky extent, not beam count, is the primary RFI discriminator: a real source
spans about one E-W beam width plus a beam spacing, so anything wider than
`filters.max_sky_extent_deg` is not one source.

## Decision chain

Per cluster, in order (apps/t2d.py):

injection match: within the matching windows of a ledger row. Tagged and
stored, never dumped, the dump ring tapping the data upstream of the injection
merge so a dump cannot contain the injected pulse.

beam veto, then wide-beam RFI: configured noisy beams, then anything spanning
more than `max_nbeam` distinct beams or more than `max_sky_extent_deg` on the
sky. Both tag `rfi_wide`. The sky test catches a burst in a dozen beams
scattered across the sky, which the count alone cannot.

tier: S/N bands A >= 30, B >= 14, C >= 12. Tiers are tested A, B, C in order,
so the storage floor is the lower of B and C, here C: nothing below 12 is
stored. A trigger needs tier A or B and peak DM above the floor (20 pc/cc).
Tier C is stored and never triggers.

extent rule (rfi_extent.py, on with `filters.record_rfi_extent`): a verdict per
stored cluster that no decision reads. A pulse is seen only in DM trials near its
own DM. The rule calls a cluster RFI when, in the peak's beam, at least 3 DM
trials hold a candidate further from the peak DM than a pulse of that S/N and
width can reach (narrowband RFI, which has no DM), or when a candidate below
DM 10 at least as bright as the peak lies within one sweep of it (a DM 0 burst). It
sees the cluster's gulp and the one before, as a live veto would, so it can miss a
burst whose DM 0 end falls in the next gulp. It assumes that a pulse fills at least
15 MHz at 430 MHz (19 MHz at 465 MHz): a bright pulse in a narrower band can be
called RFI. The check runs in a thread after the gulp's dumps are requested. The verdict is a row in
`rfi_extent` and not a tag, because a DM window refuses a cluster with a tag it does
not list.

budgets: per dump kind, a minimum spacing plus a hard daily cap, one dump per
gulp, a storm lockout, and a free-disk floor checked on the node that would
receive the data. Every refusal is recorded with its reason.

Survivors get a name, `YYMMDD` plus 6 random lowercase letters (legacy 10-char
names persist in the DB and in artifact paths), an intensity dump on the owning
node, and a trigger card in the T3 spool. Automatic voltage dumps are wired
(tier A only) but disabled, and `dumps_enabled: false` suppresses intensity
dumps as well.

The trigger card is JSON, written `context.delay_s` after a successful dump.
Besides the event (name, UTC, peak beam/S/N/DM/width/sample, cluster envelope,
sky position, the live pointing table and the dump window) and the casm_t2
commit that wrote it (`t2d_commit`), it carries two views of the T1
neighbourhood: `context`, raw candidates within `context.window_s` of the
event, kept for older readers; and `gulp`, every trial t2d clustered in the
event's gulp with its cluster id, every cluster with its outcome, the rules
applied and recent candidate counts, which T3 draws as its bottom row. The
`gulp` block is built from the same clustering and decisions the DB records and
changes no decision; its layout, units and size caps are in
`docs/CARD_SCHEMA.md` (casm_t2/gulp_card.py). A gulp with an `injection`
cluster gets the same block, built around the injection cluster and written to
`injection.gulp_dir` after the gulp's decisions, in a thread and fail-soft, for
t3-replay-injection's bottom row (CARD_SCHEMA.md, "Injection gulp blocks").

`trigger.fast_path` picks between two trigger styles. Strict cluster-first
(`false`) waits for DBSCAN and the full chain before any dump; ring-window
misses are then recorded as refusals, which is the data that sizes the ring
buffer. The hybrid fast path (`true`) fires on bright single candidates at once
and reconciles with the cluster afterwards, for when the latency budget is
tighter than the ring.

## Voltage dumps

A separate path with its own daemons. Raw voltages are tapped on the antenna
side, before beamforming: six antenna streams, three per node, each with a
casm_cand_dump daemon on port `voltage_control_base_port` + stream (a site value; 0-2 on
the primary node, 3-5 on the secondary node). Every antenna sees the whole sky, so a voltage dump goes to all six endpoints. The
streams split the band top-down in 15.625 MHz slices: stream 0 is
468.75-484.375 MHz, stream 5 is 390.625-406.25, and the 440-465 MHz live band
sits in streams 1 and 2, both on the primary node.

Two automatic paths. Known-source DM windows (`trigger.voltage.dm_windows`,
policy.py `VoltageWindow`) request voltages for any cluster, at any tier, whose
peak DM, S/N, boxcar width (an S/N-dependent cap) and peak-beam pointing match
a source, such as the Crab: DM 55.5-58, beam within 20 deg, source above 15 deg. They are evaluated
before the storage floor, so a matching cluster below tier C is stored with its
trigger. Their requests are dispatched before the intensity dump, one per
window per gulp, under the window's own spacing and daily budget and the disk
floor on both nodes. A hit also triggers the intensity path as a known source
(reason `dm_window:<name>`, no tier, no blind storm lockout, first in its gulp),
so the event gets both dumps and a card. A window with `voltage: false` keeps the
match, its storage and the intensity route and sends no voltage request; the
startup log lists each window's voltage and intensity state. After the daemons reply, each node runs
`voltage_archive.py` (stdlib only, sent over ssh to the secondary node) to move its complete
files into `<archive_root>/<event>/voltages/stream_N/`; nothing crosses nodes. The window is [stamp - pre_s, stamp + DM sweep + width +
post_s] in stamp time, the voltage daemons' frame. The tier path
(`trigger.voltage.enabled`, tier A) ships disabled and skips an event a window
already dumped.

Reach, by the NTP-synchronized primary clock (2026-10-30): voltage windows dump while
their stamps are up to about 61 s old (the daemon reads 28 s behind the ring
writer); younger windows wait for their data. T2 sees a gulp about 47 s after
its last stamp, so a window request has 4-13 s to spare. Both figures carry the
same stamp offset, so SNAP drift does not change the margin. `casm-voltage-dump` drives
them by hand, needs nothing from T2, and runs with t2d stopped. At 2.0625 GB/s
per stream the binding constraint is disk rather than the ring, so that CLI
does the window and disk arithmetic before sending; see `docs/operations.md`.

## Database

One SQLite file, WAL mode (db.py):

| table | holds |
|---|---|
| clusters | every stored event: name, tier, tags, peak, envelope, sky |
| triggers | the dump audit: action, detail, bytes, cleanup state |
| injections | the ledger, with per-gate recovery columns |
| gulp_stats | per-gulp funnel counters |
| rfi_extent | the extent rule's verdict per stored cluster; no row: not checked |
| labels, frbs | human classifications and the promoted catalog |

Trigger actions are `triggered`, `refused` (policy), `refused_daemon` (the dump
daemon said no, usually the ring window), `failed`, `shadow`, and
`suppressed_commissioning` (`dumps_enabled: false`).

`gulp_stats.n_cands` is the raw count in; `n_vetoed` and `n_shed` are what the
width veto and the storm cap dropped before clustering, so DBSCAN saw
`n_cands - n_vetoed - n_shed`. `gulp_stats.skipped` is 1 for a gulp dropped
because `coalesce_max_s` expired with jobs missing; such a row carries the
counts that arrived with `n_clusters` 0.

`clusters.sky_extent_deg` is the largest pairwise separation of a cluster's
member beams in degrees: 0 for a single-beam cluster, NULL for legacy rows.
Trigger cards carry the same number alongside `n_beams`.

Timestamps are ISO-8601 UTC with a `T` separator. sqlite's `datetime('now')`
renders with a space, which string-compares wrongly against them, so build
cutoffs in Python, never in SQL.

## Injections

The injection daemon synthesises a pulse with parameters drawn from configured
ranges, converts it to DADA, and writes it into a beamformer injection FIFO. The
ledger row goes in before the FIFO write, so a crash cannot leave an unaccounted
pulse in the data. Reconciliation a few minutes later fills the gate columns
(seen at T1, clustered at T2, trigger-eligible), and the first failed gate is
the failure reason.

Alongside the gates the ledger records what the amplitude solver was
working from and what the matched cluster looked like:

| column | meaning |
| --- | --- |
| inject_snr | injected (true, analytic) S/N the amplitude was solved for |
| target_snr | the reported S/N that injected value is predicted to give |
| sigma_n | live per-channel std of the beam the solver read from Redis |
| nchan_usable | channels the solver assumed were unmasked |
| rec_width | ibox of the matched cluster: log2 of the boxcar in samples |
| rec_beam | peak beam of the matched cluster |
| rec_samp | peak sample of the matched cluster |
| rec_lead_s | cluster event time minus inject_utc, seconds |
| rec_offset_arcsec | sky separation of the injected and recovered beams; shown only when they differ |
| n_t1_trials | newly arriving raw T1 matches; NULL means unavailable or not counted |
| match_evidence_json | per-shot arrival window, match tolerances, file offsets, liveness gaps and first-match delay; no raw stream rows |
| sub_incoh | incoherent-beam subtraction on (1) / off (0) at fire time, from the beamformer log; NULL unknown |
| dump_dir, dump_utc_start, dump_utc_stop | the intensity dump taken for the replay |
| replay_png, replay_posted | the rendered replay plot, and whether it reached Slack (the raw replay figure is posted after it, fail-soft, and not recorded) |
| slack_ts | ts of the Slack message for this shot, when posting is on |
| outcome | closed enum, below |

`rec_lead_s` compares the candidate's data time with submission wall time.
It is not a reporting delay or an identified injection gulp. Live recovery
uses newly arriving reports, not a predicted data-time interval.

`fail_reason` stays free text naming the first failed gate.  `outcome`
(`casm_t2.inject_outcome`) is the closed set that anything counting over
injections uses, so a new failure string cannot invent a category:

| outcome | when |
| --- | --- |
| recovered | a matching cluster, at ANY S/N |
| missed_t2 | no cluster, but matching raw T1 trials |
| missed_t1 | no cluster or matching trial by the deadline, with usable output coverage |
| fire_failed | the shot never reached the stream (file or FIFO failure) |
| unconfirmed | missing, incomplete or stalled output prevents a negative conclusion |

An outcome records only whether the search saw the pulse. The trigger gates are
not part of it: whether a recovered injection would also have earned a dump is
policy (tiers, DM floor, beam vetoes, occupancy) and policy changes, so a shot
recorded as a miss because the tier floor moved would make the record
unreadable over time. `gate_trigger` still holds the counterfactual.

Injection matching requires the **exact injected global beam ID**. The payload
is added to one beam after beamforming. A signal in a sky neighbour, an adjacent
beam index, or the same local beam number in another stream does not establish
recovery. `reconcile()` requires the cluster's peak beam to match and restricts
the raw T1 scan to that beam. T2 uses this same beam rule for slow and fast
injection tags, including the forced ledger refresh before a blind trigger.
No pointing table is needed and there is no neighbouring-beam fallback.
The ledger holds host time, and data stamps fall behind it while the SNAP sample
clock runs slow. T2 therefore accepts a stamp from 600 s before to 60 s after the
ledger time, with a DM within 10% or 5 pc/cm3, whichever is larger.
Real-event sky clustering is unchanged.

The exact-beam correction went live on October 21 at 19:05 UTC. The subsequent
arrival-window implementation went live at 19:40:31 UTC (12:40:31 PDT), after
an approved injector-only restart.
It does not change T2 tagging, real-event filtering, the injection parameter
distribution, or historical rows.

Live recovery checkpoints the candidate file offset and cluster primary key
before the FIFO write. It polls new output every 5 s while dump/plot work runs.
A matching cluster completes recovery early. A raw T1 match sets `gate_t1=1`
early, then waits for T2. Otherwise it waits until `reconcile_wait_s`, default
180 s from submission, before deciding the outcome. This deadline includes
dump/plot time. The cadence sleep subtracts actual elapsed time, not the deadline.

Both raw trials and cluster peaks must meet these configurable rules:

- Exact global beam ID.
- Peak DM within `max(0.02 * injected DM, 5)` pc cm^-3.
- Kernel FWHM between `max(one sample, injected FWHM / 8)` and
  `max(4 * injected FWHM, 16 ms)`.

These are operational associations. They do not prove pulse identity or the
cause of a miss. The injection gulp is unknown. Width tolerance is broad to
allow discrete kernels and narrowed recovered peaks. The last-week audit
included a recorded kernel/injected-width ratio of 0.168 and maximum absolute
DM difference of 2.097. See the dated timing audit in casm-wiki for selection
limits. An unrelated new report can still match these rules.

A `missed_t2` is worth a second look: T2 clusters every surviving trial, DBSCAN
noise points becoming singleton clusters, and stores everything at S/N >= 12, so
trials arriving with nothing clustered means the gulp or the trials were dropped
before clustering ran. `t2_miss_reason()` asks `gulp_stats`, one row per
coalesced gulp, and names the cause: skipped incomplete, dropped by the storm
cap, partly shed, or width-vetoed. If none fits, the reason says "intact but no
cluster (unexpected, investigate)" and logs a WARNING.

The gulp index is exactly `samp // 8192`.

Telling `missed_t1` from `missed_t2` needs the raw trials, which T2 never
stores. The arrival watcher therefore reads hella's own candidate file for the
observation and stream,
`<hella_cands_dir>/cands_<UTC_START>.dat.<stream>`
(`snr samp time_days width dm_idx dm beam`, samp absolute from UTC_START at
1.048576 ms). `obs_utc_start_at()` finds UTC_START from the most recent
cluster at or before the injection. It saves the starting offset and reads
only appended lines. Each poll reads at most 4 MiB per file; each shot reads
at most 64 MiB per file. New clusters use a primary-key cursor and at most
5,000 rows per poll. Each file handle closes in the same poll.

A match needs the injected beam, the DM and a kernel width within limits. From
1.5 times the estimated S/N on (`any_width_snr_factor`) the width does not
count: a narrow bright peak in the pulse can win in a much narrower kernel.
Just after a restart the most recent cluster still names the observation
before. A cluster of a newer observation therefore matches too, and without a
match the outcome is `unconfirmed`, because only the older file was read.

Injections only go to streams 0-3, which are local to the primary node, so the file is always
readable in principle. Missing, replaced, truncated, malformed or unread
output makes a negative result `unconfirmed`. New trials or a same-stream
completed-search log line establish progress, including gulps with zero
candidates. Any observed progress gap above `reconcile_health_s` (45 s)
makes the negative result unconfirmed. Log timestamps are not used to guess
the injection gulp. Positive matches can still succeed with missing logs.
Unconfirmed shots are excluded from recovery rates and miss streaks. Their
Slack card is neutral and their dump is retained under `keep_dump_on_miss`.

The old `reconcile()` call without a watcher retains its historical data-time
scan for explicit offline use. The live scheduler always supplies a watcher.
No historical rows are automatically reclassified.

`reconcile()` writes a full sentence into `fail_reason` and the Slack line
prints it verbatim:

    lost at T2: gulp 432 width-vetoed
    lost at T1: no matching report within 180 s after submission in beam 200 at DM 500.0 (+-10); width 1.47-47.10 ms
    unconfirmed: T1 output stalled or unavailable for 60 s; no matching T2 cluster

### Per-injection miss evidence

After reconciliation, `inject_evidence.enrich` saves one category and bounded
evidence in the existing injection row. Four nullable fields hold the result:
`miss_reason_code`, `miss_evidence_json`, `miss_reason_version`, `miss_checked_utc`.
There is no new database or per-gulp table. An evidence record is at most 8 KiB.
Outcomes, gates and original `fail_reason` stay unchanged. Evidence failures
are logged and do not prevent the normal outcome or replay workflow.

T2 categories use the saved reconciliation reason. On a T1 miss, the helper
reads at most 16 MiB from `injection.hella_log` (default
`<log_dir>/bf_proc_hella.log`). Handles close on success and failure.
It saves a count and at most three same-stream cap warnings from the 90 seconds
after the FIFO write. Local OVRO timestamps are converted to UTC; ambiguous
daylight-saving timestamps are excluded. Coverage describes the retained tail,
not a guarantee that every log line exists. These timestamps do not identify
the injection's data-clock gulp, so a warning is a possible contributor only.

The one-gulp reference checks whether the lowest-channel pulse centre exceeds
the current 8192-sample payload. It does not read or certify an older payload,
include Gaussian tails/masks, or prove why a shot was missed. High-DM recovered
shots can also exceed the window. A combined category counts cap plus overflow
once. Missing candidate files and unclassified misses remain explicit.

The monitor reads saved categories only. It validates their version and source
fields; stale or absent results appear as Not yet classified. Repeated runs
reuse valid saved evidence, so log rotation does not erase it.

### Shot parameters

Every drawn parameter is one entry in `injection.sample`:

```yaml
sample:
  dm:         {dist: uniform,    lo: 100.0, hi: 900.0}
  fwhm_ms:    {dist: loguniform, lo: 2.5,   hi: 30.0}
  inject_snr: {dist: powerlaw,   lo: 12.0,  hi: 100.0, alpha: 1.5}
```

The October 21 draw-floor change raises injected S/N from 8 to 12. The
upper draw bound, exponent, amplitude floor and width-dependent S/N caps are
unchanged. A draw of 12 predicts reported S/N 9.24 at FWHM 30 ms under the
current ratio table. It does not guarantee recovery above the search threshold
of 10, or prevent a candidate-cap loss. Historical records remain unchanged.

`dist` is `uniform`, `loguniform`, `choice` (with `values` and optional
`weights`), `fixed` (with `value`) or `powerlaw` (with `lo`, `hi` and
`alpha`, default 1.5: N(> x) proportional to x**-alpha between the bounds,
the Euclidean source count, so most shots sit above `lo` and a few are
bright). `casm_t2.inject_calib.draw` validates the
spec and raises on anything malformed, so a bad spec stops the daemon rather
than injecting at the wrong brightness. The legacy `dm_range` / `fwhm_ms_range`
/ `inject_snr_range` keys still work, with a warning. The manual flags `--dm`,
`--fwhm-ms` and `--inject-snr` override any of it.

A calibration run is the same block expressed as a grid:

```yaml
sample:
  fwhm_ms:    {dist: choice, values: [3.0, 8.0, 20.0]}
  inject_snr: {dist: fixed,  value: 15.0}
  dm:         {dist: fixed,  value: 300.0}
```

Two clamps are applied after the draw, both logged: FWHM at
`MIN_RENDERABLE_FWHM_MS` (2.469 ms, the generator's own floor) and DM to hella's
searched grid [0, 1000].

`injection.summary_dm_bins` gives the edges of the daily summary's per-DM tally
and of the recovery figure's colour/marker bins. It defaults to
`[100, 300, 500, 700, 900]`, matching the sampled DM range, with an under- and
an over-flow bin so a DM outside the range still lands somewhere.

### Width

Widths are FWHM everywhere a human reads them. The ledger column is still
`sigma_ms` (Gaussian sigma, FWHM/2.355) so old rows and queries keep working,
and the generator takes a sigma.

FWHM is sampled log-uniformly because the search trials are spaced in powers of
two: a uniform draw puts two thirds of the shots on the two widest trials.

Recovered widths are not `2**ibox` samples. hella smooths with a Gaussian-like
kernel (`smooth.cpp`) whose FWHM is about 0.67 of the trial label, 11.5 ms at
ibox 4 rather than 16.8 ms, so `casm_t2.hella_kernel.kernel_fwhm_ms` computes it
from the same polynomial:

| ibox | trial | kernel FWHM | equivalent boxcar |
| --- | --- | --- | --- |
| 0 | 1 samp | 1.0 ms | 1.1 ms |
| 1 | 2 samp | 1.0 ms | 1.8 ms |
| 2 | 4 samp | 3.1 ms | 3.9 ms |
| 3 | 8 samp | 5.2 ms | 7.9 ms |
| 4 | 16 samp | 11.5 ms | 15.7 ms |
| 5 | 32 samp | 22.0 ms | 31.4 ms |
| 6 | 64 samp | 45.1 ms | 62.7 ms |

ibox 6 is dropped by t2d's width veto, so 30 ms is the sampling ceiling, still
nearest ibox 5.

### Amplitude

The sampled quantity is the injected S/N, the true analytic matched-filter S/N
of the pulse being written, independent of how hella reports it. The amplitude
solver takes it directly, with no calibration table in the loop:

    amp = inject_snr * sigma_n / (sqrt(nchan_usable) * sqrt(sigma_t * sqrt(pi)))

Injected S/N is sampled log-uniformly. The formula is the analytical Gaussian
matched filter, agreeing with the offline injector's numerical matched filter
(`casm_offline_frb_injector.SNRCalibrator`) to 1-3% above FWHM 4.7 ms and
running about 10% high at 2.5 ms.

The table is needed only to predict what hella will report:

    predicted_reported = inject_snr * rec_per_true(FWHM)

`rec_per_true` is hella's reported S/N divided by the analytical value, a
function of width rather than a constant: hella's matched trial is the smoothing
kernel above, over unit-variance rows, so the ratio falls as the pulse widens
(2.24 at FWHM 4.7 ms, 2.08 at 11.8, 1.22 at 23.5, with T1 subtraction off).
`rec_per_true_table` holds those pairs and the daemon interpolates linearly in
log FWHM, holding the end values flat.

### The live std, and what makes it stale

The amplitude is solved from the beam's per-channel std read live from Redis
(`bf_proc_stat`). A beamformer restart makes that value untrustworthy: Redis
keeps whatever was last published and it can sit unchanged for minutes. A shot
fired on a stale std comes out a factor low.

Redis carries no timestamp for these keys (`ts_hi`/`ts_lo` are PNG timeseries
plots, not times) and the `age_s` from `query_live_noise_std` is the local disk
cache age, always 0.0 on the `force_refresh` path. Freshness is decided from the
beamformer log instead: no `START casm_bfcorr` within `max_std_age_s` and the
value is trusted at once, one Redis read; after a recent restart the daemon
polls every `std_poll_s` until the value changes, which is proof the publisher is
back, giving up after `std_wait_s` and recording the shot as `fire_failed` with
`live std stale (age N s)`.

The same log gives `sub_incoh`, the incoherent-beam subtraction state at fire
time, from the flag on the most recent start. The log interleaves the antenna
nodes, so most recent means the largest timestamp, not the last line. The
reported/true S/N ratio differs between the two states, so a Slack summary over
a day that mixes them splits its ratio line by state.

### The saturation cap

Only the *reported* S/N saturates hella, so the prediction is what gets
capped. When `predicted_reported` exceeds `reported_snr_cap(FWHM)`, the
injected S/N is scaled down to land exactly on the cap and the clamp is
logged.

Above the ceiling the injected pulse fills hella's 10000-peak per-gulp
candidate buffer and the gulp stops being searched across the whole beam set:
reported 78 left 31/64 beams searched and reported 132 left 43/64, while
reported 43 at FWHM 4.7 ms and 35.5 at 11.8 ms left the gulp intact. A
candidate's footprint grows with width, so a wide pulse saturates at a lower
reported S/N:

| FWHM | cap |
| --- | --- |
| below 6 ms | 50 |
| 6 to 15 ms | 40 |
| above 15 ms | 40 * sqrt(12 / FWHM), so 25 at 30 ms |

The wide branch is extrapolated from two points rather than measured, and errs
low. A config carrying only the flat `target_rec_snr_max` is honoured as a
width-independent cap.

The sampled injected S/N range is chosen so the cap does not bite inside it: at
18, the top of the range, the predicted reported S/N stays under the cap at
every width from 2.5 to 30 ms. The tightest point is FWHM 6.0 ms, where the cap
steps from 50 to 40 and the prediction is 39.6, about 1% of headroom. The clamp
is a safety net for manual shots and for a change to either number. A test
sweeps the width range and fails if that stops being true.
