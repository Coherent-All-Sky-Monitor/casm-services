# solar_bot

Detects solar bursts in coherent and incoherent beam dumps and saves dynamic spectra for review.

## Install

From the workspace root:

```bash
uv sync --package solar_bot
```

## Quick start

Supply the solar janitor plan and a state directory containing its
`binding.json`. The foreground run saves candidates and figures locally.

```bash
source .venv/bin/activate
export CASM_SITE_CONFIG=/path/to/site.toml
state=/path/to/janitor-state
plan=/path/to/plan.json
solar-bot run --help
solar-bot run --janitor-state "$state" --plan "$plan"
```

## Check the observation binding

Read the binding for the configured observation.

```bash
solar-bot status --janitor-state /path/to/janitor-state --plan /path/to/plan.json
```

## Start or stop the background bot

Start the bot as a transient user unit for the bound observation. Stop
the bot when changing observations.

```bash
solar-bot start --janitor-state /path/to/janitor-state --plan /path/to/plan.json
solar-bot stop
```

With the operator's OK, add `--post` to post candidates to the Slack channel
named by `solar_post_channel`.

```bash
solar-bot start --janitor-state /path/to/janitor-state --plan /path/to/plan.json --post
```

## Replay an archived filterbank

Use the UTC bounds covered by the input filterbank.

```bash
solar-bot offline --stream IB=/path/to/beam.fil --start 2026-12-01T00:00:00 \
  --end 2026-12-01T00:10:00 --out /path/to/replay
```

## Configuration

Set `beam_dir = "/path/to/cb"`, `incoh_beam_dir = "/path/to/ib"` and
`solar_bot_dir = "/path/to/products"`. Posting needs `solar_token_file`, and
`--post` reads the channel ID from `solar_post_channel`. Set `http_proxy` when
the bot reaches Slack through a proxy. [Site example](../../site.example.toml)

## Documentation

See the [operator guide](docs/solar-bot.md) and
[IB subtraction notes](docs/ib-subtraction.md).
