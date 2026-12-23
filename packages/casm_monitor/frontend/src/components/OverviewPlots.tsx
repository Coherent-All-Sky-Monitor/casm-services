import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { FigureZoom } from "./FigureZoom";
import { api, Json, Notice } from "./Workspace";
import { timeTicks } from "./vis/PlotTicks";
import {cachedApi,useTabState} from './CachedResource';
import {readCache} from '../lib/readCache';
import {prepareImages,useDelayedBusy} from './RefreshState';
import {startReadLoop} from '../lib/readLoop';
import {OUTCOMES,outcome} from './injectionDiagnostics';
export {OUTCOMES,outcome} from './injectionDiagnostics';
export function localStamp(value:string|number,zone:string,dated=true) {
  const date=new Date(typeof value==='number'?value*1000:value);
  return Number.isFinite(date.getTime())?new Intl.DateTimeFormat('en-GB',{timeZone:zone,...(dated?{month:'short',day:'2-digit'} as const:{}),hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(date):'Unknown';
}

export function OverviewImage({src,title}:{src:string;title:string}) {
  const [zoom,setZoom]=useState<{src:string;title:string}|null>(null);
  return <><button className="overview-image" aria-label={`Enlarge ${title}`} onClick={()=>setZoom({src,title})}><img src={src} alt={title}/></button>
    {zoom&&<FigureZoom title={zoom.title} onClose={()=>setZoom(null)} actions={<a href={zoom.src} target="_blank" rel="noreferrer">Original PNG</a>}><img src={zoom.src} alt={zoom.title}/></FigureZoom>}</>;
}

function Timeline({data,zone,onTrial}:{data:Json;zone:string;onTrial?:(shot:Json)=>void}) {
  const t0=Date.parse(data.window_start_utc)/1000,t1=Date.parse(data.window_end_utc)/1000;
  const x=(t:number)=>108+(t-t0)/(t1-t0)*660;
  const y=(row:number)=>30+row*165/(OUTCOMES.length-1);
  const ticks=timeTicks(t0,t1,520,zone);
  return <svg className="injection-timeline" viewBox="0 0 800 265" role="img" aria-label="Injection outcomes over the selected interval">
    {ticks.map(t=><g key={t}><line className="overview-guide" x1={x(t)} x2={x(t)} y1="18" y2="210"/><text x={x(t)} y="230" textAnchor="middle">{localStamp(t,zone,false)}</text></g>)}
    {OUTCOMES.map(([key,label],i)=><g key={key}><text x="97" y={y(i)+4} textAnchor="end">{label}</text><line className="overview-guide" x1="108" x2="768" y1={y(i)} y2={y(i)}/></g>)}
    <line className="overview-axis" x1="108" x2="768" y1="211" y2="211"/>
    {(data.trials??[]).map((shot:Json)=>{const [key,label,colour]=outcome(shot.outcome),row=OUTCOMES.findIndex(o=>o[0]===key);return <g key={shot.file_id} role={onTrial?'button':undefined} tabIndex={onTrial?0:undefined}
      aria-label={`${shot.file_id}, ${label}, ${localStamp(shot.inject_utc,zone)}`} onClick={onTrial?()=>onTrial(shot):undefined} onKeyDown={onTrial?e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onTrial(shot);}}:undefined}>
      <title>{`${shot.file_id} · ${label} · ${localStamp(shot.inject_utc,zone)} · beam ${shot.beam} · DM ${shot.dm??'unknown'}`}</title>
      <circle cx={x(Date.parse(shot.inject_utc)/1000)} cy={y(row)} r="9" fill="transparent"/>
      <circle cx={x(Date.parse(shot.inject_utc)/1000)} cy={y(row)} r="5" fill={colour} stroke="white" strokeWidth="1"/>
    </g>;})}
    <text x="438" y="256" textAnchor="middle">Time ({zone==='UTC'?'UTC':'OVRO local'})</text>
  </svg>;
}

export function InjectionPanel({data,zone}:{data:Json;zone:string}) {
  const [shot,setShot]=useState<Json|null>(null),[zoom,setZoom]=useState<{data:Json;zone:string}|null>(null);
  const c=data.counts??{},complete=data.status==='ok'&&data.counts_complete;
  const fraction=complete&&c.completed_fired>0?`${Math.round(100*c.recovered/c.completed_fired)}%`:null;
  return <>
    <div className="overview-panel-heading"><h3>Injection recovery</h3><button onClick={()=>setZoom({data,zone})}>Enlarge timeline</button></div>
    <div className="recovery-summary"><strong>{data.status==='unavailable'?'Unavailable':`${c.recovered??'N/A'} / ${c.completed_fired??'N/A'}`}</strong><span>recovered / completed fired{fraction&&<b>{fraction}</b>}</span></div>
    {data.status!=='ok'&&<Notice>{data.reason??'Injection counts are incomplete.'}</Notice>}
    <div className="recovery-counts">{OUTCOMES.slice(1).map(([key,label,colour])=><span key={key}><i style={{background:colour}}/>{label} <b>{data.status==='unavailable'?'N/A':c[key]??0}</b></span>)}</div>
    <button className="overview-image" aria-label="Enlarge injection recovery plot" onClick={()=>setZoom({data,zone})}><Timeline data={data} zone={zone}/></button>
    {data.status==='ok'&&!data.trials?.length&&<p className="overview-caption">No trials recorded in this interval. This is not a recovery measurement.</p>}
    <p className="overview-caption">{localStamp(data.window_start_utc,zone)} – {localStamp(data.window_end_utc,zone)} · click to enlarge, then select a trial for details</p>
    <div className="overview-panel-footer"><Link to="/injections">Injection diagnostics →</Link></div>
    {zoom&&<FigureZoom title="Injection recovery timeline" onClose={()=>setZoom(null)}><Timeline data={zoom.data} zone={zoom.zone} onTrial={s=>{setZoom(null);setShot({...s,...(zoom.data.recent??[]).find((r:Json)=>r.file_id===s.file_id)});}}/></FigureZoom>}
    {shot&&<FigureZoom title={`Injection ${shot.file_id}`} onClose={()=>setShot(null)} actions={<Link to="/review">Investigation queue →</Link>}><div className="injection-detail"><h3>{outcome(shot.outcome)[1]}</h3><p>{localStamp(shot.inject_utc,zone)} · {zone}</p><dl><dt>Beam</dt><dd>{shot.beam??'Unknown'}</dd><dt>DM (pc cm⁻³)</dt><dd>{shot.dm??'Unknown'}</dd><dt>Injected / recovered S/N</dt><dd>{shot.inject_snr??'Unknown'} / {shot.rec_snr??'Unknown'}</dd><dt>Matched cluster</dt><dd>{shot.matched_cluster??'Unknown'}</dd><dt>T1 trials</dt><dd>{shot.n_t1_trials??'Unknown'}</dd></dl><p>{shot.fail_reason||'No failure reason recorded.'}</p>{shot.n_t1_trials==null&&<p>Missing trial evidence is not zero trials.</p>}{shot.replay?.artifacts?.png?.available&&<p><a href={shot.replay.artifacts.png.url} target="_blank" rel="noreferrer">Saved synthetic replay PNG →</a><br/>Synthetic replay, not a recording of live recovery.</p>}</div></FigureZoom>}
  </>;
}

export function VisibilityPreview({catalog,t0,t1,zone}:{catalog:Json;t0:string;t1:string;zone:string}) {
  const [quantity,setQuantity]=useTabState('overview.quantity','amplitude_waterfall'),[product,setProduct]=useState<Json|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(true);
  const cacheKey='overview-plot:'+JSON.stringify([t0,t1,zone,quantity,catalog.current_layout]);
  const cached=readCache.peek<Json>(cacheKey)?.data;
  const shown=product;
  const updating=useDelayedBusy(busy);
  useEffect(()=>{
    let active=true;const controller=new AbortController();setBusy(true);setError('');
    const load=async()=>{
      if(active)setBusy(true);
      try {
        const saved=readCache.peek<Json>(cacheKey)?.data;
        if(saved){await prepareImages((saved.images??[]).map((im:Json)=>im.url),controller.signal);if(active){setProduct(saved);setError('');}return;}
        // The window starts at the newest layout change inside it; the caption shows the window drawn.
        const starts=(catalog.layouts??[]).map((l:Json)=>l.start!=null?l.start*1000:Date.parse(l.date+'T00:00:00Z'));
        const from=Math.max(Date.parse(t0),...starts.filter((ms:number)=>ms>Date.parse(t0)&&ms<=Date.parse(t1)));
        const start=from>Date.parse(t0)?new Date(from).toISOString():t0;
        const epoch=[...(catalog.layouts??[])].reverse().find((l:Json)=>(l.start!=null?l.start*1000:Date.parse(l.date+'T00:00:00Z'))<=from);
        const dated=epoch?await cachedApi('/api/science/catalog?layout_id='+encodeURIComponent(epoch.id),300000):catalog;
        const selection=new Set(dated.inspection_inputs??[]);
        const has=(p:number)=>(dated.inputs??[]).some((a:Json)=>a.packet_idx===p);
        const ref=dated.reference_pair;
        const pair=dated.baselines?.find((b:Json)=>selection.has(b.i)&&selection.has(b.j))
          ??(Array.isArray(ref)&&ref.length===2&&has(ref[0])&&has(ref[1])?{i:ref[0],j:ref[1]}:undefined);
        if(!pair)throw new Error(epoch?.provisional?'No reference baseline: antenna positions are not assigned on this map. Autocorrelations are on Visibilities.':'No reference pair available in this layout.');
        if(!active)return;
        const stations=[pair.i,pair.j].map(p=>dated.inputs.find((a:Json)=>a.packet_idx===p)?.station??`input ${p}`);
        const result=await readCache.read<Json>(cacheKey,async()=>{
          const result=await api('/api/science/render',{pairs:[[pair.i,pair.j]],t0:start,t1,fmin:390.625,fmax:484.375,kind:quantity,reference:'raw',resolution:'avg8',time_tz:zone,...(epoch?{layout_id:epoch.id}:{})});
          return {...result,quantity,zone,t0:start,t1,pairLabel:`${stations.join(' × ')}${pair.length_m!=null?` · ${pair.length_m.toFixed(2)} m ${pair.orientation}`:''}`,pair:[pair.i,pair.j]};
        },120000);
        await prepareImages((result.images??[]).map((im:Json)=>im.url),controller.signal);
        if(active){setProduct(result);setError('');}
      } catch(e) {if(active)setError((e as Error).message);throw e;}
      finally {if(active)setBusy(false);}
    };
    // This POST only renders a saved-data plot. Operational POSTs never use this loop.
    const stop=startReadLoop(load,{delay:cached?0:350});
    return()=>{active=false;controller.abort();stop();};
  },[catalog,t0,t1,zone,quantity,cacheKey]);
  const query=new URLSearchParams({view:'detail',t0:shown?.t0??t0,t1:shown?.t1??t1,time_tz:shown?.zone??zone,reference:'raw',kind:shown?.quantity??quantity,...(shown?.pair?{pairs:shown.pair.join(',')}:{})}).toString();
  return <><div className="overview-panel-heading"><h3>Visibility snapshot</h3><div className="overview-quantity" role="group" aria-label="Visibility quantity">{[['amplitude_waterfall','Amplitude'],['phase_waterfall','Phase']].map(([q,l])=><button key={q} className={quantity===q?'active':''} aria-pressed={quantity===q} onClick={()=>setQuantity(q)}>{l}</button>)}</div></div>
    {busy&&!shown&&<p className="overview-loading" role="status">Loading the reference baseline…</p>}{error&&<Notice>{error}</Notice>}
    {shown&&<><p className="overview-caption">{shown.pairLabel} · Raw · 8-channel averaged<br/>{localStamp(shown.t0,shown.zone)} – {localStamp(shown.t1,shown.zone)} <span className="refresh-status" role="status">{updating?'Updating…':''}</span></p>{(shown.images??[]).map((im:Json,i:number)=><OverviewImage key={i} src={im.url} title={shown.quantity==='phase_waterfall'?'Reference baseline phase':'Reference baseline dynamic spectrum'}/>)}<details className="overview-evidence"><summary>Figure details</summary>{(shown.warnings??[]).map((w:string)=><p key={w}>{w}</p>)}<p>One reference baseline; not a whole-array health test.</p><a href={shown.metadata_url} target="_blank" rel="noreferrer">Figure metadata</a></details></>}
    <div className="overview-panel-footer"><Link to={'/vis?'+query}>Visibilities →</Link></div>
  </>;
}
