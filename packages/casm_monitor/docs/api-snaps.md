# SNAPs API

The legacy APIs remain available. The current `/snaps` preview uses the new
[full-band saved-spectrum routes and white panels](snap-spectra.md).
The overview below remains on `/antennas`; legacy presentation descriptions
are historical context.

`GET /api/snap-workspace/health` supplies independent streaming and PPS-timing
boxes on SNAPs and Overview. Each board has `streaming`, `pps_status`,
`control_status`, `production_evidence` and Unix-second check/data timestamps;
aggregate `streaming`, `pps` and `timing` contain `state`, `ok`, `total`.
An attention flag takes priority over unknown evidence. Every core board carries its map `state` and
`graded: {"streaming": bool, "pps": bool}`, which decides the aggregates:
`streaming` counts boards with `graded.streaming` (`up`), `pps` and `timing`
count boards with `graded.pps` (`up` and `tx_off`; the PPS comparison and
baseline use the same set). The outrigger has `graded` both false and its own
PPS-period grade.

- A `tx_off` board (common telescope-time frame, TX off) has `streaming` and
  `transmit_status`
  `{"state": "not_graded", "label": "TX off", "detail": "TX off by the board map: streaming not graded"}`,
  empty `production_evidence`, and graded `pps_status` and `timing_status`.
- A `spectra_only` board (outside that frame) has `streaming`,
  `transmit_status`, `pps_status` and `timing_status`
  `{"state": "not_graded", "label": "Spectra only", "detail": "Outside the common telescope-time frame: not graded"}`
  and is in no aggregate.

Streaming grades receiver delivery from three consecutive saved integrations.
Every subband must have a finite positive autocorrelation value that changes
on both transitions. The newest integration must be recent (15 minutes).
Frozen values show **No new data**. Changes in fewer than all six subbands
show **Partial / intermittent**. Missing inputs or incomplete comparison data
leave delivery unverified. `transmit_status` reports the last saved TX-enable
and packet-counter check separately. An unmonitored outrigger can show
**Not streaming** when that check indicates disabled or stopped TX.
An advancing TX counter only establishes transmission.

`acquisition_status` and `control_status` follow the reads of every board. Each all-antenna spectrum job and the explicit PPS-only
CLI publish cross-board TT evidence with a 90-minute expiry, under the same
persisted read lease. The API selects the newest monitoring-DB or local-JSON
attempt, including failures; without that evidence, healthy PPS period readings
alone leave alignment `unknown`. Legacy failed
control reads may carry `programmed=false`; do not interpret that as verified
absent firmware. See the full-band guide for freshness and scale semantics.

The displayed `timing_status` per board and `timing` aggregate compare fresh,
advancing measurements against `watermarks(snap_read, pps_baseline)`. The
explicitly accepted version-1 reference includes `accepted_at`, `measured_at`,
`reference_ip` and an IP to integer-string `offsets` mapping. Unchanged accepted
offsets define a per-board range of ±2 ticks around that board's saved offset.
Both frames must be in range for **Within tolerance**. The reference can use
a peer graded within tolerance from the same read when there is no exact
match. Out-of-range offsets or hard faults such as stopped PPS need attention.
Missing/invalid references and failed/stale reads remain Unknown. The baseline
changes only on explicit acceptance. Strict `pps_status`/`pps` retain the
reader's exact-offset verdict against its configured reference.
Source-check records no longer affect this health response.

Legacy timestamps are ISO 8601 strings unless noted otherwise (UTC, e.g.
`"2026-09-08T12:00:00Z"`). The new full-band routes use Unix seconds.
`age_s` fields are seconds (float ok), server-computed at response time so the
frontend never needs client/server clock sync for staleness.

## `GET /api/snaps/boards`

Returns the board and input inventory from the configured layout.

```json
{
  "boards": [
    {
      "ip": "<board_ip>",
      "feng_id": 0,
      "slot": "<slot>",
      "role": "antenna",
      "inputs": [
        {
          "adc": 0,
          "packet_idx": 0,
          "antenna": 1,
          "station": "<station>",
          "in_bf": true,
          "functional": true
        }
      ]
    },
    {
      "ip": "<relay_ip>",
      "feng_id": null,
      "slot": "?",
      "role": "relay"
    }
  ]
}
```

- `role` is `"antenna"` or `"relay"`. Relay boards have **no `inputs` key**
  (frontend treats an absent/undefined `inputs` as "relay, PPS-only card").
- Antenna boards always have exactly 12 `inputs` (one per ADC channel 0..11),
  in ADC order.
- `packet_idx`/`antenna`/`station` are `null` for an unwired ADC channel (no
  row at all for that `(snap, adc)` in the layout).
- `in_bf` reflects the layout's intended `include_in_beamforming` flag, not
  verified deployed membership. `functional` is the wiring flag.
- A row that exists in the layout but is marked non-functional (a gated/dead
  feed) keeps its layout `packet_idx` and `station`: the correlator input
  index does not change when a feed is gated: but reports `antenna: null`
  and `functional: false`, so the frontend dims the tile without losing the
  Kafka-row lookup key.
- Both `/api/snaps/boards` (`board_table()`) and the `snap_read` job's input
  tagging (`snapmap.read_layout_inputs`) read the SAME layout file: the
  `current` symlink (config key `snap.layout_csv`), via one shared CSV-parsing
  routine (`casm_monitor.collectors.rowmap.read_layout`).
- Without a provisional map the antenna cards follow `snap.antenna_boards`
  in `feng_id` order. The frontend takes the board count from the reply.
- With `snap.provisional_map` the route reads the provisional board and input
  maps instead (`Settings.snap_boards_csv` / `snap_inputs_csv`). Boards are in
  slot order. Antenna cards add `plank`, `serial`, `note`, `state` (`up`,
  `tx_off`, `spectra_only` or `standby`), and `polled: false` for a `standby`
  board; a `tx_off` or `spectra_only` board is read and has no `polled` key. Each input without an antenna adds
  `label` (`"<slot> · <station> <pol> · ADC 3"`: slot, element and pol, ADC) and `wiring` (`"Antenna position not
  assigned"` or `"No antenna connected"`; null when the layout gives its position). Element and pol come from
  the array layout as in Visibilities ([provisional layout](api-vis.md#provisional-layout-snapprovisional_map)). Boards the map lists as not up
  come last as `role: "not_up"` cards with no `inputs`. An IP the map lists
  is never a relay. Without the block the reply is unchanged.
- A configured board map that is missing, unreadable or breaks a map rule
  ([board maps](snap-spectra.md#board-maps)), an outrigger whose IP
  is a mapped board, or a polled outrigger whose `feng_id` is a core board's,
  gives 503 `{"detail": "... no board is
  read."}` on every SNAP route that needs the board list.
- `/api/snaps/history` and `/api/snaps/trend` answer 409 "Monitor data start
  at the F-engine ID change, <PT>, <UTC>. Choose a later window." for a
  window that starts before the origin (the later of `snap.rewired.utc` and
  `snap.reindexed.utc`), including one ending exactly at it; without `t0`
  the window starts there. Kafka shards and power scalars count only with
  `index_epoch` equal to the origin (`docs/api-vis.md`, "Shard identity");
  `/api/snaps/live` shows no frame written without it. The Kafka row of an
  input is `2 (c mod 64) + (c div 64)` with `c` its file index
  (`docs/notes/kafka-bandpass-schema.md`); an input the correlator drops
  has no row: 404 "input N has no Kafka row: not correlated: no Kafka row"
  from history and that status in `/api/snaps/live`. Row checks saved
  before the origin or against another layout file are ignored, and the
  collector checks again when none matches the layout in force or the newest
  check covered another number of inputs (a board joined or left).
  The Kafka collector's replay guard compares new samples only with shards
  of the current epoch that end at most one hour after now, so shards that
  older producers dated weeks ahead do not block new ones.

`/api/snap-workspace/spectra` adds `provisional` (`note`, `order_note`, `date`,
`boards_csv`, `inputs_csv`), `rewired` (`ts`, `note`), `reindexed` (`ts`,
`note`; the monitor origin), `frequency_note` and
`not_read` (boards never contacted, with `state` `standby`, `not_up` or
`not_polled`) only when those settings are present. `note`, `order_note` and
the `reindexed` `note` are `null` unless configured (no fallback text), and
`frequency_note` is absent unless configured. A `tx_off` or `spectra_only`
board is in `boards`, not `not_read`. No SNAP route lists a
read from before the monitor origin (the later of `snap.rewired.utc` and
`snap.reindexed.utc`); `spectra`, `spectra-change-detail` and other routes
given an explicit read id from before it answer 409 "Monitor data start at
the F-engine ID change, ... This read is earlier. Choose a later read."; an
explicit `at` (`spectra`, `spectra-trend`) or `day` (`spectra-catalog`,
`spectra-playback`) wholly before it gets the same 409 naming a time or
date. `spectra-days` lists only days with reads at or after it. Catalog,
trend, playback and change windows start at the origin. `spectra-trend` adds `rewired` only when
its window reaches back to that instant; `changes` adds `input_label`. The
`before_rewire` flag remains in the reply shape for reads between
`snap.rewired.utc` and the origin, which are not listed.

## `GET /api/snaps/live?ip=<ip>&nchan=<int>`

Latest correlator-side (Kafka) bandpass for all 12 ADC inputs of one board.

```json
{
  "ts": "2026-09-08T12:00:00Z",
  "age_s": 8.4,
  "freq_mhz": [484.4, 484.3, "...3072 or nchan floats, descending"],
  "subbands_ok": [true, true, true, false, true, true],
  "inputs": [
    {
      "adc": 0,
      "packet_idx": 12,
      "bp": [1.2, 1.3, "...same length as freq_mhz, or null"],
      "mapping": "formula"
    }
  ],
  "eq_epoch": "2026-09-02T00:00:00Z"
}
```

- `nchan` is optional; omitted or `3072` returns full resolution. Any other
  value (e.g. `384`, `768`) asks the server to return a channel-averaged
  version at that length (server-side decimation: the frontend does not
  downsample the `live` full-res response itself, though it may further
  downsample client-side for small card plots if the server ever returns
  more than it asked for). The current SNAPs page uses the [full-band workspace routes](snap-spectra.md#storage-and-api).
- `subbands_ok` has exactly 6 entries, subbands 0..5 (centre MHz 476.3, 460.6,
  445.3, 429.7, 414.1, 398.4), independent of `nchan`.
- `bp` is `null` when this input has no recent Kafka data (dead/unwired).
  `mapping` is one of (see [Kafka bandpass schema](notes/kafka-bandpass-schema.md)):
  `"formula"` (the primary `row = 2 * packet_idx` assignment, not yet
  validated against the measured bandpass shape, or the vis file was
  unavailable when it last ran), `"formula+verified"` (a daily/obs-restart
  validation pass confirms the formula row's shape best matches this input),
  `"mismatch"` (that validation disagrees: an operator-visible flag, not a
  fallback: the tile still shows the formula row's data), or `"unmapped"`
  when `packet_idx` itself is `null`/not a wired input (frontend renders the
  tile dimmed for `unmapped`, and with a red badge for `mismatch`).
- If the board has never been seen on Kafka, return `ts: null, age_s: null`
  and all `bp: null` (not a 404) so the card can render an empty state.

## `GET /api/snaps/board-read?ip=<ip>`

Returns the latest saved read from the configured SNAP gateway. Its age can
exceed the configured acquisition interval.

```json
{
  "ts": "2026-09-08T11:03:00Z",
  "age_s": 2580,
  "freq_mhz": [500.0, 499.97, "...4096 floats, 500->375, descending"],
  "spectra": [[4096], "...12 arrays total, one per ADC"],
  "adc_rms": [12.3, "...12 floats"],
  "adc_mean": [0.1, "...12 floats"],
  "adc_gain": [8, 16, 32, 25, "...12 ints, or null if unread"],
  "eq_epoch": "2026-09-02T00:00:00Z",
  "feng_id_hw": 0,
  "feng_id_cfg": 0,
  "pps": { "ok": true, "period": 1, "detail": "locked" },
  "programmed": true
}
```

- `ts: null` (and `age_s: null`) means this board has never been read since
  the service started; the frontend shows "never read" rather than an age.
- Relay boards only ever populate `pps`/`programmed`/`ts`/`age_s`
  (`freq_mhz`/`spectra`/`adc_*`/`feng_id_*` may be `null`/absent): the
  frontend's relay card only reads those four fields.
- `feng_id_hw` comes from the packetizer BRAM read; `feng_id_cfg` is the
  configured value; a mismatch is a caller concern (not rendered specially
  in M1, but keep both so it can be later).

Implementation notes from the board-read half (2026-09-08, measured against the
live boards: treat these as amendments to the shape above):

- `eq_epoch` is **not** a timestamp: it is a 12-hex-digit sha256 prefix over
  the board's 12x512 EQ coefficients plus its FFT shift (e.g. `"a12aaaaeffdf"`),
  which is what the store compares to raise `eq_changed`. Render it as an
  opaque tag; the *time* the epoch changed is on the Events timeline.
- `adc_gain` is always `null`: `casm_f` exposes no ADC coarse-gain getter, and
  no write-capable call may be used to discover it.
- `pps.period` is in FPGA/ADC clock ticks (250 MHz), so a healthy board reads
  ~249,998,690, and `pps.detail` is a human string
  (`count_pps=..., count_ext=..., period_pps=..., clk=250 MHz[, loopback on]`).
- The three relay boards answer *every* sync call and report `programmed: true`,
  but their autocorrelator is not accumulating (`acc_len = 0`), so they return
  `freq_mhz: null` / `spectra: null` while `adc_rms`/`adc_mean` do come back
  (from the noise generator, all 12 identical). `pps` and `programmed` are the
  fields to trust on a relay card.
- `ts` is the board's own read timestamp, so the seven boards of one pass have
  timestamps a few seconds apart rather than one shared value.

## `POST /api/snaps/board-read`

### Workspace acquisition and scheduler coordination

`GET /api/snap-workspace/board-overview` serves the legacy `/antennas` view. It renders
stored board spectra through `figures.snap_figures.render_spectra_board`, with
black surfaces, restrained traces, scientific axes and per-input power scales.
It returns immutable PNG and JSON evidence links under the isolated artifact
root. Per-board acquisition timestamps remain distinct from rendering time;
the overview provenance stores acquisition times as Unix seconds.
missing board spectra are labelled. No Plotly or new scientific reader is used.
The browser polls the saved overview every minute and after a read job finishes.
Selected transmitted-band history retains the existing bounded solar-style
renderer, through `POST /api/snap-workspace/render`.

The isolated workspace exposes `GET /api/snap-workspace/acquisition` for stored
board timestamps, the latest `snap_read` job, cooldown, configured interval and
whether a read is due. GET never contacts hardware or the production HTTP API.
The configured interval is not a verification that acquisition is working;
`cadence_verified` remains false and actual read ages are shown separately.

`POST /api/snap-workspace/acquire` accepts `{"confirm":true,"ips":null}`.
Use `null` for all boards or pass a list of configured, readable board IPs.
The route requires workspace mode with an explicit artifact root, loopback
same-origin `Origin`, `X-CASM-Workspace: 1` and the acquisition GET token in
`X-CASM-Snap-CSRF`. It opens the production store briefly to submit the job
with the same pending-job checks, persisted lease and manual cooldown as
`POST /api/snaps/board-read`. A successful response contains the job ID.
Use the acquisition GET to check completion.

The dedicated `casm-monitor-snap-read.service` worker handles scheduled and
manual reads independently of figure rendering. The reader selects the
diagnostic autocorrelator mux and arms readout. It performs no programming,
EQ update or PPS synchronization. The automatic interval defaults to 900
seconds, with the same minimum. Acquisition and health replies expose
`configured_interval_s`.

The scheduler uses a separate `snap_read/last_scheduled_ts` slot and
the last completed read to enforce its configured interval. Successful job
submission also stamps the existing liveness slot. A liveness-only `ssh true`
does not consume the SNAP scheduling slot. A manual or automatic completion
can postpone the next scheduled read. Queued or running jobs and the worker
lease exclude concurrent reads. Failed scheduled attempts retain their slot.

### Existing production endpoint contract

Body: `{"ips": ["<board_ip>", "..."] }` or `{"ips": null}` (null/omitted
= all boards, both antenna and relay).

Success (job accepted): `200 {"job_id": 123}`.

Rate-limited / locked refusal: `429 {"detail": "...human-readable...",
"retry_after_s": 240}`. The frontend disables the "Read boards now" button(s)
and shows a countdown from `retry_after_s` on a 429; it does not retry
automatically, the user can click again once the countdown reaches 0.

## `GET /api/snaps/history?packet_idx=<int>&t0=<iso>&t1=<iso>&source=kafka|board&max_cells=<int>`

```json
{
  "t": [1757332800, 1757332810, "...unix seconds"],
  "freq_mhz": [484.4, 484.3, "..."],
  "z_db": [[1.2, 1.3, "...len(freq_mhz)"], "...len(t) rows"],
  "res": "10s"
}
```

- One input (`packet_idx`) at a time, per `source`.
- `max_cells` (default `1000000`) upper-bounds `len(t) * len(freq_mhz)`; the
  server decimates time and/or frequency to stay under it and reports which
  resolution it picked in `res` (one of `"10s" | "60s" | "10min" | "1h"`).
  The frontend fetches the whole `[t0, t1]` window once per selected board
  (looping this call over that board's up-to-12 `packet_idx` values) and
  scrubs the returned frames client-side with a time slider: it does not
  re-fetch per slider tick.
- `z_db` is already in dB (frontend does not re-convert unless the units
  toggle is `linear`, in which case it converts client-side with
  `10**(z_db/10)`).

## `GET /api/snaps/trend?packet_idx=<int>&t0=<iso>&t1=<iso>`

```json
{
  "t": [1757332800, "..."],
  "night_median_db": [-3.1, "..."],
  "band_power_db": [-2.8, "..."],
  "epochs": [
    { "ts": "2026-09-02T00:00:00Z", "kind": "eq", "label": "EQ coeffs reloaded" }
  ]
}
```

- `epochs[].kind` is one of `"eq" | "adc_gain" | "obs_restart"`; the frontend
  draws each as a vertical line on the trend plot with `label` as hover text.

## `GET /api/jobs/{id}`

Already specced at M0; the SNAPs tab polls this (every ~2 s) after a
`POST /api/snaps/board-read` to know when to stop showing "reading..." and
refresh the board layer. Frontend only depends on `state` being one of
`"queued"|"running"|"done"|"failed"|"cancelled"` and `id`/`kind` being
present; any extra fields are ignored.

## Client behavior

- Every numeric array field may legitimately be `null` at the whole-array
  level (never-collected) rather than an array of `null`s: the frontend
  checks for a `null` array first, then treats an all-`null`/all-`NaN`
  contents as a flat/dead trace for the diagnosis legend.
- Frequencies are always returned descending (500 to 375 or 484.4 to 390.6-ish);
  the frontend renders whatever `freq_mhz` it is given as the y-axis order
  for waterfalls in the supplied descending order.
