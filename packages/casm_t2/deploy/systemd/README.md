# T2 and T3 systemd user units

Prepare a [release build](../../../../README.md#deploy-a-release) and install a configured
[t2d.yaml](../../config/t2d.example.yaml) and
[site.toml](../../../../site.example.toml). Substitute absolute paths for
`<venv>` and `<config_dir>` in the chosen T2 templates. The example t2d.yaml
listens on 127.0.0.1 in shadow mode with dumps off; set `listen_host`,
`shadow` and `dumps_enabled` for live running. The T3 units also
need their executable, log, archive and mask paths configured. See
[T3 operations](../../../casm_t3/docs/operations.md#deployment).

Install the selected units in `~/.config/systemd/user/`, removing the
`.example` suffix from templates. Enable lingering for the service account
to let the user manager run after logout.

```bash
loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable --now t2d
systemctl --user status t2d
journalctl --user -u t2d -f
```

Install plotter units where dumps are written and run the collector where it
can read the configured artifact and event trees. Keep each listener and
plotter single-instance. For injections and voltage dumps, see the
[T2 runbook](../../docs/operations.md#runbooks).
