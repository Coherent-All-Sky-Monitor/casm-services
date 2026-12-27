# casm_monitor architecture

The monitor collects telescope telemetry and serves a FastAPI backend with a
React and TypeScript frontend. The observation workspace reads the production
monitor store and writes generated products and operator records to a configured
workspace directory.

## Processes

| Process | Responsibility |
| --- | --- |
| `casm-monitor-collect` | Polls array state, reads visibility files and search candidates, consumes Kafka telemetry and records results in the monitor store. Schedules SNAP acquisition when due. |
| `casm-monitor-web` | Serves the frontend, status and history APIs, and bounded scientific render requests. |
| `casm-monitor-jobs` | Claims SQLite jobs and runs them in subprocesses. Deployments use separate workers for figure rendering, SNAP acquisition and calibration. |
| Optional Beams service | Processes new raw beam dump parts and writes preview products for the Beams tab. |

The SNAP worker serializes diagnostic spectrum and timing acquisitions. The
SNAPs page reads saved results. **Ping now · get spectra** submits a read
through the worker queue with its cooldown. Calibration uses a separate workspace
store for jobs and exports. Calibration builds use `grid_mode: exact`.
Live calibration upload requires explicit
deployment configuration and authorization. Candidate review and optional
Beams controls have their own configured write paths.
[Systemd deployment](../deploy/systemd/README.md)

## Data sources and storage

- Collectors read native correlator visibility files, Kafka antenna statistics,
  search candidate files, telescope and process status, and deployed weights
  metadata. The configured board map and antenna layout supply input labels.
- The monitor store uses `monitor.sqlite` for scalars, events, job state and
  the shard manifest. Array data live below `shards/`. Readers use the manifest
  to find completed shards. Retention applies by stream.
- The workspace reads T2 candidate and injection records, T3 event folders and
  saved source evidence. It saves local science figures, investigation records
  and candidate annotations. Visibility playback combines saved shards and
  bounded reads of available native files. SNAP playback uses saved board reads.
- The figure worker renders supporting plots to disk. The web process uses
  bounded caches for repeat requests, including prepared playback responses.
  [Paths, caches and retention](resources-and-storage.md)

## Tabs and API reference

| Tab or page | What it shows | Reference |
| --- | --- | --- |
| Overview (`/observation`) | Recording state, deployed weights, array context and recent outcomes | [Observation API](api-observation.md) |
| Search (T1) (`/search`) | Search streams, per-gulp rates and candidate distributions | [Search API](api-search.md), [review API](api-review.md) |
| Injections (`/injections`) | Recovery, measured parameters and saved miss evidence | [Injection diagnostics](injection-diagnostics.md) |
| Visibilities (`/vis`) | Autos, cross-correlations, all pairs, waterfalls and playback | [Visibilities API](api-vis.md), [science API](api-science.md), [playback](visibility-playback.md) |
| SNAPs (`/snaps`) | Saved spectra, PPS and streaming checks, trends and playback | [SNAPs API](api-snaps.md), [spectra](snap-spectra.md), [history](snap-history.md) |
| Source history (`/sources`) | Saved pulsar detections and visibility-derived transit products | [Source history API](api-commissioning.md) |
| Candidates (`/cands`) | Event plots, candidate statistics and classifications | [Candidates API](api-cands.md), [annotations](candidate-annotations.md) |
| Calibration (`/cal`) | Solar solves, inspection, comparisons and weights exports | [Calibration workspace](calibration-workspace.md), [Calibration API](api-cal.md) |
| Beams (`/beams`, optional) | Raw-beam power previews and acquisition status | [Beams](beams.md) |

The app also serves supporting routes for Readiness, Events and Review. Use
`/api/health` to check web and store access, and `/api/status`, `/api/events`
and `/api/scalars` for collector state. The figure collector omits Imaging
from its schedule, and the worker skips queued Imaging targets. Use the
[stored imaging API](api-imaging.md) to read previously rendered files.

## Replies ready before a visit

A thread in the web process makes the replies that pages open with as soon as new
data arrives, one at a time, so no visitor waits for the computation and all
visitors share the result (`web/ready.py`):

| Reply | Looks for new data | Computed |
| --- | --- | --- |
| Visibilities opening spectra | every 15 s | once per integration |
| SNAP spectra, checks and board figure | every 15 s | once per acquisition |
| Search, rolling 24 h | | every 4 min |
| Overview search activity | | every 90 s |
| Calibration defaults and sky plan | every 15 min | once per deployed weights file and date |

Requests get the previous Search view until the next one is complete. The figures
stay in memory until a visitor asks for them, so an unwatched monitor writes no
files. The thread only reads the production store and contacts no hardware.
`CASM_MONITOR_READY_REPLIES=0` disables it; replies are then computed on request.

The transits of Source history are computed by the scheduled `render_figures` job
instead, in its own process: one takes about 14 s of work, and stored files survive a
restart ([details](api-commissioning.md)).

## Plots as WebP

Plots are saved and served as PNG. When a browser draws one in a page, the server
sends the same pixels as lossless WebP, about 40% of the bytes (`web/pictures.py`):
a candidate plot is 0.11 MB instead of 0.31 MB. Downloads, scripts and the review
queue get the PNG file. Encoded plots stay in a 48 MiB memory cache.

## First visit

A tunnel that was idle starts slowly, so the first 100 kB decide how soon a page
appears. `frontend/firstDownload.ts` and the lists beside the pages keep them few:

- Each page in `src/pages/routes.json` is its own file. Code that pages share is in
  `plots` (waterfalls and spectra) and `common`; React and the header are in `main`.
  2.5 s after the start the browser fetches the other pages and `BackgroundReads`.
- A script at the top of `index.html` asks for the opened page's files and for the
  replies in `src/pages/opening.json`, before the application runs. The first read of
  such an address takes that reply (`src/lib/openingReads.ts`). An address with a
  query (`?t0=...`) opens another view, so only its files are asked for early.
- Candidates downloads the two plots on screen first, then the rest of the grid.
- The build stores each script and style sheet as `.br` and `.gz` too, and the web
  process sends the copy the browser accepts.
- If a page's file is gone after a release, the page waits for the server and reloads
  once.

Once the open page is at rest, `src/lib/tabReads.ts` reads what three other tabs show
first: the Visibilities snapshot, and the lists of Candidates and Source history with the
two plots on screen. One read runs at a time, only while the browser tab is seen and in use,
and again every 5 minutes. Such a tab draws the held copy at once and then its own fresh read.
Replies with health verdicts are never read ahead.

When you add a page, add its address to `routes.json` and its loader to
`src/pages/parts.ts`. When a page changes its first reads, change `opening.json`:
a wrong address there costs an unused request. `tests/page-parts.test.mjs` checks these lists.

## Configuration

Use the [monitor YAML example](../config/monitor.example.yaml) for paths,
cadences, collector inputs and calibration settings, and the
[site TOML example](../../../site.example.toml) for site defaults.
`CASM_MONITOR_CONFIG` selects the YAML file. A key that no setting reads is
ignored and named in a warning in the service log at start. Set
`CASM_MONITOR_OBSERVATION_ROOT` to the workspace product directory. The
[frontend guide](../frontend/README.md) covers builds and browser behavior.

## Additional screenshots

[Capture manifest](screenshots/2026-09-25-latest/manifest.json)
[Cross-correlation dynamic spectra](screenshots/2026-09-25-latest/visibilities-crosses.png)

![SNAP spectra](screenshots/2026-09-25-latest/snaps.png)

![Candidates](screenshots/2026-09-25-latest/candidates.png)

![B0329 history](screenshots/2026-09-25-latest/sources-b0329.png)

![Sun transit history](screenshots/2026-09-25-latest/sources-sun.png)
