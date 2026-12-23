"""Bounded rendering from preview arrays only. Never opens a raw dump."""
from __future__ import annotations
import hashlib
import io
import json
from pathlib import Path
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from collections import OrderedDict
import numpy as np
from PIL import Image
from . import cache

LOCK = threading.Lock()
MAX_TIME_BINS = 9002  # 24 h at 10 s, with room for aligned edge bins
MAX_SERIES = 64
IB_REFERENCES = OrderedDict()  # Small per-channel baselines shared by CB renders.


class IncompatibleSeries(ValueError):
    pass


def history_key(entry):
    """Join restarted recordings only with known compatible beam metadata."""
    common=[entry.get(k) for k in ('host','family','beam','dt','frequency')]
    if any(v is None for v in common):
        common.append(entry['series'])
    elif entry['beam']!='IB':
        pointing=[entry.get(k) for k in ('pointing_product','alt_deg','az_deg')]
        common.extend(pointing if all(v is not None for v in pointing) else [entry['series']])
    return hashlib.sha256(json.dumps(common,sort_keys=True).encode()).hexdigest()[:24]


def combine_history(entries):
    groups={}
    for entry in entries:
        groups.setdefault(history_key(entry),[]).append(entry)
    out=[]
    for key,members in groups.items():
        # Keep requests bounded even after many restarts. Separate cards are
        # safer than silently dropping old data or allowing unbounded SQL.
        members.sort(key=lambda e:e['observation'])
        for offset in range(0,len(members),MAX_SERIES):
            chunk=members[offset:offset+MAX_SERIES]
            latest=max(chunk,key=lambda e:(e['active'],e['observation']))
            first=[e['first'] for e in chunk if e.get('first') is not None]
            last=[e['last'] for e in chunk if e.get('last') is not None]
            out.append(dict(latest,series=','.join(sorted(e['series'] for e in chunk)),
                display_key=f'{key}/{offset}',active=any(e['active'] for e in chunk),
                first=min(first) if first else None,last=max(last) if last else None,
                parts=sum(e['parts'] for e in chunk),
                observations=[dict(observation=e['observation'],series=e['series'],
                                   first=e['first'],last=e['last'],parts=e['parts']) for e in chunk]))
    return out


def channel_power(raw, freq, meta, normalisers=None):
    """Channel curves with an explicit positive reference (IB uses its mean).

    Its default native channels map to the containing eight-channel preview
    bins. Return only bins present in this frequency selection. Never bridge
    absent samples or present a preview bin as an individual native channel.
    """
    valid=np.isfinite(raw)
    count=valid.sum(axis=0)
    norm=(np.divide(np.where(valid,raw,0).sum(axis=0,dtype=np.float64),count,
                   out=np.full(raw.shape[1],np.nan),where=count>0)
          if normalisers is None else np.asarray(normalisers,dtype=float))
    normalised=np.divide(raw,norm,out=np.full_like(raw,np.nan),where=np.isfinite(norm)&(norm>0))
    def values(a): return [float(v) if np.isfinite(v) else None for v in a]
    curves=[]
    for channel in (505,1200,1500,2000):
        first=channel//8*8
        target=meta['fch1']+(first+3.5)*meta['foff']
        i=int(np.argmin(np.abs(freq-target)))
        if abs(float(freq[i])-target)>abs(meta['foff'])*.01: continue
        curves.append(dict(label=f'ch {first}–{first+7}',frequency=float(freq[i]),
                           values=values(normalised[:,i])))
    good=np.isfinite(normalised); n=good.sum(axis=1)
    mean=np.divide(np.where(good,normalised,0).sum(axis=1),n,
                   out=np.full(len(raw),np.nan),where=n>0)
    curves.append(dict(label='Band mean',frequency=None,values=values(mean)))
    return normalised,values(norm),curves


def ib_reference_plan(db, rows, t0, t1):
    """Match IB by source host and observation; never borrow another recording."""
    intervals={}; sampling={}
    def grid(row):
        meta=json.loads(row['meta'])
        return tuple(meta[k] for k in ('dt','fch1','foff','channels'))
    for row in rows:
        ident=cache.key(row['host'],row['observation'],'beam_Incoherent','IB')
        lo,hi=max(t0,row['t0']),min(t1,row['t1'])
        if lo<hi:
            intervals.setdefault(ident,[]).append((lo,hi))
            sampling.setdefault(ident,set()).add(grid(row))
    for ident,spans in intervals.items():
        merged=[]
        for lo,hi in sorted(spans):
            if merged and lo<=merged[-1][1]+1e-6:
                merged[-1]=(merged[-1][0],max(hi,merged[-1][1]))
            else: merged.append((lo,hi))
        intervals[ident]=merged
    if not intervals: return [],intervals
    slots=','.join('?' for _ in intervals)
    refs=[dict(r) for r in db.execute(
        f'SELECT * FROM parts WHERE series IN ({slots}) AND t0<? AND t1>? ORDER BY t0,id',
        (*intervals,t1,t0))]
    refs=[r for r in refs if sampling[r['series']]=={grid(r)} and
          any(lo<r['t1'] and hi>r['t0'] for lo,hi in intervals[r['series']])]
    return refs,intervals


def ib_reference(root, refs, intervals, freq):
    """Count-weighted IB mean over overlapping CB coverage, constant in time.

    Read mean previews even for a CB peak plot. Cache only the small reference;
    all CBs with the same recording, coverage and frequency grid can reuse it.
    Called under the render lock. Partial missing IB times do not erase CB data.
    """
    key=json.dumps([str(root),[r['id'] for r in refs],intervals,freq.tolist()],sort_keys=True)
    if key in IB_REFERENCES:
        IB_REFERENCES.move_to_end(key)
        return IB_REFERENCES[key]
    sums=np.zeros(len(freq)); weights=np.zeros(len(freq)); seen=set()
    for row in refs:
        path=root/row['path']
        if not path.resolve().is_relative_to((root/'arrays').resolve()):
            raise ValueError('IB preview path outside cache')
        try:
            with np.load(path,allow_pickle=False) as z:
                allfreq=z['freq']; keep=np.isin(allfreq,freq)
                if not np.array_equal(allfreq[keep],freq): continue
                full=any(lo<=row['t0'] and hi>=row['t1'] for lo,hi in intervals[row['series']])
                # Complete-part means need only the small count-weighted level.
                # Keep one-second bins for clipped boundaries or internal gaps.
                suffix='_60' if full and 'mean_60' in z else ''
                edges=z['edges'+suffix]; overlap=np.zeros(len(edges)-1)
                for lo,hi in intervals[row['series']]:
                    overlap+=np.maximum(0,np.minimum(edges[1:],hi)-np.maximum(edges[:-1],lo))
                mean=z['mean'+suffix][:,keep]
                w=z['count'+suffix][:,keep].astype(float)*(overlap/np.diff(edges))[:,None]
                w=np.where(np.isfinite(mean),w,0)
                sums+=(np.where(np.isfinite(mean),mean,0)*w).sum(axis=0)
                weights+=w.sum(axis=0)
                if np.any(w>0): seen.add(row['series'])
        except FileNotFoundError:
            continue
    result=(np.divide(sums,weights,out=np.full_like(sums,np.nan),where=weights>0)
            if seen==set(intervals) and seen else None)
    # Don't persist a missing-file result: pruning can race a render.
    if result is not None:
        IB_REFERENCES[key]=result
        while len(IB_REFERENCES)>64: IB_REFERENCES.popitem(last=False)
    return result


def catalog(cfg, hours, now=None, *, combine=False):
    now=time.time() if now is None else now
    try:
        state=json.loads((cfg.root/'status.json').read_text())
    except (OSError,ValueError):
        state={}
    active=state.get('series',{})
    known=state.get('catalog_series',{})
    rows=[]
    if (cfg.root/'index.sqlite').exists():
        with cache.connect(cfg.root) as db:
            rows=db.execute('SELECT series,host,observation,family,beam,min(t0) first,max(t1) last,count(*) parts '
                            'FROM parts WHERE t1>? GROUP BY series',(now-hours*3600,)).fetchall()
    entries={r['series']:{**dict(r),**known.get(r['series'],{}),**active.get(r['series'],{}),'active':r['series'] in active} for r in rows}
    for ident,v in active.items():
        entries.setdefault(ident,dict(series=ident,first=None,last=None,parts=0,active=True,**v))
    def order(v):
        return (0 if v['beam']=='IB' else 1, v.get('sort_time') or float('inf'),
                int(v['beam']) if v['beam']!='IB' else -1,v['observation'],v['host'])
    fresh=now-state.get('checked',0)<300
    host_errors={h:s.get('errors',[]) for h,s in state.get('hosts',{}).items() if s.get('errors')}
    writer_count=sum(len(s.get('writers',[])) for s in state.get('hosts',{}).values())
    status='recording' if writer_count and fresh else 'unknown' if not fresh or host_errors else 'idle'
    local=datetime.fromtimestamp(now,ZoneInfo('America/Los_Angeles'))
    midnight=local.replace(hour=0,minute=0,second=0,microsecond=0)
    displayed=combine_history(entries.values()) if combine else entries.values()
    return dict(enabled=True,status=status,checked=state.get('checked'),heartbeat=state.get('heartbeat'),
                hosts=host_errors,series=sorted(displayed,key=order),sun=state.get('sun'),
                today=dict(date=local.date().isoformat(),start=midnight.timestamp(),
                           end=(midnight+timedelta(days=1)).timestamp(),zone='America/Los_Angeles'),
                window=[now-hours*3600,now],cache_bytes=state.get('cache_bytes',0),
                pending_parts=state.get('pending_parts',0),last_error=state.get('last_error'),
                preview='About 1 s × 8 channels; average and maximum native-sample power',
                retention_days=cfg.retention_days)


def aggregate(rows, root, t0, t1, f0, f1, statistic, width=720, fixed_grid=False):
    if not fixed_grid:
        width=min(width,max(1,int(np.ceil((t1-t0)/1.000341504))))
    xedges=np.linspace(t0,t1,width+1)
    sums=None; weights=None; maxima=None; freq=None; min_dt=None; source_count=0
    for row in rows:
        path=root/row['path']
        if not path.resolve().is_relative_to((root/'arrays').resolve()):
            raise ValueError('Preview path outside cache')
        try:
            with np.load(path,allow_pickle=False) as z:
                allfreq=z['freq']; keep=(allfreq>=f0)&(allfreq<=f1)
                if not np.any(keep):
                    keep[np.argmin(np.abs(allfreq-(f0+f1)/2))]=True
                f=allfreq[keep]
                if freq is not None and not np.array_equal(freq,f):
                    continue  # do not silently mix incompatible frequency grids
                suffix='_60' if (t1-t0)/width>=120 else ''
                edges=z['edges'+suffix]
                select=np.flatnonzero((edges[:-1]<t1)&(edges[1:]>t0))
                if not len(select): continue
                values=z[statistic+suffix][select][:,keep]
                count=z['count'+suffix][select][:,keep]
                min_dt=float(np.median(np.diff(edges))) if min_dt is None else min(min_dt,float(np.median(np.diff(edges))))
                if sums is None:
                    freq=f; sums=np.zeros((width,len(f)),dtype=np.float64); weights=np.zeros_like(sums)
                    maxima=np.full_like(sums,-np.inf)
                # Split each source bin over the output bins it actually
                # overlaps. Edges (and therefore destination columns) are
                # ordered, so reduceat replaces the per-sample Python loop.
                left,right=edges[select],edges[select+1]
                a=np.maximum(0,np.floor((left-t0)/(t1-t0)*width).astype(int))
                b=np.minimum(width,np.ceil((right-t0)/(t1-t0)*width).astype(int))
                spans=b-a
                source=np.repeat(np.arange(len(select)),spans)
                col=a[source]+np.arange(len(source))-np.repeat(np.cumsum(spans)-spans,spans)
                overlap=np.maximum(0,np.minimum(right[source],xedges[col+1])-np.maximum(left[source],xedges[col]))
                w=count[source].astype(float)*(overlap/(right[source]-left[source]))[:,None]
                v=values[source]
                valid=np.isfinite(v)&(w>0)
                w=np.where(valid,w,0)
                starts=np.r_[0,np.flatnonzero(np.diff(col))+1]
                columns=col[starts]
                weights[columns]+=np.add.reduceat(w,starts,axis=0)
                if statistic=='mean':
                    sums[columns]+=np.add.reduceat(np.where(valid,v,0)*w,starts,axis=0)
                else:
                    maxima[columns]=np.maximum(maxima[columns],np.maximum.reduceat(np.where(valid,v,-np.inf),starts,axis=0))
                source_count+=1
        except FileNotFoundError:
            continue  # cache expiration while a request was queued
    if sums is None:
        return None
    values=np.divide(sums,weights,out=np.full_like(sums,np.nan),where=weights>0) if statistic=='mean' else maxima
    values[weights==0]=np.nan
    return values.astype('<f4'),freq,min_dt,source_count


def palette_image(shown, lo, hi, name='viridis'):
    """Exact palette pixels with a separate missing-data grey.

    Viridis has 254 distinct RGB colours; the diverging map uses 255 levels
    including an exact midpoint. Both leave a palette entry for true gaps.
    """
    from matplotlib import colormaps
    cmap=colormaps[name] if name=='viridis' else colormaps[name].resampled(255)
    colours,inverse=np.unique(cmap(np.arange(cmap.N),bytes=True)[:,:3],axis=0,return_inverse=True)
    scaled=np.clip((shown-lo)/(hi-lo),0,1)
    indices=np.minimum((np.nan_to_num(scaled,nan=0)*cmap.N).astype(np.uint16),cmap.N-1)
    pixels=inverse[indices].astype(np.uint8)
    pixels[~np.isfinite(shown)]=len(colours)
    colours=np.vstack((colours,[237,240,243])).astype(np.uint8)
    # Frequency descends, so transpose places the high channel at the top.
    image=Image.fromarray(pixels.T).convert('P')
    image.putpalette(colours.ravel().tolist())
    return image


def cached_plot(root, ident):
    """A published JSON manifest is the completion marker; tolerate pruning."""
    try:
        info=json.loads((root/(ident+'.json')).read_text())
        if all((root/(ident+ext)).is_file() for ext in ('.png','.bin')):
            return info
    except (OSError,ValueError):
        pass
    return None


def render(cfg, series, t0,t1,f0,f1,statistic,scale,time_bin=None):
    view_t0,view_t1=t0,t1
    width=720
    if time_bin is not None:
        t0=float(np.floor(t0/time_bin)*time_bin)
        width=int(np.ceil(t1/time_bin)-np.floor(view_t0/time_bin))
        if not 1<=width<=MAX_TIME_BINS:
            raise ValueError('Too many shared time bins')
        t1=t0+width*time_bin
    series_ids=sorted(set(series.split(',')))
    if len(series_ids)>1:
        try:
            state=json.loads((cfg.root/'status.json').read_text())
            known={**state.get('catalog_series',{}),**state.get('series',{})}
            keys={history_key(dict(known[s],series=s)) for s in series_ids}
        except (OSError,ValueError,KeyError) as e:
            raise IncompatibleSeries('Beam metadata unavailable; refresh the beam list') from e
        if len(keys)!=1:
            raise IncompatibleSeries('Selected recordings have different beam pointing or sampling metadata')
    with cache.connect(cfg.root) as db:
        slots=','.join('?' for _ in series_ids)
        rows=[dict(r) for r in db.execute(f'SELECT * FROM parts WHERE series IN ({slots}) AND t0<? AND t1>? ORDER BY t0,id',
                                         (*series_ids,t1,t0))]
        is_ib=bool(rows) and all(r['beam']=='IB' for r in rows)
        refs,intervals=([],{}) if is_ib else ib_reference_plan(db,rows,view_t0,view_t1)
    ends={}
    for row in rows:
        if any(end>row['t0']+1e-4 for source,end in ends.items() if source!=row['series']):
            raise IncompatibleSeries('Recordings overlap in time; inspect them separately')
        ends[row['series']]=max(ends.get(row['series'],0),row['t1'])
    identity=json.dumps([8,series_ids,t0,t1,view_t0,view_t1,time_bin,f0,f1,statistic,scale,
                         [r['id'] for r in rows],[r['id'] for r in refs]])
    ident=hashlib.sha256(identity.encode()).hexdigest()
    root=cfg.root/'plots'; dest=root/(ident+'.json')
    # Never queue a cached read behind another beam's cold render. Keep the
    # miss lock to bound CPU/memory and deduplicate simultaneous requests.
    saved=cached_plot(root,ident)
    if saved is not None: return saved
    with LOCK:
        saved=cached_plot(root,ident)
        if saved is not None: return saved
        data=aggregate(rows,cfg.root,t0,t1,f0,f1,statistic,width=width,fixed_grid=time_bin is not None)
        if data is None: return dict(status='empty',message='No cached samples in this range')
        raw,freq,dt,nparts=data
        reference=None if is_ib else ib_reference(cfg.root,refs,intervals,freq)
        notice=None
        if not is_ib and (reference is None or
                np.any(np.isfinite(raw).any(axis=0)&(~np.isfinite(reference)|(reference<=0)))):
            reference=np.ones(raw.shape[1])
            normalisation='none'
            curve_label='Power (counts)'
            notice='IB reference unavailable · showing raw power.'
        else:
            normalisation='finite channel mean' if is_ib else 'matched IB mean'
            curve_label='Normalised channel power' if is_ib else 'CB / mean IB'
        normalised,norm,curves=channel_power(raw,freq,json.loads(rows[0]['meta']),reference)
        actual_scale='raw' if normalisation=='none' else scale
        shown=normalised if actual_scale=='relative' else raw
        finite=shown[np.isfinite(shown)]
        signed=bool(np.any(finite<0))
        if signed:
            bound=max(float(np.percentile(np.abs(finite),98)),np.finfo(np.float32).tiny)
            lo,hi=-bound,bound
        else:
            lo,hi=np.percentile(finite,[2,98]) if len(finite) else (0.,1.)
        if hi<=lo: hi=lo+max(abs(lo)*.01,1.)
        palette='RdBu_r'
        from matplotlib import colormaps
        cmap=colormaps[palette].resampled(255)
        stops=[dict(offset=float(v),color='#%02x%02x%02x'%tuple(cmap(v,bytes=True)[:3]))
               for v in np.linspace(0,1,17)]
        root.mkdir(parents=True,exist_ok=True)
        im=palette_image(shown,lo,hi,palette)
        buf=io.BytesIO(); im.save(buf,format='PNG')
        (root/(ident+'.png')).write_bytes(buf.getvalue())
        with (root/(ident+'.bin')).open('wb') as f: f.write(raw.tobytes())
        # Curve represents the chosen statistic across the displayed channels.
        valid=np.isfinite(raw); den=valid.sum(axis=1)
        curve=np.divide(np.where(valid,raw,0).sum(axis=1),den,out=np.full(raw.shape[0],np.nan),where=den>0)
        step=abs(float(freq[1]-freq[0])) if len(freq)>1 else .244140625
        info=dict(status='ok',id=ident,image=f'/api/beams/plots/{ident}.png',
                  values=f'/api/beams/plots/{ident}.bin',width=raw.shape[0],height=raw.shape[1],
                  t0=t0,t1=t1,view_t0=view_t0,view_t1=view_t1,freq=freq.tolist(),extent=[float(freq[-1]-step/2),float(freq[0]+step/2)],
                  limits=[float(lo),float(hi)],scale=actual_scale,requested_scale=scale,statistic=statistic,
                  normalisers=norm,channel_curves=curves,normalisation=normalisation,
                  curve_label=curve_label,curve_scale='raw' if normalisation=='none' else 'relative',
                  value_label=curve_label if actual_scale=='relative' else 'Power (counts)',
                  normalisation_notice=notice,palette=palette,colour_stops=stops,
                  preview_dt=dt,display_dt=(t1-t0)/raw.shape[0],parts=nparts,
                  curve=[float(v) if np.isfinite(v) else None for v in curve])
        cache.atomic_json(dest,info)
        return info
