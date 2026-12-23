# casm_t3

Produces candidate figures, archives event files and collects them for Slack posting.

## Install

From the workspace root:

```bash
uv sync --package casm_t3
```

## Quick start

Fill in the site TOML with the spool, plot directory, event archive and artifact
destination. This starts the dump plotter in the foreground.

```bash
source .venv/bin/activate
config=/path/to/site.toml
export CASM_SITE_CONFIG="$config"
t3-dump-plotter --help
t3-dump-plotter --spool /path/to/spool --events-root /path/to/events
```

## Collect events and watch weights

Collect archived event artifacts for Slack posting and record beamformer
reloads for candidate coordinates. Run each process in its own terminal
with the same site configuration.

```bash
t3-collect --help
t3-collect
t3-weights-watch --help
t3-weights-watch
```

See [weights watch and the beam ellipse](docs/weights-watch.md) for log
replay and FWHM backfill.

## Replay and replot

Re-render a saved event folder or replay a ledger injection into a saved dump.

```bash
t3-replot --event-dir /path/to/event --view both
t3-replay-injection --db /path/to/t2.sqlite --inject-id 1 --dump /path/to/dump.dada --out replay.png
```

## Preview storage maintenance

Inspect the janitor's pending work and validate a solar archive plan.

```bash
t3-janitor --help
t3-janitor --once --dry-run
t3-solar-janitor --plan /path/to/plan.json check-plan
```

## Legacy candidate viewer

Use the monitor's Candidates tab for the current workspace. To inspect the
legacy app, set `t2_db`, `t2_config`, `candidates_dir` and `t2_spool` in the
site file and start it. It listens on 127.0.0.1:8050 by default; reach it
through an SSH forward. It answers only requests addressed to a loopback name
or a name given with `--allowed-host`. Label buttons write to the T2 database
only with `--allow-label-writes`, and only through a loopback address.

```bash
t3-web --help
t3-web --port 8050
t3-web --port 8050 --allow-label-writes
```

## Configuration

Set `t2_spool = "/path/to/spool"`, `events_root = "/path/to/events"`,
`t2_db = "/path/to/t2.sqlite"` and `weights_registry = "/path/to/registry"`.
Working deployments also set destinations, logs and Slack configuration.
[Site example](../../site.example.toml)

## Documentation

See the [app reference and runbooks](docs/operations.md), the
[event archive](docs/architecture.md#event-folder-and-hellas-flags)
and the [solar janitor](docs/solar-janitor.md).
