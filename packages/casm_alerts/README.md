# casm_alerts

Receives GCN notices, applies sky and event filters, and posts qualifying alerts to Slack when enabled.

## Install

From the workspace root:

```bash
uv sync --package casm_alerts
```

## Quick start

Supply an alerts YAML file with a GCN credentials file and an alerts database.
Keep `slack.enabled: false` for the trial.

```bash
source .venv/bin/activate
export CASM_SITE_CONFIG=/path/to/site.toml
config=/path/to/alerts.yaml
trial_db=$(mktemp /tmp/alerts-trial.XXXXXX)
casm-alerts --help
casm-alerts --config "$config" --db "$trial_db" --run-s 120
```

## Replay saved notices

Replay local notice files without posting to Slack.

```bash
casm-alerts-replay --config /path/to/alerts.yaml /path/to/notices
```

## Configuration

Set `alerts_config = "/path/to/alerts.yaml"` and
`slack_token_file = "/path/to/slack_token"` in the site file. Set `gcn.proxy`,
`gcn.credentials`, `db`, `rules` and `slack` in the service YAML.
[Site example](../../site.example.toml)

## Documentation

See [alert rules and posting examples](docs/operations.md) and the
[systemd unit](deploy/systemd/casm-alerts.service).
