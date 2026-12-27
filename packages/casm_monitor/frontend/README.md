# casm_monitor frontend

React and TypeScript with Vite. Build the static assets for the FastAPI
service. See [design](DESIGN.md) and [architecture](../docs/architecture.md).

## Build and development

From this directory, install the locked dependencies, run the tests and build
the UI.

```bash
npm ci
npm test
npm run build
```

Vite empties `casm_monitor/web/static/` before writing the bundle. Build it
before packaging the service. Git ignores the bundle and `node_modules/`.

For a running deployment, build into a temporary output directory with
`npm run build -- --outDir /path/to/staging`. Copy its assets into
`casm_monitor/web/static/assets` without deleting the existing files, then
replace `static/index.html` atomically. Copy the `.br` and `.gz` files with
their originals. Open tabs fetch every page within a few seconds of the start;
one that misses a file reloads itself once the server answers.

The build lists each address's files and first replies in `index.html`
(`firstDownload.ts`, `src/pages/routes.json`, `src/pages/opening.json`); see
[First visit](../docs/architecture.md#first-visit).

`npm run dev` starts Vite; `/api` and `/ws` target the workspace on port 8061.
The proxy gives a request from a Vite page the monitor's origin and passes any
other `Origin` through, so the monitor refuses it.
For protected POSTs use the built application on 8061 so same-origin checks
remain intact. `npm run preview` alone has no backend.

`scripts/check_navigation_performance.py` checks normal tab loads and cached
revisits. Its visibility readiness check follows the selected antennas, including
membership changes from deployed weights, rather than assuming 16 panels.

## Interface and routes

Navigation uses larger, semibold high-contrast labels on dark-blue tab surfaces.
The selected tab has a brighter blue fill, border and inset underline; keyboard
focus has a separate visible outline. Tabs wrap on narrow screens with at least
44-pixel touch targets. Route names and scientific behavior are unchanged.

The navigation row includes Overview, Search (T1), Injections, Visibilities,
SNAPs, Source history, Candidates and Calibration. Beams appears when enabled.
Readiness is available at `/readiness` and through status links. Calibration subroutes retain the Calibration active tab. The larger
telescope title sits above the row. Overview has an enlarged heading,
observation identifier and separate aligned local, UTC and local-sidereal clock
panels, responsive on phones. The heading photo is a site file, not part of the
repository: the monitor serves `<store_root>/site_assets/telescope.jpg` and a
440 x 330 copy, `telescope-440.jpg`, at `/api/site/telescope-photo`. The box
loads the copy lazily (twice its 220 CSS px width); the zoom viewer and
**Original photo** link use the original. Without the files the box is hidden.
Make the copy with Pillow (Lanczos, JPEG quality 85, keep the ICC profile).

`/observation` is **Overview**: live status cards, an injection-outcome timeline,
current array/calibration context, one stream-count heatmap and one raw
reference-baseline dynamic spectrum. The dynamic spectrum shows every native
channel and is drawn in the browser from the strips that Visibilities uses
(`components/overviewReference.ts` picks the baseline). White panels use dark labels and prominent
status bands. History shares one interval; live cards remain marked Now.
The trial-history/seven-day table disclosure is removed. Clicking the injection
timeline opens the shared Fit/zoom/pan viewer; trial details remain selectable
inside it. All displayed data figures on reachable routes use that viewer,
including candidate statistics, saved review evidence and Calibration galleries.
Array maps retain their selection actions rather than opening image zoom.
Every zoom viewer has **Download** beside Fit. Saved PNGs/photos download their
original bytes; browser-rendered figures export a white-background PNG with
the full axes, colourbars and companion panels.
Downloads are generated locally from the displayed figure, without new science
jobs or hardware reads. Export failures are shown in the viewer.

Search and the main Visibilities/SNAP antenna panels start in **Box zoom** mode.
Drag inside an axes region directly, without expanding or selecting a tool.
Each panel has **Pan**, **Back**, **Reset ranges** and a separate ↗ expand button.
Search presents five independent panels cropped from the same cached PNG,
including their Matplotlib labels and colourbars. Crop and tick metadata use
the PNG's output DPI, including scientific-notation offsets; histogram crops
exclude the neighbouring waterfall. The combined PNG remains
available through Expand all panels and Download PNG. Both limits and ticks
redraw on release. A zoomed main-view panel pins its data, labels and counts
until Reset ranges; other panels continue to refresh. Explicit data/scale
selections clear this pin. Expanded viewers also retain range controls. Inspect mode
retains hover and SNAP trend-point selection; Escape cancels an active drag.
Back affects the last selected panel. Reset ranges restores all panels.
Fit and +/− remain separate display-magnification controls. Downloads include
the selected ranges; untouched saved images retain their original bytes.

Range changes run locally. Search reuses saved bins and fixed count colours;
the dense beam raster is cached after its first zoom. Spectra retain every
loaded channel. Waterfalls reuse the loaded preview resolution and preserve
missing cells and fixed colour limits. Range zoom does not request finer bins
or reload a day's data. Expanded live snapshots stay pinned during background
refresh. A range drag pauses playback; an explicit waterfall frame change
restores that frame's full moving time window. Spectrum ranges can remain
fixed while stepping saved frames. New detailed visibility products have an
immutable artist sidecar, fetched only on expansion; old image-only products
need a new render for range zoom. No Plotly or new plotting dependency is used.
`scripts/check_box_zoom_browser.py` covers desktop/mobile, saved playback,
post-zoom Search counts, undo/reset, downloads and request/timing checks.
`scripts/check_inline_zoom_browser.py` checks direct main-view dragging, split
Search crops, mobile, pin/reset behavior and absence of range-triggered reads.
Search omits Mark for investigation, evidence JSON download and raw Full evidence
disclosures. PNG downloads, hover, plot controls and the visibility link remain.
The underlying evidence and investigation APIs and saved records are unchanged.
`/vis` opens the array inspector with the current recorded beamforming set
selected, using the same inspected payload membership as Overview and SNAPs.
Green identifies beamforming inputs, blue other wired inputs; dashed map
borders identify hidden panels. Manual selections survive refresh, while the
Beamforming preset follows membership updates. Unknown membership stays unknown.
Live dynamic spectra and the All pairs cells are coloured in the browser from immutable strips of fixed
log codes (uint16; phase uint8 bins; format 3 steps by default, format 2 decodes too),
first from a sketch of every 4th integration (format 4, `SKETCH_MIN_PARTS`), or, with the server's `STRIP_FORMAT = 1`,
float32 (`src/lib/visibilityStrips.ts`: decode, code tables, percentiles,
`time_raster`, colour bins, coverage by `source`, cache, paced loader with
retries, table reads; `components/vis/useStripWaterfalls.ts`: tables,
progressive commit, prefetch, cancelling reads when the page is left;
`stripWaterfallModel.ts`: limits, footer counts, the zoom viewer's pin, the
two-group plan; `stripMatrixModel.ts`: All pairs columns (one cross table per
reference), memory bound and the line naming what would fit, column commit rule
and download order (subset strips for antennas added to a held matrix);
`PairMatrix.tsx`: strips or, over the bound, server tiles, and the matrix
cells; `useSpectrumPrefetch.ts`: the paced read of the Spectrum view's snapshot
from a complete strip view; `earlyStripPrefetch.ts`: the early download;
`visSelection.ts`: the page's default controls and snapshot address;
`StripRaster.tsx`: canvas and hover from the pair's float32 hover strip;
`src/lib/stripTunnels.ts`: the page's other loopback name, extra SSH tunnels,
probes and rendezvous assignment;
`src/lib/linkRate.ts`: the page link's rate from resource timing;
`src/lib/stripFamilies.ts`: the per-view record of which strip URLs were
downloaded; `src/lib/linkFlow.ts`: how many downloads run at once;
`src/lib/hiddenTab.ts`: how long a hidden tab goes on; `src/lib/userInput.ts`: the tab's last pointer or key input;
`StripBoardBlock.tsx` and `useBlockSight.ts`: the all-boards page). Above 32
inputs Dynamic spectrum draws every board as its own block in SNAP order
(`boardBlocks`, `blockLoad` in `provisionalInputs.ts`), each with its own strip
table: first the blocks within one screen of the viewport
(IntersectionObserver), then the others one at a time in the background
(`nextBlock`); out of range again a block keeps its panels and reads
nothing. While the page shows spectra, `StripsAhead.tsx` downloads the first
block's strips. Blocks share the strip downloads, a block on screen first; the board
buttons jump to a block; the strip cache holds 640 MiB on that page
(`BOARD_CACHE_BYTES`). The History window draws the same strips over a saved
period, one table per board from `/api/science/array/history-strips`
(`historyStrips.ts`: positions, download plan, limits, window means;
`useHistoryStrips.ts`: one board at one time; `VisibilityPlayback.tsx`: the window
and what it reads ahead; `carriedHistory.ts`, `CarriedHistory.tsx`: the downloads of a
window that was closed or left for another page). All pairs
keeps one board at a time. Page
panels draw one canvas column per device pixel (zoom included), sampled as
nearest-neighbour scaling would; the zoom viewer draws the full raster. A
view's first load on a slow link fetches the panels on screen first: their
antennas' strips for every part, then the other antennas' (two strips per
part, all channels). The choice (all antennas, or which first group) is kept in
localStorage per view for 7 days and followed by later loads and the early
download, so they ask for the URLs this browser already holds. Strips older than
2 h come several to a request (`src/lib/stripGroups.ts`) and are kept by the
page in the Cache API (`src/lib/stripStore.ts`). A page at `127.0.0.1` or `localhost`
downloads strips under both names (`STRIP_LOOPBACK_NAMES`, 5 at a time each):
browsers allow six connections per host name, and one tunnel carries both. It
also downloads strips through extra SSH tunnels on local ports 18062-18065 when
`scripts/casm-monitor-tunnels` has opened them and they reach the same server;
the status line then shows `N extra connections`.
While another page is shown, a tab whose browser opened a dynamic spectrum
within 7 days downloads the views recorded there (at most 2, most recent first:
snapshot, tables, strips) under the prefetch pacing, and refreshes them only
while the tab had input within 30 min. Prefetch yields to every page's requests:
`src/lib/foregroundActivity.ts` counts each `fetch()` until its body ends
(resource timing) and every finished image or script; prefetch reads use
`quietFetch`. Strips persist across reloads in the page's own store (joined
requests) or the browser's HTTP cache (single, immutable replies). A hidden
tab goes on with what the page wants for at most 10 minutes (`STRIP_AWAY_MS`) and
reads nothing newer; failed strips are tried again after 5, 15, 30 and
then every 60 s, and at once for a new table, a shown tab or a restored network.
Settings are in `components/vis/stripSettings.ts` and take effect after
`npm run build`: `PAGE_WATERFALLS='tiles'` reverts to
server-drawn tiles, `STRIP_PREFETCH=false` stops the idle download of the other
correlation mode, `STRIP_EARLY_PREFETCH=false` stops the download from other
pages (`STRIP_EARLY_REFRESH_MS`, 15 min, renews it; `STRIP_EARLY_VIEWS` 2,
`STRIP_EARLY_INPUT_MS` 30 min, `STRIP_FAMILY_*` the record), `STRIP_SCREEN_FIRST=false`
loads all antennas together (`STRIP_FIRST_MARGIN` 0.1 viewport heights,
`STRIP_SPLIT_MIN_PARTS` 4, `STRIP_SPLIT_MAX_RATE` 4 MB/s: the split only below this measured rate of one connection),
`STRIP_EXTRA_TUNNELS=false` stops the extra-tunnel probes (`STRIP_EXTRA_PORTS`,
`STRIP_EXTRA_CONCURRENCY` 3 per port, `STRIP_PROBE_*`), `STRIP_TOTAL_CONCURRENCY` (10 foreground strips
over all origins), `STRIP_PREFETCH_IDLE_MS` (10 s) and
`STRIP_PREFETCH_BYTES_PER_MINUTE` (6 MiB) pace both prefetches, and the 384 MiB strip cache
and 32 MiB hover cache are set there. `MATRIX_WATERFALLS='tiles'` returns All
pairs to server tiles; `MATRIX_STRIP_BYTES` (576 MiB: 17 antennas at 24 h; a
larger matrix is drawn from server tiles with a line naming the antenna count,
offered window or Phase that would load strip by strip), `MATRIX_CACHE_BYTES`
(640 MiB strip cache while All pairs draws from strips; when it stops, its kept
strips are released and the cache evicts down to 384 MiB at once, whichever of
the page's strip users unmounts first) and
`MATRIX_FILL` (`'columns'`: column by column after the newest two hours) set
its bound and order; `MATRIX_CONCURRENCY` (2) caps its strip downloads over all
origins on a link measured at `MATRIX_CAP_RATE` (4 MB/s) or faster, so another
viewer's strip view keeps half the server's strip threads. `LIGHT_SNAPSHOT=false` reads the snapshot with spectra in
strip views too; `SPECTRUM_PREFETCH=false` stops the read of the Spectrum
view's snapshot from a strip view (quiet prefetch work, at most once per 15
min, `SPECTRUM_PREFETCH_MS`; `SPECTRUM_PREFETCH_START='frame'`, the default,
starts it in Dynamic spectrum once the frame is drawn and no snapshot read or
strip download runs, `'idle'` after the prefetch idle time under the byte cap;
All pairs always uses the idle rule and waits for the matrix);
`PAUSE_HIDDEN_STRIPS=false` lets a dynamic view still drawn after a switch to
another view keep downloading strips. A snapshot read the page no longer needs
(a quick switch of view) is cancelled unless another reader shares it
(`useCachedResource(..., {abortable: true})`, `ReadCache.read(..., signal)`).
Check with `node --test tests/visibility-strips.test.mjs tests/strip-early-prefetch.test.mjs tests/strip-tunnels.test.mjs tests/strip-split-rate.test.mjs tests/strip-families.test.mjs tests/strip-matrix.test.mjs tests/strip-matrix-hooks.test.mjs tests/read-cache.test.mjs tests/provisional-inputs.test.mjs tests/playback-buffer.test.mjs tests/strip-sketch.test.mjs tests/link-flow.test.mjs tests/history-strips.test.mjs tests/history-hook.test.mjs`
(`strip-matrix-hooks` and `history-hook` run the hooks with a fake React, `tests/fake-react.mjs`, and a fake server),
`scripts/check_strip_waterfalls_browser.py`, `scripts/check_history_browser.py`,
`scripts/measure_strip_first_screen.py` and
`scripts/measure_strip_extra_tunnels.py` and
`scripts/measure_strip_multi_client.py`; contract in
[page waterfall strips](../docs/visibility-playback.md#page-waterfall-strips).
The processing bar directly above the plots and above All pairs
(`components/vis/ProcessingBar.tsx`, reasons and line order in
`processingBar.ts`) holds, in processing order, **Night template**,
**Fringe-stop** (Off, Sun, Cyg A, Cas A; Off is `reference=raw`) with
**Subtract delay model** nested under it, and **Source elevation** set apart.
The top block keeps Correlation, Reference, Quantity, View and Time & scales.
Operator lines sit under the bar: night window, source elevation, delay-model
fit window, elevation strip legend. Disabled controls keep their reasons; focus
order follows the visual order (`tests/processing-bar.test.mjs`,
`scripts/check_processing_bar_browser.py`; contract in
[processing bar](../docs/visibility-playback.md#processing-bar)).
**Subtract night
template (crosstalk)** has **Mean** / **Median** and **Night window: Auto**
(**Set…** a PT window, **Back to auto**). Subtraction asks the strip tables
(and the All pairs tile batches) for cross values minus each pair's
per-channel night template (`night=auto|START,END&night_estimator=mean|median&night_inputs=<every antenna of the view>`);
off by default, kept in the tab's controls, disabled with its reason in
Autocorrelations, in Spectrum and with `PAGE_WATERFALLS='tiles'`. The pieces
do not depend on the hosting page: `components/vis/nightTemplate.ts` (query,
identity, labels such as `|V - night mean|`, the operator line naming the
window, the window form), `components/vis/NightControls.tsx` (the controls)
and `components/vis/processingTitles.ts` (heading, panel, colour-bar, zoom,
All pairs and options-summary titles; without processing they read as
before; in All pairs they name the matrix as drawn, which `PairMatrix` reports
through `onProcessing`, and a clicked cell's processing comes with `onSelect`).
A restored choice is validated (`restoreNight`; strip records with
`validWindow`/`validEstimator`); a set window the server reports as older than
the retained data falls back to Auto with a one-line notice, and the early
download never asks for a set window. `NIGHT_TEMPLATE=false` in `stripSettings.ts` hides the controls and no
request then names `night`. Plain, mean and median strips have their own URLs,
so caching, coverage, limits and the strip record keep them apart; switching
Mean and Median keeps the drawn picture until the other one is final; autos and
the All pairs diagonal are never subtracted. Tests:
`tests/night-template.test.mjs`, `tests/processing-titles.test.mjs` and the
night cases in `tests/strip-matrix-hooks.test.mjs`; contract in
[night template subtraction](../docs/visibility-playback.md#night-template-subtraction).
The fringe-stop select lists Off, Sun, Cyg A and Cas A
(`processingTitles.FRINGE_SOURCES` and `REFERENCE_LABELS`, names from
`lib/sourceLabels.ts`, which the Calibration tab's source list also reads); the
History viewer and saved-product renderer label the same references as Raw and
`<source> fringe-stopped`. For Cyg A
and Cas A a line under the bar adds the source's elevation over the window from
the snapshot's `reference_altitude` (`altitudeLine`), with the times below the
horizon; contract in
[fringe-stop references](../docs/visibility-playback.md#fringe-stop-references).
**Subtract delay model** (Off, Linear, Per-channel phasor) removes a delay
model fitted over 60 min around the source's latest complete transit, after
fringe-stopping (`delay_model=linear|phasor` on strip tables and All pairs
batches). It is disabled with `Choose a fringe-stop source first` while the
source is Off and with the night template's reasons. It applies to Phase, Real
and Imag; |V| uses the strips without it and asks for nothing. The pieces:
`components/vis/delayModel.ts` (choices, reasons, query, identity, titles
`· linear delay model subtracted` and `· per-channel phasor subtracted`, the
operator line naming the fit window in PT and UTC, integrations, Sun
elevation, the 420-430 MHz band left out and the count of doubtful baselines;
the footer marks `delay fit low quality`, `delay at search limit` and `no
delay fit`, the All pairs `!` and the hover and zoom line `Delay fit X ns, r²
Y` in the orientation shown). Model and fit window are in every strip URL, position key, strip record
and All pairs batch, and every table and batch names the view's antennas in
`delay_inputs`; the early download asks for a delay variant only for a view
recorded with one. A refused table (422, or a night template refusal, 404
`Night template unavailable: ...`) is asked again only for another URL or view,
or on Refresh (`tableRefused`, `StripTables` `kept`). Tests:
`tests/delay-model.test.mjs`; contract in
[delay model subtraction](../docs/visibility-playback.md#delay-model-subtraction).
**Source elevation** (on by default, tab state) draws a strip under each
dynamic spectrum raster (live panels,
expanded panel, All pairs cell zoom), between the raster and the time labels
in the raster's column: Sun, Cyg A and Cas A elevation from 0 to 90 deg, from
the 5 min samples of `GET /api/science/sky-events` (whole UTC days, at most 8
replies held). 30 px high in panels, 24 px when the raster is under 320 px,
40 px enlarged; curves, horizon line and ticks only, no names (the legend
swatches and the hover identify the curves). The hover readouts add the
elevations at their time. Off draws as before and asks
nothing; disabled in Spectrum. A failed read keeps each strip's height with
nothing drawn and is tried again once per new snapshot. Pieces:
`components/vis/skyEvents.ts` (span, request, interpolation, paths),
`ElevationStrip.tsx` (strip, axis ticks, strip hover, legend),
`rasterPlace.ts` (the raster's placement, shared), `elevation-strip.css`.
Tests: `tests/source-elevation.test.mjs`,
`scripts/check_source_elevation_browser.py`; contract in
[source elevation strip](../docs/visibility-playback.md#source-elevation-strip).
Visibility **History** opens a paused full-window viewer directly, carrying those
selections into 24-hour/48-hour/week periods, end date, all four quantities, all layouts
and an adjustable reference antenna. Spectra advance saved integrations;
dynamic spectra and the upper triangle slide a separate fixed panel window.
`VisibilityPlayback.tsx` is the window, `useHistoryStrips.ts` reads one board's strips
and `VisibilityDynamic.tsx` draws them, with no per-frame image fetch. The picture of
every 4th integration comes first. Changes keep the last picture until the new one is here;
reference changes preserve the timestamp and pause.
Saved UTC/local/LST and the shared zoom/download viewer remain available.
Visibility-only speeds extend to 32×, with full-movie and remaining-time
estimates from saved frame counts. Rates do not change averaging or skip samples.
The expanded baseline has its own playback controls; it retains zoom across
loading and returns the array to the same time, paused. Download pauses first.
See [visibility playback](../docs/visibility-playback.md) for limits and estimators.
`/snaps` opens white full-band spectrum panels in compact SNAP order, with
station order/grid, a prominent all-12-ADC switch and expanded 30-day power trends.
Spectrum panels share the visibility autos' 324:192 aspect ratio at every width
and zoom level; the companion history trend retains its compact strip layout.
Its default and green borders follow inspected nonzero slots in the latest
recorded deployed CB weights, not layout intent. All wired inputs remain in
the nearby layout and Overview map. SNAP status/read-details include board IPs.
`/cands` adds Browse/Classify with named independent reviewers, class-coloured
badges, fixed queues, six label shortcuts, optional RFI details, undo and JSONL
export. Saves use the separate annotation API; the event-detail page links to
Classify instead of writing legacy pipeline labels. The reviewed PNG has a
checksum-bound URL; the next two plots and metadata prefetch with a bounded cache.
Labels advance after durable save by default; RFI opens optional descriptors and
**Save RFI & next**. Failed saves never advance. Candidate/badge refreshes run every
five seconds while visible; incoming candidates leave the active queue fixed.
See `docs/candidate-annotations.md` for storage and verification.

`/cands` shows 12 recent saved plots by default (6/12/24/48 selectable), a compact
searchable right sidebar with show/hide toggles, and the shared image zoom.
All spectrum panels share 374.9-500.1 MHz and a full-data power scale. The default
display is dB re 10⁻¹⁰ native power units. Scale/reference controls are removed.
Live is the default. **History** opens a paused full-window grid directly, with
day/48-hour/week presets, play/pause, speed, seek and Loop. `SpectrumClocks`
shows UTC, OVRO local and mean LST together in the playback header, historical
frame header and spectrum zooms. All use saved timestamps; LST is supplied by
the backend's existing offline Overview clock, not calculated or fetched per
animation step. The Plot timestamps selector affects captions/timeline labels.
`SnapPlayback.tsx` pins the sequence and shared full-data axes, prefetching
selected inputs in 12-frame packed batches. Two batches are retained; closing
cancels requests. `snapPlaybackModel.ts` validates/decodes float32 transport and
implements time/grid helpers. All 4096 channels remain separate. Memoized
`SnapPlot` traces avoid rebuilding on prefetch completion; the playback clock
includes render time in its frame interval. Compact playback panels fit the
viewport, while ordinary/expanded spectra retain the autos aspect ratio.
**Open this read** opens the selected frame's comparison/trend inspector, retaining
the UTC calendar, within-day slider and read/day arrows. Closing the viewer alone
leaves the previous Live/saved-read selection unchanged.
Optional **Compare with…** defaults to the preceding saved read and adds an
orange comparison overlay. Trend points open saved
spectra. Missing boards stay blank, and current wiring labels remain explicit.
The latest-spectrum check reserves amber/red for level/broad-shape/zero changes;
fine-channel variations are collapsed neutral details, and missing evidence
stays unknown. Entry clicks open the exact median reference and difference plot
without changing the history selection. See
[history and change rules](../docs/snap-history.md). Collection is unchanged. Power limits cover
every finite displayed channel with padding, including narrow peaks. They update
with each saved spectrum or selection change; compact and expanded views match.
The preferred ceiling is 65 dB, expanding above real peaks with 1 dB of
headroom rounded up to a 2.5 dB step. No channel is hidden to meet that ceiling.
SNAPs and Overview show independent Streaming/PPS boxes from saved evidence.
Live SNAP spectra (`/api/snap-workspace/spectra`) load at once, without waiting
for the acquisition status. A newly finished read job forces one re-read; the
previous spectra stay visible while it loads (`src/lib/snapLiveSpectra.ts`).
Five seconds after another tab opens, an idle callback reads the live spectra
once into the session read cache (about 0.5 MB for 10 boards), so
SNAPs opens with data and then revalidates. It is skipped on Visibilities and
SNAPs, under Save-Data and on 3G or slower links; failures leave no error.
`/antennas` retains the legacy URL but no longer appears as a SNAP submenu.
See [SNAP views and acquisition status](../docs/snap-spectra.md); hourly collector
activation remains separate from the preview build.
`/injections` is **Injections**: paired count/recovery panels for S/N, DM and
width; injected-versus-recovered S/N; a width heatmap; recovered S/N ratio and
DM error distributions; and separate T1/T2 miss reasons from saved records.
The three coverage cards lead, followed by a two-column measurements grid,
miss reasons and the trial table. There are no duplicate S/N recovery panels,
confidence intervals, S/N-time plots or width-DM plots.
The default is rolling 24 hours, with 48-hour, week and 30-day tabs and local/UTC
labels. All plots have live numeric hover, inline box zoom, new axis ticks,
pan/back/reset and download. Zoom pins data; reset resumes live updates.
Inspect mode lets points, parameter/measurement bins and reason bars select trials. It reads the existing
ledger every minute while visible and starts no jobs or Slack
actions. Search does not load or display injection diagnostics. See
[Injection diagnostics](../docs/injection-diagnostics.md).

`/search` is **Search (T1)**, with white Matplotlib figures, labelled count
scales and the shared click-to-zoom viewer. Zoom pins the image and interval;
it does not query or rebin data. Hover over any of the five panels to inspect
the saved count and its time, stream, beam, DM bin or width index. Hover works
in the page and enlarged viewer, without another data request. Values and
axis geometry stay pinned to the displayed image during refresh. Missing
coverage stays distinct from zero; partial counts carry a warning.
Stream cards wrap on smaller screens.
Its **Search configuration** card has one row per setting in two compact
headerless tables. The mask has separate status, frequency and
channel rows, with no bar graphic. SumThreshold RFI has an ON/OFF badge.
All streams share one display with no selector. **Details** keeps sampling,
boxcar trials and last-check times; the per-stream table only appears for
differences or unavailable reads. Raw parameters remain available in the API.
White backgrounds use black text and green badges. The two columns stack on narrow
screens. This card remains current when the plotted interval is historical.
It polls saved evidence, never contacting the correlators from a page request.
See [configuration API and freshness](../docs/api-search.md).
`/cal/compare`, `/cal/transit`,
`/cal` and `/sources` expose their respective scientific workflows. Existing
candidate/event routes remain available. The old monitor and T3
web units are retired. The current workspace uses the preview unit.
The old
`/imaging` frontend route is removed; scientific code and backend artifacts remain untouched.

The scientific controls select baseline pairs, quantity, reference, date/time and
frequency interval. Cached overview/explorer plots load automatically and refresh
every two minutes in rolling mode while visible. Day/range selections pause rolling;
Live restores the past 24 hours. Native reads and comparisons remain explicit.
No interactive Plotly widget or whole-array/raw-data fallback runs silently. Every new scientific view
provides its image, numerical product and metadata downloads where supported.
Saved investigations copy immutable plot pixels and preserve the selected data
and processing. Workspace queue refresh retains newly seen injection misses
locally; an explicit request changes `queued` to `requested`, not `running`.
There is no agent executor or Slack integration.

The interface uses a black background. Readiness leads with non-OK checks, then
disk capacity and observation/data-flow checks; detailed measurements are collapsed.
OVRO local (PDT/PST) is the default selection/plot clock; UTC is optional.
Hella DM plots use logarithmic spacing over 10-1000 pc cm^-3. The bottom
histogram shows linear counts per existing log-spaced bin. The width histogram
shows indices 0-6 with integer ticks. The 0-10 DM bucket and spare width bins
remain in stored/API evidence but are omitted from these figures. Recorded counts and
search configuration are unchanged. White figure surfaces match Visibilities;
the surrounding application stays dark. Search retains rolling 24-hour
coverage with five-minute refresh and separate zero/missing-coverage colours.

T1 emitted candidate distributions and raw-peak cap warnings have different
evidence. The fork's clustered output count cannot measure its pre-clustering
10k cap. Coverage and bounded log-tail limits must stay visible. Missing data,
missing artifacts and failed requests must not become zero counts or flat spectra.

Calibration uses a separate persistent worker with explicit offline actions.
The Solve & inspect view reuses the visibility-style antenna/SNAP
layouts, white native-channel curves and dynamic spectra. Processing ends at
SVD-corrected phase, not a fitted straight-line delay. Amplitude schemes and
their formulas are in Antenna weights; these are diagnostic experiments, with
Uniform still used for generated products. Expanded plots share zoom/download.
`check_calibration_inspector_browser.py` tests the saved September 30 example
without posting jobs; detailed science semantics are in the calibration manual.
Solving, grid generation and scientific review are distinct. Local/UTC time
controls and the API are documented in [Calibration workspace](../docs/calibration-workspace.md).
Upload is dry-run-only, with live requests blocked server-side. The sky view
uses schematic ellipses over saved beam positions and exact source tracks;
scientific grid placement stays exact. **Get latest spectra** submits the existing
SNAP diagnostic job through the protected atomic queue helper. The
production worker retains serialization and cooldown; no parallel reader exists.
Acquisition times, overdue status and job state are distinct from display refresh.
Navigation performs no acquisition. Operational injection/dump, deployment and
restart-default changes remain disabled. Calibration comparison starts with a
verified reference product and matched local-clock windows, not two blank ranges.

## Implementation pointers

Source history has two groups of buttons: folded pulsars (B0329+54, the default,
B1133+16 and the Crab pulsar) and sources in the visibilities (Sun, Cyg A, Cas A
and Tau A). A pulsar shows the saved fold of each detection of the array as it is
now, with its S/N, time, beam and antennas (`lib/foldText.ts`). Earlier dates and
non-detections are lines of a table. The others use a stationary beam at transit,
±2 hours, and show one chart per polarization with a line per day
(`components/TransitCurves.tsx`): the median over the native channels. Under it
stands the dynamic spectrum of the chosen day at every channel; `transitHours`
gives the curve the time edges of that picture, and the plot margins of both are
the same (70 px left, 14 px right), so they line up. Negative cross-power and missing
data are retained. These are tests of visibility phasing with the current
calibration, not hardware-weight readback.
Completed windows are capped at three per source and cached in browser storage;
switching sources preserves figures and pending reads. The server computes a
transit in the background; a row with `ready: false` is not asked for. Only the small catalogue
polls, every five minutes while selected. The calibration follows uploaded
weights through the deployment ledger, never a newly generated trial file.
The title/location scale up to 68/25 px on desktop. Overview, Visibilities and
SNAPs share larger green/blue antenna keys on white layout cards, with dark
navigation and compact controls. Operational SNAP safety details stay in docs;
failed/stale reads and missing history remain visible.
The unified tab row is text-only, with muted navy surfaces and a light selected
underline/border. Visibilities and SNAPs use a shallower header and wide,
compressed north-up maps, keeping the first plot row near the top. Less-used
visibility controls and detailed SNAP status are expandable. SNAP status chips
are white, with separate coloured Streaming/PPS labels and readable UTC times.
Keyboard focus, touchscreen target sizes and reduced-motion behavior remain.
Background refresh keeps completed plots at full contrast and clickable. A
small Updating label appears after 500 ms. `RefreshState.ts` decodes replacement
rasters before committing their accompanying labels/times and preserves the
previous view on failure. Matrix refresh waits for the full selected triangle;
its first load can still show partial progress. Status and membership poll every
30 s with a separate 120 s maximum response age; actual measurement-age limits
and failed-read warnings remain active. No acquisition cadence changed.
`scripts/check_refresh_stability_browser.py` verifies delayed/out-of-order reads,
image failure, zoom retention and health expiry using browser-only fixtures.
Hourly spectrum reads now also run the getter-only cross-board PPS check under
the existing lease. The page only polls saved results. **PPS timing** compares
fresh advancing timestamps with SNAP 0. For all four current boards, both readings
from −2 through +2 ticks inclusive are green, including 0. The saved reference
remains 0/−1/0/−1; the range is relative to SNAP 0, not to those offsets. Larger offsets or
stopped PPS are red; failed/stale/incomplete reads are Unknown. Overview uses
the same colours, and both measured offsets stay visible. The strict API result
and saved baseline remain unchanged; green does not assert sample-exact alignment.
See [source-history API](../docs/api-commissioning.md#sun-cyg-a-cas-a-and-tau-a-visibility-history).

For real documentation screenshots and a bounded service CPU/RAM sample, run
`scripts/capture_monitor_docs.py --output /path/to/screenshots` with the
offline Python environment from the repository root. It captures loaded live
views, never fixture responses or calibration/acquisition jobs. The resource
report, `measurements.json`, records process, disk and file system details of
the host: keep it outside the repository and copy only reviewed screenshots
into `docs/screenshots/`. See
[resources and storage](../docs/resources-and-storage.md) for paths and limits.
For README screenshots only, add `--screenshots-only`; this captures the
current dashboard and a small image-hash manifest without resource sampling,
hardware acquisition or Calibration actions. Images are decoded before capture.

Returning to a tab can restore an already decoded plot on the first render.
`RefreshState.ts` keeps at most 32 successful images and 64 MiB of decoded-pixel
storage in an in-memory LRU. It is cleared on full reload. Failed or aborted
decodes are never cached. A new image still decodes before its pixels, labels,
axes and hover data replace the preceding complete view. Health checks keep
their existing refresh and expiry rules. A cached Overview visibility plot
also skips the render debounce. Check this with
`node --test tests/prepared-images.test.mjs tests/read-cache.test.mjs` and the
repository's `scripts/check_search_week_browser.py` and refresh browser scripts.

- `src/App.tsx`: current reachable routes; do not infer bundle use from legacy
  source files merely remaining in the tree.
- `src/workspace.css`: current dark tokens, layout and controls, loaded after
  the retained base stylesheet.
- `src/components/Workspace.tsx`: range controls, plot/download presentation and
  saving investigation selections.
- `src/pages/SciencePage.tsx`, `T1Page.tsx`, `ReviewPage.tsx`,
  `SnapWorkspacePage.tsx`, `CalibrationWorkspacePage.tsx`, `TransitPage.tsx` and
  `SourceHistoryPage.tsx`: operator workflow pages.
- API contracts: [science](../docs/api-science.md),
  [search/review](../docs/api-review.md),
  [commissioning/source history](../docs/api-commissioning.md).

`src/calibration.css` scopes the Calibration layout. Its acceptance script is
`scripts/check_calibration_browser.py` (desktop/tablet/mobile overflow, disabled
upload, recorded-reference import and no browser errors).

Run the repository's `scripts/check_workspace_browser.py` against the isolated
backend for desktop/mobile overflow, route, scientific-render and safe-request
checks. Browser checks are not proof of scientific usefulness or calibration
validity; compare the selected plots and their provenance with trusted workflows.
