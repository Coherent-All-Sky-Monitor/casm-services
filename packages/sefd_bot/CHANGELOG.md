# Changelog

All notable changes to `sefd_bot` are recorded here, newest first. The
format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Tests: the fit gives back the SEFD of simulated transits, and an unusable `sefd_inputs` is refused.

### Fixed

- `sefd_inputs` with an unknown input, both polarizations or two inputs at one position stops
  with an error that names them. Before, the fit failed with "Singular matrix".
- The visibilities are read by the layout's `vis_index`, not by packet index.

## [1.0.0] - 2026-12-26

### Added

- `pyproject.toml`, so `sefd_daily` installs with its dependencies.

### Changed

- Takes in `casm_io` 1.1.0 from casm-software, pinned to its release tag.
- Released under GPL-3.0; the package now ships a LICENSE file.
- Document on-demand runs and log inspection under systemd.
- Document local report generation, backfills, and timer configuration.
- The `sefd-daily` service and timer ship as examples. The service runs `python -m sefd_daily`.
- Daily reports use configured pol1 inputs, data paths and Slack settings.

## [0.1.0] - 2026-12-22

### Changed

- Moved into the casm-services repository as `packages/sefd_bot`. The code is the
  same as in the standalone repository.
