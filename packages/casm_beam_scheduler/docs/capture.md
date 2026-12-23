# Filterbank capture for tracked beams

1. Record the `index` of each tracked beam in the [schedule spec](tracking-spec.md).
   Configure a stationary beam at the source's initial altitude and azimuth if you
   want a control.
2. Save the beam dump parts that cover those indices and the observation interval.
3. Convert all parts for the same dump to one SIGPROC filterbank per selected beam.

   ```python
   from casm_beam_scheduler.capture import tracked_beams_to_filterbank

   tracked_beams_to_filterbank(
       infiles=[
           "/path/to/beam_0-63_2026-12-01-00:00:00.dat.0",
           "/path/to/beam_0-63_2026-12-01-00:00:00.dat.1",
       ],
       beam_indices=[0, 1],
       out_dir="/path/to/filterbanks",
   )
   ```

Set `beam_converter = "/path/to/converter.py"` in the
[site file](../../../site.example.toml). The converter detects Stokes I from the packed beam dump data and writes
the selected beam.

## Compare tracking quality

Fold each filterbank with the same channel selection and mask. Compare S/N
across the transit for the tracking and stationary beams. Inspect the tracked
filterbank for changes at the update cadence. Shorten `cadence_sec` if the
update interval introduces visible steps. See the
[validation workflow](validation.md#validate-live-tracking) for the
scheduler and beamformer log checks.

To compare calibrations, assign each beam a different `calibration` or
`inactive_antennas` setting while tracking the same source. Read each beam's
inputs from the snapshot's `beam_setup` attribute.
