# Weights watch and the beam ellipse

`t3-weights-watch` reads the weights-transfer and beamformer logs. It records
identified reloads and unknown loads in the T2 weights registry. Configure
`weights_log`, `bfcorr_log`, `weights_registry` and `weights_file_pattern` in the
[site file](../../../site.example.toml).

## Follow live reloads

```bash
export CASM_SITE_CONFIG=/path/to/site.toml
t3-weights-watch --upload-grace-s 60
```

The watcher waits up to the grace period for a per-stream uploader receipt
before inferring a defaults reload. It checks START against transfer times
from the same log clock. For remote log times it uses a read-only clock probe
cached for five minutes. It records the original time and timing uncertainty.
A failed probe uses the local observation time as an upper bound. An
unmatched transfer near an upload can remain unknown even when on-disk
defaults match. The pending grace queue lives in memory.

## Switch times

The beamformer applies a CB load at a data stamp. A load sent ahead of its
header `UTC_START` switches at that `UTC_START`. A load whose `UTC_START` has
passed switches where the output was when the load arrived. The watcher reads
the two beamformer lines of each load (`Received new weights ... BYTE_OFFSET`
and `applying new weights`) and computes the switch stamp from the output byte
counts. It records one `applied` event per stream, linked to its upload by
`upload_utc` and matched on the header `UTC_START`. T2 and T3 take each
stream's pointing from that time. IB loads and defaults reloads add no
`applied` event.

When you upgrade from a version without `applied` events, restart t2d first and
`t3-weights-watch` last. An older t2d reads these rows as uploads and can name the
wrong product for a few minutes after a load.

List the last switches:

```bash
grep '"applied"' /path/to/registry/live_events.jsonl | tail -6
```

## Replay saved logs

Use copies of the two logs and the registry. Replay keeps the original log
times and requires a registry path different from the configured live path.
Unmatched transfers still inspect the configured restart defaults, which
can involve a read over SSH. Use site settings that point to the defaults
you intend to compare.

```bash
t3-weights-watch --registry /path/to/registry-copy \
  --weights-log /path/to/weights.log --bfcorr-log /path/to/bfcorr.log \
  --from-start --once --no-slack
```

## Backfill beam widths

The deployer and watcher use the same geometry helper to estimate east-west
and north-south FWHM from the union of nonzero CB antenna slots across
channels, polarizations and beams. The helper uses a lambda/D estimate at
the saved mean frequency and uses the saved active mask for legacy metadata
without a payload. The result is one geometry estimate for the product.

Preview backfill, then run it against the registry you intend to update.

```bash
t3-weights-watch --registry /path/to/registry-copy --backfill-fwhm --dry-run
t3-weights-watch --registry /path/to/registry-copy --backfill-fwhm
```

The backfill skips products with existing widths and reports unreadable or
missing HDF5 files as unavailable. T2 reloads product metadata and updates
its clustering widths when they change. It uses `cluster.beam_fwhm_x_deg`
and `cluster.beam_fwhm_y_deg` when a product lacks an ellipse. A single
all-band pointing requires consistent evidence from all six streams.
