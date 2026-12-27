# Saved SNAP history and change checks

The SNAPs page defaults to Live. **History** opens the saved-data viewer directly,
paused. Scrub, step or press Play; there is no second entry button. **Open this
read** opens an exact saved board pass in the comparison/trend inspector, with a
UTC date and within-day time slider. Its day arrows skip to dates with saved data;
read arrows step through saved reads, including across midnight. Selecting a day
keeps the nearest available time of day. Empty dates explicitly show no data.
**Compare with…** opens an optional second navigator, initially the preceding
read relative to the selection (not an unrelated recent date). Close comparison
removes its orange dashed trace. Missing boards
are blank, and archive age alone is not a stale-read warning. Click a full-band
power trend point to open its saved spectrum. Zoom and PNG download remain
available. Station and beamforming labels always describe the current mapping.

Packed movie responses use lossless HTTP gzip when supported by the browser.
This reduces transfer bytes without changing stored or displayed samples.

Select All wired before History to play the complete wired set. The selected
inputs are pinned when the viewer opens; Beamforming and manual subsets work
the same way. Returning to Live retains that selection and shows the latest reads.

The playback period buttons follow the saved-date catalogue for the selected end date.
**Day** appears when that date has reads. Longer periods require older retained reads and data inside the requested interval.
SNAP coverage is independent of the three-day native visibility cache. Interior gaps remain marked; no reads are synthesized.

## Playback

**History** opens the selected inputs together in a full-window grid, paused.
Every panel header shows SNAP, slot and ADC beside the station name.
Live remains the page default. The default interval is the latest saved UTC day
when opened from Live, or the selected saved day when opened from an inspected read.
**Last 48 hours**, **Last 72 hours**, **Last 96 hours** and **Last week**
end now when today's date is selected, or at the selected past UTC day's end.
The date selector covers all retained dates. The top-right line shows **UTC,
OVRO local time and LST together**, wrapping on small screens. UTC and local each
include their calendar date; local includes PDT/PST. All three describe the
displayed saved frame, also while another one loads, not the current wall clock.
The Plot timestamps selector changes the per-board captions and timeline labels.

Opened historical frames and enlarged spectra also show all three clocks.
The frame header uses the latest board timestamp in that sequential pass; an
individual enlarged spectrum uses its own board timestamp. LST is mean local
sidereal time at OVRO, using the same offline Astropy/observatory constants as
Overview. Results are cached for up to 2048 saved timestamps and travel with
existing responses; playback makes no per-frame clock request. If the offline
calculation is unavailable, LST says Unavailable rather than substituting UTC.

Play/pause, previous/next read, the time slider, 0.5/1/2/4× speed and optional
Loop control saved-read playback. At 1× each read gets one second; 4× targets
250 ms. Playback stops at the end unless Loop is enabled and pauses when the
browser tab is hidden, a request fails or a plot is first enlarged. **Open this read**
opens the comparison/trend inspector at that exact snapshot. Closing leaves
the previous selection unchanged. The zoom viewer retains PNG download.

An enlarged antenna has its own Play/Pause, speed, Loop,
previous/next read and timeline controls. Only that antenna is drawn while zoom
is open, using the reads already here and the shared axes. Closing zoom
returns the full grid to the same saved read, paused. The dialog and display
magnification stay while a read loads; no old spectrum is shown under a new time.
Download is disabled while loading and pauses before capturing a ready frame.
Missing reads stay blank, gaps/settings changes stay labelled, and UTC/local/LST
describe the selected antenna's board read. No additional hardware request or
per-antenna manifest is introduced. Enlarged playback uses the same 324:192
spectrum frame as ordinary SNAP/visibility autos, including at display zoom.
Short windows scroll instead of stretching the frame to a fixed screen height.
The compact all-input grid retains its viewport-fit layout. Regression:
`scripts/check_history_plot_aspect_browser.py`.

Frequency and power axes stay fixed throughout an interval. Power limits cover
every finite native channel of the selected inputs across that interval, with
padding; no percentile clipping or per-frame normalization. The player fits a
compact grid to the viewport; dense/all-ADC and small-screen views scroll inside
the grid rather than making labels illegible. The usual History/zoom spectrum
proportions are unchanged.

**Power (dB)** and **Linear** are available in the grid and antenna player.
They inherit the page's choice (default dB). Unit changes pause at the same
saved read and recompute fixed limits from the already-loaded interval extrema;
they do not fetch another manifest or re-read hardware. Linear removes the
fixed display reference and shows native power. Existing unavailable channels
stay blank. The spectrum-change evidence remains in dB because its thresholds
and difference plots are defined in dB, independently of the spectrum viewer.

Reads are pinned when playback opens. Each frame groups a sequential board pass,
not simultaneous acquisitions. Missing boards remain blank, gaps are labelled,
and timestamps always describe the displayed frame, also while another one loads.
EQ/FFT changes are labelled against the first setting encountered. No samples
or missing hours are interpolated. Selection, wiring and beamforming membership
are captured from the page when playback opens, not reconstructed historically.

This also applies across observation/monitor restarts: failed reads do not
become zero spectra, and a missing board never borrows another frame's data.
Live can retain the last successful read with its original timestamp and stale
status. Trends break across missing hours or changed EQ epochs. Tests include `tests/test_snap_spectra.py`, `tests/test_snap_workspace.py`
and the `frontend/tests/snap-*.test.mjs` files; the scheduled reader remains independent
of visibility rendering. A saved movie steps between recorded reads and labels
the gap, rather than inventing frames during an outage.

The window draws as soon as its first saved read is here. While the SNAPs page is
at rest and in use, that read, the list of reads and the axes download ahead of
the click, so **History** normally opens at once. The other reads follow in blocks
of up to four within a half hour, four downloads at a time: first the read chosen,
then those after it, then those before. A place that has not arrived is asked for
alone and first. The line beside the speed says how many reads are here.
Play waits only for the reads about to be drawn; after such a stop it goes on when
three seconds of playing are here. Until a new read or period arrives, the last
picture stays with its own times.

Reads travel with every channel, in steps of 0.05 dB (within 0.025 dB of the saved
value, a third of the noise between two reads), one byte per channel. They stay
in that form in a cache of 384 MB per browser tab, 800 reads of 120 inputs; a longer
period keeps the reads that come next. `frontend/src/lib/snapSteps.ts` decodes them and
`frontend/src/components/snapMovie.ts` sets the order of downloads.
Closing the window or hiding the browser tab does not stop the downloads. They go
on for up to 10 minutes, with the window closed one at a time and between the
requests of the open page. Playback itself pauses while hidden.
Grid plots narrower than their channels draw one bar per pixel column, from the
lowest to the highest point of the line there: peaks of single channels stay.

Frequency resolution is explicit beside the controls and in each plot footer.
Each footer also shows the saved board accumulation time: `acc_len × 8192 / fs_hz`
seconds. Missing or invalid saved settings remain unavailable; no present-day
board setting is substituted. Scheduled-read cadence is labelled separately.

The list of reads and their extremes are separate requests. The server keeps the
extremes of each read, so a longer period costs only the reads it adds. Until they
arrive the axes cover the reads drawn so far, and then they settle once.
The native cache reader uses the same checked local Zarr fast path as visibility
history. Unsupported formats retain the general reader. Sidereal labels are
evaluated in batches. A 512 MiB server cache keeps the exact powers of recent
reads. The optional web history worker can prepare the extremes of the last two
days; the example web unit disables it. See `resources-and-storage.md`.

A failed download is repeated three times, then **Retry saved read** appears. A request
ends when no bytes arrive for a while, not when a slow link needs long.
No native channels or reads are dropped.
Saved-read and comparison views show source-labelled [Fun facts](loading-facts.md) while loading.

History lists the duration and endpoints of gaps between saved reads. Empty
intervals show the selected dates and duration. Live shows the age of the last
successful spectrum for unavailable boards and a countdown to the next scheduled
attempt. That time respects both the last completion and scheduler slot. Queued,
running and overdue reads have distinct labels; a due time does not promise that
an unavailable board will recover. Navigation never queues an acquisition.

## Change badges

The Latest spectrum check covers all currently wired inputs, independently of which
plots are shown. It refreshes from stored data every minute while visible.
It does not acquire hardware data, send notifications or keep an alert ledger.
The separate spectrum/PPS job supplies saved reads at its configured interval.

- **No large power / shape change:** below the broad-change thresholds, not proof
  of health or a claim that every channel is unchanged.
- **Fine-channel variation:** collapsed neutral detail, with affected channel
  count/fraction and band-power change. Never amber/red solely for narrow peaks.
- **Amber:** a band-power, broad-shape or new-zero threshold exceeded.
- **Red / Repeated:** the same large change in two reads separated by
  0.5-1.5 configured intervals (7.5-22.5 minutes at the 15-minute cadence).
- **Unknown:** missing, overdue, failed or incomplete data, unknown EQ/FFT
  identity, insufficient history, or a bounded-read limit. Never green.
- **EQ / FFT changed:** recorded configuration differs from the previous read.

The newest two reads are compared with the preceding 24-hour baseline, excluding
both tested reads. Require at least six valid same-EQ/FFT reads spanning four
hours, each with at least 80% positive channels. Channel references are medians
in dB with majority support. Thresholds include normal historical scatter
(1.4826 × median absolute deviation):

| Change | Minimum threshold | Confirmation |
| --- | --- | --- |
| Full-band power | 6 dB or 6 × historical scatter, whichever is larger | Same direction |
| Broad spectral shape | 3 dB or 6 × per-channel scatter on at least 10% of channels | At least 5% of all channels overlap in the same direction |
| Fine-channel excursion (information only) | 12 dB or 8 × per-channel scatter | Never promoted to a red alarm on its own |
| New zero-power channels | At least 1% of the band with a supported positive baseline | At least 1% overlap |

Band power averages native linear power before converting to dB, including real
zeros. Shape/peak checks subtract each read's median spectral offset to separate
shape changes from uniform gain shifts. Displayed spectra are **not** normalized.
Fine-channel details report frequency, direct difference against the plotted
reference and how often that channel exceeded the current shape threshold in
baseline reads. No novelty or physical-cause claim is made. An all-zero
read is signal loss; NaN/negative/incomplete reads are unknown.

Clicking an entry opens a separate evidence window without changing the date,
selection or manual comparison behind it. Orange is the **exact per-channel
median used by the check**, labelled with its read count and actual time span.
A second plot shows selected minus reference in dB; vertical markers identify
reported fine-channel excursions. The table's dB values match those traces.
The uniform offset removed for the shape test is stated separately. Full-band
power compares each linear-band mean with the median of baseline band means;
it is not the mean of the orange median-channel spectrum.

The check's sample IDs are pinned, so later acquisitions cannot move an open
comparison. `GET /api/snap-workspace/change-detail?ids=<sample_ids>&adc=<adc>`
reproduces its bounded, single-board input set and returns the plotted arrays.
Missing stored evidence makes that comparison unavailable.

Version 1 labelled a single high channel "New strong spectral peak" and could
turn it red after two reads. It did not test novelty, and its representative
orange read was not the mathematical reference. Those presentation/severity
measurements do not establish a hardware cause.
Version 2 retains the measurements as neutral details and uses the exact
reference. The power, broad-shape and zero thresholds were not raised to hide
data. Intermittent lines can be above a median repeatedly without being new.

This is a relative-change diagnostic, not a calibrated hardware-fault classifier.
Sky variation, RFI and unrecorded analogue gain changes can trigger it. Existing
faults can be stable; a persistent change can become part of the rolling
baseline. Missing attempts are inferred from the latest saved failure or overdue
timestamp, not invented as zero spectra. No offsets or hardware are corrected.

## Storage and budgets

History reuses `snap_read` Zarr arrays and the SQLite manifest documented in
[SNAP spectra](snap-spectra.md#storage-and-api). No second spectrum database or
retention policy is added. Thirty days limits the displayed power trend, not
retention; the date selector lists every retained day.

The change endpoint scans at most 28 hours and 128 reads per board, loading one
board at a time. Extra reads produce Unknown. Small summary caches expire after
120 seconds and hold four entries. Existing path/shape checks still apply.
Trend reads retain their 512 MiB budget and eight small summary-cache entries.
The ordinary history browser keeps at most eight response objects in memory,
not the entire archive. Today's catalogue refreshes; the chosen spectrum remains
pinned. Playback uses the separate byte-bounded cache described above.
A period holds at most 8192 board reads, more than a week of twelve boards at the
15-minute cadence. The extremes are read one board at a time and kept for the last
20000 reads, two numbers per input. Each packed batch is limited
to 12 frames, configured ADCs only, and 64 MiB of raw reads. No movie files or new
server-side spectrum cache are written.

## Checks

The SNAP history tests cover playback bounds, cache behavior and change detection.

Run these checks from `packages/casm_monitor` with saved spectra available
in the local preview. The audit checks stored changes over a bounded
interval. The playback sample measures saved manifest and frame reads and
the preview process's resource use.

```bash
python scripts/audit_snap_changes.py --output /path/to/change-audit.json --backtest-hours 24
python scripts/measure_snap_playback.py --day 2026-12-01 --output /path/to/playback-timings.json
```

The [browser playback check](../scripts/check_snap_playback_browser.py)
exercises the first picture, fixed axes, intervals, seeking, stepping, a failed download and
the enlarged antenna.
With Playwright and Chromium available, use `--dom-only` to check controls
and layout bounds without exercising native painting and PNG downloads.
