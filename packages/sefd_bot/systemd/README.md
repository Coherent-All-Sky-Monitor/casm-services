# SEFD systemd user units

Set the reporting site keys in [site.toml](../../../site.example.toml).
Replace `<venv>` with the absolute path to the release environment in
`sefd-daily.service.example`. Install the service and timer in
`~/.config/systemd/user/` without the `.example` suffix.

```bash
systemctl --user daemon-reload
systemctl --user enable --now sefd-daily.timer
systemctl --user status sefd-daily.timer
```

The timer runs daily at 15:00 UTC. The service runs the same module as the
[foreground example](../README.md#quick-start) and posts to the configured
Slack channel.

Run one report on demand and inspect the service log.

```bash
systemctl --user start sefd-daily.service
journalctl --user -u sefd-daily.service
```
