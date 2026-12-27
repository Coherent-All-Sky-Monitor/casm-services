# Changelog

All notable changes to `casm_monitor` are recorded here, newest first. The
format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- All pairs shows every pair of the array in one zoomable map, live and in History: autocorrelations
  on the diagonal, waterfalls or spectra in all cells, a click for the full plot. Before, it showed
  one board at a time. Small cells show single channels and integrations, never averages; zooming in
  adds the rest. At 1.5 MB/s and 0.3 s round trip 84 inputs (3,486 pairs) draw in 1.5 s (0.5 MB).
  With a delay model it still shows one board.
- `GET /api/science/array/pair-map` and `pair-map/block` give the saved integrations of a window and
  samples of any pairs at chosen native channels.
- SNAPs History draws its first saved read at once instead of loading the whole period first, with
  every channel. At 1 MB/s and 0.3 s round trip a day of 120 inputs opens in 0.6 s instead of 41 s
  and is all here after 13 s; seeks, steps and Play use what is here and ask for the rest in turn.
  It goes on loading when the window is closed.
- `GET /api/snap-workspace/spectra-playback` takes `limits=false`, `spectra-playback-limits` gives
  the axes, and `spectra-playback-frames` takes `steps=true`: every channel in 0.05 dB steps, a
  quarter of the bytes. Replies without these stay as they were.
- Visibilities, Candidates and Source history open at once from another tab: their first data
  download ahead while the open page is at rest. At 1 MB/s and 0.3 s round trip the first click
  shows Visibilities after 0.5 s instead of 3.4 s, Candidates after 1.7 s instead of 4.5 s and
  Source history after 0.1 s instead of 3 s.
- `GET /api/sources/transits/{source}/{day}` gives one beam per polarization in `pols`. The figure
  fields that stood beside `source` and `date` are in its entries.
- Source history shows folds and visibility sources only. Ledger rows about single pulses are left out.
- Source history shows only the plots that answer a question. The Sun, Cyg A, Cas A and Tau A have one
  chart per polarization with a line per day, and under it the time-frequency picture of the
  chosen day, on the same time axis and with all 3072 channels instead of 128 averages. The large folds are of the array as it is now. Earlier dates and
  non-detections are lines of a table; the notes name the folder of the other saved figures.
  The search box is gone: every source has a button.
- Each transit of the Sun, Cyg A, Cas A and Tau A is computed once in the background, by the
  scheduled figures job, and stored: the first visitor no longer waits 16 to 32 s, also after a
  restart. Until then the page says that it is not ready yet. `GET /api/sources` gives `ready` for
  each transit; `GET /api/sources/transits/{source}/{day}` gives the address of each picture and of
  its values, and no `preview`.
- The transit curves are the median over the channels, before the mean, so narrow interference
  makes no jumps. `GET /api/sources` gives `array_since`, the first date of the array as it is now.
- One clear map of the antennas on Overview, Visibilities and History: one mark per antenna, north
  up, with the long gaps to C00 and S19 shortened and labelled. SNAP, ADCs, visibility inputs,
  signal level and position stand in a card beside it for the antenna pointed at. A click shows one
  antenna, a second click the pair with its baseline; a row name shows its SNAP.
- The card of an antenna gives its signal in dB against the median antenna input
  (`GET /api/science/array/levels`). A button colours the map by SNAP.
- Visibilities waterfalls draw first from every 4th integration, at every frequency channel, and
  the other integrations fill in. The picture a click would show next (cross-correlations, phase)
  downloads ahead of the click. At 1 MB/s and 0.3 s round trip |V| of the crosses draws 0.8 s after
  the click instead of 18 s.
- History draws from the same parts as the live page instead of loading the whole period first: it
  opens in 0.5 to 3 s on that link instead of 5 minutes, and steps, seeks, phase and other boards
  draw in 0.1 to 1 s. It asks `/api/science/array/history-strips`; the older playback endpoints stay
  for API clients.
- History goes on loading in a hidden browser tab, and after its window is closed or left for
  another page, until all of it is here or for 10 minutes. A hidden tab used to stop its downloads.
- The page asks for as many waterfall parts at once as the link carries (3 to 10), so a click does
  not wait behind parts queued in the SSH tunnel. Strip tables are version 4, without the colours.
- The Overview dynamic spectrum shows every native channel and is drawn in the browser from
  the same strips as Visibilities. The server no longer renders an image for each open page.
  Periods over 24 hours, or older than the native cache, still show the 8-channel average.
- A page opened at `localhost` or `127.0.0.1` downloads waterfall strips under both names, up
  to ten at a time instead of four, over the same SSH tunnel. Users change nothing.
- The page asks for several waterfall strips in one request (`/api/science/array/strip-group`)
  and keeps the strips it received in the browser. A later visit downloads only new ones.
- Spectra on the Visibilities and SNAPs pages come in steps of 0.01 dB (phase 0.1 deg), with
  every channel, and only for the quantity shown: 0.35 MB instead of 5.8 MB for 84 crosses.
  The API still sends full numbers by default.
- The web process computes the SNAP checks, the board figure, the rolling Search views and the
  opening spectra as new data arrives. Before, the first visitor waited 1 to 6 s for each.
  `CASM_MONITOR_READY_REPLIES=0` turns this off and replaces `CASM_MONITOR_SNAP_PREWARM=0`.
- Pages show plots as lossless WebP: the same pixels in about 40% of the bytes. Downloads and
  scripts still get the PNG file.
- A first visit downloads only the page it opens (about 0.1 MB of scripts and styles instead of
  0.34 MB) and asks for its first data at the same time. The other pages follow in the
  background, so changing tabs stays immediate.
- Visibilities downloads the waterfalls of the first board while the page shows spectra, and in
  Dynamic spectrum the boards further down once the ones on screen have arrived.
- Waterfalls redraw at most four times per second while strips arrive, and axis ticks reuse one
  time formatter. A board whose strips the browser kept is drawn in about three quarters of the time.
- The Calibration page no longer waits 11 s after a restart: its defaults are computed before a
  visit, and visitors who come together share one read of the weights file.
- `/api/calibration` and `/api/calibration/builds/{tag}` list jobs without their results, which
  the page never used: 3 kB instead of 515 kB. The results stay in `actions`.
- Waterfall strips are compressed by runs only: the same data in 7 to 9% fewer bytes (amplitude and
  phase), at half the server time.
- The deployment guide describes a release build with the frontend in it.

### Fixed

- Visibilities no longer asks closed local ports again and again. Leaving a view and opening it while
  the page looked for extra SSH tunnels could start an endless round of hundreds of requests a second
  in the browser.
- **Last week** in SNAPs History opens again: with ten boards a week holds more than the 4096 board
  reads allowed before. The limit is now 8192.
- Source history left out detections whose ledger text words the result another way or names a null
  after it. The first status word of a row now counts.
- Source history gives the real reason when no transit of a visibility source can be shown.
- Source history shows the Sun, Cyg A, Cas A and Tau A on the rebuilt array, in both polarizations.
  It waited for a layout of the new array after that layout existed, took at most 32 antennas and
  read one calibration file.
- Source history names a ledger row with a missing column. Before, it left the row out without a message.
- With `snap.provisional_map` set, stations, polarizations and positions come from the array
  layout (`snap.layout_csv`) when that is dated on or after the rebuild. The map named the
  inputs of a plank in ADC order, which put 72 of them on a neighbouring antenna. Fringe-stopping
  and baseline lengths work again for every input with a position.
- The rows C00 and S19 have their place in station order. Before, every station outside the
  N rows counted as row 0.
- History, All pairs: a whole 12-input board (78 pairs) is drawn. The server refused more than 66.
- A busy SSH tunnel no longer makes the page drop its second loopback name: the check waits 15 s
  for the reply instead of 1.5 s.
- The store size on the status strip is estimated from the newest shards of each stream. Before,
  the collector walked every file of the store, hit its 120 s limit and stored no size.

### Added

- Source history shows the Crab pulsar and B1133+16 beside B0329+54, with their folds from the ledger.
- Each Source history card gives the S/N, time, beam and number of antennas of its fold. A line above the
  cards says what the source is and how to read the figures.
- A key in `monitor.yaml` that no setting reads is named in a warning at start. Before, a typo
  or an old key name was ignored without a word.

### Removed

- The search collector no longer looks for a `search:` block in `monitor.yaml`; it never reached
  the collector. `paths`, `hosts`, `cadences.search` and `CASM_MONITOR_SEARCH_*` set it.

## [1.0.0] - 2026-12-26

### Added

- `npm test` runs the frontend tests in `frontend/tests/`.

### Changed

- Takes in `casm_io` 1.1.0, `casm_vis_analysis` 1.1.0, `casm_imaging` 1.1.0 and
  `bf_weights_generator` 2.0.0 from casm-software, pinned to their release tags.
- The Commissioning page links the calibration walkthrough in the casm-software repository.
- Docstrings and API notes no longer cite private notes or dated reviews.
- The hella collectors read the search configs from the `hella_config_dir` site value
  (or `CASM_HELLA_CONFIG_DIR`); an unset value is reported as `hella_cfg_unavailable`.
  Add `hella_config_dir` to site.toml before upgrading.
- The playback guide states the `--compare-off` check instead of one run's reply counts.
- Calibration docs drop notes about the retired API snapshot.
- Screenshots no longer show the telescope photo or a service port, and examples use neutral paths and names.
- The Readiness page and status sentences find disk rows by their `_pct_used` key, so any configured mount name shows.
- `web.allowed_hosts` (or `CASM_MONITOR_WEB_ALLOWED_HOSTS`, comma separated) lists the host
  names the web app answers besides `localhost`, `127.0.0.1` and `::1`.
- The web app listens on 127.0.0.1:8061 by default; port 8060 is retired.
- Declare the GPL-3.0 license in the package metadata.
- The Overview telescope photo is a site file: the monitor serves
  `<store_root>/site_assets/telescope.jpg` and `telescope-440.jpg` at
  `/api/site/telescope-photo`, and hides the photo box when they are absent.
- Config keys, collectors and stored metric names use role names: `hosts.secondary_ssh`,
  `hosts.snap_gateway_ssh`, `hosts.check_secondary`, `snap_gateway_min_interval_s`, the
  `hella_secondary` cadence, `services.snap_gateway_*`, `services.secondary_ok`,
  `search.secondary_*` and `CASM_MONITOR_SEARCH_SECONDARY_SSH`. Rename them in an existing
  config and store before upgrading. The t2d check reads its port from the t2d YAML, and
  the LMC port falls back to the site value `lmc_port`.
- Remove em dashes from comments, docstrings and messages. Missing values in the
  pages show `N/A`, or `?` in wiring and baseline labels, in place of a dash.
- Fold the former central monitoring guide into the current workspace, visibility, SNAP and calibration documentation.
- Document the visibility workflows, stored Imaging access and SNAP checks with examples.
- Document the current workspace, service layout, and API, and archive the historical plan and rollout notes.
- Beams and commissioning default to `sys.executable`. The Beams `python` setting still overrides it.
- Declare `jinja2`, `nbformat` and `python-multipart`. The units in `deploy/systemd/` ship as examples.
- Staging and upload jobs run `casm_t2.weights_deploy` with the monitor interpreter. Re-stage older builds before upload.
- Monitor paths and hosts come from service configuration and casm_io.site.
- SNAP views use the configured board inventory. Tests generate synthetic layouts.
- `pyproject.toml` declares the six sibling packages it imports:
  `bf_weights_generator`, `casm_imaging`, `casm_io`, `casm-t2`, `casm-t3` and
  `casm_vis_analysis`.

### Fixed

- Calibration defaults bind a beamformer switch row (`applied`) to its upload receipt, so the
  current calibration and scale stay known once `t3-weights-watch` records switches.
- A failed Kafka connection no longer leaves threads or sockets in the collector: each
  Kafka consumer runs in its own subprocess, which is stopped after any error.
- The service probe waits 30 s after a Kafka error, doubling up to 5 min, and reports
  `services.kafka_retry_in_s`. `services.kafka_advancing` is 0 while Kafka is down.
- `kafka-python` is pinned to 3.0.11.
- The HELLA runtime collector reports an unset `hella_config_dir` as an error payload.
- HELLA error payloads and events name an unset site value without the path of the site file.
- Two different mount paths no longer share a stored disk metric or a status row. Metric
  names percent-escape `%` and `_` (as `%25` and `%5F`) before `/` becomes `_`.
- Disk rows stay distinct when two mounts share a basename: those rows are keyed by the whole mount path.
- The web app no longer counts the host name `testserver` as loopback. Tests add it with a
  fixture.
- WebSockets from another origin are refused, so a page on another site cannot read the status stream. The vite dev proxy sends the monitor's own origin.
- The vite dev proxy gives only its own pages the monitor's origin. Another site's `Origin`
  passes through unchanged, so the monitor refuses its writes and WebSockets.
- Lock the build dependencies semver 6.3.2 and source-map-js 1.3.0, which fix two published advisories.
- A site value missing for one service check (redis, kafka, t2d or the secondary node) skips
  only that check: `services.<check>_unavailable` names the key, a `service_unavailable`
  event marks the change, and the other checks still run.
- The web app answers 403 to any request addressed to a host name it does not serve, and to
  any write whose `Origin` is not the address the request was sent to. A page on another
  site can no longer read or write through the SSH forward.
- Keep cached and uncompressed HTTP replies valid with the current Starlette gzip middleware.
- Keep strip table IDs stable when the default window is omitted.
- Support provisional visibility maps with unknown polarizations.
- Use stable test dates, route checks, and ephemeris comparisons across supported dependencies.
- Use local ephemerides and simulate the process list in calibration API tests.
- Remove the camera and GPS metadata from the telescope photo. The pixels are unchanged.
- Candidate annotations: the first label saved after start writes a local backup. On a
  machine up for under 5 minutes that backup was skipped.

### Removed

- Remove `frontend/check-time.cjs`, which no longer ran; `tests/time-zones.test.mjs` covers the same cases.
- `docs/reviews/`: internal review reports of the development milestones. They stay
  in the site records, outside the package.
- Git ignores the built frontend in `casm_monitor/web/static/`. Build it before packaging.
- `docs/screenshots/2026-09-24/measurements.json`, a host resource report. Capture
  reports stay outside the repository.

### Breaking changes

- A browser that reaches the web app by a host name other than `localhost`, `127.0.0.1` or
  `::1` gets 403 until that name is listed under `web.allowed_hosts`.
- Disk metrics of a mount whose path contains `_` or `%` are stored under a new name, so
  their history starts again after the upgrade. Mounts without these characters keep their
  names.

## [0.1.0] - 2026-12-22

### Changed

- Moved into the casm-services repository as `packages/casm_monitor`. The code is the
  same as in the standalone repository.
