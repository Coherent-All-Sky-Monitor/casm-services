# casm-services

casm-services runs the online services for the Coherent All-Sky Monitor (CASM).
It processes real-time candidates, issues alerts, monitors the array and
schedules beam weights. Packages release independently and depend on the
offline libraries in casm-software. `pyproject.toml` pins each of those
libraries to a release tag.

| Directory | What runs |
| --- | --- |
| [packages/casm_t2](packages/casm_t2) | Candidate ingestion, clustering, dump requests and injection monitoring |
| [packages/casm_t3](packages/casm_t3) | Candidate plots, event archiving, Slack posts and storage maintenance |
| [packages/casm_alerts](packages/casm_alerts) | GCN alert reception, sky filtering and Slack posts |
| [packages/casm_monitor](packages/casm_monitor) | Monitoring collectors, background jobs and a web interface |
| [packages/casm_beam_scheduler](packages/casm_beam_scheduler) | Beam weight generation and scheduled tracking updates |
| [packages/solar_bot](packages/solar_bot) | Solar burst detection and review figures |
| [packages/sefd_bot](packages/sefd_bot) | Daily antenna sensitivity measurements and reports |

## Install and check

From the workspace root, sync all seven packages and run the checks.

```bash
uv sync --all-packages
make check
```

## Site configuration

Copy the example, then fill in the values used by your services.

```bash
mkdir -p ~/.config/casm
cp -i site.example.toml ~/.config/casm/site.toml
```

Set `CASM_SITE_CONFIG=/path/to/site.toml` to load another file. Package READMEs
link to their service-specific configuration. [site.example.toml](site.example.toml)

## Deploy a release

Each package has a release tag of the form `<package>/vX.Y.Z`. The services run
from a build, not from a checkout: one virtual environment with regular
(non-editable) installs of the packages from one casm-services commit and its
pinned casm-software. To deploy a change, make a new build in a new folder, point
the units at it and restart them. Keep the old build as the way back, and never
edit a build that runs.

Put a `RELEASE.json` at the root of the environment that names the commit. Trigger
cards and event files record it as `t2d_commit` and `t3_commit`:

```json
{"sources": {"casm-services": "<full commit id>", "casm-software": "<full commit id>"}}
```

The deployment guides describe the unit setup and checks
for [T2 and T3](packages/casm_t2/deploy/systemd/README.md),
[Monitor](packages/casm_monitor/deploy/systemd/README.md) and
[SEFD](packages/sefd_bot/systemd/README.md). The alerts package ships a
[listener unit](packages/casm_alerts/deploy/systemd/casm-alerts.service).

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and release steps.

## License

GPL-3.0. See [LICENSE](LICENSE).
