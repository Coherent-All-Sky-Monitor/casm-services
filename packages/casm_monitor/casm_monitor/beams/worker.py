"""Isolated optional collector: python -m casm_monitor.beams.worker [--once]."""
from __future__ import annotations
import argparse
import fcntl
import io
import json
import logging
import os
from pathlib import Path
import re
import shlex
import subprocess
import time
import numpy as np
from casm_io.site import site_path
from . import cache, config, node
from .order import order_series, current_sun

log=logging.getLogger('casm_monitor.beams')


def call_node(cfg,host,request):
    roots = [str(site_path('beam_dir')), str(site_path('incoh_beam_dir'))]
    payload = json.dumps({**request, 'roots': roots})
    cmd=[cfg.python,'-m','casm_monitor.beams.node',payload]
    script=None
    if host!='local':
        if not re.fullmatch(r'[A-Za-z0-9_.-]+',host) or host.startswith('-'):
            raise ValueError('Invalid configured SSH host')
        remote=['env','OPENBLAS_NUM_THREADS=1','OMP_NUM_THREADS=1',cfg.python,'-',payload]
        cmd=['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','-o','ServerAliveInterval=15',
             '-o','ServerAliveCountMax=2',host,shlex.join(remote)]
        script=Path(node.__file__).read_bytes()
    result=subprocess.run(cmd,input=script,capture_output=True,timeout=300 if request['command']=='reduce' else 25)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors='replace')[-1500:])
    return result.stdout


def collect(cfg, previous=None):
    started=time.time(); snapshots={}; errors={}
    if previous is None:
        try: previous=json.loads((cfg.root/'status.json').read_text())
        except (OSError,ValueError): previous={}
    for host in cfg.hosts:
        try:
            snapshots[host]=json.loads(call_node(cfg,host,{'command':'snapshot'}))
        except Exception as e:
            errors[host]=str(e); snapshots[host]={'writers':[],'errors':[str(e)],'checked':started}
    series=order_series(cfg,snapshots,started)
    with cache.connect(cfg.root,True) as db:
        done={r[0] for r in db.execute('SELECT id FROM inputs')}
        retained={r[0] for r in db.execute('SELECT DISTINCT series FROM parts')}|set(series)
    known={**previous.get('catalog_series',{}),**series}
    state=dict(checked=started,hosts=snapshots,series=series,errors=errors,
               catalog_series={k:v for k,v in known.items() if k in retained},sun=current_sun(time.time()),
               last_error=previous.get('last_error'),processed=previous.get('processed',0),
               last_part=previous.get('last_part'),cache_bytes=previous.get('cache_bytes',0))
    # Status contains metadata only. Source lists stay internal to the worker.
    def status():
        view={**state,'heartbeat':time.time(),'hosts':{h:{**s,'writers':[{k:v for k,v in w.items() if k!='files'} for w in s['writers']]} for h,s in snapshots.items()}}
        cache.atomic_json(cfg.root/'status.json',view)
    pending=[]
    for host,snap in snapshots.items():
        for writer in snap['writers']:
            for item in writer.get('files',[]):
                identity=cache.input_id(host,item)
                if identity not in done and item['mtime']>=started-cfg.backfill_hours*3600:
                    pending.append((item['mtime'],host,identity,item))
    pending.sort(reverse=True,key=lambda item:item[0])  # rescue recent parts before the janitor; older history follows
    state['pending_parts']=len(pending)
    status()
    for _,host,identity,item in pending:
        if not config.load().enabled: break
        try:
            raw=call_node(cfg,host,{'command':'reduce',**item,'read_mbps':cfg.read_mbps})
            with np.load(io.BytesIO(raw),allow_pickle=False) as z:
                meta=json.loads(str(z['meta'])); arrays={k:z[k] for k in ('mean','peak','count','edges','freq')}
            cache.publish(cfg.root,host,identity,meta,arrays)
            state['processed']+=1; state['pending_parts']-=1
            state['last_part']={'host':host,'name':meta['name'],'bytes':meta['bytes'],
                                'elapsed':meta['elapsed'],'finished':time.time(),'t1':meta['t1']}
            log.info('cached %s %s %.1f GB in %.1fs',host,meta['name'],meta['bytes']/1e9,meta['elapsed'])
        except Exception as e:
            state['last_error']={'utc':time.time(),'host':host,'file':item['path'],'message':str(e)[-1500:]}
            log.warning('preview read failed: %s',state['last_error'])
        status()
        if time.time()-started>=60: break  # rediscover often; a stop/restart must update the page
    state['cache_bytes']=cache.prune(cfg.root,cfg.retention_days,cfg.max_cache_gb)
    status()
    return state


def main():
    ap=argparse.ArgumentParser(description=__doc__); ap.add_argument('--once',action='store_true'); args=ap.parse_args()
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    cfg=config.load(); cfg.root.mkdir(parents=True,exist_ok=True)
    with (cfg.root/'worker.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state=None
        while True:
            started=time.monotonic()
            try:
                cfg=config.load()
                if cfg.enabled: state=collect(cfg,state)
            except Exception:
                log.exception('Beams pass failed; retrying with all source files unchanged')
            if args.once: break
            time.sleep(max(1,cfg.interval-(time.monotonic()-started)))


if __name__=='__main__':
    main()
