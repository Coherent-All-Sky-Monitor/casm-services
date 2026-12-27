# Commissioning and source history workspace

These routes belong to the isolated observation preview. They do not use the
production calibration queue. Set `CASM_MONITOR_OBSERVATION_ROOT` to a directory
outside the production monitor store. Mount `web.commissioning.build_router(settings)`
and `web.source_history.build_router()` in the application.

## Reviewed Sun build

`GET /api/commissioning?date=YYYY-MM-DD` returns the existing Sun recipe defaults,
the wiring list, local build records and authority limits. Dates are UTC.
The existing defaults carry ledger-derived calibration/product information;
they are a starting point for review, not a new verification of live payloads.
The proposed static window must be checked for sky and hardware changes.
`recorded_diagnostics` links existing reports, notebooks and figures adjacent
to the ledger products, through `/api/commissioning-recorded/artifacts/{id}`.
These are historical evidence, not freshly rendered diagnostics. A factorial
weights file can use several calibrations; its ledger calibration is one
reference, not proof that every beam uses that calibration.

`POST /api/commissioning/stage` takes `source`, `tag`, `source_window`,
`static_window`, `antennas`, `ref_ant` and `reviewed: true`. Windows use the existing
calibration API's UTC syntax. Each source/static window is limited to one hour.
The existing calibration admission validator checks Sun-only operation, time
bounds, reference antenna, recipe invariants and approved IB-generator identity.
This last check is inherited admission policy; this endpoint does not run that
generator.

Staging writes a UUID-scoped private layout snapshot, recipe JSON and state JSON.
Only functional antennas can be selected. The snapshot's inclusion flags match
the reviewed selection, avoiding the driver's silent intersection with old
inclusion flags. It never edits `antenna_layouts/current` or CASMAN. The response
contains `id`, `state: staged`, `recipe`, `command`, hashes, resource `budget`,
warnings and an initially empty `artifacts` list. A staged request is not a build.

`POST /api/commissioning/{id}/start`, body `{"confirm_id":"<id>"}`, is the explicit
human build action. It rechecks recipe/layout hashes, current wiring and free
space, acquires a process lease, then starts only:

```text
python -m bf_weights_generator.make_cal_and_weights --config /path/to/recipe.json
```

The existing canonical driver supplies all calibration, exact-grid, validation,
plot and notebook implementation. No new solver, reader or calibration plotting
algorithm is added. The web wrapper enforces a 30-minute wall/CPU budget,
24 GiB per-process address-space limit and 2 GiB per-file limit, and requires 10 GiB free
before launch. CPU and address-space limits apply to individual processes, not
an aggregate cgroup; the wall deadline covers the process group. These are
limits, not runtime/memory predictions. One process
lease prevents concurrent builds across web processes. Logs, caches and products
stay in the isolated build directory. No expensive build was run to test this API.

The canonical driver generates a new exact 512-beam grid. This does not preserve
custom B0329 factorial cells from the recorded deployed product. It writes CB
weights and diagnostics; the required paired IB generation/inspection remains a
separate step. Deployment and restart-default replacement are disabled, with no
deploy-script or registry invocation. A successful process enters `review_required`,
not `approved` or `deployed`. Review notebook `SKIPPED` sections explicitly.

`GET /api/commissioning/{id}` returns state and allowlisted PNG/report/notebook
artifacts; `GET /api/commissioning/{id}/log` returns at most the final 128 kB.
`GET /api/commissioning/{id}/artifacts/{artifact_id}` serves only discovered files
inside that build. If the web process exits during a build, a running record may
remain unresolved: inspect its log and process state before taking any action.
The API labels a record whose web supervisor no longer exists `interrupted`,
with completion unknown; a surviving builder still holds its exclusion lease.
There is no automatic retry, restart or deployment.

The canonical source-tracking beam diagnostic is not the separately requested
stationary Cyg A transit experiment. Rank-1 and phase drift alone do not establish
beam sensitivity or authorize deployment. The historical stationary experiment
and its exact-response comparison remain separate scientific workflows.

## Pulsar history: B0329, B1133 and the Crab pulsar

The page shows folded pulsars and sources seen in the visibilities. It opens
with the B0329+54 detection dates, newest first, with one large saved figure per
date. **B1133+16** and **Crab pulsar** show the same view. Dates are UTC, so one
night at OVRO is one date. A card gives the date, its best status, and the S/N,
time, beam and number of antennas of the fold in the figure. Long outcome,
configuration and directory text is inside **Working notes and all plots**.
Click a plot to enlarge and zoom it. **All observations** includes
non-detections, disputed attempts and withdrawals. Rows of one date share a card
and keep their notes. A date with no image stays visible.

`GET /api/sources?q=B0329` (or `B1133`, `Crab`, and names such as `B0531+21`)
returns `sources[0]` with:

| Field | Content |
|---|---|
| `key`, `name` | Selector key and display name |
| `attempts` | Folds: the rows of the pulsar's table in `casm-wiki/detections.md`, newest first |
| `unreadable_rows` | Dates of ledger rows that do not have four columns |

`array_since` beside `sources` is the UTC date of `snap.rewired`, the first date
of the array as it is now, or null. The page shows a detection from that date on
as a large figure. Earlier detections are lines of a table with a button for the
figure (`splitDays` in `frontend/src/lib/sourceHistory.ts`). A date without a
detection is a line without one: its fold shows only noise.

The page names the unreadable rows, so a typing error in the ledger cannot hide
a result. Each pulsar has its own section in `detections.md`; `PULSARS` in
`web/source_history.py` holds the heading text and the aliases. A row whose
outcome opens with "single pulses" is not a fold and is left out.

`fold` in a row holds `snr` (text), `minutes`, `beam` (`fixed` or `tracking`) and
`antennas` from `FOLD_FACTS`: a person read them from the figure and the row. A
new or changed row has `fold: null` until someone adds it there.

Rows preserve date, configuration and complete outcome text, including
non-detections, nulls and retractions. Multiple qualified S/N/width measurements
in one row are retained as prose; `snr` and `width_ms` are null rather than
guessed from the first number.

Each row's `status` is one of `detection`, `contested`, `non_detection` or
`recorded_attempt`. It is the first of the words
NON-DETECTION, CONTESTED and DETECTION in the outcome prose, or `non_detection`
when the text starts with NULL. So a detection can name its own control nulls
later in the text. A plot merely named `..._detection.png` does not count.
Status is never inferred from `snr` or any number in the text. Start the outcome
of a new row with its status word. Rows that say it another way have a reviewed
status in `REVIEWED_STATUS`, keyed by their exact SHA-256-derived row ID. Any
change to one of those rows invalidates it; neither its date nor a high S/N
carries it forward.

### Saved plots

Saved PNGs are discovered only under explicit ledger directories and that date's
wiki evidence folder: at most two nested levels, 3000 directory entries and
80 images per attempt. A row that names subfolders after its pulsar
(`crab_beam3/fold/`) gets only those, because one night's folder can hold folds
of several pulsars. Raw/filterbank/dump subtrees are excluded. Each artifact
has an opaque identifier and URL; symlinks and out-of-root paths are refused.
This is archive discovery, not new folding or scientific reclassification.

`artifacts[0]` is the headline plot: every backticked `.png` basename named in
the row's outcome, then its directory text (brace patterns like `name.{png,log}`
expanded, full paths matched by basename), is promoted to the front of
`artifacts` in that order. A name not found among the row's own scanned
artifacts is borrowed from another row sharing the same `YYYY-MM-DD` date
prefix (same URL, not a copy). `headline_from_ledger` is true when
`artifacts[0]` was named this way, false when it is merely the first PNG the
scan happened to find. `HEADLINE_PDMP` adds reviewed per-row PDMP preferences,
including the June 3 SVD fold instead of its null StEFCal control and the
August 24 high-altitude fold instead of its extended low-altitude trial.
Those preferences only reorder discovered files, never create artifact paths.
`headline_selection: reviewed_pdmp` records that selection; `headline_from_ledger`
still states whether its basename was explicitly named in the row. The page shows
only this plot. The notes give the number of saved figures and the ledger's
folder; `artifacts` still lists them all, controls and unsuccessful folds included.
The preferred path suffix also disambiguates identical filenames in different
fold directories. `headline_artifact` is null when the reviewed detection plot
is unavailable, even if other associated files exist. In particular, the May 25
date remains visible without a figure: its PNGs are free-DM artifact fits, not
the recorded at-par result. August 4/5 select checked DM-locked
folds, not the old broad-artifact/uncorrected-period variants. Discovery also
admits the exact preferred PNG basename when it lacks `pdmp` or `fold`.

`artifact_scan_partial` reports a discovery cap. Missing files do not remove the
attempt. A directory-associated plot is not automatically a valid detection;
read the corresponding ledger qualifications. Unknown source queries return
`state: no_match`; a missing ledger is `unavailable`.

## Sun, Cyg A, Cas A and Tau A visibility history

The page has a button for each source: the pulsars **B0329** (default), **B1133**
and **Crab**, then **Sun**, **Cyg A**, **Cas A** and **Tau A**. Aliases of `q` include `cyg-a`,
`Cygnus A`, `cas-a`, `Cassiopeia A`, `tau-a` and `Taurus A`. `Crab` opens the
pulsar; the nebula is `Tau A`.
One chart per polarization shows the beam power against hours from the transit,
one line per day, so a change of the array between days is visible. The power is
the median over the usable native channels at each integration: narrow
interference moves a mean and not the median. Under each chart stands the
time-frequency picture of one day at every channel, on the same time axis. It
opens with the latest day; the button of a day or its line in the chart changes
the day in both polarizations. Dates on the page use OVRO local time. The beam stays at
the source's transit altitude/azimuth, so the source crosses it. This is not a
source-tracking view.

`GET /api/sources?q=sun` (or another selector name) returns `kind: visibility_beam`, the current
ledger calibration identity, native-cache coverage and available `transits`.
Catalog dates are UTC, newest first, with the latest three completed windows
selected from at most seven searched dates. They require at least
three cached native integrations within ±2 hours of the source's meridian
transit, on both sides of it. Normally only three days survive native-cache retention. The catalog
does not list a window until its end is behind native-cache coverage, or treat
a date as a detection. Each row has a `cache_key` tied to source, date, figure
version, deployed calibration and dated layout identity, and `ready`: whether its
figure is stored. Browser Cache Storage
retains at most three figure responses per source, with a memory fallback when
browser storage is unavailable. Switching sources preserves loaded views and
in-flight requests. Only a new completed date needs a new read; successful
replacement evicts the oldest saved browser figure. A changed deployed cal or
layout invalidates reuse. The small catalogue refreshes every five minutes while
selected. No figure polling, continuous native read or SNAP acquisition is introduced.

**No visitor waits for a computation.** The `transits` target of the scheduled
`render_figures` job (every 30 minutes, before its other targets) computes each
listed transit once, the newest first, and stores it in
`<store_root>/figures/transits/<cache_key>/`: `figure.json`, and for each
polarization the picture (`pol1.webp`) and the values under the pointer
(`pol1.values`). One transit takes about 14 s and 2.6 MB. The web process only
reads these files. A restart loses nothing; after a new calibration the job
computes all of them again. Until a transit is stored its row has `ready: false`
and the page says that it is not ready yet. A transit that cannot be computed
leaves its reason in `refused.json`, which the page shows, and is tried again in
the next job. The job removes the folders that no catalog lists, so at most three
transits per source are kept: this is not a permanent archive.

`GET /api/sources/transits/{source}/{day}?calibration_id=<id>` accepts canonical
`source` values `sun`, `cyg_a`, `cas_a` and `tau_a`, a `YYYY-MM-DD` UTC date and the catalog's
32-hex calibration ID. A changed/unavailable calibration returns 409: refresh
history rather than silently using a different solution. No arbitrary product
paths, old averaged-cache fallback or raw archive scan are accepted. A transit
that is not stored yet returns 404. `GET /api/sources/transits/files/{cache_key}/{name}`
gives the picture and the values that the reply names (`tile.src`, `tile.hover_url`).

The default is the latest deployment-ledger calibration, never the newest trial
build on disk. Creating unuploaded calibration/weights files does not change
the default or invalidate browser figures. That deployed calibration is applied to **every**
displayed date, not a claim that it was deployed on that historical date or
that every beam in a mixed-calibration weights product uses it. The page names
the file; "How these curves are made" records the policy, dated layout, antenna IDs, shard IDs
and read budget. All 2-64 distinct calibration antennas of a polarization must
be wired in that layout, without a silent subset or substitution. The current calibration
can therefore use a different antenna set from a manually selected Visibilities view.

A layout with a `pol` column gives one beam per polarization, each with its own
calibration file: the ledger names `..._pol0.h5` and `..._pol1.h5` lies beside
it. They are `pol` 1 and 2 of `pols` in the response. A missing file is a 409,
not a figure of one polarization. A layout without the column gives one beam,
`pol: null`.

Names and positions come from the layout that was valid on the date
(`source_transits.transit_layout`). Before `snap.rewired.utc` that is the dated
layout. From then on it is the array layout (`snap.layout_csv`) when the date in
its file name is on or after the rebuild and not after the start of the window,
also while `snap.provisional_map` is set: the map has no antenna numbers.
Transits without such a layout are not listed; `layout_note` gives the reason
and their number. The store names inputs by `packet_idx`, so
`cal.readers_use_corr_input` does not apply to this view.

The `transit_center` helper selects one altitude maximum per UTC date.
The date-keyed catalogue can omit a crossing when two transits fall on the
same UTC date. The gallery reports calibrated cross-power in weighted
correlator counts.

The maintained `casm_vis_analysis.sources.source_altaz` resolves the transit
pointing. `source_transits.beam_spectrum` holds that altitude
and azimuth fixed, with geometric sign −1 and applies `c_i conj(c_j)` once, at the
3072 native frequency channels. It is the sum of
`casm_vis_analysis.beam_power.beam_power_vs_time` for a fixed pointing (a test
compares them), with the phases computed once per read instead of once per
integration: 14 s instead of 70 s for a transit of two polarizations with 36 antennas. Calibration flags and nonfinite weights mask
channels. Stored-pair orientation and compact selected-triangle mapping retain
physical antenna identity. Output is signed cross-only power,
`2 Re(sum_{i<j} w_i conj(w_j) V_ij)`, **not** total tied-array power or `|V|`.
Autos are excluded; no static/off-source subtraction or flux calibration is
performed. Negative values remain valid and the units are calibration-weighted
correlator counts, not Jy. A crossing tests calibration and geometric phasing
in the cached visibilities, not the quantized weights uploaded to hardware.
RFI, other sources, calibration errors and partial coverage can obscure or
shift a peak. A peak alone is not a calibration pass/fail or source detection.

The four-hour window admits at most 110 integrations. Balanced groups of at
most 26 integrations, and near 128 MiB, are read and beamformed sequentially,
retaining only power spectra between groups. Each native read retains the existing 500 MiB
limit; calibration metadata is limited to 32 MiB. The picture has one row per
native channel, without averaging; a browser that draws it smaller averages
neighbouring rows on the screen. It covers the whole window, empty where the day
has no data. Missing cross baselines propagate to missing beam samples;
flagged/missing channels remain in place. First-of-file position never excludes a sample. Actual time gaps stay blank.
Each plot uses its own labelled symmetric linear colour limits; no channel
normalization is applied. Edge-truncated windows are labelled partial.

The 1D curve is the median over the fixed set of good native channels. A source
that a polarization sees in part of the band only can stand in the picture and
not in the curve. No time smoothing,
absolute value, peak fitting or baseline subtraction is used. A missing good
channel makes that integration's curve value null; missing samples and time
gaps are not joined. The four-hour span provides shoulders around the broader
Cas A crossing in the current geometry; it does not guarantee complete
off-source coverage for every future array/calibration or retained date.

The response has `pols`, one entry per polarization with `pol`, `tile` (addresses
of the picture and its values, colour scale, time edges), native `freq_mhz`, actual `t0`/`t1`, `integration_s`, `samples`,
`antenna_ids`, `calibration` (file name) and `light_curve`. The file at `hover_url` has the
signed cross-power at every channel as float32 (T×F, `web/visibility_hover.py`), NaN where missing.
`light_curve` has `time_unix` (T), `cross_power` (T, nullable), `channels` and
`freq_range_mhz` (minimum/maximum good-channel centers, not a contiguous-band claim).
The response also contains the calibration, `beam_mode: stationary_transit`, fixed `pointing`
(altitude/azimuth in degrees and transit Unix time), `window_hours: 4` and `details`.
GET requests do
not compute beams, write visibility, calibration or plot files, or start acquisition.

`tests/test_source_transits.py` covers aliases, dates, channel order, calibration
amplitude/phase, reversed packet pairs, signed values, excluded autos, missing
samples, native-only chunked reads, fixed pointing, band medians, JSON output, transits computed once
before a visit, a transit not ready or refused, removal of old figures and
the rebuilt array: transits listed for every source and seen in both polarizations. Browser checks
are in `scripts/check_source_transits_browser.py`; the bounded live independent
Hermitian-matrix check is `scripts/check_source_transits_science.py`.

Preview dependency: the local `casm_vis_analysis` working tree already supplies
`beam_power_vs_time(return_spectrum=True)` and
`calibration_checks.transit_center`. Those existing calibration-workspace
additions are not committed by this monitor change. Preserve and review them
together before deploying from clean checkouts; the historical central API
snapshot does not describe these additions.
