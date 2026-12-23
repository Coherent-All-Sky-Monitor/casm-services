# casm_monitor

Collects array telemetry and serves a browser workspace for observation, search, visibility and calibration diagnostics.

## Install

From the workspace root:

```bash
uv sync --package casm_monitor
```

Build the UI assets before running the web process. [Frontend build](frontend/README.md#build-and-development)

## Quick start

Prepare a monitor YAML file using the linked example. For the observation
workspace, supply a writable directory for plot products and review records.

```bash
source .venv/bin/activate
export CASM_SITE_CONFIG=/path/to/site.toml
export CASM_MONITOR_WORKSPACE=1 CASM_MONITOR_READ_ONLY=1
export CASM_MONITOR_OBSERVATION_ROOT=/path/to/preview
config=/path/to/monitor.yaml
casm-monitor-web --help
casm-monitor-web --config "$config" --port 8061
```

Open the configured web address and select a tab.

| Overview | Visibilities | Search (T1) |
| --- | --- | --- |
| ![Overview](docs/screenshots/2026-09-25-latest/overview.png) | ![Visibilities](docs/screenshots/2026-09-25-latest/visibilities-autos.png) | ![Search (T1)](docs/screenshots/2026-09-25-latest/search.png) |

## Collect history

The collector records telemetry in the monitor store.

```bash
casm-monitor-collect --help
casm-monitor-collect --config /path/to/monitor.yaml
```

## Process queued jobs

Run a worker for figure jobs. The deployment guide lists separate units for
calibration and SNAP acquisition.

```bash
casm-monitor-jobs --help
casm-monitor-jobs --config /path/to/monitor.yaml --kinds render_figures
```

## Configuration

Set `monitor_store_root = "/path/to/monitor"`, `vis_dir = "/path/to/visibilities"`,
`t2_db = "/path/to/t2.sqlite"` and the other inputs your deployment uses.
Explicit service YAML values override site defaults. [Site example](../../site.example.toml)

The web process answers only requests addressed to `localhost`, `127.0.0.1` or
`::1`, and refuses a write whose `Origin` is another address. To reach it by
another host name, list that name under `web.allowed_hosts`.

## Documentation

- [Visibilities workflows](docs/visibility-playback.md#live-visibility-workflows), including extra SSH forwards and crosstalk subtraction
- [Observation checks](docs/api-observation.md#check-an-observation), from Overview to the saved evidence
- [Calibration workflow](docs/calibration-workspace.md), including phase comparison and export review
- [Architecture and tab reference](docs/architecture.md)
- [Stored imaging products](docs/api-imaging.md)
- [Monitor configuration](config/monitor.example.yaml)
- [Optional Beams configuration](config/beams.example.yaml)
- [Deployment](deploy/systemd/README.md)
