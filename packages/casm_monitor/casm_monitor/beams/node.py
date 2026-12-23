"""Read-only helper that reduces raw data on the node that recorded it.

The header parser and timestamp convention come from casm_io. Payload layout
matches its beam_dump converter: [dump, beam, channel, inner time], float32.
No filterbank or other full-resolution copy is written.
"""
from __future__ import annotations
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time
import numpy as np
from casm_io.filterbank.beam_dump import parse_dump_header, dump_start_mjd

NAME = re.compile(r'(beam_(?:\d+-\d+|Incoherent))_(\d{4}-\d\d-\d\d-\d\d:\d\d:\d\d)\.dat\.(\d+)')


def signature(s):
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def metadata(path: Path, output_bits: int = 32):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or path.resolve() != path:
        raise ValueError('Require a regular, non-symlink raw file')
    match = NAME.fullmatch(path.name)
    if not match:
        raise ValueError('Not a continuous beam dump')
    with path.open('rb') as f:
        header = f.read(4096)
    h = parse_dump_header(header.split(b'\0', 1)[0])
    ib = match[1] == 'beam_Incoherent'
    prefix = 'INCOH_BEAM_DUMP' if ib else 'BEAM_DUMP'
    if output_bits != 32 or int(h['HDR_SIZE']) != 4096 or int(h.get('NDIM', 1)) != 1:
        raise ValueError('Only float32 power dumps are supported')
    beams = ['IB'] if ib else [int(b) for b in h['BEAM_DUMP_LIST'].split(',')
                              if int(h['FIRST_BEAM']) <= int(b) <= int(h['LAST_BEAM'])]
    if not beams or len(set(beams)) != len(beams) or len(beams) > 64:
        raise ValueError('Invalid beam list')
    nc, ns, nd = int(h['NCHAN']), int(h[prefix+'_SAMPS_PER_DUMP']), int(h[prefix+'_DUMPS_PER_FILE'])
    dt = float(h['TSAMP']) * 1e-6 * float(h[prefix+'_DOWNSAMP'])
    if nc != 3072 or not 1 <= ns <= 8192 or not 1 <= nd <= 8192 or not 0 < dt <= 10:
        raise ValueError('Unsupported dump geometry')
    expected = 4096 + len(beams)*nc*ns*nd*4
    # casm_io adds PICOSECONDS and interprets UTC_START per part.
    start = (dump_start_mjd(h)-40587)*86400
    return dict(path=str(path), name=path.name, family=match[1], observation=match[2],
                part=int(match[3]), signature=signature(s), bytes=s.st_size, expected=expected,
                beams=beams, channels=nc, inner=ns, dumps=nd, dt=dt,
                t0=start, t1=start+ns*nd*dt, fch1=float(h['FREQ_START']), foff=float(h['CHANBW']))


def snapshot(roots, proc=Path('/proc'), now=None):
    now = time.time() if now is None else now
    writers, errors = [], []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid() or entry.joinpath('comm').read_text().strip() != 'casm_beam_dump':
                continue
            argv = entry.joinpath('cmdline').read_bytes().decode().strip('\0').split('\0')
            flags = dict(zip(argv[1::2], argv[2::2]))
            prefix = Path(flags['-p'])
            if prefix.parent not in roots:
                continue
            files = sorted(prefix.parent.glob(prefix.name+'.*'), key=lambda p: int(p.suffix[1:]))
            info = dict(pid=int(entry.name), prefix=str(prefix), files=[], latest_mtime=None)
            if files:
                info['latest_mtime'] = files[-1].stat().st_mtime
                info['header'] = metadata(files[-1], int(flags.get('-c', 0)))
                for p in files[:-1]:  # never read the writer's newest part
                    try:
                        s = p.stat()
                        if s.st_size == info['header']['expected'] and now-s.st_mtime >= 10:
                            info['files'].append(dict(path=str(p), signature=signature(s), mtime=s.st_mtime))
                    except FileNotFoundError:
                        pass  # concurrent janitor; it remains the source owner
            writers.append(info)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (PermissionError, ValueError, KeyError, OSError) as e:
            errors.append(f'PID {entry.name}: {type(e).__name__}: {e}')
    return dict(checked=now, writers=writers, errors=errors)


def reduce_file(path: Path, expected_signature=None, read_mbps=200):
    m = metadata(path)
    if m['bytes'] != m['expected'] or (expected_signature and m['signature'] != expected_signature):
        raise ValueError('Raw file is incomplete or changed')
    nc, ns, nb = m['channels'], m['inner'], len(m['beams'])
    group = max(1, round(1/m['dt']))
    total = ns*m['dumps']; nt = math.ceil(total/group); nf = nc//8
    if nt*nb*nf > 8_000_000:
        raise ValueError('Preview exceeds memory bound')
    sums = np.zeros((nb,nt,nf), dtype=np.float64)
    counts = np.zeros((nb,nt,nf), dtype=np.uint32)
    peaks = np.full((nb,nt,nf), -np.inf, dtype=np.float32)
    started = time.monotonic(); done = 0
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as f:
        if signature(os.fstat(f.fileno())) != m['signature']:
            raise ValueError('Raw file replaced before read')
        f.seek(4096)
        for dump in range(m['dumps']):
            for beam in range(nb):
                buf = f.read(nc*ns*4)
                if len(buf) != nc*ns*4:
                    raise ValueError('Short raw payload')
                raw = np.frombuffer(buf, dtype='<f4').reshape(nf,8,ns)
                valid = np.isfinite(raw)
                s = np.where(valid, raw, 0).sum(axis=1, dtype=np.float64)
                c = valid.sum(axis=1, dtype=np.uint32)
                p = np.max(np.where(valid, raw, -np.inf), axis=1)
                offset = 0
                while offset < ns:
                    index = (dump*ns+offset)//group
                    stop = min(ns, (index+1)*group-dump*ns)
                    sums[beam,index] += s[:,offset:stop].sum(axis=1)
                    counts[beam,index] += c[:,offset:stop].sum(axis=1, dtype=np.uint32)
                    peaks[beam,index] = np.maximum(peaks[beam,index], p[:,offset:stop].max(axis=1))
                    offset = stop
                done += len(buf)
                wait = done/(read_mbps*1e6)-(time.monotonic()-started)
                if wait > 0:
                    time.sleep(min(wait, 1))
        if signature(os.fstat(f.fileno())) != m['signature']:
            raise ValueError('Raw file changed during read')
    mean = np.divide(sums, counts, out=np.full_like(sums, np.nan), where=counts>0).astype('<f4')
    peaks[counts==0] = np.nan
    edges = m['t0'] + np.minimum(np.arange(nt+1)*group,total)*m['dt']
    freq = m['fch1'] + (np.arange(nf)*8+3.5)*m['foff']
    m.update(preview_dt=group*m['dt'], elapsed=time.monotonic()-started)
    return m, dict(mean=mean, peak=peaks, count=counts, edges=edges, freq=freq)


def main():
    req = json.loads(sys.argv[1])
    roots = tuple(Path(root) for root in req['roots'])
    if req['command'] == 'snapshot':
        print(json.dumps(snapshot(roots)))
    elif req['command'] == 'reduce':
        path = Path(req['path'])
        if path.parent not in roots:
            raise ValueError('Raw path outside continuous dump directories')
        m, arrays = reduce_file(path, req['signature'], req.get('read_mbps',200))
        out = io.BytesIO()
        np.savez_compressed(out, meta=np.array(json.dumps(m)), **arrays)
        sys.stdout.buffer.write(out.getvalue())
    else:
        raise ValueError('Unknown read-only command')


if __name__ == '__main__':
    main()
