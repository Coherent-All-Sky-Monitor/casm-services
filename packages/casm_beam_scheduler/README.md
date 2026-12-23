# casm_beam_scheduler

Builds beamformer weight snapshots on a schedule so selected beams track celestial sources.

## Install

From the workspace root:

```bash
uv sync --package casm_beam_scheduler
```

## Quick start

Copy the example JSON and set its layout CSV, calibration and survey weights
paths. Match the inactive antenna list to the calibration. The dry run reads
the correlator destinations from the site configuration.

```bash
source .venv/bin/activate
export CASM_SITE_CONFIG=/path/to/site.toml
cp packages/casm_beam_scheduler/examples/track_b0329_crab.json track.json
${EDITOR:-vi} track.json
casm-track --help
casm-track track.json --print-schedule
casm-track track.json --dry-run --once
```

## Run a tracking schedule

Build and save all scheduled snapshots back-to-back. Set `output.save_dir`
in the JSON to keep them and leave `output.upload` set to `false`.

```bash
casm-track track.json --no-sleep
```

## Configuration

The [JSON specification](docs/tracking-spec.md) sets the antenna input files,
beam slots, cadence and output mode. Set `beam_converter = "/path/to/converter.py"`
for filterbank capture. [Site example](../../site.example.toml)

For a dual-pol layout, use `{pol}` in the calibration path. This spec reads
`cal_pol0.h5` and `cal_pol1.h5` and tracks one source without uploading.

```json
{
  "layout_csv": "<layout_csv>",
  "calibration": "<cal_dir>/cal_pol{pol}.h5",
  "beams": [{"track": {"source": "b0329+54"}}],
  "fill": {"mode": "zero"},
  "output": {"upload": false}
}
```

## Documentation

See the [tracking specification and CLI](docs/tracking-spec.md),
[validation workflow](docs/validation.md) and [filterbank capture guide](docs/capture.md).
