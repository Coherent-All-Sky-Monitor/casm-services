# Beams: optional live power previews

The **Beams** tab reads a monitor-owned numerical cache. Its separate worker
reads completed continuous raw dumps on both correlator nodes. It does not create a
filterbank, change recording settings, delete raw data or control the solar
janitor. All feature code and its service definition live in `casm_monitor`.

## Display

The default **Today** view shows cached data from midnight in
`America/Los_Angeles` through the current time. UTC display changes labels,
not this local-day boundary. Daylight-saving transitions use the actual local
midnights. If no data exists today, the default shows **All available data**
until today's first samples arrive. An explicit All available data selection
stays selected on refresh. That separate tab shows retained history up to
30 days. Each view fits each beam's own available samples within the selected
window. A short CB history does not inherit IB's longer time axis. Fixed 1-hour, 6-hour,
24-hour, 48-hour, week and month tabs appear only when the displayed history
spans that duration and has data in that recent interval. These tabs select
rolling windows, clipped to each beam's available coverage. Internal gaps
remain visible. Saved previews remain usable after raw cleanup or archival;
this does not limit history to raw files still on the recording disk.
No time tabs appear before data arrives.
If a selected fixed duration is no longer available, the view returns to Today,
or All available data when today has no samples. UTC and OVRO local time change labels only.
IB appears first. CBs with a current-day model follow their predicted Sun-peak
order. If the model is unavailable, a matching retention schedule or the
closest daytime Sun approach supplies display order only. Unknown pointings
sort by beam number. Discovery reads active writer arguments and file headers;
beam numbers and beam count are not hardcoded.

Each CB heading gives altitude and azimuth from the registered weights at the
latest raw part's timestamp. Partial or unknown deployments show Pointing
unavailable. Cached observations retain their last known coordinates. IB has
no single pointing. The top strip shows current server time and the Sun's
altitude/azimuth at OVRO. The worker uses the existing registry Sun helper;
the page reads its cached result each minute and marks it stale after three
minutes. Azimuth is measured east from north. These are display coordinates.

Each CB waterfall has a gold Sun-transit strip above its time axis. A small
**Sun expected passage time** label sits above the visible strip. The model
threshold label is omitted from the page. The model uses today's OVRO date and the deployed HDF5 geometry,
through `bf_weights_generator.plot_transit.array_factor_response`. It evaluates
all dumped CBs, including beams absent from today's retention schedule. It uses
48 frequencies and one-minute time samples, with interpolated threshold edges.
The window is one contiguous daytime run around the peak, with power at least
0.5 of beam-centre power and peak separation no more than 12 degrees. This is
the established main-lobe selection domain. Timing can differ on sky; it does
not measure the peak in these data. A dark tick marks the predicted peak.
Padded file-retention windows remain separately labelled.

Predictions are cached per local date, weights product, HDF5 signature and beam
set. The small JSON cache survives worker restarts and expires with configured
retention. Page requests never run the model. No future schedule entry becomes
a current transit. At midnight stale-day predictions disappear until the worker
supplies the new date. A successful model with no qualifying lobe reports no
half-power transit; missing geometry reports unavailable.

The strip clips to the displayed data range and follows zoom. Its text changes
from awaiting data to the visible window as coverage advances. A **Now** pointer
uses server time; an arrow shows when now lies outside the displayed interval.
The caption gives Sun-to-beam angular distance from cached Sun coordinates.
Stale coordinates do not supply a current distance. The small clock updates
only the annotation every ten seconds. Local/UTC applies to its time labels.

Each panel also gives the band-averaged array-factor FWHM along azimuthal and
altitude cuts, using the existing `_halfpower_extents` helper with 48 frequencies
and a 0.1-degree grid. Azimuthal width is on sky, not raw longitude. These are
cut widths, not fitted ellipse axes; the element primary beam is excluded.
Unresolved widths at the scan edge are unavailable, as is the azimuthal cut
above 85 degrees altitude. IB has no CB transit marker or characterised element
FWHM. Numerical-method detail remains in this manual, not a long page footer.

An observation restart is discovered from the live writer headers. Prior data
in the selected window remains visible. Matching beam histories share one
panel across observation IDs; the restart gap remains empty. Grouping requires
the same node, family, beam, sample interval and frequency grid. CBs also require
the same known weights product and alt/az. Unknown or changed CB pointings stay
separate. Requests with overlapping recordings are rejected instead of averaging
them together. A group has at most 64 observation series; additional series use
another panel. Earlier recordings need no separate history checkbox.
With no writers on either node, the page says **No beams are dumped at the moment.**
It hides history and plot controls, and sends no plot or image requests.
The lightweight catalog still refreshes each minute, so panels return when
recording resumes. Cached previews remain stored. A failed node check or stale worker status is reported as unknown,
not as recording being off. A writer with no usable header reports a check
failure until its header is available.

White scientific plots support hover values, inline box zoom, pan, back,
reset, enlargement and download. Zoom pins the current plot. Reset resumes
updates. The first three cards start loading immediately. Further off-screen
plots load when approached. The page checks metadata each
minute; fixed rolling endpoints advance in five-minute steps. All available data
uses the cached sample edges without rounding. New completed
parts invalidate the affected plots. Page reads never open raw files or SSH.
Refresh uses the same prepared-image cache workflow as Visibilities. The last
complete image, axes, colour scale, hover data and curves remain visible until
replacement JSON and its decoded PNG are ready together. Failed refreshes keep
that snapshot with an update notice. Unchanged beam windows reuse cached reads;
CB time bounds remain independent of IB history. Normalised CB plots also
depend on the matching IB parts; IB backfill invalidates their server cache.
Cached plot reads bypass the rendering lock. Uncached renders remain serial
to bound memory use and avoid duplicate work. Time-bin aggregation uses vector
operations with the same finite-sample overlap weights and peak semantics.
PNG files use the same exact 255-level blue/white/red palette for CB and IB,
and a separate missing-data grey. This reduces encoding time and transfer size without
changing pixels, dimensions, numerical hover data or time resolution.
All unzoomed overview panels share 10-second time bins for spans up to 25 hours,
including the 24-hour view. Longer histories use a coarser common step from a
fixed ladder to keep the longest span within 9000 columns. The API caps requests
at 9002 bins, including aligned edges. Bin edges share a UTC origin.
Each beam retains its own visible axis bounds;
edge bins can extend beyond that axis and are clipped. Short CB spans therefore
have fewer columns, rather than finer time bins. Frequency bins stay at eight
native channels. An explicit individual zoom can request finer bins. Automatic
backfill redraws other beams only if it crosses a shared-bin size boundary.
Pixels still fit the panel width; hover and zoom expose the finer cached bins.
Ten-second bins do not change acquisition lag or require new raw-data reads.
Background checks retry failed metadata reads. Explicit display choices remain
separate plot selections. The slow-response regression is
`scripts/check_beams_refresh_browser.py`.
These are completed-part previews. With the current 274.9-second raw parts,
updates follow part closure and reduction, so expect several minutes of lag.

**Average** shows average finite native-sample power. **Peak** shows the
maximum finite native sample across each time/frequency bin. Peak is not the
peak of an already averaged time series. **Normalised** colour uses a constant
positive reference per frequency bin. For CBs this is the finite-sample-weighted
mean IB over the displayed CB coverage. IB matching requires the same host,
observation, sample interval and frequency grid. Only overlapping cached IB
samples contribute; data outside CB coverage and in CB recording gaps are excluded.
Every recording in a joined CB history must supply a matching reference.
Peak CB plots also divide by mean IB, not peak IB. The label is **CB / mean IB**.
IB panels retain their own finite channel-mean normalization.

CB values can already include upstream IB subtraction. Negative and zero
residual means remain valid; the renderer never divides CBs by their own mean.
If any displayed CB channel lacks a positive IB reference, the entire panel
falls back to raw units with an explicit notice. Valid CB data stay visible.
**Raw power** shows the stored values, including any upstream subtraction.
No subtraction, offset, absolute-value conversion or clipping changes the data.
All CB and IB plots use the same blue/white/red colour map. Each plot retains
its own labelled limits. Signed plots use blue for negative values and red for
positive values, with symmetric limits at the 98th percentile of absolute
displayed power and zero at the colour-bar midpoint. Nonnegative plots use
2nd-98th percentile limits, with white at the middle of that range.
Hover reports the signed value in the labelled units;
values outside colour limits remain available. No RFI cleaning runs.
Each waterfall colour bar has five labelled ticks.

Each waterfall has normalised channel-power curves below it. They use the
preview bins containing the offline defaults 505, 1200, 1500 and 2000: channels
504-511, 1200-1207, 1496-1503 and 2000-2007. Legends give those ranges and their
centre frequencies. The black line averages the normalised displayed channels.
Frequency zoom omits selected bins outside the displayed band. Zero or missing
IB channel means stay undefined; lines break across missing time bins. The curve
panel has numeric hover and independent box zoom, with finer cached bins loaded
for a shorter time window. Reset restores the waterfall and curves. Curves stay
normalised when the waterfall colour control is set to Raw power, using the
same IB reference for CBs. A missing reference gives raw curves with matching
labels. Axes include negative values and a zero guide. If zoom cannot supply
the same curve units, saved samples remain visible with a notice.

IB references are small vectors cached in memory, bounded to 64 entries and
shared across CBs with identical coverage. Complete IB parts use their existing
coarse count-weighted means; clipped boundaries and internal gaps use the
one-second arrays. This changes no waterfall time resolution.
Render keys include contributing
IB part identities. These changes read only existing previews, add no raw
disk reads and do not change telescope weights, scales or subtraction settings.

The top **Local / UTC** toggle changes both panels and their hover labels.
Local time uses America/Los_Angeles and labels PDT or PST for the plotted dates.

## Numerical contract

The worker uses `casm_io.filterbank.beam_dump` for header parsing and part
timestamps. Its streaming reducer reads the converter's float32 layout
`[dump, selected beam, channel, inner sample]`. The header's `NBIT` describes
input, so the live writer's `-c 32` is checked separately. Only 3072-channel
float32 continuous dumps are supported. Unsupported data is reported.

Eight adjacent channels form one preview frequency bin. The time grouping is
the nearest integer number of native samples to one second. At the present
1.048576 ms sample interval, this is **954 samples = 1.000341504 s**. A part's
final shorter bin keeps its exact edges. Every bin stores float32 mean and
peak plus uint32 finite-sample count. Counts allow weighted averaging when
display bins combine unequal or partially valid source bins. Frequency and
time edges remain numerical; a rendered colour is never used as a measurement.

Each per-beam NPZ also holds a 60-bin level for long views. A plot has at most
9002 time columns and 384 frequency bins. Wide views combine cached bins;
narrow zooms use the one-second level. Missing intervals stay empty. Zoom
cannot recover millisecond shape or individual native channels. This feature
never retrieves archived filterbanks to recover that missing detail.

The worker reads each source part once, caches all its beams and records its
file identity. Repeated passes and restarts reuse committed parts. It excludes
the newest file, incomplete files and changed identities. File descriptors
close on success and failure. Source deletion during discovery/read is a
recoverable cache gap; the monitor never holds the janitor lock. Historical
raw already deleted before this feature started is not reconstructed.

## Configuration and services

`~/.config/casm/beams.yaml` is hot-reloaded by both API and worker. Set `enabled: false`
to stop further source reads and hide the tab. An in-flight part may finish.
Use `CASM_MONITOR_BEAMS_CONFIG` for an isolated configuration; the optional
`CASM_MONITOR_BEAMS_ENABLED` environment override takes precedence.

```bash
systemctl --user status casm-monitor-beams.service
systemctl --user stop casm-monitor-beams.service
systemctl --user start casm-monitor-beams.service
journalctl --user -u casm-monitor-beams.service -f
```

Stopping this service does not stop recording, solar cleanup, archival or any
other monitor collector. If the tab stays enabled, its status becomes stale.
The unit template is `deploy/systemd/casm-monitor-beams.service.example`.
Use `python -m casm_monitor.beams.worker --once` for one bounded pass.
The worker uses its own interpreter path for both nodes unless `python`
in `beams.yaml` specifies another path.

Defaults: 200 MB/s raw-read cap, one collector process, 1 GiB systemd memory
ceiling, one CPU equivalent, nice 10 and idle I/O priority. Reduction occurs
on the source node; SSH returns only compressed previews. The remote helper
uses the same repository module sent on stdin, plus the existing `casm_io`
and NumPy installation. Source roots are restricted to continuous CB/IB dumps.

The worker prioritizes recent closed parts, then available history up to
24 hours old. Existing janitor deletions can limit backfill. Increasing the
beam count can exceed the configured read budget; the page reports pending
parts and actual latest timestamps instead of claiming complete coverage.

Cache root: `<store_root>/beams/`. The small `index.sqlite` indexes
the feature's arrays only; `status.json` holds writer discovery and progress.
Arrays expire after 30 days or when their total exceeds 150 GB, oldest first.
PNG/hover artifacts expire after two hours or 1 GB. These limits apply only to
the feature's own products. Disabling pauses expiry along with acquisition.
At native cadence, mean/peak/count arrays use about 1.66 GB per 100 beam-hours
before NPZ compression and the small coarse level, far below native dumps.

## API and validation

- `GET /api/beams/config`: feature switch for navigation.
- `GET /api/beams?hours=24`: cached status, raw observation series and local-day bounds.
  The page uses `hours=720&combine=true` for compatible histories across restarts.
- `GET /api/beams/plot`: bounded cached-array render for series/time/frequency,
  `statistic=mean|peak`, `scale=raw|relative`. `series` accepts one ID or up to
  64 comma-separated compatible IDs. Incompatible or overlapping histories
  return HTTP 409. `scale` in the response is the actual displayed mode;
  `requested_scale` preserves the request when an unavailable IB requires raw
  fallback. `value_label`, `curve_label`, `curve_scale`, `normalisation_notice`
  and `colour_stops` keep hover, curves and colour bars consistent with the PNG.
- `GET /api/beams/plots/<hash>.png|bin`: immutable raster and float32 hover data.

`tests/test_beams.py` compares preview values against actual `casm_io`
filterbank conversion of labelled synthetic raw data. It checks NaNs, short
tail bins, IB/CB identity, incomplete and replaced files, idempotent caching,
raw preservation, gap handling, expiry, disabled/idle/unknown API states and
cache-only rendering after the source is removed. Browser acceptance:
`python scripts/check_beams_browser.py --url http://127.0.0.1:8061`.
The restart check is `scripts/check_beams_today_browser.py`. It uses real cached
history with browser-local catalog fixtures to check the Today boundary,
joined histories, blank gaps, retained images and the no-data fallback.
`scripts/check_beams_idle_browser.py` verifies that idle catalogs with retained
history produce no plot requests, including after a recording stops and on tab return.
`scripts/check_beams_signed_browser.py --catalog saved-catalog.json --out DIR`
checks signed CB hover, negative curve axes, colour bars and pointer zoom against
saved live previews through the isolated server (or `--url` for live 8061).
