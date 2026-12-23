# sefd_bot

Estimates zenith system-equivalent flux density (SEFD) from Cas A and Cyg A transits and posts daily antenna reports to Slack.

## Install

From the workspace root:

```bash
uv sync --package sefd_bot
```

## Quick start

Supply a site TOML file, the antenna layout CSV and the visibility files for the
transits. This run writes a PNG and a JSON report to `sefd_dir`.

```bash
source .venv/bin/activate
config=/path/to/site.toml
export CASM_SITE_CONFIG="$config"
python -m sefd_daily --help
python -m sefd_daily --no-slack --no-history
```

## Backfill one day

Set the report time in UTC and provide visibility files covering those transits.

```bash
python -m sefd_daily --no-slack --now 2026-12-05T15:00
```

## Configuration

Set `vis_dir = "/path/to/visibilities"`, `layout_csv = "/path/to/layout.csv"`,
`sefd_dir = "/path/to/reports"` and `sefd_inputs` to the comma-separated
packet indices. For Slack, set `sefd_channel`, `sefd_channel_file`,
`slack_channel_file` and `slack_token_file`. [Site example](../../site.example.toml)

## Documentation

See the [report guide](docs/reports.md) for calculations and output files, and
the [systemd guide](systemd/README.md) for the daily timer.
