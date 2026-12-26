# Changelog

All notable changes to `solar_bot` are recorded here, newest first. The
format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.0] - 2026-12-26

### Added

- `solar-bot run --post` and `start --post` post to the channel ID in the site value
  `solar_post_channel` (or `CASM_SOLAR_POST_CHANNEL`).

### Changed

- Takes in `casm_io` 1.1.0, `casm_vis_analysis` 1.1.0 and `bf_weights_generator` 2.0.0 from casm-
  software, pinned to their release tags.
- Released under GPL-3.0; the package now ships a LICENSE file.
- Document background control and offline beam replay.
- Document foreground solar monitoring, offline replay, and site settings.
- Live runs and validation scripts use configured data paths, proxy and token file.
- `pyproject.toml` declares `casm-t2` and `casm-t3`, which `solar_bot.sky`
  and the CLI import.

### Fixed

- `solar-bot start` hands the Slack channel to the unit in its environment and passes no
  proxy value; neither appears in a command line. The worker reads `http_proxy` from the
  site settings and uses it only when set, so a run that does not post needs no proxy.
- `solar-bot start` passes the caller's site file and `CASM_*` overrides to the unit it
  starts. Slack captions follow the candidate name with a colon, as documented.

### Removed

- Removed the site validation run in `validation/2026-11-20/`.

## [0.1.0] - 2026-12-22

### Changed

- Moved into the casm-services repository as `packages/solar_bot`. The code is the
  same as in the standalone repository.
