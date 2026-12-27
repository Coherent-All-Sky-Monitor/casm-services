# Changelog

All notable changes to `casm_t2` are recorded here, newest first. The
format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- The operations guide says that a `t2d` restart resets the dump counts, the spacing and the storm lockout.
- The deployment guide describes a release build.
- `weights_deploy.main` raises `PartialUpload` when an upload stops after it started, so a caller
  can tell it from an upload that was refused.
- When Slack refuses the plot of an injection with `invalid_blocks`, `t2-inject` tries again after
  2, 4 and 8 s before it posts the plot as its own message. Slack may still be processing the file.

### Fixed

- The `t2-inject` unit example turns off NumPy huge pages. The replay after each shot made the kernel compact
  memory on the machine that runs the live search. Copy the new line into an installed unit.
- `t2d` knows an injection up to 600 s before its ledger time, not 60 s. With a slow sample clock the
  data stamps fall behind UTC, and past 60 s `t2d` asked for a dump of each bright injection.
- The injection ledger counted some detected injections as missed. A detection of at least 1.5 times
  the estimated S/N now matches at any width (`injection.match.any_width_snr_factor`), and so does one in
  an observation that began just before the injection. With no match in that case the outcome is `unconfirmed`.

### Added

- `filters.record_rfi_extent` records in the new `rfi_extent` table whether a stored cluster lights
  DM trials that a real pulse cannot reach. It is off by default and no trigger reads it.
- A test starts the installed `t2d` with the example configuration, sends it whole, broken, empty
  and over-size batches over TCP and stops it with SIGTERM.

## [1.0.0] - 2026-12-26

### Added

- Upload events in `live_events.jsonl` carry the header `utc_start`. `Registry.switches()` lists
  events in switch-time order, and `record_live_event` stores extra fields.
- `t2-frb-noise-fil` and `t2-convert-fil-to-dada` render injections and convert filterbanks.
- `casm-deploy-weights` stages CB and IB files, writes live weights, saves restart defaults and records CB uploads in `weights_registry`.
- t2d's `max_batch_bytes` (default 16 MiB) caps what one hella connection may send. A larger
  batch is logged and dropped, and t2d keeps running.
- `injection.enabled` in `t2d.yaml` switches `t2-inject` on. The example YAML ships `false`.
- Known-source windows take `voltage` (default `true`). With `voltage: false` t2d keeps the
  match, its storage and the `dm_window` intensity route, and sends no voltage request.
  `voltage` and `intensity` both `false` is a configuration error.
- The example `t2d.yaml` ships intensity-only windows `sgr1935_bright`, `sgr1935`,
  `frb20180916b_bright` and `frb20180916b`. `frb20220912a`, `frb20201124a` and
  `frb20240114a` ship `enabled: false`.
- `weights_registry.SKY_SOURCES` includes B0329+54, so trigger cards mark it on the sky panel.
- The t2d startup log lists each window's voltage and intensity state.

### Changed

- Takes in `casm_io` 1.1.0, `bf_weights_generator` 2.0.0 and `casm_offline_frb_injector` 0.2.0 from
  casm-software, pinned to their release tags.
- `t2d_commit` is the casm-services commit named in `RELEASE.json` when the code runs from a release.
- `t2-inject` takes the Redis password from `REDIS_PW` in `medusa_cfg` when `redis_password_file` is not set.
- The README states which run mode stops which injection output.
- Docs describe behaviour without citing old source revisions.
- Require Python 3.11 or newer, as `casm_io` does.
- The example `t2d.yaml` listens on 127.0.0.1 in shadow mode with `dumps_enabled: false`.
  The deployed YAML sets `listen_host`, `shadow` and `dumps_enabled` for live running.
- The example `t2d.yaml` ships `injection.enabled: false`, `injection.replay.post: never` and
  `injection.slack.enabled: false`.
- Declare the GPL-3.0 license in the package metadata.
- Dump-daemon control ports come from the site values `intensity_control_base_port` and
  `voltage_control_base_port`, and t2d needs `ports` in its YAML. Neither has a built-in
  default. `beams.voltage_host` finds a stream's node without a port. `docs/deploy-weights.md`
  covers verifying a deployment and rolling it back.
- Remove em dashes from comments, docstrings and messages.
- The example `t2d.yaml` sets `occupancy.min_beams 56` and `filters.max_sky_extent_deg 36` (were 8 and 25). A bright point source lights up to 54 beams of the 36-antenna grid, so the old values vetoed real bursts.
- `casm-deploy-weights` defaults to `--scale 8064` and `--ib-scale 32`, the live pairing for beamformer scale factor 8 (was 32 and 32). The help gives the rule for other factors.
- Add `docs/deploy-weights.md`, the full `casm-deploy-weights` reference, and document the trigger workflow.
- Document shadow mode, injection and dump commands, and T2 configuration.
- `t2-inject` runs both modules with `sys.executable`. Calibration uses the same generator.
- Live statistics use `primary_host` and `redis_password_file`. The units in `deploy/systemd/` ship as examples.
- T2 reads correlator hosts, storage, logs and Slack file paths from site settings. The daemon YAML ships as an example.
- `pyproject.toml` declares `casm_io` and `casm-t3`, which the dump client
  and the injection plots import.
- The Crab window ships `voltage: false`: an intensity dump and card from S/N 10, no voltage dump.
- Docs: a window's `min_spacing_s` and `daily_max` budget its voltage dumps only. Intensity hits
  use the shared `trigger.intensity` budget.

### Fixed

- t2d can send a fast trigger in the first minute after the computer boots. Before, it waited until the machine had been up for 60 s.
- The gulp coalescing tests no longer hang when a task ends just as the test starts to wait for it.
- Registry lookups (`live_at`, `product_at`) place each CB load at the time the beamformer
  switched to it. A `t3-weights-watch` switch record (`applied`) sets that time; an upload
  without one counts from the later of its transfer time and header `UTC_START`. T3 cards gave
  tracked beams the next step's pointing for about 2.4 min after each tracking upload.
- `casm-deploy-weights --utc-start` refuses a value that is not `YYYY-MM-DD-HH:MM:SS`.

### Breaking changes

- `casm-deploy-weights` reads the correlator for streams 0-2 from `primary_host` and for streams 3-5
  from `secondary_host`, the names the rest of casm_t2 uses. Rename `corr_host_1` and
  `corr_host_2` in site.toml before upgrading.
- t2d listens on 127.0.0.1 when its YAML has no `listen_host` (was every interface). Set
  `listen_host` to the address hella sends to.
- t2d runs in shadow mode with dumps off when its YAML omits `shadow` or `dumps_enabled`
  (was: dumps on), and logs the assumption at start. A value other than `true` or `false`,
  such as the string `"false"`, stops t2d with a configuration error.
- `t2-inject`, `--once` included, refuses to start unless `t2d.yaml` sets
  `injection.enabled: true`. It now follows the top-level `shadow` (no Slack posts, no dump
  requests) and `dumps_enabled` (no replay dump requests), with the same safe values and
  configuration errors as t2d.

## [0.1.0] - 2026-12-22

### Changed

- Moved into the casm-services repository as `packages/casm_t2`. The code is the
  same as in the standalone repository.
