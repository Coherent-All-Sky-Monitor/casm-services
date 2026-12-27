# Daily SEFD reports

The report measures Cas A and Cyg A at their transits using the configured
visibility directory, layout CSV and list of polarization input indices.
For each source, it uses the two latest complete transits to
estimate each antenna's zenith system-equivalent flux density. The
[implementation](../sefd_daily.py) defines the source and acceptance models.

## Products

- `sefd_daily_<time>.png` shows the antenna results.
- `sefd_daily_<time>.json` stores the run time and source measurements.
- `history_summary.csv` and `history_antennas.csv` retain daily summaries
  and per-antenna measurements.

All products go into `sefd_dir`. Use `--no-history` to write the report
without updating the CSVs, `--no-slack` to skip posting and `--now` to
choose the UTC report time for a backfill.

## Configuration

Set `sefd_inputs` to the comma-separated packet indices of one polarization
and `layout_csv` to the table that labels those inputs. An input without an
antenna, a second polarization or two inputs at one position stop the run.
The visibilities are read by the table's `vis_index`. For Slack, the report
uses `sefd_channel` and the saved ID in `sefd_channel_file`, with
`slack_channel_file` as a fallback. Keep the token in `slack_token_file`.
[Site settings example](../../../site.example.toml)

See the [systemd guide](../systemd/README.md) for scheduled reports.
