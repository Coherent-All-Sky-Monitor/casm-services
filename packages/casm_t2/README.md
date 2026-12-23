# casm_t2

Clusters live search candidates, records trigger decisions and requests beam or voltage dumps.

## Install

Use the workspace Python version in [`.python-version`](../../.python-version).
Keep the companion `casm-software` checkout next to this workspace so uv
can resolve the generator, I/O and offline injection dependencies.

```bash
uv sync --package casm_t2
```

## Quick start

Supply a T2 YAML file with listening ports and a scratch database. Shadow mode
processes and records candidate decisions with dumps and trigger cards disabled.

```bash
source .venv/bin/activate
export CASM_SITE_CONFIG=/path/to/site.toml
config=/path/to/t2d.yaml
t2d --help
t2d "$config" --shadow
```

## Injections and reports

Use the configured live injection pipeline for `t2-inject`. It starts only
when the YAML sets `injection.enabled: true`, and then it injects pulses in
every mode. `shadow: true` stops its Slack posts and dump requests;
`dumps_enabled: false` stops only the replay dump requests. The report and Slack
preview read the injection ledger and write local files.

```bash
t2-inject --help
t2-inject /path/to/t2d.yaml
t2-inject-report --db /path/to/t2.sqlite --hours 24 --out-dir /path/to/report
t2-inject-slack-preview --db /path/to/t2.sqlite --config /path/to/t2d.yaml --out /path/to/preview
```

Generate a synthetic filterbank, then convert it to DADA with dimensions that
match the input and target ring.

```bash
t2-frb-noise-fil --DM 100 --pulse_amp 8 --dada_nbeam 1 --pulse_sigma_ms 2 --no_config --no_snr --output trial.fil
t2-convert-fil-to-dada --input trial.fil --output trial.dada \
  --nchan 3072 --nbeam 1 --ibeam 0 --hdr_injbeam 0 --gulp_samps 8192
```

## Candidate replay

Replay clustering over a recorded observation and write a row per cluster.
The [data path](docs/architecture.md#data-path) describes how the daemon
groups trials by time, DM, width and sky position, applies RFI and injection
checks and records dump decisions in SQLite.

```bash
t2-replay --cands-dir /path/to/candidates --obs 2026-12-01-00:00:00 \
  --from 2026-12-01T00:00:00 --to 2026-12-01T00:05:00 --csv clusters.csv
```

## Dumps and weights

Request a recent beam dump, inspect a voltage request, or stage weights locally.

```bash
t2-dump --stream 0 --last 2
casm-voltage-dump --last 2 --dry-run
casm-deploy-weights /path/to/weights.h5 --output-dir /path/to/staging --dry-run
```

See the [weights deployment reference](docs/deploy-weights.md) for CB and IB
inputs, live uploads, restart defaults and all CLI options.

## Configuration

Set `t2_config = "/path/to/t2d.yaml"`, `t2_db = "/path/to/t2.sqlite"` and
`weights_registry = "/path/to/registry"`. The
[example YAML](config/t2d.example.yaml) shows per-process settings.
[Site example](../../site.example.toml)

## Documentation

See [operations and configuration](docs/operations.md), including
[manual voltage dump and gather](docs/operations.md#voltage-dumps-manual),
[architecture](docs/architecture.md), [the card schema](docs/CARD_SCHEMA.md)
and [systemd deployment](deploy/systemd/README.md).
