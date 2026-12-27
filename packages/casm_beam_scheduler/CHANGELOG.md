# Changelog

All notable changes to `casm_beam_scheduler` are recorded here, newest first. The
format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- `casm-track` restores the survey weights on exit after an upload that stopped part way. Before,
  the streams that had been written kept the tracking weights and the others the survey weights.

## [1.0.0] - 2026-12-26

### Fixed

- A `from_weights` fill copies the file's int8 weights into every slot without a
  user beam. Before, `casm-track` rebuilt them from the stored pointings and could
  round a value 1 LSB differently, so the exit restore did not match the deployed
  survey file and the weights watcher could not identify it.

### Added

- Support per-polarization calibration for tracking, stationary and fill beams.

### Changed

- Takes in `casm_io` 1.1.0 and `bf_weights_generator` 2.0.0 from casm-software, pinned to their
  release tags.
- The safety test stub takes the header `UTC_START` that `casm-deploy-weights` now records.
- The tracking-spec docs name `primary_host` and `secondary_host` for uploads.
- Require Python 3.11 or newer, as `casm_io` does.
- Released under GPL-3.0; the package now ships a LICENSE file.
- Remove em dashes from comments, docstrings and messages.
- The default `scale` is 8064, the live CB pairing for bfcorr beamformer scale
  factor 8 (was 32). The example specs use 8064.
- Document the tracking, fill, CLI and validation workflows with examples (`docs/validation.md`).
- Document schedule previews, the tracking specification, and filterbank capture.
- `casm-track` validates streams against `N_SUBBANDS` and uses `casm_t2.weights_deploy` for uploads and restart paths.
- Capture resolves the converter through site settings. Scheduler tests build a synthetic layout.
- `pyproject.toml` declares `bf_weights_generator` and `casm_io`. They were
  installed by hand before.

## [0.1.0] - 2026-12-22

### Changed

- Moved into the casm-services repository as `packages/casm_beam_scheduler`. The code is the
  same as in the standalone repository.
