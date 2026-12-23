# Recovery from stalled plot requests

The main monitor views recover from transient reads without a full page reload.
This applies to Overview, Search, Visibilities, SNAPs, Beams and other callers of
`useCachedResource` or `useResource`. The browser keeps the last complete plot
with its own dates and labels while it retries. Failed or expired health checks
still show unknown status. A saved plot is not evidence of current health.

## Request and retry limits

- Shared workspace GETs have a 30-second deadline. It includes response-body
  decoding. A timeout aborts the request and releases both pending-request caches.
  A late response cannot replace the result of a newer attempt.
- Mounted read hooks retry network errors, timeouts and HTTP 408, 429, 500, 502,
  503 or 504. Delays are 5, 10, 20, 40, then 60 seconds. A server `Retry-After`
  can extend the delay to 120 seconds. Each hook runs one attempt at a time.
  Reads without a polling interval also retry after transient failure.
- Hidden or offline browser tabs pause new attempts. Visibility and network
  recovery resume eligible reads. Unmounting a page stops its retry loop but
  does not cancel a shared request used by another consumer.
- Invalid selections and other non-transient errors do not trigger the retry
  loop. Normal periodic status polls retain their configured interval.
- Prepared plot images have a 60-second deadline. Failed loads or decodes
  retry the same candidate. The browser keeps up to 64 decoded images within
  256 MiB. It updates pixels, axes and labels together after decoding.
  Where the view shows **Updating**, the label waits 500 ms so fast refreshes
  keep the completed plot visible without a loading indicator.
- Workspace POSTs have a 120-second deadline. Operational commands are never
  replayed automatically. A command timeout reports an unknown result; check
  the job or current state before submitting it again.
- The serialized `/api/science/render` queue has a 120-second deadline including
  queue wait. Expired queued work is skipped. Overview may retry this read-only
  rendering operation. An aborted client does not prove that server work stopped.

Pair-matrix batches and lazy Beams/visibility numeric previews also have bounded
reads. Their existing retry or re-entry controls remain available. Source-transit
network reads allow 120 seconds and retain their explicit retry button. Saved
playback and legacy typed clients have separate request paths; these limits are
not a claim that every network operation in the application uses the same policy.
Visibility history requests have no fixed total deadline: after the headers they
abort only when no bytes arrive for 45 seconds (chunks) or 30 seconds (metadata,
preparation), and the wait for headers is bounded at 180 seconds; then they
retry within a bounded schedule. Chunks use five of the browser's six
connections per host, leaving one for metadata. Chunk URLs carry no server session, so buffered
chunks and their URLs survive a web-service restart; a 409 or 410 renews only the
sequence description. See [visibility playback](visibility-playback.md).

## Reproduction and checks

The old shared API had no deadline. Its pending GET entry stayed in memory until
the promise settled. Search could remain without a plot and keep Inspect disabled
after a stalled fetch. Image preparation had a deadline but no same-image retry.
The initial trigger of the operator's intermittent stall was not captured.

Run the focused unit checks from `frontend`:

```bash
node --test tests/request-recovery.test.mjs tests/read-loop.test.mjs tests/read-cache.test.mjs tests/prepared-images.test.mjs
npm run typecheck
```

The browser fixture script intercepts all APIs. It does not invoke production
control endpoints. Use `--recovery-only` for stalled fetch/body/image tests and
automatic recovery; omit it for plot retention, zoom and stale-health checks.
Use `--expect-stuck --recovery-only` only against the old build to reproduce the
failure. `--url` selects an isolated static build or the live frontend; `--output`
selects the evidence directory.
