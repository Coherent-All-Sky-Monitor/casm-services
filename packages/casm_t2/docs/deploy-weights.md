# Deploy beamformer weights

`casm-deploy-weights` converts int8 HDF5 weights to DADA files. It can stage
files locally, upload them to the live beamformer or save restart defaults.

## Inputs and site settings

Supply a coherent beam (CB) HDF5 file as the positional argument. The expected
`format_type` is `int8_snap_weights`. For incoherent beam (IB) weights, supply
an `int8_incoh_bf_weights` file. Its `weights_int8` dataset is a uint8 mask of
shape `(3072, 132)`, with one value per channel and signal slot. An active slot
has value 1 and an inactive slot has value 0. An incorrect format tag stops the
command. An absent tag produces a warning and the loader continues.

The tool writes one DADA file per selected 512-channel subband, with a
4096-byte ASCII header followed by the int8 CB or uint8 IB payload. The
header includes `FILE_SIZE`, `RESOLUTION`, `UTC_START`, `NBIT` and `SCALE`.
Staging names are `direct.dada.<stream>` for CB and
`direct_ib.dada.<stream>` for IB.

Set `CASM_SITE_CONFIG` to your site TOML. Add `primary_host` for streams 0-2,
`secondary_host` for streams 3-5, and `default_weights_dir` for restart defaults.
Set `weights_registry` for CB registration. See the
[site configuration example](../../../site.example.toml).

## Options

| Option | Purpose |
| --- | --- |
| `--ib-weights PATH` | Load the IB HDF5 file alongside the positional CB file. |
| `--kind {cb,ib,both}` | Select payloads. Defaults to `both` with `--ib-weights`, and `cb` otherwise. IB-only still reads the CB file for channel context and leaves CB deployment state unchanged. |
| `--output-dir DIR`, `-o DIR` | Stage DADA files in this directory. Defaults to the current directory. |
| `--upload` | Write selected payloads to the correlator FIFOs. |
| `--save-defaults` | Copy the selected payloads into the configured restart directory and verify each remote file size. A failed copy or verification exits nonzero. |
| `--utc-start YYYY-MM-DD-HH:MM:SS` | Set the UTC activation time in both headers. Defaults to the current UTC time. |
| `--scale INT` | Set the positive CB DADA `SCALE`. Default 8064. |
| `--ib-scale INT` | Set the positive IB DADA `SCALE`. Default 32. |
| `--ib-pipe-fmt FORMAT` | Format the IB named pipe for each stream. The result must match that stream's built-in IB FIFO. |
| `--no-registry` | Skip CB product and transfer records. Use for offline staging without registry changes. |
| `--streams LIST` | Select distinct comma-separated stream IDs in 0-5. Defaults to all six. |
| `--dry-run` | Read the weights and print the plan. It can create the output directory and skips payload, FIFO, restart-default and registry writes. |

## Scale pairing

The live pairing is CB `8064` and IB `32` with the bfcorr beamformer scale
factor `8`. The rule `S_cb = S_ib * (127 / bf)**2`, rounded to an integer
header value, keeps the CB noise level equal to the IB noise level to rounding
precision. The two options set DADA runtime gains. The HDF5 int8
quantization scale stays at 127. Use the pairing for the active beamformer
configuration and save the same values in restart defaults.

Earlier pairings, kept for reading old headers and logs:

| Period | Beamformer scale factor | CB `SCALE` | IB `SCALE` |
|---|---:|---:|---:|
| Before 2026-05-27 | 64 | 32 | 8 |
| 2026-05-27 to 2026-09-02 | 127 | 32 | 32 |
| From 2026-09-02 07:59 UTC | 8 | 8064 | 32 |

The command defaulted to `--scale 32 --ib-scale 32` until 2026-12-22, when
the defaults moved to the live pairing.

## Preview and stage

Use the reviewed CB and IB HDF5 files. Preview the full upload and defaults
plan with the site settings above. Preview reads the weights into memory.

```bash
export CASM_SITE_CONFIG=/path/to/site.toml
casm-deploy-weights /path/to/cb.h5 --ib-weights /path/to/ib.h5 \
  --output-dir /path/to/staging --scale 8064 --ib-scale 32 \
  --upload --save-defaults --dry-run
```

Stage one subband for inspection without changing the registry.

```bash
casm-deploy-weights /path/to/cb.h5 --ib-weights /path/to/ib.h5 \
  --output-dir /path/to/staging --scale 8064 --ib-scale 32 \
  --streams 2 --no-registry
```

Before a live run, confirm the input product, calibration, membership,
subband order and header scales. Keep the previous reviewed HDF5 pair for
rollback. Live deployment converts the HDF5 inputs again.

## Upload and save restart defaults

Run this with approval for the named products and restart defaults. To
deploy a single stream, add `--streams 2`.

```bash
casm-deploy-weights /path/to/cb.h5 --ib-weights /path/to/ib.h5 \
  --output-dir /path/to/staging --scale 8064 --ib-scale 32 \
  --upload --save-defaults
```

For a CB-only upload at a scheduled time, enter the activation time in
`YYYY-MM-DD-HH:MM:SS` UTC.

```bash
read -r utc_start
casm-deploy-weights /path/to/cb.h5 --output-dir /path/to/staging \
  --scale 8064 --utc-start "$utc_start" --upload
```

For an IB-only update of one stream, keep the CB file for the channel context.

```bash
casm-deploy-weights /path/to/cb.h5 --ib-weights /path/to/ib.h5 \
  --output-dir /path/to/staging --kind ib --ib-scale 32 --streams 2 \
  --upload --save-defaults
```

The restart directory holds `direct.dada.<stream>` for CB and
`incoh.dada.<stream>` for IB. A CB-only run refreshes CB defaults. The command
registers the CB product, including all six subband identities and beam
geometry when available, before the first CB FIFO write. A registry
preparation error stops the upload before that write. The command records
each completed CB transfer immediately, with the header `UTC_START`. Until the
beamformer switch is recorded, the registry treats the upload as live from the
later of the two times. `t3-weights-watch` then records the data stamp at which
the beamformer switched each stream (an `applied` event), and lookups use that
time.

## Verify what landed

The command registers the CB product before the first FIFO write and records
one live event after each completed stream transfer. A failure part way through
can leave earlier transfers or default copies in place. Keep the command output
and find out which streams took the new payload before you treat an error exit
as "nothing changed".

After every live run, check:

1. The command output: one receipt per selected stream, and the registered
   product ID.
2. The registry (`weights_registry`): `products/<product_id>.json` lists the
   per-stream payload md5s and the beam pointings; `live_events.jsonl` has one
   new `upload` line per uploaded stream with that stream's md5, and one
   `applied` line per stream once the beamformer has switched.
3. The beamformer consumer logs on each node, which show whether each stream
   accepted the weights. The files on disk do not show what is in GPU memory.
4. With `--save-defaults`, the restart files in `default_weights_dir` on each
   node. Streams 0-2 are served by `primary_host` and streams 3-5 by
   `secondary_host`; read each node's own three files, never a copy from the other
   node, and do not judge by file age. Compare the payload md5 of each file
   with the registry:

   ```bash
   cd /path/to/default_weights_dir
   python -c '
   import sys
   from casm_t2.weights_registry import payload_md5_of_file
   for name in sys.argv[1:]:
       print(name, payload_md5_of_file(name))
   ' direct.dada.0 direct.dada.1 direct.dada.2
   ```

Then check the weights themselves. Six checks exist:

- **(a) Calibration-division pointing fit.** Divide the calibration out of the
  deployed weights and fit the residual steering phase per beam against the
  stated pointings (`bf_weights_generator.recipe_verify`). Fits near the
  horizon are degenerate.
- **(b) Subband decode of the as-deployed payloads.** Decode the
  `direct.dada.<stream>` and `incoh.dada.<stream>` files on each node and
  compare them with the `--dry-run` plan. This checks the saved defaults, not
  GPU memory.
- **(c) Byte validation.** `bf_weights_generator/tests/validate_recipe.py`
  rebuilds known-good products and compares every HDF5 dataset by md5.
- **(d) Visibility-domain achromaticity.** Synthesize a stationary beam from
  the visibilities and measure the transit half-maximum midpoint in each
  channel. Quote the cross-correlation-only figure.
- **(e) Bright-source referee.** Form the coherent beam on a bright night-time
  source with each calibration and compare the coherence, with an off-beam
  null as the control.
- **(f) Sample-slip delay check.** Difference two calibrations from matched
  source-altitude windows and fit a delay per antenna. Whole-sample slips show
  as multiples of 4.00 ns.

Finally check observation continuity, injection recovery and the calibration
or source checks that apply. Add a row with the date and the evidence to the
deployment ledger (`deployed_weights_csv`).

## Rollback

There is no rollback subcommand. A rollback is a new deployment of the
previous reviewed product:

1. Before you deploy anything, find the previous row in the deployment
   ledger. It names the product, the calibration it came from and the scale
   pairing.
2. Preview, then upload that row's HDF5 pair with its scales. Keep
   `--save-defaults` so the restart defaults match what is serving.

```bash
casm-deploy-weights /path/to/previous-cb.h5 --ib-weights /path/to/previous-ib.h5 \
  --output-dir /path/to/rollback-staging --scale 8064 --ib-scale 32 \
  --upload --save-defaults --dry-run
casm-deploy-weights /path/to/previous-cb.h5 --ib-weights /path/to/previous-ib.h5 \
  --output-dir /path/to/rollback-staging --scale 8064 --ib-scale 32 \
  --upload --save-defaults
```

The registry records the rollback as new live events for the previous
product. Run the checks in [Verify what landed](#verify-what-landed) again.
