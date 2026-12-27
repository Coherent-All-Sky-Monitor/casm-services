# Full-band SNAP spectra

Open **SNAPs** at `/snaps` to inspect saved autocorrelator power over the
4096-channel, 375-500 MHz board band. The page reads saved results. The
dedicated SNAP worker handles automatic and operator-requested acquisition.

## Board maps

The board and antenna CSVs come from the [monitor configuration](../config/monitor.example.yaml).
`snap.provisional_map` can supply an alternate board and per-input map during
a rebuild. Set `snap.rewired.utc` when configuring that block. The board CSV
requires `slot`, `feng_id`, `snap_ip` and `state`; invalid or unreadable maps
stop acquisition. Keep the collector, worker and web configurations consistent.

| State | Acquisition | PPS timing | Streaming |
| --- | --- | --- | --- |
| `up` | yes | graded | graded |
| `tx_off` | yes | graded | ungraded |
| `spectra_only` | yes | ungraded | ungraded |
| `standby` | no | ungraded | ungraded |
| `not_up` | no | ungraded | ungraded |

An optional `snap.outrigger` block adds a diagnostic receiver. Set
`poll: true` to acquire its spectra. Its independent PPS measurements do not
enter the core board totals. See the [SNAPs API](api-snaps.md) for map details
and [input membership](api-vis.md#provisional-layout-snapprovisional_map).

Generate the provisional input CSV from a configured board CSV and the
`snap_named_inputs` table in the site configuration. Run from
`packages/casm_monitor`. The output keeps antenna coordinates unknown. Its
element names are placeholders in ADC order: the pages take station, pol and
position from `snap.layout_csv` once that is dated on or after the rebuild.

```bash
python scripts/make_provisional_layout.py /path/to/boards.csv /path/to/inputs.csv
```

Preview index stamps for saved visibility shards whose identities match the
configured input map. Add `--apply` to write the reviewed stamps.

```bash
python scripts/adopt_index_epoch.py --config /path/to/monitor.yaml
```

## Views and acquisition

- Use Live for the latest saved spectra. The displayed acquisition time
  stays attached to the plot when a refresh fails.
- Use History to select a date, step through exact saved reads or play the
  selected inputs together. A board missing from a read has an empty panel.
  Open a read to compare it with another frame or inspect a power trend.
  [Saved history and change checks](snap-history.md)
- View all ADC inputs when investigating an unwired channel. Labels and
  beamforming membership come from the current configured mapping.
- Read the Streaming and PPS timing boxes independently. They use saved
  evidence and carry their own timestamps. The latest spectrum-change
  check compares saved spectral shapes independently of those checks.
- Use **Ping now · get spectra** to request an acquisition through the shared
  queue, lease and manual cooldown. The default automatic interval and
  enforced minimum are 15 minutes. A scheduled board pass is sequential.
  The page lists queued, running and overdue attempts separately from the
  time of the last saved spectrum. [Acquisition API](api-snaps.md#workspace-acquisition-and-scheduler-coordination)

The live spectra request starts before acquisition status arrives. On other
tabs the browser may prefetch one reply when idle. Visibilities and SNAPs skip
that prefetch, as do connections reported as slow or using Save-Data.

## Storage and API

The existing collector stores linear float32 arrays in
`<store_root>/shards/snap_read/`, indexed by the `shards` table in
`<store_root>/monitor.sqlite`. `snap_read_latest` records each latest
attempt and its errors. This stream has **no expiry**. Five 12×4096 float32
spectra every 15 minutes cost about **90 MiB/day (32 GiB/year)** before compression and
metadata. History uses this storage, not <snap_gateway>, Kafka or browser state.

New read-only routes, with Unix-second timestamps:

| Route | Result |
| --- | --- |
| `GET /api/snap-workspace/health` | Per-board and aggregate status from cached visibilities and the latest stored board attempts. No full-band SNAP spectrum loads or hardware contact. |
| `GET /api/snap-workspace/spectra[?at=<unix>]` | Current layout, frequency axis, per-board dB spectra, timestamps, errors and zero/invalid counts. Omitted time means latest saved success. `ids=1,2,3,4` selects exact saved shards (at most one per configured board); absent boards stay blank. Historical age alone is not stale. `codes=true` (the pages) sends `spectra_codes` in place of `spectra_db`: every channel in steps of `spectrum_step_db` (0.01 dB, so within 0.005 dB), one base64 string per ADC as `web/spectrum_codes.py` describes; 0.5 MB instead of 1.4 MB for 10 boards. |
| `GET /api/snap-workspace/spectra-days` | All retained UTC dates and counts, using manifest metadata only. |
| `GET /api/snap-workspace/spectra-catalog?day=YYYY-MM-DD` | Exact day's sequential read groups, IDs and board coverage, including archive. Legacy `days=30` remains supported. |
| `GET /api/snap-workspace/spectra-playback?day=YYYY-MM-DD&span_days=1` | Pinned saved-read groups and exact per-input dB extrema for fixed axes. Span is 1, 2, 3, 4 or 7 days, up to 8192 board reads within 2 GiB. The server caches four manifest summaries. With `limits=false` (the page) the reply comes without the extrema, which need every array of the period, and with `freq_mhz`. |
| `GET /api/snap-workspace/spectra-playback-limits?start=<unix>&end=<unix>` | The same extrema (`limits_db`, by `ip/adc`) over the reads of an interval, and `unavailable_ids`. The extremes of each read are kept, so the next interval reads only what it adds. |
| `GET /api/snap-workspace/spectra-playback-frames?frames=<id,id;id,id>&inputs=<ip/adc,ip/adc>` | Up to 12 pinned frames and 12 distinct inputs per configured board, with a 64 MiB batch read budget. Binary response uses a little-endian uint32 padded JSON header length, UTF-8 JSON padded to four-byte alignment and little-endian float32 dB `[frame,input,4096]`. The header includes IDs, ordered input keys, the frequency axis and per-board timestamps and settings. NaN marks missing or nonpositive power. With `steps=true` (the page) every channel comes in steps of `step_db` (0.05 dB) instead, one byte per channel and a list of the larger differences (`web/spectrum_codes.py`, `step_bytes`): a quarter of the bytes. The header then has version 2 and encoding `steps8`, no frequency axis, and lists zero and invalid counts only for inputs that have any. |
| `GET /api/snap-workspace/spectra-trend?ip=<configured-ip>&adc=0&days=30` | Full-band mean power, timestamps, shard IDs, EQ/FFT tags and missing samples. Optional `at=<unix>&archive=true` anchors historical views. |
| `GET /api/snap-workspace/changes` | Bounded live saved-spectrum change summaries, reference IDs and method thresholds; no acquisition or storage writes. |
| `GET /api/snap-workspace/change-detail?ids=<sample_ids>&adc=0` | Exact pinned single-board check, current/median/difference arrays and measurements. At most 128 reads in 28 hours; no hardware access or storage writes. |

Catalog queries stop at 20,000 records. Trends preflight shapes, dtypes and
path containment, with a 512 MiB decoded read budget; shorten the period if
it exceeds the budget. An eight-selection in-memory cache avoids repeated
trend reads. Only one cold trend is loaded at a time; no plot artifacts are
written. A requested year can exceed the read budget once enough data exist.

The live, `at=` and `spectra-days` routes select rows through an in-memory
index of the `snap_read` manifest: ID, time, board IP and UTC date, 24 bytes
per row. The board IP is read once per row from the first 64 bytes of its
metadata; later requests add only new IDs, and a deleted row rebuilds the
index. Selections equal the previous manifest SQL: same rows, `(t0, id)` order
and `date(t0,'unixepoch')` days. The encoded dB spectra of each saved read are
cached as JSON text plus a deflated copy, keyed by form (steps or numbers),
shard ID, path, shape, dtype and the array metadata file's inode, mtime and
size, within 16 MiB (63 board reads in steps, 19 as numbers). Health, timing, streaming, control status and staleness are rebuilt on
every request. The route joins separately deflated JSON segments in one gzip
member.
`changes` keeps 16 results keyed by board, interval and read IDs, and retries a
failed check after 120 s. In workspace mode the web process looks for new reads
every 15 s, loads each board's newest read, runs one `changes` pass and, 8 s
after the last board of an acquisition, draws the board figure, without hardware
or production-store writes. The figure stays in memory until a visitor asks for
it. See [Replies ready before a visit](architecture.md#replies-ready-before-a-visit).
The legacy `/antennas` page includes **Selected input history** for the
transmitted-band Kafka cache. The renderer refuses reads over 256 MiB or time
averaging that would hide gaps. The **SNAPs** tab instead shows full-band
saved spectra and trends. [SNAPs API](api-snaps.md)

## Checks

`tests/test_snap_spectra.py` covers channel order, mapping, missing data,
read budgets and read-only access. The browser checks use saved data and
intercept acquisition requests. [Saved screenshots](screenshots/2026-09-25-latest/snaps.png)

Run these commands from `packages/casm_monitor` with the package environment
active. Compare the preview's displayed spectra with saved shards and
generate a beam membership record from the configured weights.

```bash
export CASM_MONITOR_CONFIG=/path/to/monitor.yaml
python scripts/audit_snap_spectra.py --output /path/to/spectra-audit.json
python scripts/check_beam_membership.py --output-root /path/to/preview
```

The PPS-only check takes the shared acquisition lease, uses timing getters
and writes a JSON report. After reviewing saved timing evidence, an operator
can accept its offsets as the monitor's baseline.

```bash
python scripts/check_snap_timing.py --output /path/to/pps-timing.json
python scripts/check_snap_timing.py --accept-saved-baseline
```
