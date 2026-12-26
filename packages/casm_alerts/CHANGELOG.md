# Changelog

All notable changes to `casm_alerts` are recorded here, newest first. The
format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.0] - 2026-12-26

### Changed

- Takes in `casm_io` 1.1.0 from casm-software, pinned to its release tag.
- Require Python 3.11 or newer, as `casm_io` does.
- Released under GPL-3.0; the package now ships a LICENSE file.
- Document the alert rules and mock replay with examples.
- Document foreground alert listening, YAML and site settings, and offline notice replay.
- Alerts loads external YAML and reads the Slack token from the configured file.
- `pyproject.toml` declares `casm-t2`, which `casm_alerts.sky` imports.

### Fixed

- Tests skip when `casm_io` is not installed.

## [0.1.0] - 2026-12-22

### Changed

- Moved into the casm-services repository as `packages/casm_alerts`. The code is the
  same as in the standalone repository.
