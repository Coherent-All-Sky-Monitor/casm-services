"""Observation-bound solar raw-part cleanup. Never patrols visibility data.

Dry-run is the default. The only source directories allowed by the CLI are
the two continuous beam-dump directories on the primary correlator. This module neither starts
nor stops observing, converts data, archives files, nor changes disk quotas.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from casm_io.site import site_path

from casm_io.filterbank.beam_dump import parse_dump_header
from casm_io.filterbank.header import read_sigproc_header


def source_roots() -> dict[str, Path]:
    return {"CB": site_path("beam_dir"), "IB": site_path("incoh_beam_dir")}


NAME = re.compile(r'^(beam_(?:[0-9]+-[0-9]+|Incoherent))_'
                  r'([0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{2}:[0-9]{2}:[0-9]{2})\.dat\.([0-9]+)$')
HEADER_BYTES = 4096
NCHAN = 3072
DT = .001048576
NSAMP = 512
NDUMP = 512
PART_SECONDS = NSAMP * NDUMP * DT
ALARM_HOURS = 3          # low-space alarm: free space below this many hours of raw writing


class Refusal(RuntimeError):
    """A safety condition failed; do not delete anything further."""


def utc(value: str) -> float:
    """Parse an explicit UTC ISO timestamp or the backend's UTC tag."""
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}-\d{2}:\d{2}:\d{2}', value):
        return datetime.strptime(value, '%Y-%m-%d-%H:%M:%S').replace(tzinfo=timezone.utc).timestamp()
    d = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if d.tzinfo is None or d.utcoffset().total_seconds() != 0:
        raise Refusal('Timestamp must explicitly be UTC')
    return d.timestamp()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def signature(s: os.stat_result) -> dict:
    return {k: getattr(s, 'st_'+k) for k in ('dev', 'ino', 'size', 'mtime_ns', 'ctime_ns')}


def regular(s: os.stat_result) -> None:
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1:
        raise Refusal('Require a single-link regular file owned by the service user')


def safe_read(path: Path, limit: int = 8_000_000) -> bytes:
    """Read a small config/receipt without following symlinks."""
    if not path.is_absolute() or path.resolve() != path:
        raise Refusal(f'Noncanonical or symlink path: {path}')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        s = os.fstat(fd); regular(s)
        if s.st_size > limit:
            raise Refusal(f'Oversized metadata: {path}')
        with os.fdopen(fd, 'rb', closefd=False) as f:
            data = f.read(limit+1)
        if signature(os.fstat(fd)) != signature(s):
            raise Refusal('Metadata changed during read')
        return data
    finally:
        os.close(fd)


def load_plan(path: Path) -> dict:
    raw = safe_read(path)
    p = json.loads(raw)
    if p.get('schema') != 1 or p.get('kind') != 'solar_raw_janitor':
        raise Refusal('Unsupported plan schema/kind')
    if Path(p['filterbank_root']) != site_path('solar_filterbanks'):
        raise Refusal('Filterbanks must use the dedicated solar_filterbanks tree')
    beams = p['dump_beams']
    if not beams or beams != sorted(set(beams)) or any(type(b) is not int or not 0 <= b < 256 for b in beams):
        raise Refusal('Expected sorted unique local CB indices')
    if not isinstance(p['weights_product'], str) or not p['weights_product']:
        raise Refusal('Missing weights product')
    start, end = utc(p['valid_from_utc']), utc(p['valid_until_utc'])
    lo, hi = map(utc, p['bind_utc_start_range'])
    if not start <= lo < hi <= end:
        raise Refusal('Invalid plan/binding interval')
    if p.get('settle_seconds', 60) < 60 or p.get('protect_newest', 3) < 3:
        raise Refusal('At least 60s stability and three newest parts are required')
    if p.get('hard_free_GB', 300) < 300 or p.get('warning_free_GB', 750) < 600:
        raise Refusal('Disk warning/floor cannot be weakened')
    jobs = p['jobs']; ids = set()
    if not jobs or not any(j['beam'] == 'IB' for j in jobs):
        raise Refusal('Missing science windows or IB protection')
    for j in jobs:
        if not re.fullmatch(r'[A-Za-z0-9_-]+', j['id']) or j['id'] in ids:
            raise Refusal('Unsafe or duplicate job identifier')
        ids.add(j['id'])
        if j['beam'] != 'IB' and j['beam'] not in beams:
            raise Refusal('Window refers to an unrecorded beam')
        j['_start'], j['_end'] = utc(j['keep_start_utc']), utc(j['keep_end_utc'])
        if not start <= j['_start'] < j['_end'] <= end:
            raise Refusal('Science window outside certified interval')
    zone=ZoneInfo('America/Los_Angeles')
    first_day=datetime.fromtimestamp(start,zone)
    final_day=datetime.fromtimestamp(end,zone)
    if (first_day.time()!=datetime.min.time() or final_day.time()!=datetime.min.time() or
        not 1 <= (final_day.date()-first_day.date()).days <= 31):
        raise Refusal('Certificate must cover complete local dates, at most 31')
    day=first_day
    while day<final_day:
        ds=day.date().isoformat()
        today=[j for j in jobs if j.get('local_date')==ds]
        ib=[j for j in today if j['beam']=='IB']
        cb=[j for j in today if j['beam']!='IB']
        if len(ib)!=1 or not cb:
            raise Refusal(f'Missing daily IB/CB protection: {ds}')
        for j in today:
            if (datetime.fromtimestamp(j['_start'],zone).date().isoformat()!=ds or
                datetime.fromtimestamp(j['_end'],zone).date().isoformat()!=ds or
                not ib[0]['_start']<=j['_start']<j['_end']<=ib[0]['_end']):
                raise Refusal('Daily windows inconsistent with the IB envelope')
        day+=timedelta(days=1)
    if any(not first_day.date().isoformat()<=j.get('local_date','')<final_day.date().isoformat() for j in jobs):
        raise Refusal('Job has an invalid local date')
    p['_sha256'] = digest(raw); p['_path'] = str(path)
    p['_start'], p['_end'] = start, end
    return p


def families(plan: dict) -> dict[str, list[int | str]]:
    out = {}
    for b in plan['dump_beams']:
        first = b//64*64
        out.setdefault(f'beam_{first}-{first+63}', []).append(b)
    out['beam_Incoherent'] = ['IB']
    return out


def family_root(family: str) -> Path:
    return site_path('incoh_beam_dir' if family == 'beam_Incoherent' else 'beam_dir')


@dataclass(frozen=True)
class Part:
    path: Path
    family: str
    index: int
    start: float
    end: float
    fingerprint: dict
    header_sha256: str


def inspect_part(path: Path, plan: dict, tag: str, origin: float | None = None) -> Part:
    """Validate native float32 geometry and per-file header times.

    NBIT describes the writer INPUT (8/16), not its float32 output. The live
    writer argv is independently bound to -c 32, -d 1, -m 512, -n 512.
    Header UTC_START advances per part; filename UTC_START stays fixed.
    """
    m = NAME.fullmatch(path.name)
    if not m or m[2] != tag or m[1] not in families(plan):
        raise Refusal('File is outside the bound observation/families')
    if path.parent.resolve() != path.parent or path.resolve() != path:
        raise Refusal('Source path contains a symlink')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        s = os.fstat(fd); regular(s)
        raw = os.read(fd, HEADER_BYTES)
        if len(raw) != HEADER_BYTES:
            raise Refusal('Incomplete header')
        h = parse_dump_header(raw.split(b'\0', 1)[0])
        k = 'INCOH_BEAM_DUMP' if m[1] == 'beam_Incoherent' else 'BEAM_DUMP'
        expected = {k+'_DOWNSAMP': 1, k+'_SAMPS_PER_DUMP': NSAMP,
                    k+'_DUMPS_PER_FILE': NDUMP, 'NCHAN': NCHAN, 'HDR_SIZE': HEADER_BYTES}
        if any(int(h.get(key, '-999')) != value for key, value in expected.items()):
            raise Refusal('Header geometry does not match the native-resolution plan')
        if not math.isclose(float(h['TSAMP'])*1e-6, DT, rel_tol=0, abs_tol=1e-12):
            raise Refusal('Wrong sample interval')
        if float(h['FREQ_START']) != 484.375 or float(h['CHANBW']) != -.030517578125:
            raise Refusal('Unexpected native frequency grid')
        if int(h['NBIT']) not in (8, 16) or int(h.get('NDIM', '1')) != 1:
            raise Refusal('Unexpected writer input format')
        if k == 'BEAM_DUMP':
            actual = [int(b) for b in h['BEAM_DUMP_LIST'].split(',')]
            if actual != plan['dump_beams']:
                raise Refusal('Header beam list differs from the approved plan')
            if f"beam_{int(h['FIRST_BEAM'])}-{int(h['LAST_BEAM'])}" != m[1]:
                raise Refusal('Header block disagrees with filename')
        nbeam = len(families(plan)[m[1]])
        if s.st_size != HEADER_BYTES + NDUMP*NSAMP*NCHAN*nbeam*4:
            raise Refusal('Part is incomplete or has the wrong payload size')
        ps = int(h['PICOSECONDS'])
        if not 0 <= ps < 10**12:
            raise Refusal('Invalid fractional timestamp')
        start = utc(h['UTC_START']) + ps*1e-12
        base = start - int(m[3])*PART_SECONDS
        if not utc(tag)-.0001 <= base < utc(tag)+1.0001:
            raise Refusal('Header timing disagrees with filename observation/part')
        if origin is not None and abs(base-origin) > .0001:
            raise Refusal('Header origin changed within a family')
        if signature(os.fstat(fd)) != signature(s):
            raise Refusal('Part changed during inspection')
        return Part(path, m[1], int(m[3]), start, start+PART_SECONDS, signature(s), digest(raw))
    finally:
        os.close(fd)


def process_identity(pid: int) -> dict:
    proc = Path('/proc')/str(pid)
    if proc.stat().st_uid != os.getuid():
        raise Refusal('Writer is not owned by the janitor user')
    raw = (proc/'stat').read_text()
    start_ticks = raw[raw.rfind(')')+2:].split()[19]
    argv = (proc/'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
    return {'pid': pid, 'start_ticks': start_ticks, 'argv': [x.decode() for x in argv]}


def writer_matches(identity: dict, family: str, tag: str, plan: dict) -> bool:
    argv = identity['argv']
    if not argv or Path(argv[0]).name != 'casm_beam_dump':
        return False
    def option(key):
        try: return argv[argv.index(key)+1]
        except (ValueError, IndexError): return None
    expected = {'-p': str(family_root(family)/f'{family}_{tag}.dat'),
                '-c':'32','-d':'1','-m':str(NSAMP),'-n':str(NDUMP),'-f':str(NCHAN)}
    if not all(option(k) == v for k,v in expected.items()):
        return False
    if family != 'beam_Incoherent':
        first = int(family.split('_')[1].split('-')[0])
        if option('-l') != ','.join(str(b-first) for b in families(plan)[family]):
            return False
    return True


def own_processes() -> list[int]:
    pids=[]
    for p in Path('/proc').iterdir():
        if not p.name.isdigit(): continue
        try:
            if p.stat().st_uid == os.getuid(): pids.append(int(p.name))
        except FileNotFoundError: pass
    return pids


def fd_targets(pid: int) -> list[tuple[str, Path]]:
    """(link target, /proc fd path) for each open descriptor of pid.

    PermissionError means the process hides its descriptors from its owner
    (non-dumpable: systemd --user, sshd, gpg-agent, capability-holding daemons).
    """
    out=[]
    for f in (Path('/proc')/str(pid)/'fd').iterdir():
        try: out.append((os.readlink(f),f))
        except FileNotFoundError: continue
    return out


def open_source_inodes(roots: list[Path], strict_pids=()) -> tuple[set[tuple[int,int]], list[int]]:
    """Protect source files open by any process of the writer's Unix user.

    This reads /proc descriptor metadata, not directory contents or payloads
    of other data trees. Same-user processes that hide their descriptors are
    skipped and returned: on the primary correlator these are permanent (systemd --user, sd-pam,
    sshd, gpg-agent, the capture daemons) and never read dump parts. A hidden
    bound writer (strict_pids) still fails closed.
    """
    found,hidden=set(),[]
    for pid in own_processes():
        try:
            fds=fd_targets(pid)
        except FileNotFoundError: continue
        except PermissionError as exc:
            if pid in strict_pids: raise Refusal(f'Cannot inspect bound writer {pid} descriptors') from exc
            hidden.append(pid); continue
        for target,f in fds:
            if not any(target.startswith(str(root)+'/') for root in roots): continue
            try:
                s=f.stat(); found.add((s.st_dev,s.st_ino))
            except FileNotFoundError: continue
            except PermissionError as exc: raise Refusal('Cannot stat an open source descriptor') from exc
    return found,sorted(hidden)


def write_rate(plan: dict) -> float:
    """Raw bytes/s the bound writers produce: every dumped CB beam and the IB, float32."""
    return (len(plan['dump_beams'])+1)*NCHAN*4/DT


def atomic_json(path: Path, value: dict) -> None:
    """Create a new immutable metadata file; refuse replacement."""
    data=(json.dumps(value,indent=2,allow_nan=False)+'\n').encode()
    temp=path.with_name(path.name+f'.{os.getpid()}.partial')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        with os.fdopen(fd,'wb',closefd=False) as f: f.write(data);f.flush();os.fsync(fd)
        os.link(temp,path,follow_symlinks=False)  # no overwrite on retries
        temp.unlink()
        dfd=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(dfd)
        finally:os.close(dfd)
    finally:
        os.close(fd)
        if temp.exists(): temp.unlink()


def bind(plan: dict, tag: str, weights_product: str, now: float) -> dict:
    """Bind to actual running writers and complete headers after restart.

    weights_product is an operator attestation from the upload registry and
    consumer logs; raw headers do not identify the loaded weights.
    """
    if weights_product != plan['weights_product']:
        raise Refusal('Weights attestation differs from the plan')
    lo,hi=map(utc,plan['bind_utc_start_range'])
    if not lo<=utc(tag)<hi or utc(tag)>now or not plan['_start']<=now<plan['_end']:
        raise Refusal('Observation/time outside approved binding interval')
    identities=[]
    for pid in own_processes():
        try: identities.append(process_identity(pid))
        except FileNotFoundError: continue
    writers={};origins={}
    for family in families(plan):
        matches=[i for i in identities if writer_matches(i,family,tag,plan)]
        if len(matches)!=1: raise Refusal(f'Need exactly one matching live writer for {family}')
        root=family_root(family)
        if root.resolve()!=root or not root.is_dir(): raise Refusal('Invalid source directory')
        samples=[]
        for path in root.iterdir():
            m=NAME.fullmatch(path.name)
            if m and m[1]==family and m[2]==tag:
                try:samples.append(inspect_part(path,plan,tag))
                except Refusal:continue
        if not samples: raise Refusal(f'Wait for a complete header-verified part in {family}')
        part=min(samples,key=lambda x:x.index)
        writers[family]=matches[0];origins[family]=part.start-part.index*PART_SECONDS
    return {'schema':1,'plan_sha256':plan['_sha256'],'utc_start':tag,
            'weights_product':weights_product,'weights_evidence':'operator attestation; not raw-header/GPU readback',
            'writers':writers,'origins':origins,'bound_at_unix':now,
            'source_directories':{k:{'dev':r.stat().st_dev,'ino':r.stat().st_ino} for k,r in source_roots().items()}}


def validate_binding(plan: dict, binding: dict, now: float, check_processes: bool = True,
                     after_end: bool = False) -> None:
    """after_end: the arming allows cleanup to continue past the plan's end (keep-deleting rule)."""
    if (binding.get('schema')!=1 or binding.get('plan_sha256')!=plan['_sha256'] or
        binding.get('weights_product')!=plan['weights_product']):
        raise Refusal('Binding does not match plan/weights')
    lo,hi=map(utc,plan['bind_utc_start_range'])
    if not lo<=utc(binding['utc_start'])<hi or utc(binding['utc_start'])>now:
        raise Refusal('Binding observation outside approved interval')
    if now<plan['_start'] or (now>=plan['_end'] and not after_end):
        raise Refusal('Response certificate not active; stop cleanup and request solar-write inhibition')
    if set(binding['writers'])!=set(families(plan)) or set(binding['origins'])!=set(families(plan)):
        raise Refusal('Missing bound writer families')
    if check_processes:
        for family,identity in binding['writers'].items():
            if process_identity(identity['pid'])!=identity or not writer_matches(identity,family,binding['utc_start'],plan):
                raise Refusal('Writer stopped/restarted/changed; explicit rebind required')
    if digest(safe_read(Path(plan['_path'])))!=plan['_sha256']:
        raise Refusal('Plan changed on disk; explicit review and rebind required')


def required_jobs(part: Part, plan: dict) -> list[dict]:
    beams=families(plan)[part.family]
    return [j for j in plan['jobs'] if j['beam'] in beams and j['_start']<part.end and j['_end']>part.start]


def verify_receipt(receipt: dict, job: dict, part: Part, plan: dict, binding: dict,
                   output_root: Path, cache: dict, *, full_readback=False) -> bool:
    """Validate a native local filterbank and source inventory before release.

    No remote receipt alone authorizes raw deletion. The complete local output
    must still exist. Full hashing belongs to a separate certification step,
    never the pruning loop. The loop checks the certified inode signature and
    header, so a changed output or an unverified receipt cannot release raw.
    """
    if (receipt.get('schema')!=1 or receipt.get('plan_sha256')!=plan['_sha256'] or
        receipt.get('utc_start')!=binding['utc_start'] or receipt.get('job_id')!=job['id'] or
        receipt.get('weights_product')!=plan['weights_product']):
        return False
    sources=receipt.get('sources',[])
    expected={**part.fingerprint,'name':part.path.name,'family':part.family,'header_sha256':part.header_sha256}
    if expected not in sources:return False
    out=receipt['output'];path=Path(out['path'])
    if path.resolve()!=path or not path.is_relative_to(output_root) or path.suffix!='.fil':return False
    # Actual retained interval starts no earlier than this observation.
    origin=binding['origins'][part.family]
    first=max(0,math.ceil((job['_start']-origin)/DT))
    stop=max(first,math.ceil((job['_end']-origin)/DT))
    if not stop>first:return False
    expected_start=origin+first*DT
    expected_family='beam_Incoherent' if job['beam']=='IB' else f"beam_{job['beam']//64*64}-{job['beam']//64*64+63}"
    indices=[]
    for src in sources:
        m=NAME.fullmatch(src.get('name',''))
        if (not m or m[1]!=expected_family or m[2]!=binding['utc_start'] or
            src.get('family')!=expected_family):return False
        indices.append(int(m[3]))
    part_samples=NSAMP*NDUMP
    required=list(range(first//part_samples,(stop-1)//part_samples+1))
    if indices!=required:return False
    intervals=receipt.get('sample_intervals',[])
    if intervals!=[[max(first,i*part_samples),min(stop,(i+1)*part_samples)] for i in required]:return False
    if not intervals or intervals[0][0]!=first or intervals[-1][1]!=stop:return False
    cursor=first
    for a,z in intervals:
        if type(a) is not int or type(z) is not int or a!=cursor or z<=a:return False
        cursor=z
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        s=os.fstat(fd);regular(s)
        if out['size']!=s.st_size:return False
        if not re.fullmatch(r'[0-9a-f]{64}',out['sha256']):return False
        if not full_readback and (receipt.get('certifier')!='solar-janitor-v1' or
                                  out.get('verified_fingerprint')!=signature(s)):return False
        if full_readback:
            os.fsync(fd)
            directory_fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:os.fsync(directory_fd)
            finally:os.close(directory_fd)
        key=(str(path),tuple(signature(s).values()),out['sha256'],first,stop,job['id'])
        if key in cache and not full_readback:return True
        with os.fdopen(fd,'rb',closefd=False) as f:
            # The existing parser takes a path; /proc/self/fd pins the inode
            # already opened with O_NOFOLLOW instead of re-resolving its name.
            header,hsize=read_sigproc_header(f'/proc/self/fd/{fd}')
            if (header.get('nchans')!=NCHAN or header.get('nbits')!=32 or
                header.get('nifs')!=1 or header.get('nbeams')!=1 or
                not math.isclose(header.get('tsamp',0),DT,rel_tol=0,abs_tol=1e-12) or
                header.get('fch1')!=484.375 or header.get('foff')!=-.030517578125 or
                abs((header.get('tstart',0)-40587)*86400-expected_start)>DT/4 or
                s.st_size-hsize!=(stop-first)*NCHAN*4):return False
            if job['beam']!='IB' and header.get('ibeam')!=job['beam']:return False
            if full_readback:
                f.seek(0);sha=hashlib.sha256()
                for chunk in iter(lambda:f.read(8*1024*1024),b''):sha.update(chunk)
                if sha.hexdigest()!=out['sha256']:return False
        if signature(os.fstat(fd))!=signature(s):return False
        # Cover the full output using contiguous source-part sample intervals.
        # The receipt is a durable converter attestation of per-source contents;
        # current part identity is independently checked above and at unlink.
        if full_readback:
            out['verified_fingerprint']=signature(s)
            receipt['certifier']='solar-janitor-v1'
        cache[key]=True
        return True
    finally:os.close(fd)


def certify_receipt(plan: dict, binding: dict, state: Path, receipt: dict) -> dict:
    """Readback-verify a converter receipt and store it as STATE/receipts/JOB_ID.json.

    Every source identity must match the current part on disk; no source path is
    taken from the receipt. Raises Refusal on any mismatch.
    """
    matches=[job for job in plan['jobs'] if job['id']==receipt.get('job_id')]
    if len(matches)!=1:raise Refusal('Unknown conversion job')
    sources=receipt.get('sources',[])
    if not sources:raise Refusal('Empty source inventory')
    part=None
    for source in sources:
        family=source['family']
        if family not in families(plan):raise Refusal('Unknown source family')
        if Path(source['name']).name!=source['name']:raise Refusal('Unsafe source basename')
        path=family_root(family)/source['name']
        part=inspect_part(path,plan,binding['utc_start'],binding['origins'][family])
        expected={**part.fingerprint,'name':path.name,'family':family,'header_sha256':part.header_sha256}
        if source!=expected:raise Refusal('Source inventory changed')
    if not verify_receipt(receipt,matches[0],part,plan,binding,Path(plan['filterbank_root']),{},full_readback=True):
        raise Refusal('Full native filterbank verification failed')
    atomic_json(state/'receipts'/f"{matches[0]['id']}.json",receipt)
    return matches[0]


class Janitor:
    """One-observation cleanup engine. Explicit paths only, no recursion."""
    def __init__(self, plan: dict, binding: dict, state_dir: Path, *, roots=None):
        self.plan=plan;self.binding=binding;self.state=state_dir
        self.roots=roots or source_roots()
        self.seen={};self.verified={};self.hidden=None
        self.log_path=state_dir/'janitor.jsonl'

    def strict_pids(self, check_processes: bool) -> set[int]:
        return {w['pid'] for w in self.binding['writers'].values()} if check_processes else set()

    def log(self, event: str, **fields):
        row={'utc':datetime.now(timezone.utc).isoformat(),'event':event,
             'plan_sha256':self.plan['_sha256'],'utc_start':self.binding['utc_start'],**fields}
        fd=os.open(self.log_path,os.O_WRONLY|os.O_APPEND|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            regular(os.fstat(fd))
            os.write(fd,(json.dumps(row,allow_nan=False)+'\n').encode());os.fsync(fd)
        finally:os.close(fd)

    def sweep(self, *, apply=False, allow_converted=False, check_processes=True, now=None, authorize=None,
              keep_deleting_after_end=False) -> dict:
        clock_now=(lambda:now) if now is not None else time.time
        now=time.time() if now is None else now
        if authorize:authorize()
        validate_binding(self.plan,self.binding,now,check_processes,after_end=keep_deleting_after_end)
        tag=self.binding['utc_start'];candidates=[];counts={};deleted=0
        roots=list(self.roots.values())
        for kind,root in self.roots.items():
            s=root.stat()
            if self.binding.get('source_directories',{}).get(kind)!={'dev':s.st_dev,'ino':s.st_ino}:
                raise Refusal('Source mount/directory changed since binding')
        opened,hidden=open_source_inodes(roots,self.strict_pids(check_processes))
        if hidden!=self.hidden:
            self.log('skipped_hidden_processes',pids=hidden);self.hidden=hidden
        for family in families(self.plan):
            root=self.roots['IB' if family=='beam_Incoherent' else 'CB']
            if root.resolve()!=root:raise Refusal('Source directory has symlink components')
            names=[]
            for path in root.iterdir():
                m=NAME.fullmatch(path.name)
                if not m or m[1]!=family:continue
                if utc(m[2])>utc(tag):raise Refusal('Newer observation found; explicit rebind required')
                if m[2]==tag:names.append((int(m[3]),path))
            newest={n for n,_ in sorted(names)[-self.plan.get('protect_newest',3):]}
            for number,path in sorted(names):
                reason='protected_newest'
                part=None
                try:
                    if number in newest:
                        counts[reason]=counts.get(reason,0)+1;continue
                    part=inspect_part(path,self.plan,tag,self.binding['origins'][family])
                    key=str(path);sig=part.fingerprint
                    prior=self.seen.get(key)
                    if prior is None or prior[0]!=sig:self.seen[key]=(sig,now);reason='awaiting_stability'
                    elif now-prior[1]<self.plan.get('settle_seconds',60):reason='awaiting_stability'
                    elif now-sig['mtime_ns']/1e9<self.plan.get('settle_seconds',60) or part.end>now-60:reason='recent_part'
                    elif (sig['dev'],sig['ino']) in opened:reason='open_file'
                    elif part.start<self.plan['_start']:reason='outside_certificate'
                    elif part.end>self.plan['_end']:
                        # Past the plan's end only with the keep-deleting rule, and never a keep-window part.
                        after=keep_deleting_after_end and not required_jobs(part,self.plan)
                        reason='after_plan_end' if after else 'outside_certificate'
                    else:
                        jobs=required_jobs(part,self.plan)
                        if not jobs:reason='outside_keep_windows'
                        elif allow_converted and self._receipts_ok(jobs,part):reason='validated_conversion'
                        else:reason='required_science'
                    if reason in ('outside_keep_windows','validated_conversion','after_plan_end'):
                        candidates.append((part,reason))
                except (OSError,ValueError,KeyError,Refusal) as exc:
                    reason='refused_part';self.log('refused_part',path=str(path),error=str(exc))
                counts[reason]=counts.get(reason,0)+1
        # Inspect all source families before any deletion. No actions occur if
        # a newer observation or invalid global binding was encountered.
        for part,reason in candidates:
            self.log('delete_intent' if apply else 'would_delete',path=str(part.path),reason=reason,
                     bytes=part.fingerprint['size'],source_fingerprint=part.fingerprint)
            if not apply:continue
            if authorize:authorize()
            validate_binding(self.plan,self.binding,clock_now(),check_processes,after_end=keep_deleting_after_end)
            if json.loads(safe_read(self.state/'binding.json'))!=self.binding:
                raise Refusal('Binding changed; stop before deletion')
            opened,_=open_source_inodes(roots,self.strict_pids(check_processes))
            if (part.fingerprint['dev'],part.fingerprint['ino']) in opened:
                self.log('delete_cancelled_open',path=str(part.path));continue
            fresh=inspect_part(part.path,self.plan,tag,self.binding['origins'][part.family])
            if fresh!=part:raise Refusal('Part changed between selection and delete')
            if reason=='validated_conversion' and not self._receipts_ok(required_jobs(part,self.plan),part):
                raise Refusal('Conversion proof changed before delete')
            dfd=os.open(part.path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                if signature(os.stat(part.path.name,dir_fd=dfd,follow_symlinks=False))!=part.fingerprint:
                    raise Refusal('Directory entry changed before delete')
                os.unlink(part.path.name,dir_fd=dfd);os.fsync(dfd)
            finally:os.close(dfd)
            deleted+=part.fingerprint['size'];self.log('deleted',path=str(part.path),reason=reason,bytes=part.fingerprint['size'])
        fs=os.statvfs(self.roots['CB']);free=fs.f_bavail*fs.f_frsize
        rate=write_rate(self.plan)
        # Warn while there is still time to stop the writers by hand.
        floor=max(self.plan.get('warning_free_GB',750)*1e9,ALARM_HOURS*3600*rate)
        summary={'apply':apply,'counts':counts,'candidate_bytes':sum(p.fingerprint['size'] for p,_ in candidates),
                 'deleted_bytes':deleted,'free_bytes':free,'write_rate_bytes_per_s':rate,
                 'hours_to_full_if_halted':round(free/rate/3600,2),'hidden_processes':hidden,
                 'low_space':free<floor}
        if summary['low_space']:
            self.log('LOW_SPACE_OPERATOR_ACTION_REQUIRED',free_bytes=free,
                     message='No control over writers. Never delete required science or visibility data to meet a quota.')
        self.log('sweep',**summary)
        return summary

    def _receipts_ok(self,jobs,part):
        for job in jobs:
            try:
                r=json.loads(safe_read(self.state/'receipts'/f"{job['id']}.json"))
                if not verify_receipt(r,job,part,self.plan,self.binding,Path(self.plan['filterbank_root']),self.verified):return False
            except (OSError,ValueError,KeyError,Refusal,TypeError):return False
        return True
