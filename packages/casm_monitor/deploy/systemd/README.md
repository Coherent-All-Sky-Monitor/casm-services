# Monitor systemd user units

Prepare a [release build](../../../../README.md#deploy-a-release). Build the frontend
before you make the package wheel: the built pages are not in the repository, and
an install without them serves no page. Replace `<venv>` and `<config_dir>` with absolute paths in each
selected template. Copy the configured files to `~/.config/systemd/user/`
without the `.example` suffix.

| Unit | Purpose |
| --- | --- |
| `casm-monitor-preview.service` | Observation workspace web process |
| `casm-monitor-web.service` | Plain web process, without the observation workspace |
| `casm-monitor-collect.service` | Telemetry collectors and scheduled SNAP requests |
| `casm-monitor-jobs.service` | Background figure rendering |
| `casm-monitor-snap-read.service` | Dedicated worker for scheduled and manual SNAP reads |
| `casm-monitor-calibration.service` | Calibration jobs in a separate store |
| `casm-monitor-beams.service` | Optional raw-beam previews |

Install the preview unit or the web unit, not both: each listens on
127.0.0.1:8061.

Install the configured [monitor YAML](../../config/monitor.example.yaml)
and [site TOML](../../../../site.example.toml). Point the web unit's
`preview.env` to the product directory with
`CASM_MONITOR_OBSERVATION_ROOT=/path/to/preview`. In `calibration.env` set the
same workspace root and set `CASM_MONITOR_STORE_ROOT=/path/to/calibration` for
the calibration worker. Keep the web, collector and SNAP worker settings
consistent. Use the preview template for the current workspace.

```bash
systemctl --user daemon-reload
systemctl --user enable --now casm-monitor-preview.service
systemctl --user status casm-monitor-preview.service
journalctl --user -u casm-monitor-preview.service
```

Check `/api/health` at the configured web address and confirm the expected
timestamps on Overview. Restart the affected user units after replacing
configuration or the release environment. See the [architecture](../../docs/architecture.md)
for the data paths and [resource settings](../../docs/resources-and-storage.md)
for playback memory and bandwidth.
