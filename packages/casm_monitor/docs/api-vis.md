# Visibilities API

## Workspace visibility views

Singleton-baseline Sun fringe stopping has a fix:
the canonical delay routine squeezes one baseline to `(T,)`; the previous
`atleast_2d` produced `(1,T)` and could broadcast time into the baseline axis.
`sun_delays` now returns `(T, n_baselines)` explicitly. Unmocked canonical
transform/render tests cover a single baseline and cross-day phase comparison.
Re-render singleton Sun-reference products made before this fix.
The dark workspace contract is [api-science.md](api-science.md).

These routes serve visibility data and figures. See [playback](visibility-playback.md) for the current viewer.

All timestamps in JSON bodies are unix seconds (float ok) unless noted.

**Visibility readers.** The routes are implemented in
`casm_monitor/web/vis.py` and the transforms in `casm_monitor/vis_ops.py`. Four
points where the served responses differ from the first draft of this contract;
the doc is now the served behaviour:

1. Times are **unix seconds**, with an ISO companion where one is useful:
   `obs.latest_ts` + `obs.latest_ts_iso`, `obs.oldest_ts` + `obs.oldest_ts_iso`,
   `spectra.ts` + `ts_iso`, `waterfall.t` + `t_iso`. `obs.utc_start` is the
   correlator's own UTC_START base string (`"2026-09-04-16:43:47"`), not an ISO
   timestamp: it is the observation's identifier, used verbatim in file names,
   the status strip and t2/t3.
2. `nchan` **defaults to 768**, not full resolution, and is clamped to
   `1..3072`; a request is further reduced so that
   `n_baselines * nchan <= max_cells` (default 400 000). The served `nchan` is
   echoed in the response, and can be one or two channels below what was asked
   for (the block size has to divide 3072 somehow).
3. An **inapplicable `quantity`/`units`/`ref`/`pairs`/`set` combination is a
   400** with a `detail` string, never silently ignored: including
   `quantity=coh&pairs=auto` (coherence is not defined on an autocorrelation).
   Valid unit sets: `amp|real|imag` -> `linear|db|log10`, `phase` -> `deg|rad`,
   `coh` -> `linear` only. `amp` in dB is `20 log10 |V|`; `real`/`imag` in dB are
   `sign(x) * 10 log10 |x|`.
4. Every response echoes `quantity`, `units`, `units_label`, `ref` and a
   `ref_meta` block (for `ref=cal`: `cal_file`, `cal_path`, `cal_source`,
   `cal_ref_ant_id`, `inputs_without_cal`; for `ref=sun`: `sign`,
   `sun_alt_deg`, `sun_below_horizon`), plus `transform_s`. `flags` carries the
   integration's own `first_of_file` (a file-position marker, not a quality
   rejection; the sample is retained) together with
   `sun_below_horizon` / `cal_file` when those references were used.

## `GET /api/vis/inputs`

The cached sub-matrix inventory: which packet indices are cached in each of
the two sets (`live` = beamforming set, `wired` = every cached input, see "Provisional layout"), plus
the per-input facts needed for panel titles.

```json
{
  "sets": {
    "live": [0, 1, 2, 5, 9],
    "wired": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]
  },
  "inputs": [
    { "packet_idx": 0, "antenna": 1, "station": "<station>", "in_bf": true }
  ],
  "obs": {
    "utc_start": "2026-09-04-16:43:47",
    "latest_ts": 1788917084.61,
    "latest_ts_iso": "2026-09-09T01:24:44Z",
    "n_cached": 317,
    "oldest_ts": 1788873653.9,
    "oldest_ts_iso": "2026-09-08T13:20:53Z",
    "age_s": 371.3,
    "n_cached_avg8": 40,
    "oldest_avg8_ts": 1788873653.9
  },
  "quantities": ["amp", "phase", "real", "imag", "coh"],
  "units": { "amp": ["linear", "db", "log10"], "phase": ["deg", "rad"] },
  "refs": ["raw", "sun", "cal"]
}
```

- `quantities`/`units`/`refs` are served so the toggle bars can be built from
  the backend's own vocabulary instead of a hard-coded copy.
- `obs.age_s` is the age of the newest cached integration (the status strip's
  `vis.age_s`: amber past 600 s, stale past 1800 s); `n_cached` counts
  full-resolution `vis_full` shards (3 d retention) and `n_cached_avg8` the
  8x channel-averaged `vis_avg8` shards (60 d, up to eight integrations each).
  Short batches publish at the end of each collector pass; live plots do not
  wait for a batch to fill. Each recorded integration remains a separate sample.
- Each `vis_avg8` channel is the MEAN of its 8 native channels, and its
  frequency axis reports the mean frequency of that block (channel 0 is the
  mean of native channels 0-7, not native channel 0's own frequency) --
  `freq_top_mhz` in the shard's meta is already offset by half a block so
  `freq_axis()`'s `top - k * chan_bw_mhz` lands on each block's centre.
- `sets.live`/`sets.wired` are packet indices, ascending, matching the keys
  used everywhere else (`spectra.baselines[].i/j`, `matrix.inputs`).
- `inputs` covers the union of both sets; a packet index absent from
  `wired` never appears elsewhere in a response for the current layout.
- `obs.n_cached` is the number of integrations in the store for the current
  obs (drives the "integration N of M" framing if ever needed; not currently
  rendered, kept for parity with the SNAPs `age_s` "never blank" rule).
- Fetched once on page load and whenever `set` changes is not necessary: the
  frontend fetches this once per mount, not polled.

### Provisional layout (`snap.provisional_map`)

While `snap.provisional_map` is configured, Visibilities and the Kafka row
labels read its `inputs_csv` (`rowmap.array_layout`) instead of
`antenna_layouts/current`. Calibration, deploy, commissioning, observation
and weights keep `layout_csv`. Removing the block returns every consumer to
`layout_csv`: no code change.

The map says which inputs exist. Its element names follow the ADC order and are
a guess. When `layout_csv` has a date in its file name on or after
`snap.rewired.utc`, it is the only source of the station, polarization and
position of each input (`rowmap.read_inputs`, matched by board IP, ADC and
`packet_idx`); an input it does not list has no station. A new `layout_csv`
takes effect without a restart of the web process. With an older or undated
`layout_csv` the names of the map stay and no input has a position.

- Cached inputs (`rowmap.carried`): on a layout with a `state` column (the
  provisional layout) every input of an `up` board with a correlator input
  (`corr_input`), antenna or not; on a layout without one, `functional = 1`.
  Inputs of a `tx_off`, `spectra_only` or `standby` board are never cached,
  listed or given a Kafka row. An input without an antenna uses its slot
  and ADC label. `functional` records whether it is wired. The correlator keeps 128 of 132 inputs: `corr_input` is
  `packet_idx` up to 63, none for 64 and 65 (F-engine 5 ADC 4 and 5) and for
  130 and 131 (F-engine 10 ADC 10 and 11), and `packet_idx - 2` above 65 (`rowmap.corr_input`, measured; never
  assume `corr_input == packet_idx`). A layout without a `corr_input` column
  uses the same rule, so every `inputs[]` row carries `corr_input`, the
  August layout included. The collector and `/api/science/recorded` read the
  file at `corr_input`; an input with none raises in the collector and gives
  409 from `recorded`. The collector reads the file at `corr_input` and keys
  pairs by `packet_idx`; `vis_full`/`vis_avg8` meta add `corr_inputs`,
  `input_map`, `slots` and `adcs` when the file index differs from the packet
  index or the layout is provisional.
- `/api/science/catalog` adds `reference_pair`: the `snap.provisional_map.reference_pair`
  packet_idx pair (two different non-negative integers) when both inputs are
  in the layout, else null. The Overview Visibility snapshot draws it on a
  provisional layout. `baselines` then lists only this pair, with its length
  when both inputs have a position; without positions the caption shows the two
  input labels alone.
- `inputs[]` rows of a provisional layout add `provisional: true`, `plank`,
  `element` (`N21E2`, or null), `pol`, `corr_input`, `map_source` and `label`;
  `station` is the full label
  (`"<station> <pol> · <slot> ADC 3"`: element and pol, then slot and ADC) and
  `antenna` is the provisional id `9000 + packet_idx`, never an antenna
  number. Inputs the correlator drops are listed with `corr_input: null`.
- The page's **Polarization** control (Both, P1 only, P2 only) filters the
  selected inputs by the layout's `pol` column. One board at one pol is 6
  inputs and 21 pairs with autos.
- The origin of all monitor data is the later of `snap.rewired.utc` and
  `snap.reindexed.utc`. The provisional layout is a dated layout that starts
  there (`start` in `/api/science/array` `layouts[]`), and `layouts[]` lists
  only layouts in force from the origin on (a canonical one dated earlier
  starts at the origin). Every explicit window that starts before the
  origin, including one ending exactly at it, answers 409 "Monitor data
  start at the F-engine ID change, <PT>, <UTC>. Choose a later window."
  (pair tiles, renders, recorded reads, transits, a playback `end`, night
  templates and delay fits). A rolling window (`hours` of
  `/api/science/array` and the strip tables, the playback span before `end`)
  that reaches back over the origin or a later dated layout start begins
  there; the reply says so in `window_note`, naming the first saved
  integration when it is later ("Window starts at the first saved data,
  <PT>, <UTC>: 13.6 h of 24 h."), and manifests and strip tables add
  `layout_start`. An explicit range across a later dated layout start is
  refused with 400 "Split this selection at the dated layout boundary".
  Views never join integrations across a boundary.
- Fringe-stopping (Sun, Cyg A, Cas A, Tau A), delay models and baseline
  geometry need a position for every input used. `/api/science/array` leaves the
  others out of a fringe-stopped reply and names them in `positions_note`; the
  strip, pair and playback routes answer 409 "No antenna position for input(s)
  ..." when asked for one. Without any position the answer is 409 "Antenna
  positions are unknown for the rebuilt array ... use Raw." The night template,
  source elevation strip, |V|, Real, Imag and phase in Raw need none.
- Inputs are ordered north to south by row, west to east, then by pol; inputs
  without a position come last, by slot and ADC (`science.station_order`, and
  `byStation` in `frontend/src/components/vis/stations.ts`).
- Antenna-numbered work on data after the rebuild (calibration builds,
  calibration diagnostics and the calibration transit view) answers "No
  layout for the rebuilt array yet: antenna numbers and positions are not
  assigned." Source history takes them from `layout_csv` when that is dated on
  or after the rebuild ([rules](api-commissioning.md)); with an older one it lists no transit and says so in
  `layout_note`.
- The legacy routes `/api/vis/spectra`, `/api/vis/matrix`,
  `/api/vis/waterfall` and `/api/vis/coherence` answer 409 for an explicit
  window that starts before the index boundary (`snap.reindexed`, else
  `snap.rewired`); default windows start at it. This holds with or without
  `snap.provisional_map`. The Visibilities figures of
  the figure job are not drawn while the provisional map is set.
- Shard identity: collectors stamp `index_epoch` (the index boundary, unix s)
  into the meta of every `vis_full`, `vis_avg8`, Kafka bandpass and Kafka
  night-median shard, into the tags of Kafka power scalars, and into the
  latest-integration and Kafka-frame mirrors. With an origin set, a shard,
  scalar or mirror is read only if its `index_epoch` equals the origin:
  every listing, span (`availability`, catalog, `/api/vis/inputs`
  `oldest_ts`), latest-integration lookup and the Kafka replay guard. Data
  before the origin, and shards written by a collector on another map (no
  `index_epoch`), are never shown; none is deleted. The epoch, not the
  label file, is the identity, so changing only the labels (a CAsMan layout
  later) keeps history.
- A board joining the cached set (a map state change to `up`, same layout
  file, same origin) keeps history: the collector writes the larger input set
  from the next integration, every read resolves each pair against the
  shard's own `inputs`, and a pair whose input a shard lacks is NaN for that
  shard (missing colour in plots). No dated layout boundary is added, so no
  window is split or clipped. Integrations the collector cached with the
  smaller set after the board started sending stay without its inputs until
  `scripts/rebackfill_vis.py --obs <obs> --since <first integration>` re-reads
  them (dry run first; about 4.4 s per integration, 67 MB per `vis_full`
  shard at 84 inputs). The collector itself catches up at most
  `vis.backfill_hours` (12 h): after a longer outage the older integrations
  have no shard at all, and `--until <first integration not to write>` gives
  the script the end of that gap.
- `scripts/adopt_index_epoch.py --config <yaml> [--apply]` stamps the epoch
  on `vis_full`/`vis_avg8` shards that a collector without the stamp wrote on
  the current map: no `index_epoch`, observation started at or after the
  boundary, and per packet input the same `corr_inputs`, `slots` and `adcs`
  as the configured map. Shards without that per-input identity (the 24-input
  August mapping) never match. It also stamps a staged `vis_avg8` buffer
  (`staging/vis_avg8_<obs>.npz`) whose observation started at or after the
  boundary and whose input list equals that of a `vis_full` shard of the
  same observation with the current identity; without the stamp the next
  collector publishes that buffer without identity and it stays hidden.
  `--restamp` also replaces a stamp naming another boundary (same identity
  checks). A row whose meta changed between the read and the update is left
  alone and counted ("changed during the run, not stamped"). The dry run
  (default) opens the store read-only; run `--apply` with the vis collector
  stopped. `scripts/rebackfill_vis.py` run from this code writes stamped
  shards itself.
- The vis collector reads only the newest observation and refuses one that
  started before the index boundary (`vis.ok 0`, one warning per
  observation). Backfill starts at `max(now - backfill_hours, boundary)`.
- `cal.readers_use_corr_input` (default `false`) says the calibration readers
  (casm_vis_analysis `read_selected`, bf_weights_generator `run_recipe`) read
  packet_idx 64 and above at its file index. The pinned versions use
  the layout's `vis_index` column. Without that column they take packet_idx as the
  file index, which reads those inputs two off after the rebuild. Until the
  flag is true, data at or after `snap.rewired` are refused by calibration
  builds, calibration diagnostics, the calibration transit view,
  the solar figure and `ref=cal` on the legacy routes ("No calibration for the
  rebuilt array yet ... Use Raw."), also after `provisional_map` is removed.
  A provisional map refuses them even with the flag (no antenna numbers).
- Kafka row map: the row of file index `c` is `2 (c mod 64) + (c div 64)`,
  measured on the live stream (`docs/notes/kafka-bandpass-schema.md`); J at
  file index 106 to 117 is rows 85 to 107, odd. Checks saved before the origin
  or against another layout file are ignored. The collector checks again when
  the newest check covered another number of inputs than the layout in force
  carries (a board joined or left).
- `/api/science/array` replies on a provisional layout add `provisional`
  (map date, note and `order_note`, `null` unless configured), `positions_note`
  (only when positions limit the view), `not_correlated`,
  `rewired`, `reindexed` (`note` `null` unless configured), `frequency_note` (only when
  configured), and, with no beamforming set, `default_inputs` = every
  cached input plus `selection_note`. When the inputs at native resolution
  over the rolling window exceed the 64 M-cell read budget the window starts
  later and `window_note` says by how much (measured on the live store for
  the mean spectrum of all inputs: 72 inputs 13.0 h of 24 h, 84 inputs
  11.4 h). The budget counts the requested inputs, also for older
  integrations that hold fewer.
  The latest-spectrum read (`statistic=latest`, `images=none`) reads two
  integrations and is not shortened. Strip tables take at most 32 inputs. Above that the
  page draws Dynamic spectrum and History as one block per board, each with its own strip table ([details](visibility-playback.md#all-boards-on-one-page));
  All pairs draws the whole array in one map ([details](visibility-playback.md#the-all-pairs-map)). Strips are `format=3` by default, the picture drawn
  first is `format=4`, and the strip table `version` is 4 ([format table](visibility-playback.md#page-waterfall-strips)).

## `GET /api/vis/times?t0=<iso>&t1=<iso>`

Available integration timestamps in `[t0, t1]`, for the history time slider
(same pattern as the SNAPs history slider).

```json
{ "t": [1757325600, 1757325737, 1757325874], "t0": 1757325600, "t1": 1757326000,
  "n": 3, "n_raw": 3, "dt_s": 137.438953472 }
```

- `t0`/`t1` accept an ISO 8601 UTC string OR a unix timestamp; both default
  sensibly (`t1` = now, `t0` = 6 h back) and the span is clamped to 90 d.
  Anything unparseable is a 400.
- `n_raw` is how many integrations the span really holds; `t` is uniformly
  decimated above 50 000 entries.
- `t` is ascending unix seconds. May be decimated server-side for a very wide
  window; the frontend only uses it to drive a slider index, never assumes a
  fixed cadence.

## `GET /api/vis/spectra`

One or more baseline spectra at a single integration.

Query: `ts=latest|<unix>`, `set=live|wired`, `pairs=auto|cross|all`,
`quantity=amp|phase|real|imag|coh`, `units=linear|db|log10|deg|rad`,
`ref=raw|sun|cal`, `nchan=<int>` (optional, default 768, clamped to 1..3072 and
further reduced to honour `max_cells`, default 400 000).

```json
{
  "ts": 1757325874,
  "freq_mhz": [484.4, 484.3, "...nchan floats, descending"],
  "baselines": [
    {
      "i": 0,
      "j": 0,
      "ant_i": 1,
      "ant_j": 1,
      "y": [1.2, 1.3, "...same length as freq_mhz, null where flagged"]
    }
  ],
  "flags": {
    "first_of_file": false,
    "sun_below_horizon": false,
    "cal_file": "cal_sep03peak_core17.h5"
  },
  "ts_iso": "2026-09-09T01:24:44Z",
  "obs": "2026-09-04-16:43:47",
  "set": "live", "pairs": "auto",
  "quantity": "amp", "units": "db", "units_label": "dB",
  "ref": "raw", "ref_meta": { "ref": "raw" },
  "nchan": 96, "source": "mirror", "transform_s": 0.001
}
```

- `pairs=auto` returns only `i === j` (the autos view); `pairs=cross` returns
  only `i < j` pairs among the selected `set`; `pairs=all` returns both
  (mainly for the expanded cross-detail view fetching one specific `i,j`, in
  which case the frontend still uses `pairs=cross` and picks the one entry it
  wants out of the full list: there is no single-baseline query param,
  fetching the whole set at low `nchan` for the panel grid and again at full
  `nchan` for the expanded view).
- `units=deg|rad` only apply when `quantity=phase`; `linear|db|log10` apply to
  `amp|real|imag`; `coh` (coherence, crosses only) is always linear in
  `[0, 1]`. An inapplicable `units` value is a **400** (see backend note 3);
  omitting `units` picks the default for that quantity (`amp` -> `db`,
  `phase` -> `deg`, `real`/`imag`/`coh` -> `linear`).
- Channel averaging follows the quantity: `amp` averages LINEAR POWER (so a
  fringing baseline keeps its rms amplitude), `phase` and `coh` average in the
  COMPLEX plane (so an unstopped fringe correctly averages away). A `coh`
  spectrum at `nchan=3072` is therefore larger than the same one at `nchan=8`;
  that is physics, not a bug.
- `ts` must be within half an integration of a cached one; anything else is a
  404 rather than a silent nearest-neighbour match.
- `ref=sun` fringe-stops toward the Sun before computing `quantity`; `ref=cal`
  divides by the deployed cal file (`flags.cal_file` names it); `ref=raw`
  applies neither. `flags.sun_below_horizon` lets the frontend note in prose
  when a Sun-stopped reference is meaningless right now.
- `y` entries are `null` for a flagged/missing channel (RFI, dark subband),
  matching the SNAPs "null and downstream skip it" convention
  (`lib/spectrumUtils.ts`).

## `GET /api/vis/matrix`

An NxN amplitude/phase/etc. matrix at one integration, for the `matrix` view.

Query: `ts=`, `set=`, `quantity=`, `units=`, `fmin=<MHz>`, `fmax=<MHz>`
(the band average window; omitted = the whole band).

```json
{ "inputs": [0, 1, 2, 5, 9], "m": [[0.1, 0.2], [0.2, 0.05]] }
```

- `inputs` gives the packet index for each row/column, same order both axes;
  the frontend looks up antenna numbers via `/api/vis/inputs`.
- `m` is row-major, `m[i][j]` for `inputs[i], inputs[j]`; diagonal is the
  autocorrelation value in the requested quantity/units (exactly 1 for `coh`).
  The lower triangle is filled from `V_ji = conj(V_ij)`, so `phase` and `imag`
  are antisymmetric and every other quantity symmetric. A cell with no value
  (an input missing from the cal, say) is `null`.
- `ref` is accepted here too (`raw|sun|cal`), and `ts` defaults to `latest`.
- Also served: `antennas` (ant numbers per row), `band_mhz`, `n_channels`,
  `ts`/`ts_iso`, `quantity`/`units`/`units_label`/`ref`/`ref_meta`, `flags`.
  `fmin >= fmax`, or a window with no channels in it, is a 400.

## `GET /api/vis/waterfall`

Time-frequency waterfall for one baseline, for the cross-detail expanded
view.

Query: `i=<packet_idx>`, `j=<packet_idx>`, `t0=<iso>`, `t1=<iso>`,
`quantity=`, `units=`, `ref=`, `max_cells=400000` (server-side decimation,
same convention as the SNAPs history endpoint).

```json
{
  "t": [1757325600, 1757325737],
  "freq_mhz": [484.4, 484.3],
  "z": [[1.2, 1.3], [1.1, 1.4]],
  "res": "60s"
}
```

- `z[time_index][freq_index]`, i.e. one row per `t` entry, matching the
  SNAPs `SnapHistoryResponse.z_db` shape (`lib/types.ts`) so the same
  heatmap-building code path can be reused.
- `res` names the sample spacing actually served (`"137s" | "10min" | "1h" |
  "6h"`), and `stream` says which store stream it came from: `vis_full`
  (full 3072 channels) for a span up to 6 h, `vis_avg8` (384 channels, 60 d of
  history) above it, with an automatic fallback to `vis_avg8` when the
  full-resolution shards for that span have already expired.
- `i`/`j` may be given in either order; the response reports them sorted, with
  `ant_i`/`ant_j` alongside. `i == j` is allowed and gives the input's
  autocorrelation waterfall.
- Decimation is block-averaging in the complex plane (or in power for `amp`),
  never striding; `len(t) * len(freq_mhz) <= max_cells` holds strictly, and
  `max_cells` is clamped to 1 000..2 000 000. `n_samples_raw` reports how many
  integrations went in. An empty span returns empty `t`/`z` arrays, not a 404.

## `GET /api/vis/coherence`

The night coherence matrix (|V|/sqrt(A_i A_j) per baseline, averaged over a
time window), for the `coherence` view.

Query: `t0=<iso>`, `t1=<iso>`, `set=live|wired`.

```json
{ "inputs": [0, 1, 2, 5, 9], "m": [[1.0, 0.8], [0.8, 1.0]] }
```

Same row/column convention as `/api/vis/matrix`; values are linear
coherence in `[0, 1]` (diagonal is always 1 by construction and rendered as
such).

- With **no** `t0`/`t1` the window defaults to the 02:00-05:00 PT quiet window
  of the last completed night: the same window the SNAPs night median uses.
- The average is the VECTOR mean over time and frequency divided by
  `sqrt(<A_i><A_j>)`, so an uncalibrated fringe averages away: raw night
  coherence is small by construction and `ref=sun`/`ref=cal` (also accepted
  here) is what makes a source add up.
- Served from `vis_avg8` (falling back to `vis_full`); also returns `t0`/`t1`
  (+ `_iso`), `antennas`, `n_samples`, `n_channels`, `chan_avg`. A span with no
  data returns an all-`null` matrix of the right shape, never a 404.
- `t1 - t0` is capped at **7 d**; a longer span is a **400**, not a silent
  clamp (unlike most other spans in this API), because this route accumulates
  `vis_avg8` shard-by-shard rather than materialising the window, and a
  request that walks weeks of shards deserves to be visible to the caller.
- The accumulation is `sum V_ij` / `sum A_i` per baseline over the whole band,
  one shard loaded (and then dropped) at a time, so memory stays bounded by a
  single shard regardless of the span; each shard's baselines are resolved
  against ITS OWN stored input list (an older shard may carry fewer wired
  inputs), and a baseline absent from a given shard does not
  contribute samples from it rather than being NaN-poisoned or dropping the
  shard's other baselines.

## Server-rendered figures

The Visibilities page's **default view** is a single server-rendered PNG, not
the interactive Plotly/uPlot views above (kept behind `view=interactive` in
the frontend). `casm_monitor/collectors/figures.py` renders every
`(kind, set, ref)` combination every 1800 s (`cadences.figures`) from the last
24 h of cached `vis_avg8` (falling back to `vis_full` when it is thin) into
`store_root/figures/vis/<set>/<ref>/<kind>@{1x,2x}.png` plus a
`manifest.json`; `casm_monitor/web/figures.py` serves that tree read-only.
`set` is `live|wired`; `ref` is `raw|sun|cal` (`cal` only exists once the
deployed cal resolves); `kind` is `matrix_<q>`/`spectra_<q>` for
`q` in `amp|phase|real|imag|coh`, or `autos`.

### `GET /api/figures/vis/manifest?set=&ref=`

```json
{
  "rendered_utc": "2026-09-09T02:12:00Z",
  "set": "wired",
  "ref": "raw",
  "t0": 1788839320.29,
  "t1": 1788925720.29,
  "n_integrations": 144,
  "stream": "vis_avg8",
  "obs": "2026-09-04-16:43:47",
  "files": { "matrix_amp": { "1x": "matrix_amp@1x.png", "2x": "matrix_amp@2x.png" } },
  "kinds": ["matrix_amp", "spectra_amp", "autos", "..."]
}
```

`t0`/`t1` are the span of CACHED samples actually used (not the `[now-24h,
now]` query boundary), so `t1` doubles as the collector's own
skip-when-unchanged watermark. 404 when nothing has been rendered yet for
that `set`/`ref` (e.g. `cal` before a cal file resolves).

### `GET /api/figures/vis/<set>/<ref>/<kind>@1x.png` (and `@2x.png`)

The PNG itself. `1x` is the page-default half-resolution image (matplotlib
`dpi=55`); `2x` is the full-resolution "open full size" target
(`dpi=110`, ~1.6 in per panel: a 24-input matrix is ~4200 px wide). Both are
the same figure, so a browser `srcset="<1x> 1x, <2x> 2x"` picks the right one
without a second render. Response headers: `ETag` (a 16-hex-char sha256
prefix of the file's own bytes), `Cache-Control: public, max-age=1800`
(the collector's own cadence) and `Last-Modified`; a matching
`If-None-Match` gets a bare `304`. `kind`/`suffix` are validated against the
exact whitelist the collector renders before any filesystem access: an
unknown `kind` or a path-traversal attempt is a `400`, never a directory
listing.

### `GET /api/figures/vis/list`

Which `(set, ref)` combos have at least one rendered manifest, for the
frontend to know what exists without probing every combination:

```json
{
  "kinds": ["matrix_amp", "..."],
  "sets": ["live", "wired"],
  "refs": ["raw", "sun", "cal"],
  "combos": [{ "set": "wired", "ref": "raw", "rendered_utc": "2026-09-09T02:12:00Z", "kinds": ["..."] }]
}
```

The frontend appends `?v=<rendered_utc>` (from the manifest) to every image
URL, so an unchanged render is a guaranteed browser cache hit and a new one
is a URL the browser has never seen: this is what makes toggling views feel
instant after the first paint (which also prefetches the other four
quantities' `@1x` images for the current set/ref/view in the background).

## Errors

Same convention as the SNAPs contract: non-2xx responses carry a JSON body
with a `detail` string where practical; the frontend's `lib/api.ts` surfaces
any non-2xx as a toast via `emitError` and otherwise treats a missing/empty
series as "no data" rather than an error (e.g. no cached integrations yet).
