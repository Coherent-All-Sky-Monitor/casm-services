# Observation overview

Overview uses selectable [scientific views](api-science.md) alongside the
observation status API. The API also serves a cached fixed-baseline solar
image for older clients.

`GET /api/observation` returns the site clock, observation freshness, array
layout, recorded deployment membership, solar context and injection recovery.
It reads small records and cached products. It never opens raw visibility files
or inspects the weights payload during a request.

## Observation status

`observation.state` describes the saved local process check, separately from
`observation.daemons` (Medusa control services). Medusa daemons can stay running
while observing is off. `observation.processes` exposes the underlying saved
visibility-writer, beamformer and HELLA counts, with their timestamps.

- `off`: all three counts are zero and the observation identity is `none`.
- `running`: a visibility writer has a valid observation identity. Search and
  data-flow health remain separate checks; process presence cannot prove either.
- `partial`: processes and identity do not describe a complete recording state.
- `unknown`: missing/invalid evidence, records older than 120 seconds, or
  timestamps spanning more than five seconds (different collector polls).

The state timestamp is the oldest required process/identity record. Fresh
Medusa replies cannot renew stale process evidence. The Overview displays
**Off** and **No active observation** when the saved checks establish a stop.
The readiness page and `/api/status` expose the same derived `obs_state`,
alongside the separate `obs_daemons_state`. Both APIs use existing saved scalars;
requests do not run `ps`, contact Medusa, or change the collector. Collection and
visible-page refresh each run about every 30 seconds, so transitions can take
about one minute to appear. The evidence covers local processes.

## Check an observation

1. Open **Overview** and read the four **Now** cards. The observation state,
   Search stream activity, injection recovery and cached visibility age each
   have their own evidence. Follow a **Needs attention** link to see the
   supporting check and its timestamp. **Readiness** shows disk use and saved
   data-flow checks. Expand **All measurements and recorded values** for the
   full table.
2. Open **Injections** from the recovery card to inspect outcomes and saved
   miss reasons. The live card flags fewer than 15 recovered trials in red
   and 15-19 in yellow. It reports 20 or more as **Recovery OK** when the
   ledger is fresh and complete. These bands apply to the rolling 24-hour count.
3. Open **Search (T1)** from the activity plot to carry its interval into the
   full set of candidate distributions. Inspect amplitude or phase on the
   Overview reference-baseline plot for the selected interval. Use
   **Visibilities** to compare other baselines and **SNAPs** for separate
   Streaming and PPS checks.

The history controls apply to the injection timeline and both diagnostic plots.
Selecting a historical interval pauses those panels while the **Now** cards
continue to refresh. **Live · rolling 24 h** restores the rolling history.
Open the timeline to select a trial and read its saved outcome.
[Readiness and investigations](api-review.md#save-evidence-and-request-an-investigation)

![Overview with the injection timeline, array context and diagnostic plots](screenshots/2026-09-25-latest/overview.png)

The three membership concepts remain separate: wiring (`functional`), intended
participation (`include_in_beamforming`) and nonzero int8 slots in each beam of
the recorded deployed product. The worker scans all stored frequencies and
polarizations, bounded to 400 MiB uncompressed weights, and caches the result by
product ID, resolved path, file size and modification time. Missing or changed
products return unknown membership. Global HDF5 `active_mask` is exposed as
metadata, not substituted for the payload-derived beam membership.

Latest registry evidence is resolved separately for each stream from a bounded
1 MiB log tail. All six must name the same product and match the collector
association before a deployed union is reported. This preserves dated registry
evidence; it does not constitute a new audit of running node memory. Coordinates
from the current layout and the weights product are separate because antenna
IDs and geometry can change between layout epochs.

The fixed-baseline solar image uses `casm_vis_analysis.solar_waterfall` and
24 hours of `vis_avg8` data. `AntennaMapping` resolves the baseline. It refuses missing baseline wiring, mixed frequency axes, more than
1024 integration samples or 393216 selected cells. It disables whole-shard
fallback reads. No raw data is read. The figure shows raw correlated amplitude,
with each channel divided by its mean over the displayed interval, and uses
the cache's existing 8-channel complex averages. It is not a solar flux or
beamformed-power measurement. Other sky sources and interference contribute.
The plot uses stored integration timestamps and nominal integration widths;
absolute integration start/centre/end semantics are not independently verified.

The existing `render_figures` worker includes an `observation` target and writes
atomic manifests/images. Acquisition times and render times are distinct;
failed refreshes retain the last image with failure/staleness information.
`GET /api/observation/solar.png` serves only that cached file with HTTP caching.

For an isolated preview, set `CASM_MONITOR_OBSERVATION_ROOT` to a separate
directory and `CASM_MONITOR_READ_ONLY=1`. The web app opens SQLite read-only and
rejects write HTTP methods. Run it on a separate port; do not start collectors
or workers. A bounded manual render may call `render_observation` with a
read-only production `Store` and preview output settings. No service restart,
data acquisition, calibration build or deployment follows from viewing it.

Adding `CASM_MONITOR_WORKSPACE=1` explicitly enables the allowlisted local
render, review and confirmed-build routes, with same-origin protections.
The retained investigation queue also mirrors newly seen misses locally on
refresh. These exceptions do not enable operational writes; see `api-review.md`
and `api-commissioning.md`.

The workspace also refreshes its small antenna-membership cache on startup and
checks for a new, consistent deployment every 30 seconds. This background thread
opens the production Store read-only and reads the saved HDF5 only after its
product/file identity changes (400 MiB inspection limit). Unchanged products
cause no payload read or cache write. It contacts no hardware and queues no jobs.
GET handlers still read only small metadata; an in-progress inspection is pending.

Mean LST uses installed offline Earth-orientation tables with downloads disabled.
It is a display clock, not a precision calibration astrometry contract.

## Injection records and saved evidence

The separate **Injections** page uses
`GET /api/observation/injections/diagnostics?hours=24`. All plots use a rolling
24-hour interval by default. Tabs also select 48 hours, a week or 30 days.
Plots have local/UTC labels, live hover and inline box zoom.
It includes an expected/recovered HELLA width comparison, a 10,000-row cap
and one-minute browser refresh. The older calendar API remains supported. See
[Injection diagnostics](injection-diagnostics.md) for units, denominators,
missing-data rules and API parameters. The older Overview contract below is
unchanged.

The overview queries the existing T2 database with SQLite URI `mode=ro` and
`query_only=ON`; it never uses the schema-migrating T2 connection helper.
Counts cover rolling 24 hours and trends cover seven UTC calendar days, capped at
5000 rows with an explicit partial status beyond the cap. The response includes
30 recent trials, all retained canonical misses and the latest completed trial. Completed fired trials form
the recovery denominator; firing failures, pending/legacy and unknown outcomes
remain separate. No ledger means unavailable, not a measured zero.

`GET /api/observation/injections/artifact/{file_id}/{kind}` serves existing
PNG, JSON or filterbank files from fixed event paths under `<events_dir>`.
It rejects malformed IDs, arbitrary kinds and symlink escapes. A replay is a
synthetic pulse re-added to recorded background; matching search evidence
establishes live recovery. A missing replay does not invalidate recovery.
No endpoint renders a replay, requests a dump, labels an event or sends Slack.
The operator workspace adds an explicitly requested investigation queue and
immutable scientific plot snapshots; see `api-review.md` for its separate
preview-local write boundary.
