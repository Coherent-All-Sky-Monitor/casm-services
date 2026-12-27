# Scientific exploration API

The observation preview renders selected cached visibility data with the existing
CASM scientific Matplotlib routines. Native recordings are read only in the
explicit bounded `recorded` mode. No Plotly, telescope commands, weights
generation or deployment occur through these endpoints.

## Array snapshot

Live remains the default. **History** opens the paused viewer directly for saved autos,
reference-cross spectra and moving dynamic spectra, including the upper
triangle. See [visibility playback](visibility-playback.md) for controls,
fixed scales, scientific conventions and the strip and chunk APIs.

`/vis` opens **Visibilities**: large white figures grouped by station row,
north to south and west to east, beside a clickable layout map. The default
follows the inspected nonzero coherent-beam payload union in the latest recorded
deployed weights, matched to the snapshot's antenna/packet identities. It uses
the same inspection as Overview and SNAPs, not the former fixed 17-input preset.
Green marks beamforming membership, blue other wired inputs; dashed map borders
mark hidden panels. White member panels have green borders. All wired inputs
remain selectable. The Beamforming button follows membership updates; manual
selections survive refresh. Unknown or mismatched membership gives an empty
default with a warning, never an inferred replacement set. This is current
recorded membership, not historical membership, hardware readback or health.
The panels open in **SNAP order** (board, then ADC), also in playback; the
choice is kept while switching tabs, not across reloads.
**Compact panels** packs occupied panels into up to three readable columns,
including sparse rows side by side. Each row's six-position key distinguishes
selected antennas, hidden antennas (`off`), and slots without a wired antenna
(`×`). Empty slots consume no full-size plot area. **Station grid** restores
aligned E columns, with the two polarizations of a station under each other; the
map always retains physical station positions. On a provisional layout with
positions the page draws one mark per antenna to scale
(`frontend/src/components/vis/ArrayMap.tsx`, its rules in `antennaMap.ts`). A
row further than three row spacings from its neighbour stands close to it and
names its true distance. A click changes the controls of the page: it shows one
antenna, with one shown already the pair of the two in a polarization both
have, and on All pairs it adds an antenna. Layout
compression never removes a temporal gap in the data. Phones stack the compact
plots vertically. White figure surfaces apply to spectra, dynamic spectra,
the matrix, enlarged panels and detailed Matplotlib exports.

Every antenna panel also labels `SNAP n · SLOT letter · ADC n` from the same
dated layout as its geometry. **SNAP order** offers another compact arrangement,
grouped by SNAP and slot, sorted numerically by ADC within each board. It keeps
the existing selection, quantities, map and snapshot; changing arrangement does
not reread data. Unknown wiring fields show `: `, never inferred packet arithmetic.
Matrix headers/cells expose wiring on hover, and both antennas' wiring appears
in a matrix enlargement. All pairs itself keeps its station-ordered triangle.

Choose autos or baselines to a reference antenna, then **Real(V)**, **Imag(V)**,
**|V|**, or **Phase**. Spectrum, dynamic spectrum (time-frequency image), and
all-pairs matrix share that quantity selection. Cross-correlations opens in
Dynamic spectrum; autos opens in Spectrum. Main-view antenna panels start in
Box zoom mode: drag directly to change ranges, or use ↗ to open the larger view.
Each zoomed panel pins its samples until Reset ranges; unzoomed panels refresh.
Matrix thumbnails and detailed PNGs still open by clicking. Box zoom changes both data
limits and ticks; Pan moves the selected range, Back undoes the last panel's
change, and Reset ranges restores all panels. Fit and +/− change display size
separately. Escape cancels an active selection or closes the idle viewer.
Live enlargements pin their snapshot. Browser range changes reuse the loaded
channels/preview pixels without data reads, rebinning or changing colour limits.
Finer resolution still requires an explicit data selection. Cross tiles consistently show
`V(target, reference)`, conjugating reversed stored pairs. The reference tile
shows its auto. Detailed exports use the stored ascending packet pair instead,
explicitly identified in the title. Diagonal phase is available, normally zero
for positive real autos; phase at exactly zero visibility is undefined.

`GET /api/science/array` accepts `mode=auto|cross`, `reference=raw|sun|cyg-a|cas-a`,
`reference_input` (packet index, default 8), `hours` (0.1-24, default 24),
`fmin`/`fmax` in MHz (390.625/484.375), and `images`:
`all` (backward-compatible default), `none`, `real`, `imag`, `amp`, `phase`,
`power_db`, or `power_linear`, `spectra`: `all` (default), `none`, `real`,
`imag`, `amp` or `phase`, and `matrix`: `all` (default) or `none`.
Any value but `all` needs `images=none` (else 400). `spectra=none` returns the
same reply with every panel's `spectra` empty (`{}`). A quantity name keeps only
that quantity, with every channel, as one base64 string of fixed steps per
spectrum: 0.01 dB for power (autos) and amplitude, 0.1 deg for phase, exact zeros
and missing values. `spectrum_codes` holds the scale, `web/spectrum_codes.py` the
format. `matrix=none` leaves out the all-pairs matrix. Each choice is cached as
its own encoded body of the same numerical snapshot. The reply anchors to the newest cached sample,
returns its actual date/time and sample count, and never substitutes wall time
for stale data. With `reference=cyg-a` or `cas-a` the reply adds
`reference_altitude`: `source`, `min_deg` and `max_deg` (elevation over the
saved window, 0.1 deg), `below` ([first, last] Unix times of 10 min samples
under the horizon) and `step_s` (600); raw and Sun replies are unchanged. Autos and crosses share this rolling 24-hour default. The
browser polls every minute while visible. Spectra still explicitly select
latest integration or window mean. A 24-hour window does not silently change
those estimators. All pairs now shows time-frequency histories, not band means.

The gzip JSON contains geometry (including nullable `snap`, `slot`, `adc` and
`beamforming`), `default_inputs`, and `membership` (status, product identity,
inspection time and unresolved slots), spectra for all four
quantities (latest and window mean), lossless image data-URI previews, the latest-band
all-pairs scalar matrix (retained for API compatibility, no longer displayed),
and selection/provenance. The browser requests `images=none` for spectra, the
matrix and dynamic spectra: it colours the dynamic spectra and the All pairs
cells itself from `/api/science/array/strip`, described in
[page waterfall strips](visibility-playback.md#page-waterfall-strips). It
always sends `matrix=none`, for those two views `spectra=none` (`LIGHT_SNAPSHOT`
in `frontend/src/components/vis/stripSettings.ts`) and for spectra the drawn
quantity (`real` for autocorrelation power): the 84-input snapshot is about 20 kB
without spectra and 0.35 MB with one cross quantity, instead of 5.8 MB. The other
quantities follow one by one while the page is idle, so a switch draws at once. With the
frontend revert setting `PAGE_WATERFALLS='tiles'`, dynamic mode requests only
its selected quantity or auto-power scale, as before. Unrequested `images`/`power_images` entries are absent, while the
input identities and every cached channel remain present. Switching input
selection or panel order uses existing data. A new dynamic quantity can require one lazy request; matrix batches load separately
(`/api/science/array/pairs`, used for an All pairs matrix too large for strips,
by the `MATRIX_WATERFALLS='tiles'` revert and by `scripts/check_strip_pixels.py
--t0/--t1` and `--matrix`).
Each response includes its own complete axes/timestamps, so variants from
different integrations are never combined. Reference, processing, window and
band changes request a new snapshot. Four numerical snapshots (512 MB cube
budget) share lazy image variants, bounded to 32 MB encoded variants per entry;
an individual bounded response is retained even if it exceeds that variant budget.
Membership, layout and shard changes invalidate the numerical cache.
Identical concurrent requests share one numerical read and one render per view.
The response is a single gzip member compressed in parallel segments; compare
decoded JSON, not gzip bytes. Pool size and memory: [resources and storage](resources-and-storage.md#memory-and-bandwidth).
The browser remembers the selected controls on tab return, restores exact-key
plots immediately, and revalidates after 60 seconds or explicit Refresh.
Completed scientific product URLs have private immutable HTTP caching.
New detailed-render `images` entries also include `range_url`, pointing to
`plot-N.ranges.json`. This version-1 sidecar binds to `plot_url` and contains
final PNG dimensions, axes bounds/tick boxes, data limits/scales, line samples
and coloured mesh cells with their original edges. Time coordinates include
their Unix conversion. Colourbars are not zoom targets. The browser fetches
this sidecar only when the image is expanded. Lines keep missing-value breaks;
mesh cells keep the original colours and explicit gaps. Source identities
include the exporter. Historical PNG-only products are not rewritten; render
the selection again to add range navigation. October 15 also corrects inserted
complex gap cells so Imag(V), as well as Real(V), stays missing instead of zero.
The array endpoints admit at most 32 wired inputs, 24 hours and 64 million
selected complex cells. The UI requests `resolution=full` from `vis_full`;
legacy API calls retain `avg8`. No native-recording fallback or acquisition occurs.
A latest-only line view reads the newest two cached integrations; it does not
load a full day merely to draw the latest spectrum. Window means and waterfalls
read the selected history. Rolling snapshots reuse unchanged published samples.
Native tiles use lossless WebP with PNG fallback; colours and samples are identical.
Native hover companions have a 256 MiB server cap and compress only when requested.
Layout identities, membership evidence and source shards enter the cache key.

Overlapping windows also share immutable raw baseline rows below these response
caches. The full selected day is still read logically and displayed. Only missing
rows need disk reads while the working set fits the process cache. Planning,
data and provenance use one manifest snapshot. Identical in-flight detailed
renders share their result; different render keys retain the 429 busy response.
Memory limits, cold-start behavior and the disable setting are documented in
[resources and storage](resources-and-storage.md#memory-and-bandwidth).

**All pairs** shows the whole array in one zoomable map
([The All pairs map](visibility-playback.md#the-all-pairs-map)). With a delay
model on it is a matrix of one board, described here: an upper triangle ordered
north to south, then west to east, with N(N−1)/2 cross-pairs and N diagonal autos for N selected antennas. The blank lower
triangle is intentional. Each cell contains an actual dynamic spectrum in
`V(row, column)` order; reversed packet pairs are conjugated. Compact/larger
thumbnail sizes and sticky row/column labels support scrolling. Click a cell
for a pinned, labelled enlargement and a link to the stored-pair detailed plot.
Missing/undefined pixels are dark. The page draws the cells from cross strips
(one strip table per column), newest first with the grey loading shade for
parts not loaded, and opens a cell once it is complete with final limits
([All pairs from strips](visibility-playback.md#all-pairs-from-strips)). A
matrix whose strips would exceed the tab's bound (18 or more antennas at 24 h)
is drawn from the route below, with a line above it naming the choices that
would load strip by strip; the route also serves the `MATRIX_WATERFALLS='tiles'`
revert.

`GET /api/science/array/levels` gives the signal level of every correlated
input in the newest saved integration: `t` and `levels`, a map from
`packet_idx` to dB. The level is the median over the band of the input's
autocorrelation against the median antenna input in the same channel, so the
bandpass and narrow interference drop out. Inputs without an antenna have a
level but do not count for the median. `null` means no power in half of the
channels or more. The page asks for it only while the card of one antenna is
open, and shows a dash when it is older than 15 minutes. The marks on the map
have one colour whatever the level.

`GET /api/science/array/pairs` accepts `pairs=8:9,31:8` (ordered packet pairs),
`t0`/`t1` pinned to the overview's actual integration endpoints, `quantity`
(`amp|real|imag|phase`), `reference=raw|sun|cyg-a|cas-a`, and `fmin`/`fmax` in MHz. Requests
are capped at 16 distinct unordered pairs and 24 hours, with the existing
12-million-cell read budget enforced per batch. Reads are serialized with the
overview and never assemble an all-pairs history cube. The response contains
`panels[{pair,stored_pair,tile,valid_fraction}]`, axes and provenance. Each tile
includes a lossless image and a colourbar PNG generated from the same Matplotlib lookup
table. The batch cache is bounded to 24 entries and 64 MB. With the tile
revert the browser loads progressively, reuses existing tiles and never labels
a previous quantity's image as the new quantity. A newly selected matrix
quantity can need a read.

**Night template.** `GET /api/science/array/strips` (cross mode),
`/array/strip` (its strip URLs) and `GET /api/science/array/pairs` (native
resolution) take `night=auto` (the night-window table's window) or
`night=START,END` (Unix seconds, 60 minutes to 3 hours), `night_estimator`
(`mean`, the default, or `median`) and `night_inputs` (packet inputs the window
is chosen for, every antenna of the view; at most 48). Cross-pair values are
then V - S, S the stored pair's per-channel complex mean or median of Re and Im
over the window, formed before display conjugation and fringe-stopping;
channels without enough samples (80% of the window's integrations) are
missing; autocorrelations are unchanged. Replies add `night` (`start`, `end`,
`integrations`, `expected`, `minimum`, `estimator`, `rule` `table` or
`explicit`, `minutes`, `target_minutes`, `short_night`, `dark_minutes`,
`score_jy`, `sun_limit_deg`, `altitude_range_deg`, `warnings`, `inputs`,
`unrecorded`: packet inputs absent from every shard of the window, whose
baselines are missing).

**Fringe-stop references.** Every route that takes `reference` accepts `raw`,
`sun`, `cyg-a` and `cas-a` (`vis_ops.FRINGE_REFERENCES`; others, including
`tau-a` and `vir-a`, are 400). A source reference multiplies each cross pair by
exp(-i 2π f τ), τ = (r_j - r_i) · ŝ / c, ŝ from
`casm_vis_analysis.sources.source_enu` (`vis_ops.fringe_stop_source`). The night
template, when asked for, is subtracted first. Details and phase-rate evidence:
[fringe-stop references](visibility-playback.md#fringe-stop-references).
Errors: 400 for a bad window, statistic, mode or resolution, or for
`night_estimator`/`night_inputs` without `night`; 404 with the reason when no
window qualifies (`Night template unavailable: ...`; a set window older than
the retained data: `... the requested window starts before the oldest retained
data (<start PT>)`); 409 or 410 on a strip whose window changed or expired; 422
for a chunk of another dated antenna layout than the window (`... antenna
layout changed after the template night, set a window after the change`) or a
window with other frequency channels, in automatic and set mode, with no step
back to an older night. Without `night` every reply is unchanged.
Contract: [night template subtraction](visibility-playback.md#night-template-subtraction).

**Delay model.** `GET /api/science/array/strips` (cross mode, a source
reference), `/array/strip` (its strip URLs) and `GET /api/science/array/pairs`
(native resolution, a source reference) take `delay_model=linear|phasor`
(`off` or absent: unchanged) and `delay_inputs` (the view's antennas
`unrecorded` is counted over; the fit window does not depend on them; must
include every antenna of the request; at most 48).
After the night template (when asked for) and
fringe-stopping, each stored cross pair is multiplied by exp(-i (slope f +
intercept)) (`linear`, the coherence search of `casm_vis_analysis.delay.linear_fit`)
or by exp(-i angle(m(f_k))) per channel (`phasor`, `phasor_fit`), fitted on the
pair's complex time-mean m(f) over 60 min centred on the source's most recent
upper transit that ends by the display end and holds 80% of its integrations
(else the transit before, back 8 days). A channel of m(f) needs 80% of the
window's expected integrations (21), else it is missing. `linear` searches
±1000 ns over the channels outside 420-430 MHz and corrects every channel; a
pair with no finite non-zero channel has no fit and its cells are missing. A
channel whose m(f) is missing or zero is missing under `phasor`.
Autocorrelations and |V| are unchanged. Replies add `delay` (`model`,
`source`, `transit`, `start`, `end`, `minutes`, `integrations`, `minimum`,
`sun_elevation_deg`, `unrecorded`, `baselines` per stored cross pair with
`channels`, `missing` and for `linear` `delay_ns`, `r_squared`,
`peak_to_secondary_ratio`, `low_quality` (r_squared < 0.7 or ratio < 2, as
`linear_fit`) and `at_edge`; for `linear` also `search_ns` and
`excluded_mhz`); strip URLs carry
`delay_model`, `delay_window=START,END` and `delay_digest`, accepted only
together, and `v`, `source` and the ETag hash the fit window's shard
identities. Errors: 400 for a bad model, window or digest, auto mode, a
resolution other than native (strip URLs and pairs), `reference=raw` (`The
delay model needs a fringe-stop source`), `delay_inputs` without
`delay_model` or missing an antenna of the request, and on pairs an
unsupported reference or non-finite `t1`;
409 or 410 on a strip whose fit window changed or expired; 422 `Delay model
unavailable: no <source> transit in the retained data holds 80% of its
integrations`, or for a chunk of another layout or channel set than the fit
window. Without `delay_model` every reply is unchanged. Contract:
[delay model subtraction](visibility-playback.md#delay-model-subtraction).

**Sky events.** `GET /api/science/sky-events?start=&end=` (Unix seconds, at
most 8 days, between 2000 and 2100) returns Sun, Cyg A, Cas A and Tau A elevations at
OVRO every 300 s covering the span (`elevation`: `start`, `step_s`, `deg` per
source, 2 decimals), Sun, Cyg A and Tau A rise, transit and set,
and Cas A upper and lower transits in the span (`events`: `source`, `kind`,
`time`, `elevation_deg`) and the intervals above the horizon (`up`), with
`version` 3, `horizon_deg` 0 and `refraction` false: geometric elevation of
the source centre, no refraction. Computed once per UTC day off the event
loop; `Cache-Control: private,
max-age=86400`, weak ETag, 304 on revalidation; 400 for a bad span.
The browser requests `&v=3` to bypass cached three-source replies after this update. Contract:
[source elevation strip](visibility-playback.md#source-elevation-strip).

Native spectra and dynamic spectra retain all 3072 selected-band channels at
30.517578125 kHz, with 137.438953472-second integrations. Plot labels show both
resolutions. Explicit legacy averaged requests still reduce dynamic previews to
at most 128 bins. All saved integrations remain present; actual gaps remain blank. Per-panel scales are labelled: magnitude
uses a logarithmic 2-98% display range, signed quantities a symmetric 98th
absolute-percentile range, phase a cyclic fixed −π to π. These are display
limits, not normalization or data clipping. Matrix thumbnails use these same
rules. Their amplitude/signed colour limits are per baseline, so brightness
alone is not an absolute comparison between baselines; phase limits are shared.

Restart handling (October 12, 2026 local): each observing run may start on a
different cadence origin. Live tiles, all-pairs thumbnails and source-transit
tiles place samples at their actual timestamps, leaving uncovered time blank.
Each sample occupies one nominal integration centred on its timestamp. Regular
grids use one raster column per integration; shifted runs use sub-integration
pixels, bounded to 8192 columns, without interpolating values across gaps.
Tile `time_start`/`time_end` report the integration-cell edges for axes and
markers; snapshot `t0`/`t1` still identify the first/last actual measurements.
Stale data retain their original timestamps. Duplicate, nonfinite or reversed
timestamps are still rejected. The collector publishes short avg8 batches at
the end of each pass, so a restart no longer adds an eight-integration wait.
The complete-file guard, eight-channel averaging and crash-safe staging remain.
Regression/saved-data browser check: `scripts/check_restart_gaps_browser.py`.

Latest-integration spectra are the UI default; window means are explicit.
Spectrum axes are Frequency (MHz) versus the selected quantity (counts or rad).
Dynamic-spectrum axes are Time (named time zone) and Frequency (MHz), with the
quantity and units on the colourbar. Counts are uncalibrated correlator units,
not Jy; a logarithmic magnitude scale is labelled as such, not as dB.
Hovering Live/history dynamic spectra and their enlarged or all-pairs views
shows the actual preview-cell time, MHz and value/units, before colour clipping.
Gaps remain missing. Live previews fetch their numerical companion lazily;
History reads the exact values of the pointed pair and part. See [hover API/budgets](visibility-playback.md#numeric-hover).
Axes use rounded intermediate ticks rather than endpoints alone. Dynamic
frequency/time tick density follows the rendered image size, including zoom;
the default band uses 10 MHz frequency ticks in overview panels and 5 MHz in
the enlarged view. Clock ticks use short times, with the dated interval below
the axis. Narrow-band spectrum labels reserve space for their extra decimals.
Ticks do not resample or change the plotted values.

Acceptance checks (run from the repository with the offline venv):
`python -m pytest tests/test_science_array.py tests/test_science.py`,
`PYTHONPATH=. python scripts/check_array_science.py`,
`PYTHONPATH=. python scripts/check_array_pairs.py` and
`python scripts/check_array_browser.py`. The numerical sweep compares latest
and mean spectra and all wired matrix pairs with independent arithmetic on
read-only cached complex samples, then exercises all detailed renderers and
24-hour/Sun-reference snapshots. The pairs check compares every raster pixel
for one reversed pair, one same-row pair and an auto across all four quantities
in raw and Sun modes. Browser checks cover the default triangle, units,
quantity changes, plot-click zoom, mobile scrolling and minute refresh.
Local pair evidence is `array-pairs-audit.json` in the same directory as
`<preview_dir>/array-visibility-audit.json`.
This validates display arithmetic, not antenna health or astrophysical origin.
Axis-spacing acceptance: `python scripts/check_visibility_ticks.py` checks
label bounding boxes in compact, station-grid, mobile, enlarged and narrow-band
views. Pure tick-selection tests run with
`cd frontend && node --test tests/plot-ticks.test.mjs`.

## Detailed selection and render

The opening Overview shows one rolling-24-hour raw dynamic spectrum on a
geometry-selected reference baseline, with every native channel. The browser
draws it from the Visibilities strips (see
[visibility playback](visibility-playback.md)), so all open pages share one
prepared copy on the server. A period over 24 hours, or one that starts before
the native cache, uses the render API below and is labelled as 8-channel
averaged. Amplitude is the default; phase is selectable. The adjacent compact T1 panel shows stream counts.
`GET /api/science/catalog` retains the legacy explicit `inspection_inputs`
preset for compatibility, separate from the Visibilities membership default.
Overview chooses its preview reference from that legacy set
in the selected dated layout; its separate array map always describes current
configuration. A single baseline is not a whole-array health test.
The detailed baseline inspector and its navigation buttons have been removed.
`/vis` always opens the array page, including old `view=detail` or `pairs` URLs.
Use the inline or enlarged plots for selection, box zoom and PNG downloads.
The render API below remains available for existing products and calibration comparisons.
The observation overview refreshes every two minutes and T1 every five.

Main-page reads and prepared images recover from transient request failures.
See [browser recovery](browser-recovery.md) for deadlines, retry limits and the
distinction between read-only plot rendering and operational commands.

Plot/selection clocks default to America/Los_Angeles (PDT/PST), with a UTC
toggle. Dates use midnight boundaries in that zone; API bounds remain UTC.
Spring-forward nonexistent times are rejected. A repeated fall-back hour selects
its earlier occurrence; use UTC for the other occurrence. Phase waterfalls
label clock time, not hours elapsed from the first sample.

`GET /api/science/catalog` returns input labels, ENU baseline lengths and
orientations, plank groups, three long NS defaults from the matching inspected
recorded payload union (falling back to intended participation),
canonical dated layouts and actual cache availability. Intended participation
does not assert antenna health. `preset_source` states the membership evidence.
NS/EW labels mean the
minor horizontal component is no more than 10% of the major component.

`POST /api/science/render` accepts:

```json
{"pairs": [[8,18]], "t0": 1789315200, "t1": 1789316200,
 "fmin": 410, "fmax": 470, "kind": "phase_waterfall",
 "reference": "sun", "resolution": "avg8",
 "time_tz": "America/Los_Angeles"}
```

Pairs are ascending packet indices, not antenna IDs. Kinds are
`phase_waterfall`, `amplitude_waterfall`, `phase_spectrum`,
`amplitude_spectrum`, `real_spectrum`, `imag_spectrum`, `real_waterfall`,
`imag_waterfall`, and `autos` (diagonal pairs). `spectrum_statistic=latest|mean`
selects the spectrum estimator (API default `mean` for compatibility; UI default
`latest`). Comparisons require `mean`. `amplitude_normalization=none|channel_mean`
defaults to `none`; the legacy channel-normalized dynamic spectrum is explicit.
References are `raw`, `sun`, `cyg-a` and `cas-a` (fringe-stopped toward that
source, title `Cyg A fringe-stopped`; day comparisons stay Sun only). Both cached resolutions accept intervals up to seven days, subject to
retained coverage and the cell budget below. Native cache retention is three days. At most six selected pairs, 4,600 integration rows
and 12 million complex cells are admitted per interval. Missing full-resolution
data returns an error; it never falls back to raw files or a full-shard read.
One plot request runs at a time; concurrent requests receive 429.

`resolution=recorded` is an explicit native-recording read, not a fallback.
It allows at most one hour per interval and 64 MiB of selected complex samples.
The requested end must be at least two integrations behind now to avoid reading
an accumulating write. The existing `casm_io.read_visibilities` reads only the triangle among the
requested inputs, with frequency selection, one worker and the configured
visibility directory. It never recursively scans `/mnt` or reads the full
correlator triangle. First-of-file samples are retained; wholly zero-filled
missing records are omitted. Reader failures, including known part-boundary problems,
return an error rather than substituting another dataset. Per-part file size
and modification time enter artifact identity. This mode supports calibration
days whose native cache has expired but whose local recording remains.

Results include `id`, `images`, `metadata_url`, `data_url`, exact `selection`,
`provenance`, and `warnings`. Products are immutable and cached by request,
source-shard identities and layout file identity. Download links use
`GET /api/science/products/{id}/{filename}`. PNG files, `metadata.json` and
`data.npz` are allowlisted; no arbitrary filesystem URL is exposed. NPZ arrays
are `vis` (T, baseline, F), `time_unix`, `freq_mhz` and packet-index `pairs`.
They contain the actual reference-transformed values plotted, not raw files.

## Scientific interpretation

Phase uses the angle of the complex value or selected complex mean, never a
mean of wrapped angles. Exact-zero phase is blank. Real/imaginary views preserve
the signed components; amplitude means average magnitude, not the magnitude
of the complex mean. Amplitude dynamic spectra now show `|cached V|` without
hidden per-channel normalization. Autos are already power and are not squared
again. Values are correlator counts, not calibrated flux. First-of-file integrations are retained in cached
and recorded views, for Raw and every fringe-stopped reference. File position
alone does not establish bad data. Missing values remain missing, and actual
timestamp gaps in phase waterfalls are masked. Raw keeps its existing label
and eight-channel averaging when `resolution=avg8` is selected.

Before 2026-09-24, the workspace unconditionally omitted the first integration
of each file, introducing regular white stripes into continuous recordings.
Re-rendering produces corrected artifacts with a new code-derived cache ID;
previously saved products remain immutable.

The singleton Sun-delay adapter preserves `(time, baseline)` axes explicitly.
An older `atleast_2d` conversion produced `(1, time)` for one baseline and
broadcast the time axis into spurious baselines. The preview fixes this in the
shared monitor transform; phase plotting now rejects inconsistent shapes.

The reduced collector has already complex-averaged eight frequency channels
before fringe-stopping. This can cancel rapidly rotating phase; downstream
fringe-stopping cannot reverse that loss. Full cached resolution is the detailed
phase diagnostic. Nominal integration timestamps are retained: midpoint/end
interpretation is not independently established for every observation.

The cache has packet IDs but no layout hash. Association with canonical dated
layouts is therefore inferred and disclosed. Selections crossing dated-layout
boundaries are rejected. Experimental layout variants cannot be selected. A
future collector provenance change is needed for proven layout association.

## Product-led calibration-day comparison

Open **Calibration comparison** from Readiness or go to `/cal/compare`.
Select the recorded calibration, choose a comparison day and review both
windows. Use **Add baseline** to include more pairs, then select
**Read both windows and compare phase**. Open the resulting plots to inspect
phase versus frequency or save a plot and its provenance for review.

The comparison page starts with the ledger-recorded calibration/product reference,
not two unexplained time controls. `GET /api/science/calibration-references`
returns its adjacent canonical report, source solve window, reported antenna set
and product context. The report must identify the calibration through its
canonical `out_dir`/`tag` output path and contain a Sun `source_window` of at most
one hour. No date is inferred from the calibration filename. Missing or mismatched
evidence produces an unavailable state instead of a guessed calibration day.

`comparison_date=YYYY-MM-DD` selects an OVRO local date, default today. The
proposed interval matches the reference's local clock bounds and duration,
with daylight-saving offsets applied per date. Both intervals, report evidence,
calibration antennas and recorded product appear before rendering. A solar
window that has not completed is not shortened: choose an earlier day. The
comparison day is initially limited to the past week. Matching clock windows
does not guarantee identical Sun geometry or unchanged analog conditions.

One long N-S baseline is selected initially, restricted to antennas in the
reference's recorded recipe. Up to three baselines can be compared. Only the
explicit **Read both windows and compare phase** action requests native recordings,
at most one hour and 64 MiB of selected complex samples per window. It reuses
`/api/science/render`, `kind=phase_spectrum`, `reference=sun`, `resolution=recorded`,
with selected-day `t0`/`t1` and reference-day `compare_t0`/`compare_t1`.
`calibration_reference_id` binds those exact windows, native resolution,
Sun phase processing and baseline membership to the verified report. Stale IDs
or mismatched selections are rejected before data access; the reference and
report hash are included in saved provenance.

The same baseline and frequency axis are used, with separate Sun fringe-stopping
for each date. Different layout epochs are rejected. No deployed calibration is
applied, no solution is built, and changed phase does not constitute deployment
approval. A mixed factorial weights product may use several calibration solutions;
the ledger reference is not asserted to apply to every beam.

Waterfalls render as one landscape panel per baseline with horizontal station
and geometry titles. Full antenna/SNAP/ADC labels remain in provenance. Phase
uses a fixed −π..π color scale, and date labels are readable on dark surfaces.

## Requested stationary Cyg A check

Open `/cal/transit` for the independent stationary-source check. Select a
calibration and a cached interval. Set the fixed and control directions in
altitude and azimuth, then select **Render independent transit**. The initial
directions are editable examples. Choose a control suited to the observation.

`POST /api/science/transit` accepts `calibration_id` from catalog
`transit_calibrations`, optional `recorded_product_id` as context, `t0`, `t1`,
`fixed_alt_deg`, `fixed_az_deg`, `control_alt_deg`, `control_az_deg`, `fmin`
and `fmax`. It requires native cache, at most two hours within one UTC day,
55 integrations, 2-32 calibration antennas all wired in the dated layout,
and at most 500 MiB of selected native complex samples. No avg8 or raw fallback.

The existing `beam_power_vs_time` computes calibrated cross-only power for
two explicitly fixed directions. A compact selected triangle and correspondingly
remapped `AntennaMapping` preserve the original physical antenna IDs. Missing
antenna data removes the integration rather than silently changing membership.
Calibration flags and the selected frequency band are honored.
First-of-file integrations are retained; file position is not a quality flag.
The separate [source-history gallery](api-commissioning.md#sun-cyg-a-cas-a-and-tau-a-visibility-history)
uses this native-input helper in bounded chunks with missing samples preserved.
It fixes one beam at each source's transit position and shows four hours of
dynamic spectrum and band-averaged cross-power. It does not run this two-pointing
control comparison or its exact-model overlay.

`array_factor_response` computes the exact ideal equal-amplitude geometry
response for both directions, using 32 frequencies. A local geometry-only HDF5
feeds that maintained API; it contains no deployable weights or calibration.
The ideal model is shown on a separate normalized axis, with no fitted offset
or amplitude that could force agreement. The model excludes element-beam
response, amplitude taper and the detailed flag pattern. Measured cross-only
power and ideal total normalized power are not directly amplitude-comparable.

No static background subtraction is performed. The short view may not contain
the full transit. This is a diagnostic and not a calibration pass/fail verdict.
The selected ledger calibration is identified independently of optional recorded
weights context: a mixed-calibration beam product is not one uniform solution.
Saved numerical evidence includes both measured curves and model responses.
