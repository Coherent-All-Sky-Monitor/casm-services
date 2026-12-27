# Changelog

All notable changes to `casm_t3` are recorded here, newest first. The
format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- The operations guide covers `t3-weights-watch`, release builds on both nodes and the order of an upgrade.

### Fixed

- `t3-dump-plotter` keeps a complete event when it stops before its card is marked done. The
  next start ships the event again and deletes the rest of its dump. Before, it rendered the
  event again from the dump files that were left, so the archive lost samples.
- `t3-dump-plotter` reads only the dump files in the window its card asked for. Before, a card
  that was taken late also read, and then deleted, the dump of the next trigger.

## [1.0.0] - 2026-12-26

### Added

- `t3-weights-watch` records the data stamp at which bfcorr applied each CB upload, as an
  `applied` event linked to its upload by `upload_utc`. A defaults reload whose header
  `UTC_START` differs from the upload's is not counted as its switch.
- `t3-web --host` and `--port` choose the listening address (default 127.0.0.1) and port
  (default 8050).
- `t3-web --allowed-host NAME` serves a host name besides loopback; repeat it for more names.
- The candidate sky panel marks B0329+54 (teal triangle). Cards from a t2d without it in the
  source list take its position from `event_utc`.

### Changed

- Takes in `casm_io` 1.1.0 and `bf_weights_generator` 2.0.0 from casm-software, pinned to their
  release tags.
- `t3_commit` is the casm-services commit named in `RELEASE.json` when the code runs from a release.
- Docs and comments name the live search config by file name only.
- Require Python 3.11 or newer, as `casm_io` does.
- Declare the GPL-3.0 license in the package metadata.
- Remove em dashes from comments, docstrings and messages. Slack cards separate
  the candidate link from its S/N with a colon.
- Document each app, replay, and the beam-ellipse records kept by `t3-weights-watch` (`docs/weights-watch.md`).
- Document the plotter, event collection, replay, and janitor commands.
- Replay tests compare every sample with `casm_t2.frb_noise_fil` without requiring site data.
- Declare `fastapi`, `jinja2`, `python-multipart` and `uvicorn` for `t3-web`.
- The `t3-weights-watch` documentation identifies `casm-deploy-weights` as the writer that records live uploads.
- T3 reads archive, cleanup, weights and posting settings from the site configuration.
- `pyproject.toml` declares `bf_weights_generator`, which `t3-weights-watch`
  imports.

### Fixed

- `t3-weights-watch` fills beam widths for the product that the matched upload names.
- Raise the image-panel mask key by 1 pt so it clears the two-line title of the gulp row below it.
- `t3-solar-janitor start` passes the caller's site file and `CASM_*` overrides to the
  units it starts. Tests skip when `casm_io` is not installed.
- `t3-web` refuses a label (403) unless the request is addressed to a loopback name and any
  `Origin` header is the viewer's own address. A page on another site can no longer write
  labels through an SSH forward.
- `t3-web` no longer counts the host name `testserver` as loopback.
- Sky-panel positions for sources missing from a card use the IERS table on disk, so a node
  without internet still draws them. The UT1 error moves a marker by under 0.01 deg.

### Breaking changes

- `t3-web` listens on 127.0.0.1 (was every interface). Pass `--host` to listen elsewhere;
  label buttons still work only through a loopback address.
- `t3-web` writes labels and the FRB catalog only when started with `--allow-label-writes`.
  Without it the label buttons answer 403 and the T2 database is unchanged.
- `t3-web` answers 403 to any request addressed to a host name other than loopback or an
  `--allowed-host` name.

## [0.1.0] - 2026-12-22

### Changed

- Moved into the casm-services repository as `packages/casm_t3`. The code is the
  same as in the standalone repository.
