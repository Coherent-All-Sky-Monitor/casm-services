# Alert listener operations

Use the [alerts YAML example](../config/alerts.example.yaml) to set credentials,
proxy, GCN topics, database and posting thresholds. The listener records notices
and decisions in SQLite. Keep the database across restarts to retain Kafka read
positions and pending Slack posts.

## Alert decisions

At the event time, an alert must satisfy the configured rule and sky constraints.

| Notice | Rule in the example configuration |
| --- | --- |
| Known magnetar | Altitude of at least 20 degrees and a catalogue position match. The example caps positional error at 1.5 degrees and uses a radius of 0.2 degrees or twice the error, whichever is larger. For FRBs, DM must also be at most 1.5 times the Galactic maximum. |
| CHIME/FRB or DSA-110 | Altitude of at least 20 degrees and S/N above 30, or above 15 for a named repeater |
| Einstein Probe, SVOM or MAXI | Altitude of at least 20 degrees and the notice is for an uncatalogued source |
| LIGO, Virgo or KAGRA | Significant, below one false alarm per year, with `P(BNS) + P(NSBH)` at least 0.5 or more than 50% of sky-map probability above the altitude limit |

See [rules.py](../casm_alerts/rules.py) for the event-specific conditions.
The SQLite `notices` table records the outcome and reason for each notice.
It stores sky-map summaries. Mock, test and drill notices stay in the
database without posting. New information for a posted event goes in its
Slack thread and retractions can also appear in the channel. A magnetar
match mentions the channel and can copy the alert to the configured
candidate channel.

## Posting and replay

Keep `slack.enabled: false` to record decisions without sending messages.
To enable posting, configure the bot token file and channel ID files, then
give the bot access to those channels. The example limits first posts to
recent notices with `slack.max_age_h`. Keep the token file readable only by
the service account. The listener uses `gcn.credentials` for OAuth and
reuses the token until it expires. Kafka notices can use zstandard
compression.

Nearest beam comes from the weights registry at the external notice's UTC
event time. Convert telescope data timestamps to UTC before comparing the
notice with candidates.

`casm-alerts-replay` reads a local directory organized by topic, for example
`/path/to/notices/<topic>/<notice>.json`. Replay uses a memory database
and prints the messages it would send. Use a directory with notices grouped
by topic to inspect mock or test alerts through the same posting rules.

```bash
casm-alerts-replay --config /path/to/alerts.yaml --tests-as-real /path/to/notices
python -m pytest -q packages/casm_alerts/tests
```

See the [listener unit](../deploy/systemd/casm-alerts.service) and
[site settings example](../../../site.example.toml) for deployment.
