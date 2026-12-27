# Visibility history playback

## Live visibility workflows

### Add bandwidth over SSH

Extra forwards can speed up waterfall downloads when the link limits
throughput per TCP connection. Set `CASM_PRIMARY_HOST` to the SSH destination
for the configured monitor. Open the main forward from your laptop.

```bash
ssh -N -L 8061:localhost:8061 "$CASM_PRIMARY_HOST"
```

In another terminal, with the same destination set and the
[`casm-monitor-tunnels`](../scripts/casm-monitor-tunnels) script copied to
the current directory, open three extra forwards.

```bash
sh casm-monitor-tunnels start "$CASM_PRIMARY_HOST" 3
sh casm-monitor-tunnels status
```

Open Visibilities on the main forwarded port. The page reports the number
of extra connections after each reaches the same monitor instance. Choose
one to four extra connections on local ports 18062-18065. If a forward
fails, display strips fall back to the main connection. Numeric hover and
operational requests use the main connection. Multiplexing through a jump host can put
the forwards on a single TCP connection and remove the speed benefit.

```bash
sh casm-monitor-tunnels stop
```

### Remove crosstalk

Open **Visibilities**, choose **Cross-correlations** and select
**Dynamic spectrum** or **All pairs**. Above the plots, enable
**Subtract night template (crosstalk)**. Each cross pair subtracts its
per-channel complex template before fringe stopping or display conversion.
**Mean** uses the mean of the samples. **Median** reduces the effect of RFI
bursts in the reference window. Channels with insufficient samples stay blank.

**Night window: Auto** selects a quiet window. Use **Set…** to choose a
60-minute to 3-hour reference in Pacific time, then compare the result with
subtraction off. Choose a window from the same layout as the displayed data.
Inspect the window, integration count and source elevations below the controls.
The option applies to live cross-correlation waterfalls and their enlarged
views. Dynamic spectrum needs the strip waterfall renderer. Autocorrelations,
Spectrum, History and the stored samples stay intact.
[Template details](#night-template-subtraction)

To inspect phase evolution, open **Fringe-stop source** and choose **Sun**,
**Cyg A** or **Cas A**. In a cross waterfall, you can then select **Linear**
or **Per-channel phasor** under **Subtract delay model**. Compare **Phase**
with the correction off and inspect the fit window and quality line.
Signed north-south and east-west distances in the cross-correlation headers
give the plotted baseline. Turn individual source curves on or off with
**Source elevation**. The same curve selection appears in expanded plots
and downloaded PNGs. [Delay model details](#delay-model-subtraction)

To check raw strip parity against an earlier preview, use two existing local
forwards to instances that read the same store. Run this from
`packages/casm_monitor`.

```bash
python scripts/check_night_mean.py --base http://localhost:8088 \
  --compare-off http://localhost:8089
```

## Open and play history

Open **History** from the **Visibilities** tab. The viewer opens paused at the first
integration of the period and draws at once: first a picture made of every 4th
integration, then every integration over it. The status line says how far it is
(`Every 4th integration drawn, filling in the others · 19 of 79 parts`). Every
frequency channel is there from the first picture on. Colours settle in at most
two steps: when the panel window is here, and when the period is. Play, step and
scrub at any time; a part that is not here yet shows the loading shade, and Play
waits only for the boards on screen. Closing returns to Live, the default;
opening history stops the array page's minute refresh. The player initially
uses the selected antennas, reference, quantity, band, processing, arrangement,
spectrum statistic and panel window. The initial period is the last 24 hours
ending at the saved snapshot, not the browser clock. Period buttons follow actual saved coverage.
Longer presets appear only when their full duration is covered. **Available data** selects a partial remaining interval.
The current three-day native retention does not offer 96 hours or Last week.
A saved unsupported preference falls back to the first available period before loading arrays.
Select a UTC end date to inspect earlier data; historical dates end before the following midnight.

Play/pause, previous/next integration, timeline, 0.5-32× speed and Loop operate on
saved integrations only. 1× is one integration per second of playback, not
real time. The speed menu includes an estimated full-movie duration based on
the actual saved frame count; the adjacent label estimates time remaining.
Loading or slow rendering can extend both estimates. Faster speeds still
visit every saved integration; SNAP playback speeds are unchanged.
For example, 1,258 integrations spanning 48 hours take about 5m15s at 4×,
1m19s at 16× or 39s at 32× before overhead.
The controls and plot footers explicitly show frequency resolution and integration
time. Playback speed changes screen timing only. The header shows saved UTC,
OVRO local and mean LST simultaneously.
LST uses the same offline Astropy/OVRO convention as Overview. If unavailable,
it is labelled unavailable. No time samples are synthesized across gaps.

History inherits the current live antenna selection, including All wired or a
manual subset. The normal live preset follows deployed beamforming membership.
A new choice keeps the last picture on screen, with its own times and labels,
until the first picture of the new one is here. A cross spectrum does not load a
waterfall or an extra day; the panel window before the period is loaded only for
window means and dynamic spectra.

What is likely to come next loads ahead, after everything on screen: the first
picture of History itself while the live page is idle or the pointer is on the
**History** button, the other quantity (phase for |V|), the day before and the
other periods. The browser keeps the parts it received, so a shorter or longer
period, a later end and a return on another day download only what is new.

History goes on loading when nobody looks at it: in a hidden or covered browser
tab, and after the window is closed or left for another monitor page (there one
download at a time, after that page's own reads). It ends when everything the
open view wants is here, or after 10 minutes (`STRIP_AWAY_MS`), and it reads no
newer data meanwhile. Playing pauses when the tab is hidden. A suspended browser
or sleeping laptop cannot continue. Loading panels show the quiet,
source-labelled [Fun facts](loading-facts.md), including enlarged playback. Figures are currently
disabled; the text wraps without a lone final word and adds no image requests.

## Plots and references

- Autocorrelation **Power** defaults to **Power (dB)**, with **Linear** available
  in the grid and enlarged player. Power is the real auto diagonal, not the
  modulus of a potentially negative sample. dB is `10 log10(P / 1 count)` after
  native-power averaging. Non-positive values are blank only in dB. Spectra,
  dynamic colourbars and downloads share the choice, including live views.
  Axes say **Power (dB)** and hover values use **dB**, in live, history and zoom;
  the reference convention is documented here rather than repeated on plots.
  Changing units pauses at the same saved time and reuses the loaded data.
  Phase, signed components, cross-correlations and the all-pairs matrix retain
  their existing units/scales.
- Spectrum: one integration, or an explicit rolling-window average. Magnitude
  averages magnitudes; Real/Imag average complex values; Phase is the angle of
  that complex mean. Exact-zero phase is undefined. The UI reads the native cache:
  3072 channels at 30.517578125 kHz across the production band.
- Dynamic spectrum: a moving panel window ending at the saved playhead. Its
  duration is independent of the playback period. Every native frequency channel
  and saved 137.438953472-second integration is retained. Dark pixels mean missing/undefined values.
- All pairs: every pair of the array in one zoomable map, the map of the live
  page ([below](#the-all-pairs-map)). With 2D cells the period runs across each
  cell and a line marks the cursor; with 1D cells the spectra follow the cursor.

Compact panels use at most four columns in plank order, with a 300 px target
minimum width and 240 px minimum card height (October 5). Narrow screens use
fewer columns; the grid scrolls instead of shrinking dynamic spectra to fit.
Previously the viewport-fit rule could choose six columns on a wide, short
screen. The live compact view remains up to three columns; it was not changed.
SNAP order retains its viewport-fit sizing and sorts by
the dated layout's SNAP/slot/ADC fields. Station grid preserves empty and hidden
positions. The expandable antenna map distinguishes current recorded
beamforming members from other wired inputs; it is not historical membership.
On a provisional layout with positions it is the map of the live page
([map](api-science.md)), without the signal levels, which are only for now.

For reference R, cross panels show V(target, R), including R's auto if selected.
Changing reference pauses, preserves the selected timestamp and options, and
loads the new baselines. Old-reference plots are never shown under the new
reference label. Ordering and display-unit changes use the loaded data.
Raw and fringe-stopped toward the Sun, Cyg A or Cas A are supported
([fringe-stop references](#fringe-stop-references)). No calibration or normalization is
silently applied; the night template is subtracted only when the operator ticks
it ([night template subtraction](#night-template-subtraction)). Live and history default to native channels, including dynamic
spectra and matrix tiles. Labels state channel width and integration duration.
The native cache retains three days. Presets use saved metadata and the safe
retention boundary. Expired native data stay unavailable in the playback view.
A movie also leaves out shards that retention deletes within the next 30 minutes,
starting at the following 32-integration grid boundary (`retained_start`). The
notice, period buttons and gap list use that boundary. The oldest retained edge has a 30-to-103-minute margin under normal retention,
depending on the grid phase. Newer chunks remain retained for longer. After that margin, the oldest
parts can return 410; the browser then reads the table again, which starts later.
A gap list gives times and durations between saved integrations.

Auto-power spectra now have a visible **Y-axis** choice in the history grid and
enlarged antenna view (October 26):

- **Fit each antenna** fits each displayed spectrum independently. Its range
  follows the current integration or rolling mean, including every finite value
  that can be plotted in the selected units. dB excludes non-positive power.
- **Shared across antennas** uses one range across all selected antennas and
  keeps it fixed through history. It spans their saved per-antenna limits.
- **Fixed through history** retains the original default: a separate range for
  each antenna, fixed over the saved sequence.

The choice survives closing/reopening history within the page session. A change
pauses playback at the same timestamp and resets any manual spectral zoom.
Both Power (dB) and Linear support it. Axes, hover and downloads use the selected
range; power values and normalization do not change. Switching ranges reuses
loaded data and does not read the store again.
Live plots, cross-correlations and dynamic colour scales are unchanged.

Other axes stay fixed through the sequence. Fixed spectrum limits include all finite values
in the playback period and preceding context, with padding; signed quantities
have symmetric limits and phase is −π to π. Dynamic amplitude uses fixed
2nd/98th percentiles, signed colours fixed symmetric 98th-percentile limits,
and phase the fixed cyclic scale. The browser counts them from every 4th integration
of the period (`MovieScales`). A drawn spectrum that passes the axis widens it,
so no line is cut. Colour clipping is a display scale, not data normalization.
Colourbars remain labelled.

Click any panel or matrix cell to pause and open the shared zoom/download viewer.
The enlarged auto view labels its antenna once. Cross-correlations identify both antennas.
The enlarged baseline has Play/Pause, speed, Loop, single-frame steps and its own
timeline. Only that plot is drawn while it is open; the array grid resumes at the
same saved time, paused, when it closes. The zoom stays open at the selected
magnification while loading or seeking. Download pauses playback first so
the saved title, clocks and pixels describe the same integration, and is disabled
until that frame is here. The loaded parts are reused.
Box zoom, Pan, Back and Reset ranges redraw the selected plot locally, including
its ticks and hover mapping. A range drag pauses playback. An explicit dynamic
frame change resets its time/frequency range to the new moving window; spectral
frequency/value ranges remain available while stepping. Colour limits and
cached sample resolution do not change. Zoom does not request another day's
history or start a science render. A hover reads the exact values of its pair and
part once; subsequent hover/range changes reuse them.
Enlarged dynamic spectra retain their 16:9 frame during playback and display
zoom. Short windows scroll rather than compressing the plot vertically. This
restores the proportions before the October 5 viewport-height override; the
compact/SNAP/station grids and candidate classifier are unchanged. Regression:
`scripts/check_history_plot_aspect_browser.py`.
The enlarged view retains the saved clocks, axes and colourbar.
The detailed baseline inspector and its stored-pair navigation buttons have been removed.
Inspect data directly in the inline or enlarged plots, including history playback.

## Read-only API and budgets

`GET /api/science/array/history` reports saved start/end timestamps, integration duration and the safe `retained_start` boundary.
The browser reads this metadata before choosing a period; it does not scan native array files.

`GET /api/science/array/history-strips` gives the History window everything but the
values: `inputs` (at most 32), `mode=auto|cross|matrix`, `reference_input`, `reference`,
`span_days`, `window_hours`, `include_context`, `end`, `fmin`, `fmax`. The reply is a strip
table ([page waterfall strips](#page-waterfall-strips)) over the whole period and the
panel window before it, with the period's description under `movie` (first
playable integration, saved LST, gaps, geometry, notes). Its strips and sketches have
the same addresses as those of the live page, so a part that either has read
serves both. The table is 32 kB on the wire for one board and 24 hours. The
server keeps 64 encoded tables (`HISTORY_ENTRIES`).
All boards of one window share the list of data files: it is read once and kept
for up to 60 s (`HOLD_ROWS_S`), and every use checks it against the saved rows
(5 ms for a day), so a rewritten file shows at once.

The older movie endpoints below (`playback`, `playback-ready`, `playback-chunk`) stay
for API clients and for pages opened before this version. The History window no
longer uses them.

`GET /api/science/array/playback` accepts comma-separated packet `inputs`,
`mode=auto|cross|matrix`, `reference_input`, `reference=raw|sun|cyg-a|cas-a`, `span_days=1|2|3|4|7`,
`window_hours=0.1..24`, `resolution=full|avg8`, optional Unix `end`, MHz `fmin`/`fmax`,
and `include_context` (default true for API compatibility). Latest-spectrum movies
set `include_context=false`; fixed-scale preparation then skips the preceding day. The response
(`version: 2`) gives timestamps, dated geometry, pair direction, frequency axes,
scales, saved LST and a `chunks` table. Each entry is `{first, count, url, v}`:
`times[first:first+count]` are read from `url`, and `v` validates the source
shards. `data_first_frame` is always present. Maximum 32 inputs and 5,500
integrations, including look-back; above 32 inputs the page asks one manifest
per board ([all boards](#all-boards-on-one-page)). Layout/frequency changes require splitting
the selection. Missing, duplicate or inconsistent metadata is rejected; no
timestamps are invented. Missing baselines remain NaN. Deleted or changed
source shards produce errors, not a raw-file fallback. No retention writes are
made to the DB.

Chunks follow an absolute grid of 32 integrations (4,398.05 s buckets,
`floor(t / 4398.046511104)`). A chunk holds the saved integrations of one
bucket, so a gap or a re-sync can give fewer or more than 32. The first chunk
starts at its bucket boundary, not at the context start, so a movie can begin
with a few integrations before `data_first_frame`; it never crosses the layout
epoch or `retained_start`. A manifest is refused with 409 if a bucket holds more
than 48 integrations or overlaps more than 64 shards, and with 413 if pairs
times stored channels exceed 239,616 per integration (78 native pairs: every pair
of a 12-input board, or a 32-input averaged matrix).

The server keeps manifests in a least-recently-used list bounded by estimated
bytes, not by count: 128 B per integration, 64 B per frequency value, 3 KiB per
pair, 1.5 KiB per chunk and 64 KiB fixed. Manifests hold no shard rows.
Measured prepared entries (15 inputs) were 0.50 MiB for a 24-hour native movie
with context (1,203 integrations, 39 chunks) and 0.88 MiB for a 7-day averaged
movie (4,947 integrations, 156 chunks); the estimate gives 0.69 and 0.97 MiB.
The 128 MiB bound therefore holds about 180 such 24-hour movies or 130 7-day
movies. The ID is a hash of the selection, dated geometry, membership and chunk
validators, so a forgotten manifest requested again with the same query gets
the same ID while its source rows are unchanged.

`GET <chunks[k].url>&encoding=complex|preview|power[&shuffle=true]` returns one
chunk. The URL carries every parameter that determines its values: `bucket`,
`t0` and `t1` (first and last included stamps), `resolution`, ordered `inputs`,
`mode`, `reference_input` (cross only), `reference`, `fmin`, `fmax` and `v`.
`v` is a hash of those parameters, the antenna positions used by fringe
stopping (every reference but `raw`), and the identity of every overlapping source shard. No session state
is needed, so any server process serves a chunk, including one restarted after
the manifest was made. The server checks the address before any read (400 for
an invalid or out-of-bucket address), lists that bucket's shards again, and
answers 409 if `v` no longer matches or the bucket exceeds 48 integrations or
64 shards, 410 if all its shards were deleted, and 413 above the pair-channel
cap. Arrays are read only after these checks. The time axes of a chunk are
checked once per position and set of shard identities (`AXES_MEMO`, 256
entries; a changed shard has a new identity, so it is checked again) and the
wired positions once per layout version (8 kept), so the 15 All pairs columns at
one position repeat neither; the per-chunk work drops from 1.8 to 1.4 ms. A URL with the former
`id`/`base` parameters gets 400 asking to reload the page. Replies carry
`Cache-Control: private, max-age=604800, immutable` and a weak ETag; a matching
`If-None-Match` gets 304 under the same rules as a full reply: the encoding is
checked first, then a chunk the server still holds is answered at once, and any
other chunk needs its source to match (409 or 410 otherwise). `v` hashes shard
metadata, not file stat times: published shard files are immutable, and the
row cache already rereads replaced files. Adding the stat triple would cost
0.5 ms per chunk check and 19 ms (11%) per 24-hour manifest. Transport is
a uint32 little-endian JSON-header length, four-byte-padded UTF-8 JSON, then
float32 little-endian data shaped `[time,pair,frequency,component]`. Complex
components are Real/Imag. Auto-power encoding has one real component per native
channel, including negative values; it is rejected for cross-correlations.
Preview components are mean Real/Imag/|V| so phase
cancellation cannot erase mean magnitude. Optional `shuffle=true` stores the four
float32 byte positions in separate lanes and sets `byte_shuffle=4` in the header.
The browser reverses this exactly, including signed zero and NaN payload bits.
Gzip runs in the route worker instead of blocking the web event loop.
Concurrent requests for one cold URL share a single encode, and at most two
pack-and-gzip runs proceed at once, since each briefly holds three to four times
its chunk's size outside the retention budget. Reads still overlap.
The header has `version: 2`, `v`, `bucket`, `encoding`, `dtype`, `shape`,
`times` and `pairs`. The browser validates the version, validator, timestamps,
pairs, shape and exact byte length against its chunk table before showing a chunk.

Reads reuse VisStore and casm_io packet-to-baseline mapping. Clients that want
native channels ask for `full`; the default is `avg8`. The 8061 unit
uses two preparation workers and a **combined** 4 GiB visibility retention budget.
`CASM_MONITOR_PLAYBACK_CACHE_BYTES` controls that budget, up to 8 GiB.
Half is for complex chunks. One quarter is for source rows, capped at 2 GiB.
One sixteenth is for manifests, capped at 128 MiB. Compressed replies get the
rest of a quarter, capped at 512 MiB.
Thus the deployed allowances are 2 GiB, 1 GiB, 128 MiB and 512 MiB (3,712 MiB),
not additive caches. The library default budget remains 256 MiB.
`CASM_MONITOR_PLAYBACK_WORKERS` accepts 1-8; the default is two, or one on a
single-core host. A December 2 offline comparison (15 inputs, 24 hours, native,
`MALLOC_ARENA_MAX=2`, two runs each) found no gain beyond two workers: scale
preparation took 2.4-2.7 s with two, 2.6-2.9 s with four, 3.3-3.8 s with eight
and 3.5-3.8 s with sixteen, and sixteen raised peak RSS by about 200 MiB.
Only one scale preparation runs at a time. It submits at most one task per worker.
A prepared or expired movie answers at once instead of waiting for another
selection's preparation.
Results merge in timestamp order, preserving extrema and deterministic percentile samples.
Scale preparation and downloads share in-flight chunk reads. Immutable rows also survive period/input changes.
Keys include shard identity and metadata, so replaced samples are read again.
Row-cache pruning scans at most once per second when its retention boundary stays fixed.
A changed boundary still prunes immediately.

A request can defer the scales with `defer_limits=true` and give `buffer_bytes`, `encoding`
and `version=2`. A request with `buffer_bytes` but another version comes from a
page loaded before the format changed; it gets 400 with "This page is out of
date. Reload the browser page to open history.", which earlier pages display.
API clients that omit `buffer_bytes` are unaffected.
Oversized requests fail with HTTP 413 before native reads. Metadata arrive with `prepared=false`.
`GET /api/science/array/playback-ready?id=…` then prepares fixed scales and LST.
A client that goes away ends the ready request. The server stops queued preparation at chunk boundaries.
A preparation still running after 5 seconds streams one space every 5 seconds
before the JSON manifest, so the browser can distinguish a busy server from a
stalled link. Leading spaces are valid JSON. An error after streaming has begun
arrives in the 200 body as `{"detail": ..., "status": ...}`.

Recovery in the History window is automatic and bounded. A 409 or 410 from a strip
reads the table again while the current picture stays on screen; strips under
unchanged addresses are kept. Renewals wait 0, 1, 3 and 8 seconds. Network
failures, stalls and 5xx replies are tried again as on the live page. **Playback
unavailable** then appears with the server's reason text, together with the
reload control. Refusals such as 400, 404 and 413 appear at once.

The web unit keeps `MemoryHigh=12G` and `MemoryMax=16G`.
These limits include temporary arrays, other caches and charged file cache.
`MALLOC_ARENA_MAX=2` bounds allocator arenas. The process-local cache allowances are not a total RSS guarantee.
The deployed `CASM_MONITOR_HISTORY_PREWARM=0` disables speculative 24/48-hour rebuilding.
Setting it to 1 enables the optional worker, but is not recommended with the measured memory-pressure failure.
Requested movies still fill and reuse the same caches. No telescope acquisition is involved.

The native local reader has a narrow fast path for the monitor writer's 2-D Zarr
arrays: regular row or whole-array chunks, little-endian bytes and Zstd.
Unsupported codecs, chunk grids or dimensions use the general Zarr reader.
Missing chunks use the declared fill value; corrupt chunks fail visibly.
Tests compare native complex values, missing chunks and repeated rows with Zarr.
Format reference: [Zarr v3 specification](https://zarr-specs.readthedocs.io/en/latest/v3/core/).

The browser draws History as it draws the live page: strips by address in one
cache (640 MiB decoded while the window is open), the same loader and the same
order of downloads (`frontend/src/components/vis/historyStrips.ts`, `useHistoryStrips.ts`).
For a frame it needs the sketch of its window (drawn at once), then the strips of
the window from the cursor on; then, ahead of the cursor, the pictures and
strips that playing needs at the chosen speed (30 s of it), and while nothing
else loads up to 80 more strips. Boards not on screen read their first picture only.
A waterfall is drawn at the pixel size of its panel and at every channel in the
enlarged view; colours are painted once per strip, quantity and scale. No
integration is skipped while playing. There are no per-frame PNG requests, new
persistent products or hardware calls.

Measured with `scripts/check_history_browser.py` and a simulated link of 1.0 MB/s and
0.29 s round trip, 84 crosses in seven boards, 24 hours: the window drew 0.5 to
0.7 s after the click with the live page open for 25 s, 2.7 s when opened at
once, and held every integration of the two boards on screen after 11 to 15 s. A
step or a seek drew in 0.1 s, phase in 0.3 s and a board further down in 1.0 s.

### Numeric hover

Live and movie dynamic spectra, including upper-triangle thumbnails and zoom,
show the cell timestamp (selected time zone), preview-channel centre in MHz,
and the plotted value with units. Phase is radians; auto power follows the
linear/dB choice. Readouts use the numerical preview before colour clipping,
not a value estimated from the colour. Gaps and undefined cells say No data /
undefined. The readout updates at a stationary pointer during playback.

History reads the exact values of the pointed pair and part (`encoding=hover`, as the
live strips). Tiles drawn by the server carry an
immutable `hover_url` at `/api/science/array/hover?id=…`; the numerical companion
is fetched only after hovering. Its binary header (same padded JSON convention
as chunks) contains `version=1`, `[time,frequency]` shape, integration `times`
and raster `columns` (`-1` means a gap), followed by float32 values in displayed
units. Server storage is a 256 MiB compressed in-memory cache, browser numeric
storage is capped at 32 MiB, and expired companions return 410 explicitly.
Ordinary page entry does not download every tile's numerical data.

Tests: `tests/test_visibility_playback.py`, `tests/test_visibility_strips.py`,
`frontend/tests/history-strips.test.mjs` (positions, plans, limits, window means),
`frontend/tests/history-hook.test.mjs` (the window's hook under a fake React and a fake
server: first picture, seeks, renewals, a hidden tab, a closed window),
`frontend/tests/visibility-playback.test.mjs`, and the saved-data-only
`scripts/check_history_browser.py` (every choice of the window, timed, over an
optional slow link) and `scripts/check_visibility_hover_browser.py` (live hover). This
validates presentation and arithmetic, not array health or astrophysical interpretation.

## Page waterfall strips

The Live page's dynamic spectra (Visibilities, Dynamic spectrum, autos and
crosses) are coloured in the browser from immutable strips on the playback
chunk grid, and so are the All pairs cells ([below](#all-pairs-from-strips)).
The array snapshot then carries `images=none`, and in these two views also
`spectra=none&matrix=none` (about 20 kB on the wire for 84 inputs;
`LIGHT_SNAPSHOT=false` reads the drawn quantity's spectra too). A switch from Spectrum to a
strip view draws from the same selection's Spectrum snapshot if it was read within
60 s, while its own light snapshot loads. So that a switch back to
Spectrum still draws at once, a strip view reads the Spectrum view's snapshot
(statistic latest) into the page's read cache as quiet prefetch work, at most
once per 15 minutes (`SPECTRUM_PREFETCH`, `SPECTRUM_PREFETCH_MS`). In Dynamic
spectrum it starts once the view's frame is drawn (its strip table read) while
no snapshot read and no strip download runs (`SPECTRUM_PREFETCH_START='frame'`):
at 1.4 MB/s, Spectrum 3 s after Cross then draws in 0.33-0.39 s (base
0.17-0.24 s; 1.51-1.72 s when the read waited for the prefetch idle rules),
first colours are unchanged and the cross view completes 0.4-0.9 s later
(still before base). `'idle'` waits for the prefetch rules below (10 s without
foreground requests, under 6 MiB of prefetch in the last minute, a visible tab).
All pairs always uses the idle rules, with the matrix busy until its strips are
in. A failed prefetch waits 60 s. The switch shows that copy with `Copy read
N min ago, updating` in the status line and reads a fresh one at once. A switch
to Spectrum before the strip view is complete reads it then (1.5 MB for 15
cross antennas), showing the strip view with `Updating…` meanwhile, or the read
error if it fails; that view's strip downloads stop at the switch (running ones
are cancelled) so the snapshot has the link (`PAUSE_HIDDEN_STRIPS`). A snapshot
read the page no longer needs (a quick switch of view) is cancelled unless
another reader shares it. History is unchanged.
`PAGE_WATERFALLS='tiles'` in `frontend/src/components/vis/stripSettings.ts`
restores the server-drawn tiles and `MATRIX_WATERFALLS='tiles'` the All pairs
tiles from `/api/science/array/pairs`, after a frontend rebuild (`npm run
build`; the constants are compiled into the bundle); both tile paths are kept.

`GET /api/science/array/strips` takes `inputs`, `mode=auto|cross`,
`reference_input`, `reference=raw|sun|cyg-a|cas-a`, `hours` (0.1-24), optional Unix `end`
and `fmin`/`fmax`. It derives from the native 24-hour playback manifest of the
same selection (no context, deferred limits) and returns `version: 4`, `format`, `id`,
`inputs`, `pairs`, `times`, `first` (index of the first window integration),
`end`, `window_start`, `freq_axis` (first channel, step, channel count), `channel_width_mhz`,
`strip_rows: 8`, `missing_rgb`, `codes.phase_missing` (format 1),
`codes.phase_missing8` (formats 2 and 3), `chunks` and `sketch`. The colour tables the
tiles index and the colourbar images are part of the page
(`frontend/src/lib/stripColours.json`, written by
`scripts/make_strip_fixtures.py`). A chunk
entry is `{first, count, url, v, source}` as in a playback manifest, but each bucket of
32 integrations is split into four strips of at most 8 (by position in the
bucket, so a re-sync can put more in one strip). `source` hashes the chunk's
stamps, its source shards' identities, every parameter but the antenna set and,
for a source reference (not `raw`), the dated layout's positions: tables of different
antenna sets built from the same data give the same `source`. Strips wholly before the window
are omitted; the first strip can start before `window_start`. `sketch` is
`{step: 4, times, chunks}`: one format 4 strip per bucket with every 4th integration
of it. The server keeps
128 derived tables (LRU, `MANIFEST_ENTRIES`: All pairs reads one per column and
one subset table per column with added rows, up to 48 for 24 antennas, and twice
that while a refresh overlaps; about 56 MB at most); the playback
manifest stays in its own budget. A request with an explicit `end` that matches
a table held for less than 60 s (`ALIAS_S`) is answered from it without reading
the playback manifest (59 ms for a 24 h table); a strip refused with 409 or 410
drops every such mapping, so the next table request reads the manifest again and
a changed shard is never hidden for more than 60 s. Each held table is encoded once, as FastAPI
renders it (the same bytes), and gzipped once (level 6, 32 kB for 3 inputs and
30 kB per All pairs column on the wire), in the worker thread; a client without
gzip gets the JSON bytes.

`GET <chunks[k].url>&encoding=amp|power|real|imag|phase|hover[&view=V&pair=N]`
returns one strip. The URL is a playback chunk address plus `format=3` (the
default, `STRIP_FORMAT` in `casm_monitor/web/visibility_strips.py`), `format=2`
or `format=1`, or `format=4&step=4` for a sketch; the validator, 400/409/410/413 rules, single-flight encode, two
encode slots, compressed-reply budget, immutable caching and the weak ETag
(`W/"<v>-strip3-<encoding>"`, `W/"<v>-strip-hover2-<view>-<pair>"`, where the
hover number is `HOVER_VERSION`) are those of playback chunks. Strip replies
are gzipped matching runs of equal bytes only (`strip_gzip`, zlib's `Z_RLE`;
playback chunks keep level 1). Channel differences are mostly noise, so longer
matches cost more bits than they save: on two boards over 24 h every quantity
came out 1-9% smaller than at level 4 (0.5 dB amplitude 8.2 to 7.5 MB, phase
10.2 to 9.3 MB per 12 inputs), in about half the time.
The table `version` (`TABLE_VERSION`, now 4) changes with the default format
and the table's fields, so a page built for another one is told to reload instead of reading
strips it cannot decode; immutable strips of different formats never share a
URL or ETag. An address without `bucket`, `t0`, `t1` or a known `format`
gets 400 asking to reload the page. Native resolution only; `power` only for
autos; `view` and `pair` only with `hover`. The body is the playback frame
(uint32 header length, padded JSON header, data). Header: `version` (the
format; `HOVER_VERSION`, now 2, for hover), `v`, `bucket`, `encoding`, `code`, `layout`, `shape`,
`times`, `pairs`; `finite` (every encoding but hover: cells with a finite
complex visibility per pair and row, `[pair][row]`); `bins` for phase;
`predictor`, `origin_db`, `db_factor`, `signed` and `steps` (one per pair) for
log codes; `pair` and `view` for hover. Rules the header does not state (phase
halving and `2*code + 1` drawing, the code formula, the sign of reversed pairs)
are listed at `STRIP_FORMAT`; changing one needs a new format number, and a
change to hover arithmetic bumps `HOVER_VERSION`.
Codes are fixed, never data dependent:

| Encoding | Format 3 (default) | Format 2 | Format 1 (exact fallback) | Layout | Bytes per cell, 3 and 2 / 1 |
| --- | --- | --- | --- | --- | ---: |
| `amp` | uint16 log code of 20 log10 \|V\|: 0.5 dB for crosses, 0.025 dB for the reference autocorrelation in cross mode | as format 3 with 0.05 dB and 0.01 dB | float32 of the tile's preview value, four byte lanes | pair, channel, time | 2 / 4 |
| `power` | signed uint16 log code of 10 log10 \|P\|, 0.01 dB | 0.005 dB | as `amp` | pair, channel, time | 2 / 4 |
| `real`, `imag` | signed uint16 log code of 20 log10 \|x\|: 0.15 dB for crosses, 0.05 dB for the reference autocorrelation | 0.05 dB for both | as `amp` | pair, channel, time | 2 / 4 |
| `phase` | twilight_shifted bin halved (`bin >> 1`), uint8, `0xFF` missing; drawn as bin `2*code + 1` | same | bin (0-509), uint16, two lanes most significant first, `0xFFFF` missing | pair, channel, time | 1 / 2 |
| `hover` | one pair's float32, as the tile's hover companion (`view` amp, real, imag, phase for crosses; db, linear, real, imag, phase for autos); with a source reference from that pair fringe-stopped again in complex128, as the tile | same | same | time, channel | 4 |

A log code is `2 + round((dB - origin_db) / step)` with `origin_db = -40`,
clipped to 2..65535 (unsigned) or 2..32767 with bit 15 set for negative
values (signed); 0 is missing (non-finite) and 1 is exact zero. The decoded
value is `±10^((origin_db + (magnitude - 2)*step) / db_factor)`, within half a
step of the tile value. Format 2 and 3 bodies are sent as each code's difference
from the previous channel (modulo 2^16, zigzag, then two byte lanes most
significant first; phase modulo 2^8); a time predictor and none were 13% and 9%
larger on one board. Range in format 2: amplitude codes reach 3,236 dB; signed
0.005 dB power reaches 123.8 dB (2.4e12) against 86 dB (4.1e8) in a measured
day, signed 0.05 dB real and imaginary 1,598 dB. Format 3 reaches further
(signed 0.01 dB power 287 dB). The floor is 0.01 counts and measured values
start at 1. Every step is per pair in the header (`steps`), so the browser
decodes both formats with the same code.

Format 3 steps (`LOG_CODES[3]`), measured on all 72 inputs over 24 h of the
rebuilt array against format 1 colours
([resources and storage](resources-and-storage.md#memory-and-bandwidth)):
cross amplitude 0.5 dB (approved; at most 7 palette levels off, 34% of pixels
more than one level, 0.49x the format 2 bytes of one board); cross real and
imaginary 0.15 dB, the coarsest step whose banding was not visible on the
smooth fringes of one baseline (0.2 dB showed mild banding, 0.25 dB mottling,
0.5 dB a checker pattern; one step spans 2.2 palette levels at the colour
limits; 0.82x the bytes); autocorrelation power 0.01 dB and the reference
autocorrelation in cross amplitude 0.025 dB, each at most one colour bin of the
256-colour map over the narrowest displayed panel range (power: 72 panels span
4.00-6.58 dB, median 5.30, so one bin is 0.0156-0.0257 dB; in 20 log10 units
the narrowest span is 8.0 dB, one bin 0.031 dB); power is 0.80x the format 2
bytes. Real and imaginary of the reference
autocorrelation keep 0.05 dB (one step under one palette level at the limit).
Phase is unchanged.

Format 4, the sketch, is what a waterfall draws first: every channel of every 4th
integration, in steps of 1 dB for cross amplitude (0.1 dB for the reference
autocorrelation), 0.05 dB for power, 1 dB for real and imaginary, and 63 phase
steps (5.7°). It is about a sixth of the bytes of format 3. Each sketched
integration stands for its bucket's four until their own strips arrive, and the
finished picture is drawn from format 3 only.

Format 2 steps are half the coarsest step that keeps every colour within one
palette level of the tile on log and dB views and within two on linear views;
power uses the coarsest passing step
(results in [resources and storage](resources-and-storage.md#memory-and-bandwidth)).
Crosses pass one level up to 0.1 dB; the reference autocorrelation's narrow
span fails at 0.03 dB; power fails the dB view at 0.0075 dB; real and imaginary
reach two levels at 0.1 dB. Halved phase bins are within one of the 510 bins
(zero phase and +π exact). Format 1 colours every pixel as the tile does; set
`STRIP_FORMAT = 1` (or 2) to serve it. Hover values are exact float32 in every
format.

Pair values are V(target, reference), conjugating reversed stored pairs, as the
tiles.

The browser (`frontend/src/lib/visibilityStrips.ts`,
`components/vis/useStripWaterfalls.ts`) ports the tile arithmetic:
`time_raster` (half-even rounding), NumPy's linear percentiles from a
65,536-bin histogram on the top 16 bits of a sortable key plus an exact second
pass, the limit rules (amplitude 2/98 of positive values, power 2/98, signed
98th percentile of |x|, phase ±π) and Matplotlib's bin arithmetic. Codes decode
through a 65,536-entry float32 table per (factor, sign, step); limits and colour
bins work on the table values (one colour bin per code). The bins of every code
for one scale (code table, kind, limits, levels) are kept for the latest 256
scales (`LUT_LIMIT`, 128 kB each, 32 MiB), so each chunk painted reuses its
panel's bins. Hover fetches the
pointed pair's `hover` strip on demand for every quantity (32 MiB browser LRU),
so the readout is the tile hover value bit for bit, raw and every source
reference (the playback cube is complex64, so fringe-stopped hover values are
formed again in complex128 for the one pair). The footer's "No samples" counts cells with a
finite complex visibility over the displayed window from the strip headers
(`finite`), the same rule in every view as the snapshot's valid fraction
(`mean(isfinite(z))`), known once every strip is held. A panel's canvas has one
column per device pixel it is drawn over (zoom included; never more than the
raster's columns) by 3072 channels: column c shows raster column
floor((c + 0.5) R / width), the column nearest-neighbour scaling of the full
raster or of the tile shows at that width (Chromium matched this in all but at
most 2 device columns per panel, which show the neighbouring raster column). A new width applies 250 ms after a
resize or zoom settles. The zoom viewer draws the full raster (raster columns ×
3072 channels); Download exports the figure through the existing exporter, as
it did the tile image.

Order of downloads (`downloadOrder` in `useStripWaterfalls.ts`): the sketches of the views on
screen, then of the views near it, then of the quantity a click would show next
(phase for |V|, |V| of the crosses on the autocorrelation page), then the full
strips on screen, then those near it. Views that are not open yet come last:
at most 3 at a time (`STRIP_QUIET_CONCURRENCY`) and only while the page reads nothing
else, so little is queued in the tunnel ahead of the reply to the next click. A
sketch is read when at least 8 full strips of a view are missing (`SKETCH_MIN_PARTS`); a
refresh misses one or two and reads those. When a view closes, what it wanted
counts for one more second (`STRIP_LINGER_MS`), because the view a click opens often
wants the same strips.

Downloads at once follow the link (`frontend/src/lib/linkFlow.ts`, `STRIP_FLOW`): two round
trips of the measured rate plus one download, from 3 to 10, and 4 before a
measurement. More would only wait in the tunnel. At most 5 run on the page's
origin. Panels on screen come first on a slow link. A view whose table misses every antenna in at
least 4 parts (`STRIP_SPLIT_MIN_PARTS`) loads as two antenna groups when the
link is slow: the page link's measured rate, one connection, is under 4 MB/s
(`STRIP_SPLIT_MAX_RATE`). A refresh of the view on screen never splits. Extra
tunnels (below) do not raise the rate: the split's extra requests spread over
them too, so it still pays while each connection is slow. The rate is the
median of the last 5 array snapshots read from the network, from their resource
timing: body bytes over the time from the first to the last body byte, replies
of at least 256 KiB only, skipping snapshots read while strips download
(`frontend/src/lib/linkRate.ts`; a cached or revalidated snapshot adds no
sample). Before any snapshot sample, the first strip of at least 64 KiB from
the page's origin gives the rate; before that the link counts as slow. The estimate
reads below a fast link, because the body times run 30-100 ms longer than bytes
over rate (the 1.5 MB cross snapshot takes 43 ms unthrottled on loopback): 3.2
MB/s on a 4 MB/s link and 5.4-5.8 MB/s on an 8 MB/s link. The split is
therefore kept at 4 MB/s and dropped from 8 MB/s up
([measured](resources-and-storage.md#memory-and-bandwidth)). The groups are
the panels in the viewport or within 10% of its height of it
(`STRIP_FIRST_MARGIN`), measured two frames after the new view's panels are
drawn, then the rest. Each group is an ordinary strip table and strip URLs
with that group's `inputs`. The first group's strips come first, newest first;
each part's remaining antennas follow as subset strips, newest first, as
foreground work (no idle wait). That is two strips per part and two extra table
reads (the second after the first; concurrent derives slow both). The groups
partition the selection, so the reference autocorrelation (the reference's
own pair in cross mode) is in exactly one group and no pair is sent twice; a
group strip holds the full strip's pairs, codes and `finite` counts unchanged.
The split is fixed per view (mode, reference, hours, band, quantity, scale and
antenna set) when first needed, so scrolling never moves antennas between
groups, and whether a table is split is decided at its first plan. The choice
is recorded per view in localStorage (`frontend/src/lib/stripFamilies.ts`,
`STRIP_FAMILY_KEY`): all antennas, or split with which first group, and when.
A record younger than the strips' max-age (7 days, `STRIP_FAMILY_MAX_AGE_MS`)
decides the next first load of that view in any tab of the browser, on any
link and with any viewport, and the early download follows it; only a view
with no record is decided by the rule above. The page writes the record when
it starts the strips (a split once its first group's table is read); a refresh
does not rewrite it. At most 16 records are kept (`STRIP_FAMILY_LIMIT`, oldest
dropped, about 350 B each); blocked or full storage keeps them in the tab
only. Strips held
under the all-antenna set or another split serve their antennas through the
`source` rule below; only missing antennas are fetched. Limits stay per panel
from that panel's own strips, so a first-group panel gets its provisional and
final limits while the second group loads. A first-group table that cannot be
read loads that table's all-antenna strips at once and keeps that table
unsplit for the rest of the tab's session (recorded as all antennas). A failed
group table shows its `Waterfall table` error on the page, so the view stops
showing busy. `STRIP_SCREEN_FIRST=false` loads all
antennas together. Until its table is read, a panel shows the snapshot's time
and frequency axes around the grey loading shade (no text placeholder). Each
panel paints as its
strips arrive, with a grey loading shade for missing parts and `Loading
waterfalls · k of N parts` in the status line (a part counts once every antenna has it). Limits from the newest two hours
hold until every strip is in, then the final window limits apply once. A
refresh keeps the previous view until the new one is complete with final
limits; other changes fill progressively. The zoom viewer follows the live view
until its panel is complete with final limits, then holds it: the rolling
refresh does not change an open inspection. Strips are cached by URL in a 384 MiB decoded LRU
per tab (640 MiB while All pairs is shown); a refresh fetches only changed URLs (normally the newest strip), and
switches between modes, quantities or antenna sets reuse cached strips. The
chunk's own URL is used first; a cached strip of another antenna set at the same
position serves its antennas only when its `source`, row count and stamps equal
the chunk's. A late shard that inserts a stamp, or a republished shard with new
values at the same stamps, changes `source`, so strips built before it are not
reused once the new table is read. A hidden tab goes on with what the page wants,
each finished download starting the next (browsers slow the timers of hidden
tabs), for at most 10 minutes (`STRIP_AWAY_MS`, `frontend/src/lib/hiddenTab.ts`). It reads
no newer snapshot, so it normally ends when the open view is complete. Leaving the
page cancels running strip and table reads, except those of a
[History window](#open-and-play-history) that was open (`CarriedHistory.tsx`). After a view is complete the other correlation mode is prefetched
over one connection. A prefetch starts only after 10 s without foreground
downloads or page reads (`STRIP_PREFETCH_IDLE_MS`), while the prefetch wire
bytes finished in the last 60 s are under 6 MiB
(`STRIP_PREFETCH_BYTES_PER_MINUTE`), and the strip fits the
cache without eviction. A hidden tab does not wait the 10 s: nobody can click there. One strip already started may exceed the cap, so the
worst case is 6 MiB plus one strip per minute (about 6.3 MiB for 15 antennas;
a strip is 0.17-0.41 MB). The other mode's table read follows the same rules
(idle time, byte cap), shares the one background connection and
its wire bytes count against the cap.
`STRIP_PREFETCH=false` disables it.

Foreground work includes every request from the visible page, including
strips (`frontend/src/lib/foregroundActivity.ts`, installed once per tab): a
`fetch()` counts from its call until its resource-timing entry (the end of its
body), its failure, or 60 s after its headers when no entry comes; the tab's
load and any other finished resource (image, script, style) restart the idle
time. Prefetch
requests use `quietFetch` and are not counted. A request that runs while a
prefetch strip is in flight lets that strip finish (at most one) and starts no
other prefetch until 10 s after it ends.

Early download. While no Visibilities page is mounted (any other page, by the
mounted hook rather than by the address, so `/vis/` or `/VIS` count as
Visibilities), the same loader downloads the strip views this browser opened
lately: the views in the strip record above younger than 7 days, most recent
first, at most 2 (`STRIP_EARLY_VIEWS`). A browser profile that opened no
dynamic spectrum within 7 days downloads nothing. Each view is its snapshot
(`arraySnapshotUrl` of the recorded controls, into the page's read cache), then
its recorded tables (all antennas, or the two groups of a recorded split) and
strips, the next view once this one is held. The same rules apply (idle 10 s on
that page, 6 MiB per minute, one connection, never evicts). The
snapshot must still give the recorded view (same identity, every recorded input
wired), else that view is skipped. After the first pass, a snapshot older than
15 minutes (`STRIP_EARLY_REFRESH_MS`) is read again, then new strips, only if
the tab had pointer or key input within 30 minutes (`STRIP_EARLY_INPUT_MS`,
`frontend/src/lib/userInput.ts`); an untouched tab stops refreshing and resumes
at its next input. A failed snapshot read waits 60 s. Showing Visibilities
pauses the queue (the page owns the loader); reads already running complete
into the caches, and the page keeps any it wants. A hidden tab reads no snapshot.
A failure is never shown as the page's error. `STRIP_EARLY_PREFETCH=false`
disables it.

Joined downloads. The page asks for several strips of one table in one
`GET /api/science/array/strip-group`, so a slow link waits one round trip for
all of them. The query holds the shared parameters once and `part=bucket,t0,t1,v`
per strip (at most 16). The reply holds, per strip in the order asked, its gzip
size (uint32, little endian) and its gzip bytes, sent as each strip is ready.
One request holds strips of about 1,000,000 cells (`STRIP_GROUP_CELLS`), so a
board block has many antennas or many parts per request. Strips of the newest
2 h (`PROVISIONAL_S`), which set the first colours, are asked for one by one.
If the first strip fails, the request fails with its status. A later failure
ends the reply early. The page then asks for the strips that did not arrive one
by one, which retries them or gives the reason. `STRIP_GROUP_CELLS=0` asks for
every strip by itself.

Reuse across reloads and days uses two places in the browser. Strips from joined
replies go into the page's own store (`lib/stripStore.ts`, Cache API name
`casm-monitor.strips`): their gzip bytes by strip URL, without the host name, so
they serve whichever origin the page uses next. It holds at most 24,000 antenna
strips (`STRIP_STORE_ANTENNAS`; 84 antennas at 24 h are 6,700 per quantity, at
5-20 kB each) and drops the ones stored first. Strips asked for one by one stay
in the HTTP cache: their replies are `Cache-Control: private, max-age=604800,
immutable` with a weak ETag, `Vary: Accept-Encoding`, `Content-Length` and gzip.
Browsers offer the Cache API at `localhost` and `127.0.0.1`. Without it, or
without `DecompressionStream`, every strip is asked for by itself and only the
HTTP cache is used. A reload, a reopened browser with the same profile and a
later visit whose window has slid download only new strips (measured in
[resources and storage](resources-and-storage.md#memory-and-bandwidth)) when the
view is the same (mode, reference, hours, band, quantity, scale, antenna set),
the strip family is the same (the record above makes the page and the early
download agree) and the browser has not evicted the entries. The HTTP cache key
holds the host name and port, so for those strips the set of live extra origins
must be the same too. The newest part's strip changes with each new integration
and is always downloaded. Tables (no cache headers) and the
snapshot (`no-cache`) are read again. A 409 or 410 renews the table (0, 1, 3 and
8 s). Other failures retry as playback chunks do within one request; a strip
that still fails is tried again after 5, 15, 30 s and then every 60 s
(`STRIP_RETRY_MS`), and at once when a new table arrives, the tab is shown or
the browser goes online. A failed table read is tried again after 30 s or on the
same events. A refused table is kept as it is until its URL changes (a new
snapshot end, window or option), the view changes or the operator presses
Refresh: any 422 (for example a delay model fit window that no transit
satisfies) and every night template refusal (404 `Night template unavailable:
...`, including an expired requested window, which still switches the view to
the automatic window). Other 404s, such as `No saved integrations in this
window`, are tried again. Refresh clears every failure and tries again at once.

Two names for one tunnel. A browser opens at most six HTTP/1.1 connections per
host name and port, and on a long path each reply waits a round trip and can be
limited on its own. `ssh -L` listens on both loopback names, so a page opened at
`localhost` also asks for strips at `127.0.0.1` on the same port, and the other
way round (`STRIP_LOOPBACK_NAMES`): 5 at a time under each name
(`STRIP_CONCURRENCY`, `STRIP_NAME_CONCURRENCY`), over the same SSH connection.
Users set up nothing. The second name follows the rules for extra ports below:
it is probed when a plot drawn from strips opens, used only when it reaches the
page's own server, and dropped after failures. It is not counted in the status
line. An empty `STRIP_LOOPBACK_NAMES` turns it off.

Extra SSH tunnels (optional). When the path limits each SSH connection on its
own, strips download faster over several. With only the page's own forward, the
extra ports cost one refused probe each and no bytes.
A page at `127.0.0.1` or `localhost` probes the local ports in
`STRIP_EXTRA_PORTS` (18062-18065, opened by `scripts/casm-monitor-tunnels`)
while a plot drawn from strips is shown (Visibilities, and the Overview
dynamic spectrum): one `GET /api/instance` per port with a 15 s
deadline (`STRIP_PROBE_TIMEOUT_MS`; a busy tunnel holds a reply for seconds), quiet and uncached. A port is used only
when it returns the same per-process id as the page's own origin. Another
service, a refused connection, a timeout or another id leaves the port unused,
with no message. The probes run beside the page's own reads and never delay
its first strip. A live port is probed again every 60 s. A closed port is probed
again after 60 s, with the gap doubling to at most 15 min
(`STRIP_PROBE_INTERVAL_MS`, `STRIP_PROBE_MAX_INTERVAL_MS`); one that gave no reply in
time after 5 s (`STRIP_PROBE_SILENT_MS`). Once some port has
been live in the tab, the window gaining focus, the tab being shown or the
browser going online probes every port at once, at most every 30 s
(`STRIP_PROBE_EVENT_MS`); before that these events probe nothing. Chromium logs
one console error per refused probe: with no extra tunnels and such a plot
shown for the hour, 28 in the first hour (rounds at 0, 1, 3, 7, 15, 30 and 45
min), then 16 per hour. Probes run only while such a plot is shown; on other
pages the early download uses the page's origin only. Leaving the page
drops the live ports; a returning page uses a port again after its next probe
answers.

Only strip downloads (foreground and prefetch) use the extra ports. Tables,
the snapshot, hover strips and every other request stay on the page's origin.
A joined request goes to the origin with the most free connections. A strip
asked for by itself goes to the origin with the highest rendezvous (highest random
weight) hash of its path and query among the page's origin and the live ports.
Such a strip keeps its origin while the live set is unchanged, so the HTTP cache
(keyed by full URL) hits on reload. A port that joins or leaves moves only the
strips that hash to it. The strip cache, coverage and URLs are
origin-independent. At most 3 strips run at a time per extra port
(`STRIP_EXTRA_CONCURRENCY`), 5 on the page's origin and 10 in all
(`STRIP_TOTAL_CONCURRENCY`); a joined request counts as one. Prefetch keeps its one
background connection, idle time and byte cap across all origins. Each origin
takes its strips in the page's order, so panels on screen still load first. A
strip that fails on an extra port with a readable retryable status (408, 429 or
5xx) is requested again at once on the page's origin, and the port is not
blamed. A transport failure (refused, cut, stalled, or a reply the browser
hides because it lacks the CORS header, as the server's reply to an unhandled
exception does) is also requested again on the page's origin and probes the
port; a second one before a strip or a probe succeeds, or a failed probe,
retires the port. Strips running on a retired port
are cancelled and start again on the origin the hash now gives (the page's or
another live port). Leaving the page cancels
reads on every origin. The status line shows `N extra connections` while N
ports are live, and nothing otherwise. `STRIP_EXTRA_TUNNELS=false` sends
everything to the page's origin.

Server side: `GET /api/instance` returns `{"instance": "<32 hex digits>"}`, a
random id drawn once per server process, with `Cache-Control: no-store`. The
strip route and the identity route reply with `Vary: Origin`, merged with
`Vary: Accept-Encoding`. They send `Access-Control-Allow-Origin` only for a GET
whose `Origin` is exactly `http://127.0.0.1:<port>` or `http://localhost:<port>`,
and then echo that origin; a request with two `Origin` headers and hover
strips (`encoding=hover`, read from the page's origin only) get none. They send
no credentials header and allow no methods or headers beyond a simple GET, so
the browser sends no preflight. No other route sends CORS headers
(`casm_monitor/web/loopback_cors.py`). A reply to an unhandled exception (500)
is built outside that middleware and carries no CORS header. ETags, 304
replies, gzip, `Content-Length` and the immutable `Cache-Control` are
unchanged. `Content-Length` and `Cache-Control` are CORS-safelisted response
headers, so the page reads the wire size of a cross-origin strip (Chromium 151,
measured). A page from any other origin, a public site included, gets no
`Access-Control-Allow-Origin` and cannot read these replies. Any page served
from a loopback port of the same browser machine can read strips and the id;
both are read-only.

The strip and strip-table routes run their work in the shared worker pool, at
most 4 requests at a time (`STRIP_THREADS` in
`casm_monitor/web/visibility_strips.py`, of anyio's 40 threads); requests over
that wait on the event loop without a thread. At most 2 cube reads run at once
for strips (`STRIP_READS`); a request for a cube already being read waits for
that read without a slot, and packing keeps its 2 slots (`ENCODE_SLOTS`). Hover
strips use the same bound, so a hover readout can wait behind a load.

Tests: `tests/test_visibility_strips.py` (also the table reply bytes and the
snapshot without spectra), `tests/test_strip_tunnels.py` (identity
route, CORS rules, strip route bounds), `frontend/tests/strip-matrix.test.mjs`
(All pairs columns, memory bound, tile fallback line and message, commit rule,
download order with subset strips, visible columns, the Spectrum prefetch gate,
the light snapshot address, colour-bin reuse), `frontend/tests/strip-matrix-hooks.test.mjs`
(the page and matrix hooks under a fake React and a fake server: column-by-column
commit with a failed table, no tables over the bound, an antenna added to a
held matrix, keep set and cache bound after either unmount order, the
fast-link download cap),
`frontend/tests/read-cache.test.mjs` (a superseded snapshot read is cancelled),
`frontend/tests/strip-sketch.test.mjs` (sketches, the order of downloads),
`frontend/tests/link-flow.test.mjs` (downloads at once),
`frontend/tests/strip-tunnels.test.mjs` (probes,
assignment, per-origin and total limits, failure and unmount), `frontend/tests/visibility-strips.test.mjs`
(fixtures from `scripts/make_strip_fixtures.py`), `frontend/tests/strip-early-prefetch.test.mjs`
(early download, foreground activity, the page's snapshot address),
`frontend/tests/strip-split-rate.test.mjs` (link rate and the split rule),
`frontend/tests/strip-families.test.mjs` (the strip record, the split session
and group-table failures). On real data,
`scripts/check_strip_pixels.py` compares browser colours with the server tiles
(add `--t0/--t1` for a past window, `--reference sun`, `--format 1`, `--width PX`
for a panel drawn PX device pixels wide, `--matrix ORDER --column J` for one All
pairs column against `/array/pairs`, `--hover` for hover values against the tile
hover companion), `scripts/measure_strip_canvas_memory.py`
measures tab memory per panel count and
`scripts/check_strip_waterfalls_browser.py` measures bytes per step and lists
the panels drawn, and `scripts/measure_strip_first_screen.py` times the first
full screen and the complete view over a throttled link (also the early
download from another page and the HTTP cache with a kept profile), and
`scripts/measure_strip_extra_tunnels.py` times views through rate-limited
loopback stand-ins for extra tunnels, and `scripts/measure_strip_multi_client.py`
runs several such browsers at once while timing other routes, and
`scripts/measure_all_pairs.py` (All pairs load and refresh),
`scripts/measure_all_pairs_changes.py` (an antenna added to a drawn matrix, and
every wired antenna), `scripts/measure_all_pairs_contention.py` (cold All pairs
loads against a cross dynamic view and a light route),
`scripts/measure_all_pairs_memory.py` (its canvas bytes and tab memory) and
`scripts/measure_vis_views.py` (first content and completion per Visibilities
view, reload and switch). Results:
[resources and storage](resources-and-storage.md#memory-and-bandwidth),
[first screen](resources-and-storage.md#memory-and-bandwidth),
[extra tunnels and the split rule](resources-and-storage.md#memory-and-bandwidth),
[several browsers, the strip record and the early download](resources-and-storage.md#memory-and-bandwidth),
[All pairs and the Visibilities views](resources-and-storage.md#memory-and-bandwidth).

### All boards on one page

Above 32 inputs (`PAGE_LIMIT`, one strip table's and one playback manifest's
limit), Dynamic spectrum and History draw every selected board as its own
block, in SNAP order, at native time and frequency resolution
(`boardBlocks` in `frontend/src/components/vis/provisionalInputs.ts`; a board
over 32 inputs splits into blocks of at most 32 by ADC). The board buttons above
the plots jump to a block without smooth scrolling, so blocks passed on the way
start nothing. All pairs draws the whole array in one map
([below](#the-all-pairs-map)).

Live (`StripBoardBlock.tsx`, `useBlockSight.ts`): the blocks within one screen
height of the viewport load first (IntersectionObserver with that margin,
`BOARD_NEAR_SCREENS`). Once all their strips have arrived, the other blocks load in
the background, one at a time from the top (`nextBlock`), so a board is usually
drawn before the reader scrolls to it. Near, or when its turn comes, a block reads its own strip table and strips
(`blockLoad`). Out of range again it is parked: its drawn panels stay, it reads
no table or strip, holds no connection (running strips are cancelled) and its
strips stay in the cache, which holds 640 MiB on this page (`BOARD_CACHE_BYTES`;
384 MiB otherwise). A parked block keeps its panels while the view stays the
same (a later window end loads when it comes near again); another view
(quantity, reference, window) shows the loading shade until then. All blocks
share the page's strip downloads: blocks on screen first, then blocks near it
(`wantOrder`; priority 0, 1), the background block last (2), in the order above. The status line names the board loading and how
many are drawn; each block's heading says `Loads when scrolled into view` until
it is read. While the page still shows Spectrum, the strips of the first block
(or of the whole selection, up to 32 inputs) download already, for the selected
mode and reference (`StripsAhead.tsx`); they pause while a new spectrum loads.
`STRIP_AHEAD` in `stripSettings.ts` turns both off. The Spectrum prefetch on this page waits for the idle rules, so it
does not take the link while lower boards load. Measured over a 0.4 MB/s link
with 50 ms latency (DevTools throttling, `scripts/measure_board_blocks.py`): one
board's 24 h cross |V| took 54.2 s and 16.45 MB in format 2 and 29.7 s and 8.23
MB in format 3; with all 72 inputs, the first board was drawn after 23.2 s and,
scrolling each next board to the top as the one before completed, all six after
143.7 s and 54.05 MB
([details](resources-and-storage.md#memory-and-bandwidth)).

History: each block reads its own table and, on screen or near it, every part of
its view; boards further down read their first picture only, after everything
else, so a jump to a board draws in about a second on a slow link. All boards
follow one cursor time. Play waits for the boards on screen, and the zoom of a
pair belongs to its board. The arrangement is SNAP order.

### The All pairs map

All pairs shows every pair of the array at once (84 inputs: 3,486 pairs) as an
upper triangle, autocorrelations on the diagonal, V(row, column). The live page
and History use the same map (`frontend/src/components/vis/PairMap.tsx`).

- **2D** draws a waterfall in each cell, time to the right and frequency up;
  **1D** draws a spectrum, of the latest integration or the mean of the window.
- Zoom with the wheel at the pointer, with + and −, or with the keyboard; drag
  to move. Fully zoomed out, the wheel scrolls the page. A click opens the pair
  as a full plot, 2D or 1D.
- **Order**: polarization then station (default), or SNAP and ADC. Reversed
  pairs are conjugated, so a cell always means V(row, column).
- **Scale**: each pair against its own median (default), or absolute. One
  colour scale serves all cells and stands beside the map with its unit.

A small cell has fewer pixels than the data have channels, so it shows samples:
single native channels of single saved integrations, never averages. The
channels are those that equal 85 modulo 2^a and the integrations those that
2^b divides, so zooming in only adds samples, down to every channel and every
integration. The line under the map names the steps on screen. The mean of a
window is the exception by definition: it averages at most 40 evenly spaced
integrations, at single channels. The full plot of a pair holds every channel
and every integration.

`GET /api/science/array/pair-map` lists the saved integrations of a window by
observation, the inputs all of them have, and the night template window when
`night` is given. `GET /api/science/array/pair-map/block` returns samples:

| Parameter | Meaning |
| --- | --- |
| `quantity` | `amp`, `phase`, `real` or `imag` |
| `pairs` | `row:first-last.other;row:...` in packet inputs, lower one first |
| `at` | `observation~first~stop~step` in integration numbers, 1 to 16 times |
| `first`, `stop`, `step`, `offset`, `skip` | native channels in [first, stop) that equal `offset` modulo `step`, without those that equal it modulo `skip` |
| `format` | steps of the values: 2 (0.05 dB), 3 (0.5 dB) or 4 (1 dB); phase 1.4°, 1.4° or 5.7° |
| `reference`, `night`, `night_estimator` | as in the strips |
| `statistic=mean` | one spectrum per pair |

The reply is a JSON header and the codes as differences from the previous
integration. A block names saved integrations, which never change, so a browser
keeps it for good. The server (`casm_monitor/web/pair_map.py`) holds 64 MB of
finished replies, uses two threads and writes nothing. For many pairs at a few
channels it reads the recorded files, where one 66 kB read holds a channel of
every pair; for few pairs or many channels it reads the `vis_full` shards. Only
integrations that have a shard are listed, so no growing file is read.

The page (`frontend/src/lib/pairMapStore.ts`) asks for the coarse grids first,
three requests at a time of at most 500,000 samples, the pairs in the middle of
the view first. The first picture has the link for itself. It keeps at most
128 MB per quantity and drops what is no longer drawn. The first picture
downloads ahead while the page is at rest or the pointer is on **All pairs**.

At 1.5 MB/s and 0.29 s round trip, 84 inputs and 24 h:

| | Time | Size |
| --- | ---: | ---: |
| First picture, downloaded ahead | 0.0 s | |
| First picture, open connection | 1.2 to 1.5 s | 0.5 MB |
| First picture, after a pause of the connection | 4.3 to 4.7 s | 0.5 MB |
| 8 times zoom, all samples of the view | 2 to 4 s | 1 MB |
| History, one day, seek | 0.0 s | 0.8 MB for the day |

### All pairs from strips

With a delay model on, All pairs shows one board from strips instead of the map:
the model is fitted per baseline, which the map does not do.

This matrix (upper triangle, autocorrelations on the diagonal) draws every cell
from cross strips at 3072 channels, the panels' pixel and hover rules.
Antennas in matrix order `order`, column j is the cross strip table with
reference `order[j]` and rows `order[0..j]`: its strips hold V(row, column) for
the column's cells, the reference autocorrelation last
(`frontend/src/components/vis/stripMatrixModel.ts`). Each unordered pair is
sent once (120 pairs for 15 antennas, 15 tables and 15 strips per strip
position). The tables of the page's cross view with the same reference share
the column's `source`, so strips held from that view serve the column, and the
column's strips serve the cross view.

Order: the newest two hours (the provisional span) of every column first, newest
first, visible columns first; then the older strips one column at a time,
visible columns first, each newest first (`MATRIX_FILL='columns'`;
`'newest'` goes newest first over every column instead). Columns therefore
become complete with exact limits one by one, and a cell opens the zoom viewer
once it is complete with final limits. The status line reads `k / N dynamic
spectra ready` and `Updating…` while strips load. A first load shows each
column as soon as its own table is read; a column whose table fails is named
with the error in the status line (`S1, S2 columns: <error>`, with Retry) and
the others carry on. A refresh keeps the drawn matrix until the new one is complete
with final limits (normally 15 tables and 15 strips, 1.3-2.3 MB). Another
matrix (antennas, quantity, window length) keeps the drawn one until every
column's table is read or failed, then fills in with the loading shade. An
antenna added to a drawn matrix loads only the missing pairs: each column
with added rows reads a subset table of those rows and downloads its subset
strips; the new antenna's own column downloads whole.
A cell canvas has one column per device pixel of the cell (the page-panel
rule) by 3072 channels: 68 x 3072 (0.84 MB) in Compact and 120 x 3072 (1.47 MB)
in Larger at a 1600 px wide window, 100 MB and 177 MB for 120 cells, twice
that at device pixel ratio 2.

Memory bound: the matrix holds every strip of its window, 2 B per cell (phase
1 B), at most `MATRIX_STRIP_BYTES` (576 MiB). At 24 h (637 rows) 15 antennas
need 470 MB and 17 antennas 599 MB. A matrix that does not fit (18 or more
antennas at 24 h; 24 antennas: 300 pairs, 1,174 MB) is drawn from the server
tiles (`/array/pairs`) instead, with one line above it naming the choices the
controls offer that would load strip by strip, for example `24 antennas over
24 h is drawn from full pictures, which is slow on a tunnel. 17 antennas or
fewer, a 6 h window, or Phase loads strip by strip.` PairMatrix decides this
from the snapshot's sample count before any strip table is read, and the tile
path requests every cell (a strip view's snapshot has no images). A table that
shows the wider format 1 can still exceed the bound; the strip matrix then
shows the limit message and requests nothing. While All pairs is shown the
strip cache limit is `MATRIX_CACHE_BYTES` (640 MiB). When the matrix closes,
whether the page or the matrix unmounts first, its kept strips are released and
the cache evicts down to 384 MiB at once. The server
cap of 78 native pairs per strip (`MAX_PAIR_CHANNELS`) never applies: a column
has at most 32 rows. Strip traffic uses the page loader, so `STRIP_THREADS`,
`STRIP_READS` and `ENCODE_SLOTS` bound the server work as for panels. On a link
measured at 4 MB/s or faster (`MATRIX_CAP_RATE`, the page's link rate) All pairs
downloads at most 2 strips at once over all origins (`MATRIX_CONCURRENCY`), so
another browser's strip view keeps half the server's 4 strip threads. Another
browser opening the cross dynamic view during a cold All pairs load on loopback
completed in 9.0 s instead of 6.0-6.8 s alone (12.7 s with 4 downloads); with
two All pairs loads, 14.3-15.0 s (16.4 s). The cap costs the matrix itself
about 9-11 s unthrottled (40.6 s to 49.0-51.6 s). On a slower link the matrix
keeps every download: there the link bounds it and the server is mostly idle.

Measured with 15 antennas, 24 h, cross amplitude, headless Chromium at 1600 x
1200 against read-only instances, December 3
([details](resources-and-storage.md#memory-and-bandwidth)):

| | Tiles (`/array/pairs`) | Strips |
| --- | ---: | ---: |
| First cell, unthrottled | 6.1 s | 0.5-0.8 s |
| All cells final, unthrottled, cold server | 17.0 s (27.4 s in an earlier run) | 49.0-51.6 s (40.6 s without the fast-link cap) |
| Wire bytes, first view | 170.6 MB | 196.7-198.1 MB |
| First cell at 1.4 MB/s | none in 600 s | 0.9-1.0 s |
| All cells final at 1.4 MB/s | none in 600 s | 156.5-156.6 s |
| Refresh after a new snapshot | 170.6 MB, 23.5 s | 1.3-2.3 MB, 9.0-10.5 s |

The first cell comes from the strips the cross dynamic view already holds (its
reference column). The cold-server time is bound by the server's per-request
cost (23 ms per strip: cube read 12 ms, packing 5.7 ms, gzip 5.3 ms; about 29
strips per second with 4 downloads, 23 with the cap of 2); at 1.4 MB/s the link
bounds it (196 MB / 1.4 MB/s = 140 s). A strip format that sends a cell-capped
thumbnail for All pairs would cut both; it is not built.

### Change waterfall transport

In `frontend/src/components/vis/stripSettings.ts`, set
`PAGE_WATERFALLS='tiles'` for server-rendered Dynamic spectrum panels or
`MATRIX_WATERFALLS='tiles'` for server-rendered All pairs. All pairs also
falls back to tiles if the selection exceeds its strip budget. Shorten the
window, reduce the antenna count or select Phase to fit more pairs.

Use `STRIP_SCREEN_FIRST`, `STRIP_PREFETCH`, `STRIP_EARLY_PREFETCH` and
`STRIP_EXTRA_TUNNELS` to control visible-panel priority, background downloads,
prefetch outside Visibilities and extra connection probes. `LIGHT_SNAPSHOT`,
`SPECTRUM_PREFETCH` and `PAUSE_HIDDEN_STRIPS` control metadata-only snapshots,
preloading of spectra and cancellation when a strip view is hidden.
`MATRIX_FILL` changes the order in which matrix strips load. Rebuild the
frontend using the [staged asset procedure](../frontend/README.md#build-and-development).

In `casm_monitor/web/visibility_strips.py`, set `STRIP_FORMAT = 1` to send
full float32 display values at higher bandwidth. `STRIP_THREADS` and
`STRIP_READS` bound concurrent strip requests and cube reads. Server code
changes take effect after a web restart.

### Processing bar

The processing controls sit in one bar directly above the plots and above All
pairs, in processing order: **Night template** (**Subtract night template
(crosstalk)**, **Mean** / **Median**, **Night window**), **Fringe-stop** (**Off**,
**Sun**, **Cyg A**, **Cas A**; Off is the API's `raw`) with **Subtract delay
model** nested under it (indented, smaller, dashed left edge), and **Source
elevation** set apart at the right. The block above keeps Correlation,
Reference, Quantity, View and Time & scales. A disabled control keeps its
reason next to it (`Choose a fringe-stop source first`, `Dynamic spectrum and
All pairs only`, the night template's reasons). The operator lines sit under
the bar in this order: night window, source elevation (Cyg A, Cas A),
delay-model fit window, elevation strip legend. In the Spectrum view the bar
sits under the results heading with the fringe-stop select as its only enabled
control; the night template, delay model and elevation strip show their
reasons.
At 1600 px the bar is one row in Dynamic spectrum and All pairs and two rows
in Spectrum (its reasons take the room); at 1280 px and in compact panels it
wraps to two rows, Source elevation moving to the second, with no control
overlapping another or leaving the bar. Focus order follows the visual order
(3 stops with the source Off; 7 with the night template on and a source). "Off" replaces "Raw" only in this select: the
History viewer and saved product titles use `Raw` or
`<source> fringe-stopped`. Replies are unchanged by the move, and the page text
equals the base apart from position and the group labels. Pieces:
`frontend/src/components/vis/ProcessingBar.tsx` (groups, the nested delay
control), `processingBar.ts` (reasons, line order); checks
`frontend/tests/processing-bar.test.mjs` and
`scripts/check_processing_bar_browser.py` (no overlaps, nothing outside the
bar, rows at 1280 and 1600 px and in compact panels, focus order, page text
against a base instance).

### Night template subtraction

The [processing bar](#processing-bar) holds the fringe-stop source (Off, or
the Sun, Cyg A or Cas A, [fringe-stop references](#fringe-stop-references)) and
**Subtract night template (crosstalk)** with
**Mean** / **Median** (enabled while subtracting) and **Night window: Auto**
(**Set…** opens a PT date and start and end times; **Back to auto** returns to
the table window). Subtraction removes each cross pair's static term, a
per-channel template over a quiet night window, from the cross dynamic spectra:
Dynamic spectrum (|V|, Real, Imag and Phase; every reference), All
pairs (from strips and from server tiles), the zoom viewer and hover. It is off
by default; the choice, statistic and window stay with the tab's other
controls while the page is open (not across reloads). A line under the controls
names the window, for example `Night mean subtracted: Dec 7 04:00 to 06:00 PT
(12:00 to 14:00 UTC), 52 integrations (42 needed), Sun below about -10 deg, Cyg
A below horizon, Cas A 6 to 10 deg`; its tooltip gives Tau A, Vir A and the
Galactic centre (not scored). For a table window the line gives the table's Sun
limit, not a maximum: the table's Sun column is its search year's (2028) and in
other years the Sun reaches -9.87 deg inside a table window; a set window gives
the Sun's range over that window. An antenna the window did not record is
named (`packet input 40 not recorded in the window, baselines blank`). Titles
name the processing: the results heading
(`Baselines to <station> · |V - night mean|`, then `Night mean subtracted · Sun
fringe-stopped · <dates>`), panel labels and colour bars (`|V - night median|
(counts) · Sun fringe-stopped`), the zoom title, the All pairs heading and
window line, and the collapsed options summary, named after its contents
(`Time & scales · 24 h · Night mean subtracted · Raw`). Without processing they
read as before. In All pairs the heading, the operator line and the Plot notes
name the matrix as drawn: a Mean / Median switch keeps the previous matrix
until the new one is final, and until then they name the previous statistic; a
clicked cell's zoom title names the processing of the pixels clicked. The Plot
notes name the selected fringe-stop source (`subtracted in complex before
display conjugation and Cyg A fringe-stopping`).
Autocorrelations are never changed: the reference autocorrelation reads
`Reference auto · not subtracted` (zoom: `reference auto, not subtracted`) and
the All pairs diagonal `auto · not subtracted`. The control is disabled with
its reason in Autocorrelations, in the Spectrum view and with
`PAGE_WATERFALLS='tiles'` (the server-drawn page tiles have no subtracted
variant). The Spectrum view is not subtracted: it reads the array snapshot's
spectra, and a subtracted snapshot costs a full snapshot read per window (not
built). History, SNAPs, the Calibration tab and stored data are unchanged. When
no window qualifies, the view shows the server's reason (`Night template
unavailable: ...`).

Definition (`casm_monitor/web/night_mean.py`). For a stored cross pair (i < j)
the template S_ij(f) is, per native channel (3072), one statistic of the finite
samples of V_ij(t, f) in the window (`estimate`): the complex mean (default,
summed in time order in complex128) or the median of the real parts and of the
imaginary parts (float64). A channel with fewer finite samples than `minimum`
(80% of the window's integrations, `ceil(0.8 * window / 137.44 s)`: 42 for
2 h) has no template; its subtracted cells are missing (dark), never left
unsubtracted. V' = V - S is formed in complex128 on the stored pair, before the
conjugation of reversed pairs for display and before fringe-stopping
(`night_mean.subtract`), the order of the calibration solve
(`bf_weights_generator` `solve_calibration` subtracts the static term, then
fringe-stops). |V'|, Real, Imag and Phase all come from V'; the cube is then
complex64 as any playback cube, so strips keep their codes and the numeric
hover is the tile's arithmetic on V'.

Statistic. On the three retained nights (105 baselines of the 15 beamforming
antennas without antenna 30, 420-430 MHz left out) both give the same
adjacent-night residual at 120 min (mean 0.197, median 0.196 of the
unsubtracted power). One all-channel burst of 30 times the median |V| in one
integration moves the mean template by 0.58 of |S| and the median by 0.004; the
median costs 1.27 times the template noise and 13.5 ms per baseline against
0.9 ms (`scripts/compare_night_templates.py`). Mean is the default; pick Median
when the window may hold RFI bursts.

Window. The default (`night=auto`) is the night-window table
`casm_monitor/web/night_windows_ovro.csv`, one row per month and day of the
night's PT morning date (366 rows), generated by
`scripts/make_night_window_table.py` (`casm_monitor/web/night_window.py`): the
120 min window, on a 5 min UTC grid, with the Sun at or below -10 deg (the
Calibration tab threshold) throughout and the lowest time mean of
F_s max(0, sin el_s) summed over Cyg A (4448 Jy) and Cas A (3159 Jy) at 440 MHz,
ties to the later window; if the longest dark stretch is shorter than 120 min,
that stretch when at least 60 min, else no row (at OVRO the shortest dark
stretch is 442 min, so this never happens). Rows store UTC times of day, so the
window follows the sky, not the clock, across daylight-saving changes; the
request path does a table lookup only, with no ephemeris. The table is built
for 2028; against a fresh search for every night of 2026, 2027, 2029 and 2030
its window starts or ends at most 5 min away, the Sun reaches at most -9.87 deg
inside it and its score is at most 6.1% above that night's best
(`tests/test_night_window.py` fails if sampled dates drift more than 5 min).
The server takes the most recent night whose window ends by the display
window's end, lies in retained data and holds at least 80% (`MIN_FRACTION`) of
its expected integrations from shards that hold every antenna of the view that
the window recorded; older nights are tried while their window is retained (at
most 8). A shard's antennas are the collector's wired set when it wrote the
shard (`meta.inputs`, `functional` in `antenna_layouts/current`), so an antenna
wired after the night is in none of the window's shards: it is left out of the
coverage rule, its baselines are missing (blank), the reply lists it in
`night.unrecorded` and the operator line names it. An antenna recorded in only
part of the window counts, so a night short of coverage for it falls back to
the night before. Retained data held one 24-input set in all 1,909 `vis_full`
and 32,231 `vis_avg8` shards on December 7, 2026, so no antenna was absent. The window
of a night is fixed once chosen: integrations that arrive late inside it change
the window's shard identities, so `v` and `source` change, the browser reads a
new table and refetches the subtracted strips; a window that loses coverage
falls back to the night before. The antennas are those of the whole view (the
selection and the reference; in All pairs every antenna of the matrix,
`night_inputs`), so every table of one view names one window. A requested
window (**Set…**, `night=START,END`) is 60 min to 3 h long, inside retained
data and ending by the newest data, and needs the same 80% coverage; it is
allowed with the Sun above -10 deg or Cyg A or Cas A above the Calibration
tab's caps (20 and 15 deg), and the operator line then states the elevations
and a warning (`Cas A up to 26 deg, above the Calibration tab cap of 15 deg`).
On the three retained December nights the table window and the Calibration
tab's ranking at 120 min differ by 1 to 3 min and give the same residual and
repeatability within 1% per baseline group; from February to March the table
window scores 18 to 37% lower. North-south templates of adjacent nights differ
by 0.34-0.37 of |S| even at 3 h (east-west 0.05-0.22), and one night's
template applied to the adjacent night (mean |V_B - S_A|^2 over mean |V_B|^2)
leaves 20 to 29% of the power on mostly north-south baselines and 0.5 to 7.5%
on mostly east-west ones, at windows of 30 to 180 min (own-night floor 2 to 4%
north-south). The static term of short north-south baselines does not converge
between nights; the template removes the term of the night it was formed on. The Calibration tab's own
suggestion is unchanged (`tests/test_calibration_planning.py`).

Layout. A dated layout starts at 00:00 UTC of its file date
(`casm_antenna_layout_YYYY-MM-DD.csv`, `science.select_layout`). A display span
that crosses a layout date is refused whole with the existing 400 `Split this
selection at the dated layout boundary`, with the night template on or off, so a
rolling view shows nothing until its window no longer spans the date (24 h for a
24 h view). The table window of the night after the change ends by 14:05 UTC
that day, so when a 24 h view returns the automatic window is already in the new
layout. A template applies only to chunks of its window's layout (a window that
spans a layout date counts as another layout). The 422 `Night template
unavailable: antenna layout changed after the template night, set a window after
the change` is reached by a set window from before the change, by the automatic
rule stepping back over a night short of coverage to one before the change, and,
for a rolling window shorter than 24 h, by the automatic rule between the window
clearing the date and that night's window completing. It refuses each chunk, and
the server does not step back further for this cause. A window recorded with
other frequency channels is refused the same way without stepping back (422,
`... the template night was recorded with other frequency channels, set a window
recorded with the current ones`). The page shows a 422 at once and does not ask
again until Refresh or another request (window, statistic, antennas). An
F-engine re-sync can shift per-board sample delays, so a template from before a
re-sync can leave or add crosstalk on baselines between boards. The automatic
window corrects itself when the next night window completes (a 24 h view is
consistent again 24 h after the re-sync); a set window must be moved by the
operator. No code guards against re-syncs.

API. `GET /api/science/array/strips` takes `night=auto` (the table window) or
`night=START,END` (Unix seconds, 60 minutes to 3 hours), `night_estimator`
(`mean`, the default, or `median`) and `night_inputs` (packet inputs the window
is chosen for; must include every table antenna and the reference; at most 48;
default the table's own). Cross mode only; `night_estimator` or `night_inputs`
without `night` is 400. The reply adds `night`: `start`, `end`,
`integrations`, `expected`, `minimum`, `estimator`, `rule` (`table` or
`explicit`), `minutes`, `target_minutes`, `short_night`, `dark_minutes`,
`score_jy`, `sun_limit_deg`, `altitude_range_deg` (min and max over the window
for the Sun, Cyg A, Cas A, Tau A, Vir A and the Galactic centre), `warnings`
and `inputs`. Its strip URLs carry `night=START,END` (shortest round-trip
floats) and `night_estimator`, so window and statistic are in every strip URL,
browser cache key, ETag and `v`; `v` and `source` also hash the window's shard
identities, so a late or republished shard in the window changes them and held
strips are not reused. Without `night`, every URL, validator, ETag and body is
the same as before the option existed; `scripts/check_night_mean.py
--compare-off` checks this byte for byte against an older instance. A strip
whose window has no shards left gets 410 (`Saved integrations of the night
template window are no longer retained; reload`) and more than 128 window
shards 409; the browser renews the table on 409 or 410 as for any strip. A
window with other frequency channels, or a chunk of another layout than the
window, gets 422 with the plain message above; the browser shows it at once.
No qualifying window, or a requested window outside the data or short of
coverage, gives 404 with the reason; a set window older than the retained data
reads `Night template unavailable: the requested window starts before the
oldest retained data (<start PT>)`. The reply's `night` adds `unrecorded`
(packet inputs absent from every shard of the window).
`/array/strip` accepts `night` and `night_estimator` only together, with
`mode=cross` and `resolution=full`. Hover strips with `night` subtract, then
fringe-stop for a source reference, in complex128 for the one pair.
`GET /api/science/array/pairs` takes the same `night`, `night_estimator` and
`night_inputs` (native resolution only) and adds `night` to its reply; the
batch cache key includes window and statistic.

Server work. Templates are computed when a strip or pair batch first needs
them and held per stored pair, window, window shard identities and statistic
in a byte-bounded LRU (`night_mean.TEMPLATES`, `TEMPLATE_BYTES` 64 MiB, 48 KiB
plus 1 KiB per entry: about 1,300 pair windows, All pairs of 15 antennas for 12
windows). Each entry is a copy of its pair's template, so a held template
never pins the 16-pair batch array. One computation per key at a time;
concurrent requests wait for it. A set window's source elevations are computed
once per window (`night_window.explicit_altitudes`, an LRU of 64 windows under
one lock), so the 15 table reads of All pairs do not each wait for the
ephemeris.
Pairs are read 16 at a time (`TEMPLATE_BATCH`: at most 31 MB of complex64 for a
3 h window, about 93 MB while the median holds its float64 copies) through the
row cache without admitting the night rows. The work runs in the strip route's
worker threads under `STRIP_THREADS`, `STRIP_READS` and `ENCODE_SLOTS`, never
on the event loop. For the 15 beamforming antennas the templates cost 0.10 s
(mean) and 0.19 s (median) for the cross view's 14 pairs and 0.39 s and 1.58 s
for All pairs' 105, once per window
([measured](resources-and-storage.md#memory-and-bandwidth)).

Frontend. `NIGHT_TEMPLATE=false` in `frontend/src/components/vis/stripSettings.ts`
hides the controls; no request then asks for a subtracted variant. The pieces
do not depend on the page that hosts them: `components/vis/nightTemplate.ts`
(query, identity, labels, operator line, window form), `NightControls.tsx`
(switch, statistic, window), `processingTitles.ts` (every title). The strip
cache, coverage and limits key on the strip URL, so plain, mean and median
strips never mix and colour limits are derived again; subtracted strips of
different antenna sets of one window and statistic share positions through
`source`. Switching between Mean and Median keeps the drawn picture until the
other statistic's view is complete with final limits (page waterfalls and All
pairs); any other change fills in as before. The strip record stores `night`,
the statistic and a requested window only for a subtracted view, and the early
download asks for subtracted strips only for a view recorded with them and
never for a set window (it can leave retention while its record lives). A
restored choice (tab state or strip record) with an unknown statistic or an
invalid window is dropped or reset to the default. A set window the server
answers 404 for as older than the retained data falls back to Auto with a
one-line notice (`The set night window Dec 1 01:10 to 03:10 PT (09:10 to 11:10
UTC) is older than the retained data; back to the automatic window.`). The
window form reads an end at or before the start on the next PT calendar date,
so a window across midnight into a daylight saving change has its true length
(2027-03-13 23:30 to 03:00 is 2.5 h). When the automatic window moves to the
next night (once a day) every subtracted strip URL changes and the view
fetches its whole strip set again (29.9 MB for the 15-antenna Dynamic
spectrum view, |V|, 24 h). The
other-mode prefetch never does: from a subtracted cross view it prefetches
autos, and the auto view is never subtracted. All pairs reports an error when
its columns name different windows (a night boundary passed between table
reads) and Retry reads them again. Subtracted strips are 22% larger (29.8 MB
against 24.5 MB for the 15-antenna cross view): at 1.4 MB/s the view completes
in 22.8 s (mean) and 23.1 s (median) against 19.3 s plain, first colours
within 0.5 s of plain; All pairs of 15 antennas from a cold server completes in
59.7 s (mean) and 68.8 s (median) against 49.9 s, peak server memory 3.40 GB
against 3.32 GB
([measured](resources-and-storage.md#memory-and-bandwidth)).

Checks: `tests/test_night_mean.py` (both statistics, missing channels,
minimum, window choice and fallback, requested windows and warnings,
validators and `source`, option-off identity, conjugation, order with each
fringe-stop source, autos, an antenna absent from the window, layout and
channel refusals, reversed pairs with a fringe reference on the pair route,
cache bound, copies and single flight, cached elevations of a set window,
window choice on the real table across noon, midnight and both DST dates),
`tests/test_night_window.py` (search rule, ties, short nights, table shape,
DST, drift against a fresh search),
`frontend/tests/night-template.test.mjs`,
`frontend/tests/processing-titles.test.mjs` and the night cases in
`frontend/tests/strip-matrix-hooks.test.mjs`. On real data
`scripts/check_night_mean.py` recomputes strips and hover from the shards with
NumPy (`--estimator median`, `--window START,END`; `--compare-off URL` compares
replies without `night` against a base instance, and needs both instances
started with their own `CASM_MONITOR_OBSERVATION_ROOT` and
`CASM_MONITOR_WORKSPACE=1` for `/render`, with one `membership.json` copied
into both roots, since snapshots and manifests carry its inspection time),
`scripts/check_night_template_physics.py` gives residuals by night and day,
`scripts/compare_night_windows.py` compares the table window with the
Calibration tab's rule, `scripts/measure_night_template_cost.py` the template
cost and `scripts/measure_night_mean_browser.py` the browser timings and
screenshots (`--hold`: All pairs during a Mean to Median switch, the heading
naming the drawn matrix).

### Fringe-stop references

The **Fringe-stop** select of the [processing bar](#processing-bar) offers
**Off**, **Sun**, **Cyg A** and **Cas A** (titles `Sun fringe-stopped` and so
on; names from `frontend/src/lib/sourceLabels.ts`, shared with the Calibration
tab). A source
reference multiplies each cross pair by exp(-i 2π f τ), τ = (r_j - r_i) · ŝ / c,
with `FRINGE_STOP_SIGN` -1, the dated layout's positions and ŝ from
`casm_vis_analysis.sources.source_enu`: the Sun reference's code with another
source name (`vis_ops.source_delays`, `vis_ops.fringe_stop_source`;
`fringe_stop_sun` calls it with `sun`). Names are those of
`cal_defaults.KNOWN_SOURCES`; `vis_ops.FRINGE_REFERENCES` lists the offered
ones (`raw`, `sun`, `cyg-a`, `cas-a`). Tau A and Vir A work in
`fringe_stop_source` but are not offered: routes answer 400 until they are
added to `FRINGE_REFERENCES` and `processingTitles.FRINGE_SOURCES`.

Every path that takes `reference` accepts them: the array snapshot (Spectrum
and server tiles), strips and hover, All pairs (strips and
`/api/science/array/pairs`), History playback and the saved-product renderer
(`/api/science/render`, title `Cyg A fringe-stopped`). The reference is in every
URL, cache key, ETag, `v` and `source`, as `sun` is. With the night template the
pair is subtracted first, then fringe-stopped; hover forms both in complex128
for the one pair. Titles name the reference as for the Sun
(`Phase(V - night mean) · Cas A fringe-stopped`).

A source below the horizon is allowed: the phase then follows its direction
below the horizon. For `cyg-a` and `cas-a` the snapshot reply adds
`reference_altitude` (`source`, `min_deg`, `max_deg`, `below`: [first, last]
sample times under the horizon, `step_s` 600; `calibration_planning.reference_altitude`),
and a line under the processing bar states it, for example `Cyg A elevation over the
window: -12 to 86 deg; below the horizon Dec 6 23:41 to Dec 7 06:01 OVRO
local`. Span edges are 10 min samples; the plots do not mark the times. Raw and
Sun replies carry no such field, so their bodies are unchanged: the 1,316
replies of the [option-off comparison](#night-template-subtraction) are byte for
byte and ETag for ETag those of the base.

Checks: `tests/test_fringe_sources.py` (names against `KNOWN_SOURCES`, Sun path
bit for bit, an independent NumPy fringe-stop for Cyg A and Cas A at rtol
1e-12, a Cyg A point source over a December transit whose direction comes from
astropy HADec with spherical trigonometry, stopped to under 0.01 rad of phase
drift, transit elevation 86.5 deg at OVRO, accepted and refused references,
elevation spans), the source cases in
`tests/test_visibility_strips.py` and `tests/test_night_mean.py`, and the
reference cases in `frontend/tests/processing-titles.test.mjs` and
`frontend/tests/night-template.test.mjs`. `scripts/check_night_mean.py
--references raw,sun,cyg-a,cas-a` (with `--no-night` or `--estimator median`)
recomputes hover with its own fringe-stop: at most 0.50 float32 ulp for every
reference; codes within half a step, phase within one bin.

### Delay model subtraction

**Subtract delay model** (nested under **Fringe-stop** in the
[processing bar](#processing-bar)) offers **Off**, **Linear** and **Per-channel
phasor** (API `delay_model=off|linear|phasor`, the model names of
`casm_vis_analysis.delay`). It removes the residual phase left after
fringe-stopping, the "Delay-subtracted" stage of the calibration notebooks
(`casm_vis_analysis.calibration_checks.phase_stages`). It is disabled with
`Choose a fringe-stop source first` while the source is Off, and with the night
template's reasons in Autocorrelations, in Spectrum and with
`PAGE_WATERFALLS='tiles'`. Off by default; the choice stays with the tab's
controls while the page is open. It applies to Phase, Real and Imag in Dynamic
spectrum, All pairs (strips and server tiles), the zoom viewer and hover.
History, Spectrum, the Calibration tab, `/render` and stored data are unchanged.

Definition (`casm_monitor/web/delay_model.py`). Per stored cross pair (i < j),
in this order and before the conjugation of reversed pairs for display: the
night template is subtracted when on, the pair is fringe-stopped toward the
selected source, and the model is removed. The fit uses m(f), the complex mean
of the finite samples over the fit window of that same night-subtracted,
fringe-stopped pair. A channel of m(f) is missing when it has fewer finite
samples than 80% of the window's expected integrations (21 for 60 min at
137.44 s, the night template's rule, `night_mean.minimum`).

- Linear (`linear_fit`): coherence |sum_f m(f) exp(-i 2π τ f)| over τ on a
  0.5 ns grid to ±1000 ns (capped at the channel Nyquist delay, 16.4 µs for
  CASM, so the range is ±1000 ns), quadratic refinement of the peak, intercept
  = angle(sum_f m(f) exp(-i slope f)); every integration is multiplied by
  exp(-i (slope f + intercept)) over every channel. The search and intercept
  use the channels with a finite m(f) outside 420-430 MHz (the notebooks'
  freq_mask; 2744 of 3072); the correction is applied to all 3072. On the
  uniform CASM grid the coherence comes from one zero-padded FFT of 65,536
  points (the same sums as `linear_fit`'s phasor matrix); slope, intercept and
  quality agree with `linear_fit` on the same channels within 1e-9 rad, the
  delay within 1e-7 ns, on the CASM grid, a 16-channel grid and an uneven grid
  (direct sums).
- Per-channel phasor (`phasor_fit`): each channel is multiplied by
  exp(-i angle(m(f_k))), over every channel, 420-430 MHz included. A channel
  whose m(f) is missing or zero has no phase; its cells are missing (dark),
  never left unchanged.

Linear fit quality, per stored pair, as `linear_fit`: `r_squared` =
(|sum_f m(f) exp(-i (slope f + intercept))| / sum_f |m(f)|)², the coherent
fraction left after the fit; `peak_to_secondary_ratio`, the coherence peak over
the highest value outside ±2 first nulls of it (the first null is 1000 ns over
the longest run of fitted channels in MHz: 18.4 ns with 420-430 MHz left out);
`low_quality` when r_squared < 0.7 or the ratio < 2. `at_edge` marks a delay
within one first null of the band (18.4 ns, from the channels outside 420-430
MHz whether or not they are missing) of the ±1000 ns limit, so a fit with
scattered missing channels is not marked at the limit. A delay beyond the range
leaves structured sidelobes inside it, so it shows as `low_quality` rather than
at the edge. The fit is applied in every case. A panel with a doubtful fit adds
`delay fit low quality` (or `delay at search limit`) to its footer; in All
pairs a `!` marks the cell. Hover, the enlarged panel and the All pairs cell
zoom give `Delay fit 10.5 ns, r² 0.49 · delay fit low quality`, the delay of the
displayed pair. The reply gives `delay_ns` for the stored pair. A plot of the
reverse pair shows the opposite sign. A
pair whose m(f) has no finite non-zero channel (an antenna absent from the fit
window, or too few samples in every channel) gets no fit: its cells are
missing, never rotated by a search-edge delay, it is marked `no delay fit`, and
hover reads `No delay fit: too few usable samples in the fit window`.

Autocorrelations are never changed. The factor has unit modulus, so |V| is
unaffected: in |V| the page uses the strips without the delay model, asks for
no delay variant and says so (`Delay model: |V| is unaffected. Phase, Real and
Imag show it subtracted.`).

Fit window. 60 min centred on the selected source's most recent complete upper
transit (from the [sky-event](#source-elevation-strip) code) whose window ends by the
display window's end and lies in retained data, holding 80% of its expected
integrations (21 of 26 at 137.44 s). Otherwise the transit before, back at most
8 days. Coverage is counted in time, from distinct saved stamps; an antenna of
the view that the window did not record is named in the line and its baselines
are missing. When no transit qualifies the reply is 422 `Delay model
unavailable: no Sun transit in the retained data holds 80% of its
integrations`. A fit window of another dated layout than a chunk refuses that
chunk with 422 (`Delay model unavailable: antenna layout changed after the fit
window`), as does a window recorded with other frequency channels (`... the fit
window was recorded with other frequency channels`). A strip table refuses the
same cases whole with the same 422 texts, checked before any fit is computed:
a fit window in another dated layout than the table, a fit window spanning a
layout change, or other channels. The line under the bar
names the fit and counts doubtful baselines, for example `Delay model
subtracted: linear fit over Dec 7 11:14 to 12:14 PT (19:14 to 20:14 UTC) around
Sun transit, 27 integrations, Sun elevation 29.7 to 30.1 deg, 420 to 430 MHz
left out of the fit; 14 of 14 baselines: low-quality fit. |V| is unaffected.`
(also `N of M baselines: delay at the ±1000 ns search limit` and `N of M
baselines: no fit, blank`). Titles and colour bars read `Sun fringe-stopped ·
linear delay model subtracted` or `· per-channel phasor subtracted`; the
reference auto panel's footer reads `Reference auto · no delay model` (`·
not subtracted, no delay model` with the night template).

Known limit. A Cyg A or Cas A transit by day is dominated by the Sun, so the
fit then models the Sun's residual phase, not the source's. The line gives the
Sun elevation over the fit window and, when the Sun is up for a Cyg A or Cas A
fit, adds `daytime Cyg A transit, the Sun dominates this fit`. In December Cyg
A transits in daylight at OVRO.

Known limit. With server tiles (`PAGE_WATERFALLS='tiles'` and the All pairs
tile matrix) each batch of 16 pairs chooses the fit window from the snapshot
end. In the minutes after a transit's fit window ends, the shard that completes
it can be saved between two batches, so they choose different transits; the
matrix then stops with `Delay model fit window changed between batches; refresh
the array`, and Refresh draws it with the newer window. Strip views choose one
window per table and do not have this case.

API. `GET /api/science/array/strips` (cross mode, a source reference) takes
`delay_model=linear|phasor` (`off` or absent: as before, the same reply and
cache key on every route) and `delay_inputs` (the packet inputs `unrecorded`
is counted over, so every table of a view names the same ones; the fit window
does not depend on them; must include every table antenna and the reference;
at most 48; default the table's own and the reference; 400 without
`delay_model`). The reply adds
`delay`: `model`, `source`, `transit`, `start`, `end`, `minutes`,
`integrations`, `minimum`, `sun_elevation_deg` ([min, max], 0.1 deg),
`unrecorded`, `baselines` (per stored cross pair of the table: `pair`,
`channels`, `missing`, and for `linear` `delay_ns`, `r_squared`,
`peak_to_secondary_ratio` (null when there is no secondary peak),
`low_quality`, `at_edge`) and for `linear` `search_ns` (1000) and
`excluded_mhz` ([420, 430]). Strip URLs carry `delay_model`, `delay_window=START,END` and
`delay_digest` (the window's shard identities); `v` and `source` also hash the
window's shard identities, so model, window and its shards are in every strip
URL, browser cache key, ETag and `v`. `/array/strip` accepts the three only
together, with `mode=cross`, `resolution=full` and a source reference (400
otherwise, `The delay model needs a fringe-stop source` for `reference=raw`).
A strip whose window shards changed gets 409 and one whose window left
retention 410 (`Saved integrations of the delay model fit window are no longer
retained; reload`); the browser renews the table as for any strip.
`GET /api/science/array/pairs` takes `delay_model` (native resolution and a
source reference) and `delay_inputs` (every antenna of the matrix, for
`unrecorded`; must include every antenna of the batch's pairs; default those),
chooses the fit
window from `t1` and adds `delay` with the batch's `baselines` to its reply;
the batch cache key includes model, window, shards and `delay_inputs`. A
reference outside the supported ones or a non-finite `t1` is 400 before any
fit window is chosen. With the night
template on, its window and statistic also enter the fit's identity. Omit
`delay_model` to leave the correction off.

Server work. Corrections are computed when a strip, hover strip or pair batch
first needs them, held per stored pair, model, fit window and its shard
identities, fringe-stop source, positions and night identity in a byte-bounded
LRU (`delay_model.FITS`, 64 MiB), one computation per key at a time, as
read-only copies; Sun elevations per window in an LRU of 64. The work runs in
the strip and pair routes' worker threads, never on the event loop.

Frontend. `components/vis/delayModel.ts` (choices, reasons, query, identity,
titles, operator line, baseline marks and hover text), `ProcessingBar.tsx` (the
nested control), `processingTitles.ts`. The page asks for a delay variant only
for Phase, Real or Imag with a source selected; every table and batch of a view
names all of its antennas in `delay_inputs`; the client position key, the strip
record and All pairs batches name the model and fit window, and All pairs
reports `Delay model fit windows differ between columns; refresh` when columns
name different windows. All pairs joins the `baselines` of its columns or
batches. The early download asks for a delay variant only for a view recorded
with one; the other-mode prefetch (autos) never does.

Checks: `tests/test_delay_model.py` (the linear fit and the phasor against
`casm_vis_analysis.delay`, a missing channel, a known delay and a second
component, window choice and its 422, order night then fringe-stop then delay
model, conjugated pairs, autos, identity in URL, `v`, `source`, ETag and the
fit key, a changed fit shard, option-off formulas, layout refusal, the pair
route, single flight and copies; strips and hover within 1 float32 ulp of
NumPy; quality against `linear_fit`, noise only, a delay beyond the range, a
zero or missing mean, the 420-430 MHz band left out, the minimum-sample rule,
`baselines` in tables and batches, `off` as absent, `delay_inputs`, pair route
validation, single-flight Sun elevation, the table's layout and channel
refusals before any fit, the search-limit margin with missing channels),
`tests/test_night_mean.py` (each night table refusal is a 404 naming the
template), `frontend/tests/delay-model.test.mjs` (control states, titles, line
and counts, request keys, baseline marks and hover text, the fit the page is
told of, records and early download), `frontend/tests/visibility-strips.test.mjs`
and `night-template.test.mjs` (a refused table, 422 or night 404, kept until
another view or Refresh) and
`frontend/tests/processing-bar.test.mjs`. On real data
`scripts/check_delay_model.py` measures residuals and cost, and
`scripts/check_delay_model_browser.py` the screenshots, request counts and the
low-quality marks, counts, hover and zoom lines.

### Baseline components in plot headers

Each cross-correlation plot labels NS and EW beside its station and antenna number, in metres to two decimal places.
These are signed horizontal components from the reference to the displayed antenna: positive NS is north, positive EW is east.
They use the ENU positions and reference belonging to the displayed snapshot, including while a replacement view loads.
Autocorrelations omit NS/EW, including the reference auto and All-pairs diagonal. Missing cross-correlation reference positions show a dash.
Spectrum, Dynamic spectrum, enlarged panels and history cards use the same labels.
An enlarged All-pairs cell uses its column antenna as the reference; the cell tooltip also gives the components.
Pinned and historical plots use their saved input geometry. Changing the live reference does not rewrite a pinned plot's baseline.
This display calculation uses metadata already loaded by the page and makes no extra data request.

### Source elevation strip

A strip under each dynamic spectrum raster plots Sun, Cyg A, Cas A and Tau A elevation at OVRO.
It shares the waterfall's column, width and time range. It appears in Dynamic spectrum panels,
including autos, expanded panels and All-pairs cell zooms. Each plot has its own compact legend
between the waterfall and the elevation curves, including in downloaded PNGs.
The legend wraps into rows on narrow panels without placing text over the curves.

The processing bar has separate **Sun**, **Cyg A**, **Cas A** and **Tau A** checkboxes.
All four start checked. Uncheck a source to hide its curve, legend entry and hover value in every elevation panel.
Expanded plots, All-pairs cell zooms and downloaded PNGs use the same selection.
The selection survives switching monitor tabs during the current page session; a reload starts with all four selected.
These checkboxes filter cached sky data locally and do not change the visibility data or fringe-stop source.
Unchecking all four hides the elevation areas. The main Source elevation toggle also hides the areas while preserving the source selection.

The elevation area is 60 px high in normal and compact panels, and 90 px when expanded.
These heights include the bottom border and exclude the legend. Ticks mark 0°, 45° and 90°.
The horizon has a faint line. Source curves are 1.5 px: Sun amber solid, Cyg A blue dashed,
Cas A green dotted and Tau A purple dash-dot. No curve is drawn below the horizon.
A curve ends at the interpolated horizon crossing. There is no separate time axis or colour bar.
The larger area and per-panel legend replace the original 30/24/40 px bands and page-level legend.

A narrow panel's time axis requests distinct ticks (`spacedTimeTicks`). A 149 px or 100 px panel
covering 24 h shows 00:00 and 12:00. Before its width is measured, a panel uses the normal height.
The elevation area's horizontal mapping follows box zoom and pan without another sky request.

Hover over either the waterfall or the elevation area to see the selected source elevations at the pointer time.
The readout uses whole degrees, or “down” for a source below the horizon.
It uses two rows of two sources so the four values fit inside the tooltip.
Values are interpolated from held five-minute samples, without another request.
Outside the held samples there is no curve or horizon line. The hover adds
`Elevation not loaded for part of this range`.

Toggle. **Source elevation** in the processing bar is on by default and stays
with the tab's controls, like every Visibilities control. Off, no strip, legend
or request: the plots draw as on main. It is disabled in Spectrum (`Dynamic
spectrum and All pairs only`). The All pairs thumbnails have no strip. History
playback has none: its viewer (`VisibilityPlayback`) draws its own frames and
does not use the panel component. When the read fails, the line under the bar
reads `Source elevation unavailable (...); the plots are unchanged.`, each
strip keeps its height and frame with no curves drawn, and the read is tried
again once per new snapshot.

Definitions (`casm_monitor/web/sky_events.py`). Elevation is the geometric
elevation of the source centre (astropy AltAz at OVRO, no refraction,
`casm_vis_analysis.sources.source_altaz`), the convention of the Calibration
tab and of the fringe-stop elevation line. Rise and set are the 0 deg
crossings, so the Sun's rise is later and its set earlier than an almanac's,
which uses the upper limb and refraction. A transit is the elevation maximum,
a lower transit the minimum. Cas A never sets at OVRO (lowest about 6 deg), so
it has upper and lower transits only. Per UTC day the server samples every 300
s with 1 h either side, then refines each event on 30 s samples using linear
crossings and parabolic peaks. Events and samples are UTC, so daylight saving changes move only the PT
labels. The regression tests also check Tau A's event times within 15 seconds and its elevation samples within 0.05 degrees.

Drawing (`frontend/src/components/vis/skyEvents.ts`, `ElevationStrip.tsx`,
`elevation-strip.css`). The panel legend is grid row 2 and the curves are row 3, in the raster's column.
Time labels use row 4. Negative margins close the 5 px grid gaps between the raster, legend and curves.
Paths are in CSS px with the raster's own mapping x = (t - t0) /
(t1 - t0) * width over its plotted range (`rasterPlace.ts`, shared with the
raster's placement): the samples inside the range plus the interpolated ends,
one SVG path per source.

Known limit. The enlarged panel and the All pairs cell zoom hold their
snapshot while the page keeps the live reply, read for whole UTC days around
the live window. Once the live window's start passes 00:00 UTC (16:00 PST),
the part of a held zoom before that midnight has no curve, and its hover says
`Elevation not loaded for part of this range`, until the zoom is closed and
opened again.

API. `GET /api/science/sky-events?start=&end=` (Unix seconds; span at most 8
days, between 2000 and 2100; 400 otherwise) returns `version` 3, `start`,
`end`, `horizon_deg` 0, `refraction` false, `events` [{`source` (`sun`,
`cyg-a`, `cas-a`, `tau-a`), `kind` (`rise`, `transit`, `set`, `lower_transit`), `time`,
`elevation_deg`}], `up` {source: [[from, to]]} clipped to the span, and
`elevation` {`start`, `step_s` 300, `deg` {source: [deg, 2 decimals]}}: the
samples every 300 s from the last at or before `start` to the first at or
after `end`. `Cache-Control: private, max-age=86400`, with a weak ETag and 304
on revalidation. The browser adds `v=3` to the request URL so a fresh cached three-source reply cannot hide Tau A. The browser asks for whole UTC days around the window (10
min margin), so a rolling view asks again only when it enters a new day, and
holds 8 replies. The original three-source reply measured 5,132 bytes gzipped for two days
and 2,753 bytes for 24 h. Tau A adds one track and its events; these older sizes are not the four-source payload size.

Server work. Events and samples are computed once per UTC day under the shared
offline-ephemeris lock, in 2 worker threads, never on the event loop, one
computation per day at a time, held for 32 days. The original three-source benchmark cost 0.10 to 0.12 s per day
cold (0.74 s for the first of a process, which loads the ephemeris). The
page's two-day request computes three days (its end is the next midnight):
0.40 s cold through the route, 3 ms held, 0.05 ms of it to assemble the reply.

Browser cost. One request per page. Turning the strip on with the reply held
takes 79 to 89 ms to the second frame with 15 panels (54 to 55 ms to turn it
off, which also re-renders every panel) and 97 to 101 ms with 24 (70 to 73 ms
off): the strips add 25 to 34 ms to a full re-render (headless Chromium,
1600 px, medians of 5 in two runs). Hover adds no request.

Checks: `tests/test_sky_events.py` (event times and 300 s samples against
astropy, Cas A circumpolar, transit elevations, up intervals across days, DST
dates, reply size, span checks, single flight and the day bound, the
ephemeris lock, route caching, the event loop kept free),
`frontend/tests/source-elevation.test.mjs` (curve vertices against the
raster's mapping under zoom and pan on a December and a June day, clipping
at the horizon, hover interpolation, a range past the held samples, toggle
off asks nothing), `frontend/tests/plot-ticks.test.mjs` (the narrow 24 h time
axis at 149 and 100 px)
and `scripts/check_source_elevation_browser.py`
(screenshots, geometry, heights, hover, requests, failure, render time).

## Checks

The visibility playback tests cover saved frames, fixed ranges, transport and cache behavior.
