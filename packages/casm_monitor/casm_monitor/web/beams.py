"""Beams routes read monitor-owned previews; acquisition is a separate service."""
import math
import re
import time
from typing import Literal
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from ..beams import config, view


def build_router():
    router=APIRouter(prefix='/api/beams',tags=['beams'])

    @router.get('/config')
    def feature():
        return {'enabled':config.load().enabled}

    @router.get('')
    def catalog(hours:int=Query(24,ge=1,le=720),combine:bool=False):
        cfg=config.load()
        if not cfg.enabled: return {'enabled':False,'status':'disabled','series':[]}
        return view.catalog(cfg,hours,combine=combine)

    @router.get('/plot')
    def plot(series:str,t0:float,t1:float,f0:float=390.6402587890625,f1:float=484.3902587890625,
             statistic:Literal['mean','peak']='mean',scale:Literal['raw','relative']='relative',
             time_bin:float|None=Query(None,ge=1,le=86400)):
        cfg=config.load()
        if not cfg.enabled: raise HTTPException(404,'Beams is disabled')
        if (not re.fullmatch(r'[0-9a-f]{24}(?:,[0-9a-f]{24}){0,63}',series) or not all(math.isfinite(v) for v in (t0,t1,f0,f1))
                or not 0<t1-t0<=31*86400 or not 300<=f0<f1<=600):
            raise HTTPException(422,'Invalid beam plot range')
        if time_bin is not None and (not math.isfinite(time_bin) or math.ceil(t1/time_bin)-math.floor(t0/time_bin)>view.MAX_TIME_BINS):
            raise HTTPException(422,'Too many shared time bins')
        if not (cfg.root/'index.sqlite').exists(): return {'status':'empty','message':'Waiting for the first completed part'}
        try:
            return view.render(cfg,series,t0,t1,f0,f1,statistic,scale,time_bin=time_bin)
        except view.IncompatibleSeries as e:
            raise HTTPException(409,str(e)) from e

    @router.get('/plots/{name}')
    def artifact(name:str):
        cfg=config.load()
        if not cfg.enabled: raise HTTPException(404,'Beams is disabled')
        if not re.fullmatch(r'[0-9a-f]{64}\.(png|bin)',name): raise HTTPException(404)
        path=cfg.root/'plots'/name
        if not path.is_file(): raise HTTPException(410,'Preview expired; reset the plot to refresh')
        return FileResponse(path,media_type='image/png' if name.endswith('.png') else 'application/octet-stream',
                            headers={'Cache-Control':'private, max-age=3600, immutable'})
    return router
