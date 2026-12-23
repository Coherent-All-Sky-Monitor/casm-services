# Solar raw-part archive and retention

Status, October 27 2026: implemented for review on branch `solar-janitor-fixes`;
no unit is running. Plan for the October 28-31 run (11 CB beams and the IB):
`/path/to/solar-campaign/2026-10-28/plan/plan.json`.

Two loops share one state directory per observation:

- `sweep` (the janitor) deletes raw parts outside every keep window and, with
  `--allow-converted`, parts whose keep windows are all converted and certified.
- `work` (`casm_t3/solar_worker.py`) converts each keep window once it has
  ended (a CB beam as the Sun leaves it, the IB after sunset) into one native
  filterbank under `<solar_filterbanks>/DATE/`, certifies it
  with a full readback (`STATE/receipts/JOB.json`), copies it and its receipt to
  `<archive_host>:<solar_archive_dir>/DATE/{CB/beam_NNNN,IB,manifests}` at
  60 MB/s, checks the SHA256 on the archive server (`STATE/transfers/JOB.json`), and
  deletes the local filterbank only when the remote copy matches and every raw
  part it came from is gone. It never deletes raw parts.

## Scope

`python -m casm_t3.apps.solar_janitor` is independent of `t3-janitor`,
`t3-mask-janitor`, observing, and the archive server visibility archive.
It only lists and opens continuous solar raw files in these fixed directories:

- `<beam_dir>`
- `<incoh_beam_dir>`

There is no recursive patrol or configurable source directory. Visibility,
candidate, voltage, mask and historical-observation data are not targets.
The process reads `/proc` descriptor metadata to protect CB/IB files open by
the observing Unix user. It does not read visibility payloads or directories.
Same-user processes that hide their descriptors from their owner are skipped and
logged (`skipped_hidden_processes`, and `hidden_processes` in each sweep). On
the primary node these are permanent: `systemd --user`, `sd-pam`, `gpg-agent`, `sshd` and the
capture daemons (`cap_net_raw`). A bound writer that hides its descriptors still
refuses; `casm_beam_dump` has no file capabilities, so its descriptors are
readable.
The optional conversion gate reads native files only in the dedicated
`<old_filterbanks>` tree.

## Deletion conditions

1. Load the immutable plan. Check its schema, explicit UTC validity interval,
   the primary node beam list, and one IB envelope plus CB windows for every local date.
   Each CB window must lie within that day's IB envelope.
2. After the operator restarts observing, bind to one exact filename observation
   tag. Verify one live writer per expected family, its PID/start time/arguments,
   and a complete native-resolution part. The operator must attest the weights
   product from registry and consumer logs. Raw headers do not carry that ID.
3. Require a separate `armed.json` matching this observation and plan hash,
   plus `sweep --apply`. Default sweeps are dry runs. `bind` does not arm.
4. Inspect only exact matching observation/family filenames. A newer observation,
   changed process, changed directory/mount, edited plan or expired certificate
   stops cleanup. Do not change weights while armed; disarm and review first.
5. Keep the three newest numbered parts in every family. This protects two closed
   parts plus the active part during normal rotation. Keep incomplete or oversized
   parts, open files, symlinks, hardlinks, foreign-owned files and malformed headers.
6. Require an unchanged inode/size/mtime/ctime across two sweeps at least 60 seconds
   apart. Require the part's end and mtime to be at least 60 seconds old.
7. Read timing from each part's `UTC_START` and `PICOSECONDS`. Header times advance
   per part; the filename observation tag does not. Check consistency with the
   bound origin. Never guess missing geometry or timing.
8. Without conversion authorization, delete only a complete part wholly outside
   every guarded keep window of every recorded beam in that physical block.
   Keep all required IB daytime raw after sunset. Sunset alone does not release it.
9. With separately approved converted-data cleanup, require a certified native
   filterbank receipt for **every** science job that uses the part. Check exact
   source identity, contiguous source/sample ranges, complete output length,
   native channels/time/frequency/bit depth, beam ID, and output inode signature.
   A shared CB block cannot be removed when only one of its consumers is done.
10. Log and fsync deletion intent. Recheck authorization, plan/binding, open file
    descriptors and source identity before descriptor-relative unlink. Fsync the
    directory and record the result. Missing proof retains the raw data.

The payload contract is float32 `[512 dumps, selected beams, 3072 channels,
512 samples]`, 1.048576 ms, descending channels from 484.375 MHz with spacing
-0.030517578125 MHz. `NBIT` in the copied header describes input, not the output.
The bound writer must have `-c 32 -d 1 -m 512 -n 512`.

## Operator sequence

Every Medusa restart starts a new observation: a new `UTC_START` tag in every
dump filename and header. Each observation needs its own state directory and
binding; the janitor refuses files of any other tag and stops when a newer one
appears. Activate the installed T3 environment and set the plan path.

```text
J="python -m casm_t3.apps.solar_janitor --plan /path/to/solar-campaign/2026-10-28/plan/plan.json"
```

1. Restart observing with the dump settings in the plan directory's
   `recording-settings.json` (human action).
2. Wait for one complete part (about 4.6 min). `$J --state S status` shows the
   live writers' observation. Use a new state directory per observation, off
   the raw disk, for example `/path/to/solar-campaign/2026-10-28/state-<OBS>`.
3. `$J --state S bind --utc-start <OBS> --verified-weights-product 69176b70d180be89`
4. `$J --state S sweep --once` (dry run): check `counts`, `hidden_processes`
   and `hours_to_full_if_halted`, and that one real CB part was accepted.
5. `$J --state S arm --confirm-observation <OBS> --confirm-plan-sha256 <HASH> --allow-converted`

   Default (`--keep-deleting-after-plan-ends`, on unless `--halt-at-plan-end` is
   given): when the plan's validity ends, the janitor
   and worker keep running instead of halting. All other rules stay: parts in a
   keep window still need a verified receipt, the newest three parts, unsettled
   parts and open files are kept, and a writer change or newer observation still
   stops cleanup. Parts recorded after the plan's end that overlap no keep window
   are deleted (reason `after_plan_end`), so raw cannot fill the raw disk while nobody
   renews the plan. New science windows need a new plan. With `--halt-at-plan-end`
   the janitor halts at the plan's end, as before 2026-11-01. Added after the 2026-11-01 07:00
   UTC expiry, when the dumps ran on and the raw disk filled (casm-wiki `solar-restart.md`).
6. `$J --state S start` launches two transient user units,
   `casm-solar-janitor-<OBS>` and `casm-solar-worker-<OBS>` (nice 10, lowest
   best-effort I/O). Logs: `journalctl --user -u 'casm-solar-*'`.
7. `$J --state S status` at any time: units, live observation, free space,
   receipts, transfers and cleaned jobs. It warns when Medusa has restarted.
8. End of run: restart observing with `BEAM_DUMP_ENABLED` and
   `INCOH_BEAM_DUMP_ENABLED` false, wait until `cleaned` equals the day's jobs,
   then `$J --state S stop`. `stop` refuses while dump writers run (cleanup would
   stop while raw still grows) unless `--force`. The units are transient: nothing
   restarts after `stop` or a reboot.

After an unplanned restart, repeat steps 2-6 with the new observation. The old
worker unit keeps converting the old observation's finished windows; the old
janitor has stopped, so that observation's remaining raw parts are deleted by
hand once their filterbanks are on the archive server. Metadata creation refuses to
overwrite an existing binding, receipt or arming record. Never stop Medusa as a
janitor recovery action.

## Conversion gate and remaining launch requirements

`certify --draft-receipt FILE` is a separate readback operation. It validates
the converter inventory, native SIGPROC header, sample coverage and full-file
SHA256, then creates `STATE/receipts/JOB_ID.json`. It fsyncs the output and its
directory before certification. It releases the pruning lock during the large
readback. The sweep only checks small metadata/header records and unchanged
certified output signatures; it never hashes a day's IB in the cleanup loop.
The state directory is trusted, operator-owned metadata, not a security boundary
against another process running as the same Unix user.

The draft receipt schema and rejection examples are exercised in
`tests/test_solar_janitor.py`. Receipt certification attests a converter's source
mapping, not an independent bit-for-bit reconstruction from raw. The producing
converter must be validated separately: `casm_io` `convert_beam_dump` with
`beams` and `sample_range` (tests in `casm_io/tests/test_beam_dump.py`; on real IB
parts the payload size is exact and `tstart` within 0.3 us). Both `arm` and
`sweep` require `--allow-converted` to enable converted-raw cleanup; `start`
refuses without it. The worker loop is tested end to end in
`tests/test_solar_worker.py` (convert, certify, janitor release, verified
transfer to a local stand-in for the archive server, local cleanup).

The janitor does not implement daily beam-response renewal or inhibit the raw
writer. It never overrides science protection or touches visibility data to meet
a quota.

Because it cannot stop the writers, every sweep reports `write_rate_bytes_per_s`
(each dumped CB beam and the IB at 3072 x 4 B per 1.048576 ms, 42.2 GB/h) and
`hours_to_full_if_halted`. The low-space alarm floor is the larger of
`warning_free_GB` and three hours of raw writing: 1.52 TB for the 11-beam plan at
506 GB/h. The `sweep` loop raises an alarm (a JSON line on stderr and an
`ALARM` row in `janitor.jsonl`, each kind at most hourly; nothing is posted to
Slack) when it halts, on low space, and in the last 6 h before the plan expires.
Stopping the writers is a human action:
restart the observation with `BEAM_DUMP_ENABLED` and `INCOH_BEAM_DUMP_ENABLED`
false.

Capacity: each raw CB part holds every requested beam of its 64-beam block, so a
part is kept for any of its beams' windows. For the October 27 plan this keeps
about 1.75 TB of raw per day (CB 1.3 TB, IB 0.47 TB), against about 133 GB/day of
visibilities and 3.56 TB free on the raw disk. The worker releases a window's raw as
soon as it is certified, so kept raw on the raw disk stays below one day's worth;
filterbanks wait on the archive disk (4.0 TB free) only until the archive server has them.
Daily volume to the archive server is about 1 TB (CB windows about 0.54 TB, the IB
about 0.47 TB), about 5 h at 60 MB/s; the IB copy runs after sunset, before the
09:00 UTC visibility archive pull. A dump-only inhibit is still not built: a
halted janitor leaves the writers running, and the alarm says so.

The IB of a day is one complete native file. An observation started after dawn cannot contain the missed morning samples.
Mark that day's coverage as partial; never synthesize missing samples.

## Review artifacts

- Core: `casm_t3/solar_janitor.py`.
- CLI: `casm_t3/apps/solar_janitor.py`.
- Preparation adapter: `deploy/solar/prepare_plan.py`.
- Tests: `tests/test_solar_janitor.py`, synthetic sparse files only.
- Audit: `STATE/janitor.jsonl`, durable intent/result records and summaries.
- Daily schedule: `proposal/YYYY-MM-DD/manifests/beam_schedule.csv` and `.json`,
  with local timezone/offset, UTC dates, nominal handoffs and padded keep windows.

No production source was deleted by these tests. Fixtures cover the supported
native format and failure guards, not production throughput or on-sky accuracy.
