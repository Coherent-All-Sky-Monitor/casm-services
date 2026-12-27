# Monitor resources and storage

The collector owns the production monitor store. The observation web process
loads that store read-only in workspace mode. Set
`CASM_MONITOR_OBSERVATION_ROOT` to a writable product directory. A separate
calibration worker uses its own store root and writes its logs and products
there. See [deployment](../deploy/systemd/README.md).

| Location | Contents |
| --- | --- |
| `<store_root>/monitor.sqlite` | Collector state, events, job records and the shard manifest |
| `<store_root>/shards/` | Visibility, Kafka and SNAP array shards |
| `<store_root>/figures/` | Figure worker output; `transits/` holds at most three transits per source, about 32 MB |
| `<workspace_root>/science/` | On-demand science figures, arrays and metadata |
| `<workspace_root>/snap_views/` | Rendered views of saved SNAP data |
| `<workspace_root>/t1_products/` | Search figure products |
| `<workspace_root>/calibration/` | Separate calibration store, job logs and generated products |
| `<workspace_root>/hella_gulps.sqlite` | Bounded search-log ledger |
| `<workspace_root>/investigations.sqlite` | Saved review records and evidence references |
| `<vis_dir>/` | Original correlator files |
| `<events_root>/` | T3 event artifacts served from the configured archive |

## Retention and refresh

The default TTLs for unpinned shards are three days for native visibilities,
60 days for channel-averaged visibilities, 14 days for full Kafka bandpass
frames and 90 days for subband frames. Saved full-band SNAP reads have no
default expiry. Shard TTLs apply to the monitor manifest, and source archives
have their own retention. The shard TTLs do not expire workspace renders in
`science/`, `snap_views/` or `t1_products/`. Those figures can accumulate
as users select new intervals. [Beams previews](beams.md#configuration-and-services)
have their own retention and size limits.

The browser polls live panels while they are visible. Selecting a fixed history
interval pins it until the reader returns to Live. See
[visibility playback](visibility-playback.md) and [SNAP playback](snap-history.md)
for request limits and caching.

## Memory and bandwidth

Visibility playback prepares frame data on demand. The
[preview unit](../deploy/systemd/casm-monitor-preview.service.example) sets
a combined 4 GiB retention budget with `CASM_MONITOR_PLAYBACK_CACHE_BYTES`
and two scale preparation workers with `CASM_MONITOR_PLAYBACK_WORKERS`.
At that budget, the cache holds up to 2 GiB of numeric chunks, 1 GiB of
source rows, 512 MiB of compressed replies and 128 MiB of manifest summaries.
Temporary arrays and live-view caches have separate limits.

The live visibility row cache reuses immutable rows across overlapping
windows, including Overview and Visibilities. It defaults to 384 MiB,
including entry overhead and in-flight reservations. Set
`CASM_MONITOR_VIS_ROW_CACHE_MIB=0` before web startup to disable it.
Oversized selections use available hits without repeatedly evicting earlier
rows. Native shard reads use one worker by default. The shared array work
pool defaults to the CPU count capped at 12.

The preview example sets `MemoryHigh=12G`, `MemoryMax=16G`,
`MALLOC_ARENA_MAX=2` and `NUMPY_MADVISE_HUGEPAGE=0`. The last setting
avoids huge-page allocation stalls in the web process. Background history
preparation is off. Startup preparation of saved **live** SNAP spectra uses
its own switch. The [figure worker](../deploy/systemd/casm-monitor-jobs.service.example)
uses two BLAS/OpenMP threads and handles `render_figures`. SNAP reads and
calibration use separate workers.

A web restart clears process-local caches. The first request for a selection
may read shards and render images. Browser session caches keep up to 192 MiB
of read responses and up to 64 decoded plot images within a separate 256 MiB
budget. Returning to a tab can show its last decoded plot while the next read
is in flight. A full reload clears those session caches. Fingerprinted
frontend assets use immutable HTTP caching. The application HTML revalidates.
[Browser recovery and retries](browser-recovery.md)

Visibility waterfall strips can use additional SSH forwards when a link
limits throughput per connection. Each forward must reach the same monitor
instance. [Waterfall transport](visibility-playback.md#page-waterfall-strips)

## Kafka connections

The service probe and the bandpass collector read Kafka through
`ManagedKafkaConsumer` (`casm_monitor/kafka_client.py`). Each consumer runs in
its own subprocess. When a connection, setup call or poll fails, the collector
stops that subprocess and starts a new one on the next try, so a failed Kafka
client cannot leave threads or sockets in the collector.

- Consumers do not join groups, commit offsets or create topics.
- Bootstrap times out after 5 s. Other calls time out 3 s after the configured
  request timeout. Replies above 128 MiB are refused.
- After an error the service probe waits 30 s, then doubles the wait up to
  300 s. It publishes `services.kafka_retry_in_s`, and sets
  `services.kafka_ok` and `services.kafka_advancing` to 0 while Kafka is down.
- The bandpass collector keeps its 2 to 60 s backoff.
- The worker needs `kafka-python` 3.0.11, the version the lock pins, and
  refuses any other.

A change to this code needs a restart of `casm-monitor-collect.service` only.

The failure tests use local endpoints that refuse connections or never answer:

```bash
python -m pytest -q tests/test_kafka_resources.py tests/test_collectors.py tests/test_kafka_bp.py
CASM_KAFKA_STRESS_ATTEMPTS=300 python -m pytest -q -s tests/test_kafka_resources.py
```

## Diagnostics

Use the browser and science checks listed in the corresponding page guides.
With the package environment active, run these from `packages/casm_monitor`.
Use a configured YAML and a private output directory. The cache check reads
the configured monitor store. The status and screenshot checks require an
existing local preview.

```bash
export CASM_MONITOR_CONFIG=/path/to/monitor.yaml
python scripts/measure_visibility_cache.py --config "$CASM_MONITOR_CONFIG" \
  --output /path/to/cache-check
python scripts/measure_status_reads.py --output /path/to/status-timings.json
python scripts/capture_monitor_docs.py --output /path/to/screenshots --screenshots-only
```

Omit `--screenshots-only` to include resource samples in the capture report,
`measurements.json`. It records host process, disk and file system details, so
it stays outside the repository.
