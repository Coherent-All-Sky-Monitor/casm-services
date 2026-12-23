# Validate a tracking schedule

## Preview and test offline

Use a completed `track.json` and the site file described in the
[CLI reference](tracking-spec.md#cli-reference). Set `output.save_dir` to
keep the generated snapshot. Run these commands from the workspace root
with the package environment active.

```bash
casm-track track.json --print-schedule
casm-track track.json --dry-run --once
python -m pytest -q packages/casm_beam_scheduler/tests
```

Check the planned cadence, the logged beam slots and the calibration and
antenna selections. The scheduler tests cover the upload gate, late steps,
size checks and survey restore with local test doubles.

## Inspect a snapshot

Build a snapshot at the first step's midpoint and plot the B0329+54 transit
against that frozen beam pattern. Supply the layout and any calibration and
survey weights named in `track.json`. Change the date to the observation date
when comparing with measured data.

```python
from casm_beam_scheduler import assemble_snapshot, load_spec, schedule_times
from bf_weights_generator.io import save_int8_weights_hdf5
from bf_weights_generator.plot_transit import plot_source_transit
from bf_weights_generator.weights_inspect import inspect_snap_weights

spec = load_spec("track.json")
step = schedule_times(spec)[0]
snapshot = assemble_snapshot(spec, step.point_time)
save_int8_weights_hdf5(snapshot.weights, "snap.h5", overwrite=True)
inspect_snap_weights("snap.h5", layout=spec.layout_csv)
plot_source_transit("snap.h5", sources=["b0329+54"], date="2026-12-01",
                    output_path="transit.png")
```

The [offline tracking demo](../examples/tracking_demo.png) shows the pointing
offset between updates and the drift of a stationary control. Regenerate a
copy from the workspace root.

```bash
demo_dir=$(mktemp -d)
mkdir -p "$demo_dir/examples"
cp packages/casm_beam_scheduler/examples/make_tracking_demo.py "$demo_dir/examples/"
(cd "$demo_dir" && MPLBACKEND=Agg python examples/make_tracking_demo.py)
```

## Validate live tracking

Use a short schedule with one reserved tracking slot, the deployed survey
pointings as fill, and an operator-approved upload. Set `output.upload` to
`true` in `track.json` before starting.

```bash
casm-track track.json --live
```

Compare each logged `UTC_START` to the matching application entry in the
beamformer log. Check the survey's candidate rate and the remaining slots
during the test. For an on-sky comparison, follow the
[filterbank capture guide](capture.md) and fold the tracked and stationary
control beams over the same transit.

## Modules

| Module | Purpose |
| --- | --- |
| `spec` | Parses and validates JSON with `load_spec` or `TrackingSpec.from_dict`. |
| `sources` | Resolves source names and converts RA/Dec to horizontal coordinates. Astropy is the default, with a warned fallback. |
| `fill` | Places specified and fill pointings with `build_pointings`. |
| `snapshot` | Loads shared inputs with `build_context` and generates a weight set with `assemble_snapshot`. |
| `scheduler` | Plans steps with `schedule_times` and runs the cadence, upload and restore with `run_schedule`. |
| `cli` | Implements the `casm-track` entry point. |
| `capture` | Converts dump parts to filterbanks with `tracked_beams_to_filterbank`. |
