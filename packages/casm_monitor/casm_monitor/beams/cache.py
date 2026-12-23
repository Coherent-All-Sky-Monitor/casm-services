"""Small numeric shards and an index owned only by the monitor Beams feature."""
from __future__ import annotations
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import numpy as np


def key(host, observation, family, beam):
    return hashlib.sha256(f'{host}/{observation}/{family}/{beam}'.encode()).hexdigest()[:24]


@contextmanager
def connect(root: Path, write=False):
    if write:
        root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(root/'index.sqlite', timeout=10)
    else:
        db = sqlite3.connect(f'file:{root}/index.sqlite?mode=ro', uri=True, timeout=10)
    try:
        if write:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''CREATE TABLE IF NOT EXISTS parts (
                id TEXT PRIMARY KEY, series TEXT NOT NULL, host TEXT, observation TEXT,
                family TEXT, beam TEXT, part INTEGER, t0 REAL, t1 REAL, path TEXT,
                bytes INTEGER, meta TEXT);
                CREATE INDEX IF NOT EXISTS parts_time ON parts(series,t0,t1);
                CREATE TABLE IF NOT EXISTS inputs (id TEXT PRIMARY KEY, t1 REAL);
            ''')
        db.row_factory = sqlite3.Row
        yield db
        if write:
            db.commit()
    finally:
        db.close()


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    with tmp.open('w') as f:
        json.dump(value, f, allow_nan=False)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)


def input_id(host, item):
    return hashlib.sha256(json.dumps([host,item['path'],item['signature']]).encode()).hexdigest()


def coarsen(mean, peak, count, edges, group=60):
    n = len(mean)
    starts = np.arange(0,n,group)
    c = np.add.reduceat(count.astype(np.uint64), starts, axis=0)
    s = np.add.reduceat(np.nan_to_num(mean).astype(np.float64)*count, starts, axis=0)
    m = np.divide(s,c,out=np.full_like(s,np.nan),where=c>0).astype('<f4')
    p = np.fmax.reduceat(peak, starts, axis=0)
    return dict(mean_60=m, peak_60=p, count_60=c.astype('<u4'), edges_60=edges[np.r_[starts,n]])


def publish(root, host, identity, meta, arrays):
    paths = []
    with connect(root, True) as db:
        for b, beam in enumerate(meta['beams']):
            series = key(host, meta['observation'], meta['family'], beam)
            ident = hashlib.sha256(f'{identity}/{beam}'.encode()).hexdigest()
            if db.execute('SELECT 1 FROM parts WHERE id=?',(ident,)).fetchone():
                continue
            day = time.strftime('%Y-%m-%d', time.gmtime(meta['t0']))
            path = root/'arrays'/day/(ident+'.npz')
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {name: arrays[name][b] for name in ('mean','peak','count')}
            payload.update(edges=arrays['edges'],freq=arrays['freq'])
            payload.update(coarsen(payload['mean'],payload['peak'],payload['count'],payload['edges']))
            tmp = path.with_suffix('.tmp')
            with tmp.open('wb') as f:
                np.savez_compressed(f, **payload)
                f.flush(); os.fsync(f.fileno())
            os.replace(tmp,path)
            detail = {k:meta[k] for k in ('dt','preview_dt','fch1','foff','channels')}
            db.execute('INSERT INTO parts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (ident,series,host,meta['observation'],meta['family'],str(beam),meta['part'],
                 meta['t0'],meta['t1'],str(path.relative_to(root)),path.stat().st_size,json.dumps(detail)))
            paths.append(path)
        db.execute('INSERT OR IGNORE INTO inputs VALUES (?,?)',(identity,meta['t1']))
    return paths


def prune(root, days, max_gb, now=None):
    now = time.time() if now is None else now
    with connect(root, True) as db:
        rows = db.execute('SELECT id,path,bytes,t1 FROM parts ORDER BY t1').fetchall()
        total = sum(r['bytes'] for r in rows)
        for r in rows:
            if r['t1'] >= now-days*86400 and total <= max_gb*1e9:
                continue
            p = root/r['path']
            if not p.resolve().is_relative_to((root/'arrays').resolve()):
                raise ValueError('Preview path outside owned arrays')
            db.execute('DELETE FROM parts WHERE id=?',(r['id'],)); db.commit()
            p.unlink(missing_ok=True); total -= r['bytes']
        db.execute('DELETE FROM inputs WHERE t1 < ?',(now-max(days,2)*86400,))
    # Render artifacts are expendable, bounded independently of numeric history.
    plots=sorted((root/'plots').glob('*.json'),key=lambda p:p.stat().st_mtime)
    plot_bytes=sum(p.stat().st_size for p in (root/'plots').glob('*') if p.is_file())
    for p in plots:
        if now-p.stat().st_mtime>7200 or plot_bytes>1_000_000_000:
            for item in (p,p.with_suffix('.png'),p.with_suffix('.bin')):
                if item.exists():
                    size=item.stat().st_size; item.unlink(missing_ok=True); plot_bytes-=size
    return total
