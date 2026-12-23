"""Convert, certify and archive the solar keep windows; the janitor then frees the raw.

For each plan job, after its keep window ends (CB as the Sun leaves the beam, IB
after sunset): cut that beam's window out of the raw parts into one native
filterbank on the staging disk (casm_io.convert_beam_dump), certify it with a full readback
(STATE/receipts/JOB.json, which lets the armed janitor delete those raw parts),
copy it with its receipt to the archive server and check the SHA256 there
(STATE/transfers/JOB.json), and delete the local filterbank only once the remote
copy is verified and every raw part it came from is gone. This module never deletes
raw parts and never touches visibility data.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from casm_io.site import site_value

from casm_io.filterbank.beam_dump import convert_beam_dump

from . import solar_janitor as sj

_DEFAULT_HOST = object()  # An explicit None requests a local transfer.
BWLIMIT = '60M'                    # rsync KB/s cap on the shared 1 GbE control net
READY_AFTER_S = sj.PART_SECONDS + 120   # the part holding the window end is closed and settled


def job_family(job: dict) -> str:
    return 'beam_Incoherent' if job['beam'] == 'IB' else f"beam_{job['beam']//64*64}-{job['beam']//64*64+63}"


def output_name(job: dict) -> str:
    who = 'IB' if job['beam'] == 'IB' else f"beam{job['beam']:04d}"
    return f"sun_{job['local_date']}_{who}.fil"


def remote_dir(job: dict, root: str | None = None) -> str:
    sub = 'IB' if job['beam'] == 'IB' else f"CB/beam_{job['beam']:04d}"
    root = site_value("solar_archive_dir", override=root)
    return f"{root}/{job['local_date']}/{sub}"


def sample_window(job: dict, origin: float) -> tuple[int, int]:
    """[first, stop) native samples from the observation origin, as verify_receipt computes them."""
    first = max(0, math.ceil((job['_start'] - origin) / sj.DT))
    return first, max(first, math.ceil((job['_end'] - origin) / sj.DT))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(8 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: list[str], host: str | None) -> str:
    """Run locally, or on host over ssh (BatchMode). Raises on a nonzero exit."""
    full = cmd if host is None else ['ssh', '-o', 'BatchMode=yes', host, ' '.join(cmd)]
    return subprocess.run(full, check=True, capture_output=True, text=True).stdout


class Worker:
    def __init__(self, plan: dict, binding: dict, state: Path, *, roots=None,
                 out_root: Path | None = None, host=_DEFAULT_HOST, remote_root: str | None = None):
        self.plan, self.binding, self.state = plan, binding, state
        self.roots = roots or sj.source_roots()
        self.out_root = out_root or Path(plan['filterbank_root'])
        self.host = site_value("archive_host") if host is _DEFAULT_HOST else host
        self.remote_root = site_value("solar_archive_dir", override=remote_root)
        for sub in ('receipts', 'transfers', 'cleaned'):
            (state / sub).mkdir(mode=0o700, exist_ok=True)
        self.log_path = state / 'worker.jsonl'

    def log(self, event: str, **fields):
        row = {'utc': datetime.now(timezone.utc).isoformat(), 'event': event, **fields}
        with open(self.log_path, 'a') as f:
            f.write(json.dumps(row) + '\n')

    def _record(self, kind: str, job: dict) -> dict | None:
        p = self.state / kind / f"{job['id']}.json"
        return json.loads(sj.safe_read(p)) if p.exists() else None

    def step(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        counts = {}
        for job in self.plan['jobs']:
            try:
                what = self._advance(job, now)
            except Exception as exc:                    # one job must never stop the others
                what = 'error'
                self.log('job_error', job_id=job['id'], error=f'{type(exc).__name__}: {exc}')
            counts[what] = counts.get(what, 0) + 1
        return counts

    def _advance(self, job: dict, now: float) -> str:
        if self._record('cleaned', job):
            return 'done'
        receipt = self._record('receipts', job)
        if receipt is None:
            if now < job['_end'] + READY_AFTER_S:
                return 'waiting_window'
            return self.convert(job)
        transfer = self._record('transfers', job)
        if transfer is None:
            return self.transfer(job, receipt)
        return self.clean_local(job, receipt, transfer)

    def convert(self, job: dict) -> str:
        family, tag = job_family(job), self.binding['utc_start']
        origin = self.binding['origins'][family]
        first, stop = sample_window(job, origin)
        if stop <= first:
            return 'outside_observation'
        per_part = sj.NSAMP * sj.NDUMP
        parts = []
        for i in range(first // per_part, (stop - 1) // per_part + 1):
            path = self.roots['IB' if family == 'beam_Incoherent' else 'CB'] / f'{family}_{tag}.dat.{i}'
            if not path.exists():
                self.log('conversion_waiting', job_id=job['id'], missing=path.name)
                return 'waiting_parts'
            parts.append(sj.inspect_part(path, self.plan, tag, origin))
        day = self.out_root / job['local_date']
        day.mkdir(parents=True, exist_ok=True)
        out = day / output_name(job)
        if out.exists():                                # an uncertified earlier attempt
            out.unlink()
        offset = parts[0].index * per_part
        names = {0 if job['beam'] == 'IB' else job['beam']: out.stem}
        written = convert_beam_dump([str(p.path) for p in parts], str(day), names=names,
                                    beams=None if job['beam'] == 'IB' else [job['beam']],
                                    sample_range=(first - offset, stop - offset),
                                    source_name='Sun', src_raj=0.0, src_dej=0.0, verbose=False)
        if [Path(w) for w in written] != [out]:
            raise sj.Refusal(f'Unexpected conversion outputs {written}')
        receipt = {'schema': 1, 'plan_sha256': self.plan['_sha256'], 'utc_start': tag,
                   'job_id': job['id'], 'weights_product': self.plan['weights_product'],
                   'sources': [{**p.fingerprint, 'name': p.path.name, 'family': family,
                                'header_sha256': p.header_sha256} for p in parts],
                   'sample_intervals': [[max(first, p.index * per_part), min(stop, (p.index + 1) * per_part)]
                                        for p in parts],
                   'output': {'path': str(out), 'size': out.stat().st_size, 'sha256': sha256_file(out)}}
        sj.certify_receipt(self.plan, self.binding, self.state, receipt)
        self.log('converted_certified', job_id=job['id'], output=str(out), samples=stop - first,
                 bytes=receipt['output']['size'], parts=len(parts))
        return 'converted'

    def transfer(self, job: dict, receipt: dict) -> str:
        out = Path(receipt['output']['path'])
        rdir = remote_dir(job, self.remote_root)
        mdir = f"{self.remote_root}/{job['local_date']}/manifests"
        target = lambda d: d if self.host is None else f'{self.host}:{d}'
        for src, d in ((str(out), rdir), (str(self.state / 'receipts' / f"{job['id']}.json"), mdir)):
            subprocess.run(['rsync', '-a', '--mkpath', f'--bwlimit={BWLIMIT}', src, target(d) + '/'],
                           check=True, capture_output=True)
        remote = f'{rdir}/{out.name}'
        got = run(['sha256sum', remote], self.host).split()[0]
        if got != receipt['output']['sha256']:
            self.log('transfer_checksum_mismatch', job_id=job['id'], remote=remote, got=got)
            return 'transfer_retry'
        sj.atomic_json(self.state / 'transfers' / f"{job['id']}.json",
                       {'schema': 1, 'job_id': job['id'], 'host': self.host, 'remote_path': remote,
                        'sha256': got, 'verified_utc': datetime.now(timezone.utc).isoformat()})
        self.log('transferred_verified', job_id=job['id'], remote=remote)
        return 'transferred'

    def clean_local(self, job: dict, receipt: dict, transfer: dict) -> str:
        if transfer.get('sha256') != receipt['output']['sha256']:
            raise sj.Refusal('Transfer record does not match the certified output')
        family = job_family(job)
        root = self.roots['IB' if family == 'beam_Incoherent' else 'CB']
        if any((root / s['name']).exists() for s in receipt['sources']):
            return 'waiting_raw_release'                # the janitor still needs the local output
        out = Path(receipt['output']['path'])
        if out.exists():
            fd = os.open(out, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                s = os.fstat(fd)
                if s.st_size != receipt['output']['size']:
                    raise sj.Refusal('Local filterbank changed since certification')
            finally:
                os.close(fd)
            out.unlink()
        sj.atomic_json(self.state / 'cleaned' / f"{job['id']}.json",
                       {'schema': 1, 'job_id': job['id'], 'removed': str(out),
                        'remote_path': transfer['remote_path'], 'utc': datetime.now(timezone.utc).isoformat()})
        self.log('local_filterbank_deleted', job_id=job['id'], path=str(out))
        return 'cleaned'
