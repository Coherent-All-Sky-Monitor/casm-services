"""Per-shot arrival matching. No inferred injection gulp or raw-T1 database.

Snapshot file offsets and the cluster primary key before submitting a pulse.
Read only new output until recovery or the configurable wall-clock deadline.
One small evidence object is saved on the existing injection row.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import time

from casm_t2 import hella_kernel, wire

READ_BYTES = 4 * 1024 * 1024
SHOT_BYTES = 64 * 1024 * 1024
CLUSTER_ROWS = 5000
CLUSTER_FIELDS = "id, snr, dm, tier, tags, n_beams, beam, width, samp, event_utc"
KERNEL_WIDTHS = tuple(hella_kernel.kernel_fwhm_ms(i) for i in range(11))


class AppendReader:
    """Bounded append-only reader. Every poll closes its file descriptor.

    Replacement, truncation, malformed long lines and exhausted budgets make
    absence inconclusive. Never silently skip unread bytes to catch up.
    """

    def __init__(self, path):
        self.path = Path(path) if path is not None else None
        self.error = None
        self.offset = self.start = self.bytes_read = 0
        self.pending = b""
        self.caught_up = False
        self.skip_first = False
        self.identity = None
        try:
            if self.path is None:
                raise FileNotFoundError("no observation known")
            with self.path.open('rb') as fh:
                st = os.fstat(fh.fileno())
                self.identity = (st.st_dev, st.st_ino)
                self.offset = self.start = st.st_size
                if self.offset:
                    fh.seek(-1, 2)
                    self.skip_first = fh.read(1) != b'\n'
        except OSError as exc:
            self.error = type(exc).__name__

    def poll(self):
        if self.error:
            return []
        try:
            with self.path.open('rb') as fh:
                st = os.fstat(fh.fileno())
                if (st.st_dev, st.st_ino) != self.identity or st.st_size < self.offset:
                    raise OSError('file replaced or truncated')
                amount = min(READ_BYTES, SHOT_BYTES - self.bytes_read)
                if st.st_size > self.offset and amount <= 0:
                    raise OSError('per-shot read budget exhausted')
                fh.seek(self.offset)
                data = fh.read(amount)
                self.offset += len(data)
                self.bytes_read += len(data)
                self.caught_up = self.offset >= st.st_size
            parts = (self.pending + data).split(b'\n')
            self.pending = parts.pop()
            if len(self.pending) > 4096:
                raise OSError('unterminated output line')
            if self.skip_first and parts:
                parts.pop(0)
                self.skip_first = False
            return parts
        except OSError as exc:
            self.error = str(exc)
            return []


@dataclass(frozen=True)
class MatchRule:
    beam: int
    dm: float
    dm_tol: float
    width_lo_ms: float
    width_hi_ms: float
    #: From this S/N on a detection may have any width.
    any_width_snr: float = math.inf

    @classmethod
    def from_config(cls, beam, dm, fwhm_ms, icfg, est_snr=None):
        mc = icfg.get('match', {})
        relative = float(mc.get('dm_fraction', 0.02))
        absolute = float(mc.get('dm_floor', 5.0))
        below = float(mc.get('width_below_factor', 8.0))
        above = float(mc.get('width_above_factor', 4.0))
        floor = float(mc.get('width_upper_floor_ms', 16.0))
        bright = float(mc.get('any_width_snr_factor', 1.5))
        values = (dm, fwhm_ms, relative, absolute, below, above, floor, bright)
        if not all(math.isfinite(v) and v > 0 for v in values):
            raise ValueError('injection match tolerances must be finite and positive')
        return cls(int(beam), dm, max(relative * dm, absolute),
                   max(hella_kernel.TSAMP_MS, fwhm_ms / below),
                   max(fwhm_ms * above, floor),
                   bright * est_snr if est_snr else math.inf)

    def matches(self, beam, dm, width, snr=0.0):
        """The width limits keep faint noise out. A detection far above the
        estimated S/N needs none: a narrow bright peak in the pulse can win in
        a kernel far below the injected width."""
        return (beam == self.beam and math.isfinite(dm)
                and abs(dm - self.dm) <= self.dm_tol
                and 0 <= width < len(KERNEL_WIDTHS)
                and (self.width_lo_ms <= KERNEL_WIDTHS[width] <= self.width_hi_ms
                     or snr >= self.any_width_snr))


class RecoveryWatch:
    """One injection's bounded arrival window; a positive match can end early."""

    def __init__(self, conn, rule, obs, path, log_path, stream, icfg, veto_widths,
                 *, clock=time.monotonic):
        self.clock = clock
        self.started = clock()
        self.wait_s = float(icfg.get('reconcile_wait_s', 180))
        self.poll_s = float(icfg.get('reconcile_poll_s', 5))
        self.health_s = float(icfg.get('reconcile_health_s', 45))
        if not all(math.isfinite(v) and v > 0
                   for v in (self.wait_s, self.poll_s, self.health_s)):
            raise ValueError('injection wait/poll/health times must be positive')
        self.rule, self.obs, self.stream = rule, obs, stream
        self.raw, self.log = AppendReader(path), AppendReader(log_path)
        self.start_cluster = conn.execute('SELECT coalesce(max(id),0) FROM clusters').fetchone()[0]
        self.last_cluster = self.start_cluster
        self.cluster_caught_up = True
        self.candidate = None
        self.n = 0
        self.best_snr = self.gulp = None
        self.widths = set()
        self.veto = set(veto_widths or ())
        self.last_activity = self.started
        self.saw_activity = False
        self.max_activity_gap = 0.0
        self.t1_seen_s = None
        self.newer_obs = None
        self.error = None

    @property
    def remaining(self):
        return max(0.0, self.started + self.wait_s - self.clock())

    @property
    def all_veto_width(self):
        return bool(self.widths) and self.widths <= self.veto

    def poll(self, conn):
        now = self.clock()
        active = False
        for line in self.raw.poll():
            # Candidate files have a header; only candidate-shaped rows parse.
            if len(line.split()) not in (7, 8):
                if line.strip() and not line.lstrip().startswith((b'#', b'snr')):
                    self.error = 'malformed T1 output'
                continue
            trial = wire.parse_line(line.decode('ascii', errors='replace'))
            if (trial is None or not math.isfinite(trial.snr)
                    or not math.isfinite(trial.dm) or trial.samp < 0
                    or not 0 <= trial.width < len(KERNEL_WIDTHS)
                    or not 0 <= trial.beam < 512):
                self.error = 'malformed T1 output'
                continue
            active = True
            if self.rule.matches(trial.beam, trial.dm, trial.width, trial.snr):
                self.n += 1
                self.widths.add(trial.width)
                if self.best_snr is None or trial.snr > self.best_snr:
                    self.best_snr, self.gulp = trial.snr, trial.samp // 8192
        # A stream can report zero trials. Its completed-search log is then
        # the liveness evidence. Error messages alone never count as progress.
        prefix = f'{self.stream} ['.encode()
        for line in self.log.poll():
            if line.startswith(prefix) and b'] [info] processed ' in line:
                active = True
        gap = now - self.last_activity
        self.max_activity_gap = max(self.max_activity_gap, gap)
        if active:
            self.last_activity = now
            self.saw_activity = True

        # Range over primary keys, not an unindexed created_utc scan. Include
        # all new rows in the cursor so rejected beams cannot be rescanned.
        rows = conn.execute(
            f'SELECT {CLUSTER_FIELDS}, obs_utc_start FROM clusters WHERE id > ?'
            ' ORDER BY id LIMIT ?', (self.last_cluster, CLUSTER_ROWS)).fetchall()
        self.cluster_caught_up = len(rows) < CLUSTER_ROWS
        for row in rows:
            self.last_cluster = row[0]
            # The observation comes from the newest stored cluster, so an
            # injection soon after a restart still names the one before.
            # UTC_START strings sort by time.
            if self.obs and row[10] and row[10] > self.obs:
                self.newer_obs = row[10]
            elif row[10] != self.obs:
                continue
            if self.rule.matches(row[6], row[2], row[7], row[1]):
                if self.candidate is None or row[1] > self.candidate[1]:
                    self.candidate = row[:10]
        if self.t1_seen_s is None and (self.n or self.candidate is not None):
            self.t1_seen_s = now - self.started

    def absence_note(self):
        """None only when this complete, live window supports a negative result."""
        if self.error:
            return self.error
        if self.newer_obs:
            return f'a new observation began ({self.newer_obs}), its T1 output was not read'
        if self.raw.error:
            return f'T1 file unavailable: {self.raw.error}'
        if not self.raw.caught_up or self.raw.pending or self.raw.skip_first:
            return 'T1 output incomplete or read budget behind output'
        if not self.cluster_caught_up:
            return 'T2 read budget behind output'
        if not self.saw_activity:
            return 'T1 output stalled or unavailable: no new completed search output'
        gap = max(self.max_activity_gap, self.clock() - self.last_activity)
        if gap > self.health_s:
            return f'T1 output stalled or unavailable for {gap:.0f} s'
        return None

    def evidence(self):
        return dict(version=1, method='new_arrivals', exact_gulp=False,
                    wait_s=self.wait_s, elapsed_s=self.clock()-self.started,
                    poll_s=self.poll_s, beam=self.rule.beam, dm=self.rule.dm,
                    dm_tolerance=self.rule.dm_tol,
                    width_ms=[self.rule.width_lo_ms, self.rule.width_hi_ms],
                    any_width_snr=(self.rule.any_width_snr
                                   if math.isfinite(self.rule.any_width_snr) else None),
                    obs_utc_start=self.obs, newer_obs=self.newer_obs, t1_seen_s=self.t1_seen_s,
                    t1_trials=self.n, best_t1_snr=self.best_snr,
                    best_t1_gulp=self.gulp, all_veto_width=self.all_veto_width,
                    raw_path=str(self.raw.path), raw_start=self.raw.start,
                    raw_stop=self.raw.offset, raw_bytes=self.raw.bytes_read,
                    raw_error=self.raw.error, log_error=self.log.error,
                    start_cluster=self.start_cluster, last_cluster=self.last_cluster,
                    max_activity_gap_s=self.max_activity_gap,
                    absence_note=self.absence_note())
