# Tracking-beam specification

`casm-track` builds a full int8 weight snapshot at each cadence step. Each
snapshot points the tracked beams at their sources at the midpoint of the
snapshot's validity window. Stationary beams keep their configured altitude
and azimuth. Live uploads set `UTC_START` for each update.

## JSON fields

Start with [an example specification](../examples/track_b0329_crab.json).
For an upload, match the deployed layout, calibration, stream selection,
beam count and DADA `SCALE`. For an offline run, use the inputs you want to
evaluate.

| Field | Default | Purpose |
| --- | --- | --- |
| `layout_csv` | required | Layout CSV consumed by the weights generator |
| `freq_config` | `layout_64ant` | Frequency configuration, `layout_64ant` or `layout_32ant` |
| `calibration` | `null` | Calibration HDF5 or NPZ path, with `{pol}` for dual-pol layouts |
| `inactive_antennas` | `[]` | Wired antenna IDs to exclude |
| `scale` | `8064` | CB DADA `SCALE` header value. 8064 pairs with bfcorr beamformer scale factor 8; for another factor bf use `32 * (127 / bf)**2`. |
| `cadence_sec` | `60` | Seconds between scheduled steps |
| `start_utc` | `"now"` | Start time or `YYYY-MM-DD-HH:MM:SS` in UTC |
| `duration_sec` | `3600` | Length of the schedule |
| `lookahead_sec` | `120` | Seconds from the scheduled start of an upload to `UTC_START`. Allow time for weight generation and transfer. |
| `n_beams` | `512` | Total beam slots |
| `beams` | `[]` | Explicit tracking and stationary beam definitions |
| `fill` | grid | Pointings for unspecified slots |
| `output.upload` | `false` | Enable live uploads with `--live` |
| `output.streams` | `[0, 1, 2, 3, 4, 5]` | Distinct stream IDs to preview or upload |
| `output.save_dir` | `null` | Keep `track_<UTC_START>.h5` snapshots in this directory |

## Beam slots

Each entry in `beams` defines either a tracking or a stationary beam.

| Field | Purpose |
| --- | --- |
| `track.source` | Fixed sky coordinates from a source name such as `crab` or `b0329+54` |
| `track.ra_deg`, `track.dec_deg` | Explicit ICRS coordinates in degrees |
| `stationary.alt_deg`, `stationary.az_deg` | Fixed horizontal coordinates in degrees |
| `index` | Unique integer from 0 through `n_beams - 1`. Omit it to take the lowest free slot. |
| `name` | Label in logs and `pointings/names`. Defaults to the source name or an empty string. |
| `calibration` | HDF5 or NPZ path, or a `{pol}` template, that replaces the top-level calibration for this beam |
| `inactive_antennas` | Wired antenna IDs to exclude in addition to the top-level exclusions |

Fixed source names include `b0329+54`, `crab`, `cyg-a`, `cas-a`, `tau-a`
and `vir-a`. The named-source field requires fixed ICRS coordinates.

Paste this `beams` field into a spec that uses the matching layout and
calibration files. Replace the example antenna ID with one from the layout.

```json
{
  "beams": [
    {"index": 0, "name": "Target", "track": {"ra_deg": 53.247, "dec_deg": 54.579}},
    {"track": {"source": "crab"}, "calibration": "/path/to/alternate-cal.h5"},
    {"track": {"source": "crab"}, "inactive_antennas": [2]},
    {"name": "Zenith", "stationary": {"alt_deg": 90, "az_deg": 0}}
  ]
}
```

Each beam must keep at least one active antenna. A calibration must supply
exactly one entry for each active antenna it applies to, per pol. The scheduler groups
overrides by calibration and antenna set, reuses each setup across steps and
splices the resulting weights into the specified slots. Use the
[per-beam example](../examples/track_b0329_percal.json) to compare setups.

When the layout's `pol` column has both 0 and 1 active, each calibration path
must include `{pol}`. The scheduler checks both files before it builds
weights. A single-pol layout takes one file. Omit `calibration` for
geometry-only weights.

```json
{
  "layout_csv": "<layout_csv>",
  "calibration": "<cal_dir>/default_pol{pol}.h5",
  "beams": [
    {"track": {"source": "b0329+54"}},
    {"track": {"source": "crab"}, "calibration": "<cal_dir>/alternate_pol{pol}.h5"}
  ],
  "fill": {"mode": "from_weights", "path": "<survey_weights>"},
  "output": {"upload": false}
}
```

## Fill modes

The fill supplies every unspecified slot. `grid` slots use the top-level
antenna and calibration settings. `from_weights` slots copy the file's int8
weights unchanged.

| Mode | Example `fill` value | Behavior |
| --- | --- | --- |
| `from_weights` | `{"mode": "from_weights", "path": "/path/to/survey.h5"}` | Copies the pointing and int8 weights of each unspecified slot from the file, by original index, so these slots and the exit restore match the file byte for byte. The file must cover at least `n_beams` slots and use the run's channels and int8 scale. Use the deployed survey for live tracking. |
| `zero` | `{"mode": "zero"}` | Sets unspecified weights to zero. |
| `grid` | `{"mode": "grid", "spacing_deg": 4, "alt_min_deg": 30, "alt_max_deg": 90, "elliptical": true}` | Generates an analytic survey grid. These values are the defaults. Use this mode for offline experiments. |

The first two modes are explicit choices. Omitting `fill` selects `grid`.

## Saved metadata

The scheduler logs each beam's calibration and active antenna count. In
saved snapshots, root attributes `calibration` and `inactive_antennas` hold the
top-level settings. `beam_calibration_overrides` and `beam_inactive_antennas`
map overridden slots to calibration paths and full exclusion lists.
`beam_setup` records per-beam indices, names, kinds, calibration sources and
active counts, plus the settings and count for the fill. For a `{pol}`
template, the run log and these attributes record the resolved file of each
pol, as a JSON map from pol to path.

## CLI reference

Use a completed `track.json` with its named input files. For preview and
upload, set `primary_host`, `secondary_host` and, for live CB registration,
`weights_registry` in the site configuration. The live size preflight also
reads `default_weights_dir`.

| Option | Purpose | Example |
| --- | --- | --- |
| `--print-schedule` | Print the step count and up to ten planned times without generating weights. | `casm-track track.json --print-schedule` |
| `--dry-run` | Build snapshots and print planned transfers without wall-clock waits, FIFO writes or registry writes. | `casm-track track.json --dry-run` |
| `--once` | Build one snapshot for the first step. | `casm-track track.json --dry-run --once` |
| `--no-sleep` | Run steps back-to-back. Set `output.upload` to `false` for offline generation. | `casm-track track.json --no-sleep` |
| `--live` | Allow FIFO uploads when `output.upload` is true. | `casm-track track.json --live` |
| `--no-restore` | Leave the last weights in place on exit. | `casm-track track.json --live --no-restore` |
| `--allow-past` | Use the scheduled `UTC_START` even when it has passed. | `casm-track track.json --live --allow-past` |
| `--allow-size-mismatch` | Override the deployed payload size check. | `casm-track track.json --live --allow-size-mismatch` |

Live upload requires both `output.upload: true` and `--live`. A live upload
refuses an all-zero snapshot. Without `--allow-past`, a step more than two
seconds late is restamped to five seconds ahead of the current time. A step
more than one cadence late is skipped. After a live tracking upload, also one
that stopped part way, the scheduler attempts a survey-only restore on exit. A `zero` fill switches to
`grid` for that restore. Use `from_weights` to restore the supplied survey
file exactly.

Exit status is 2 for invalid specifications or preflight refusals, and 130
for a keyboard interrupt that reaches the CLI. Inspect the final step summary
for transfer failures or skipped uploads even when the CLI exits with 0.
[Validation workflow](validation.md)
