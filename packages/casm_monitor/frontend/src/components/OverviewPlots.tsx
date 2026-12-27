import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { FigureZoom } from "./FigureZoom";
import { api, Json, Notice } from "./Workspace";
import { timeTicks } from "./vis/PlotTicks";
import {cachedApi,useTabState} from './CachedResource';
import {readCache} from '../lib/readCache';
import {prepareImages,useDelayedBusy} from './RefreshState';
import {startReadLoop} from '../lib/readLoop';
import {InlinePlot} from './PlotRange';
import {DynamicSpectrum,type Quantity} from './vis/ArrayPlots';
import {useStripWaterfalls} from './vis/useStripWaterfalls';
import {referenceBaseline,STRIP_WINDOW_H,type ReferenceBaseline} from './overviewReference';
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

type PreviewProps={reference:ReferenceBaseline;t1:string;zone:string;quantity:string};
const plotTitle=(quantity:string)=>quantity==='phase_waterfall'?'Reference baseline phase':'Reference baseline dynamic spectrum';
const NOTE='One reference baseline; not a whole-array health test.';

/** Every native channel, drawn from the strips the Visibilities page uses: a
 * refresh reads only the newest one, and all browsers share the server's copies. */
function NativePreview({reference,t1,zone,quantity}:PreviewProps) {
  const [expanded,setExpanded]=useState(false);
  const [target,other]=reference.pair,shownQuantity:Quantity=quantity==='phase_waterfall'?'phase':'amp';
  const candidate=useMemo(()=>{
    const end=Date.parse(t1)/1000,hours=Math.min(STRIP_WINDOW_H,Math.max(.1,(end-Date.parse(reference.start)/1000)/3600));
    return {data:{mode:'cross',reference:'raw',reference_input:other,t1:end},quantity:shownQuantity,view:'dynamic',powerScale:'linear',
      hours:String(Number(hours.toFixed(4))),band:[390.625,484.375]};
  },[reference,t1,shownQuantity]);
  const {shown,status,error,retry}=useStripWaterfalls(candidate,[target],false,undefined,false,{aside:true});
  const table=shown?.strips.rev.m,panel=shown?.strips.panels.get(target);
  const axes=useMemo(()=>table&&{freq_mhz:table.freq_mhz,t0:table.times[table.first],t1:table.times[table.times.length-1],integration_s:table.integration_s},[table]);
  if(!table||!panel||!axes)return error?<Notice>{error} <button onClick={retry}>Try again</button></Notice>:<p className="overview-loading" role="status">Loading the reference baseline…</p>;
  const plot=(fine:boolean)=><DynamicSpectrum strip={panel} data={axes} zone={zone} quantity={shown.quantity} fine={fine}/>;
  const title=plotTitle(quantity);
  return <>{error&&<Notice>{error} <button onClick={retry}>Try again</button></Notice>}
    <p className="overview-caption">{reference.label} · Raw · {axes.freq_mhz.length.toLocaleString('en-US')} channels<br/>{localStamp(axes.t0,zone)} – {localStamp(axes.t1,zone)} <span className="refresh-status" role="status">{status}</span></p>
    <InlinePlot key={quantity} onExpand={()=>setExpanded(true)}>{plot(false)}</InlinePlot>
    {expanded&&<FigureZoom title={`${title} · ${reference.label}`} onClose={()=>setExpanded(false)}>{plot(true)}</FigureZoom>}
    <p className="overview-caption">{NOTE}</p></>;
}

/** Windows longer than a day, or older than the native cache: the server draws the 8-channel averages. */
function AveragedPreview({reference,t1,zone,quantity}:PreviewProps) {
  const {pair,start,layoutId}=reference;
  const cacheKey='overview-plot:'+JSON.stringify([pair,start,t1,zone,quantity,layoutId]);
  const [shown,setProduct]=useState<Json|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(true);
  const updating=useDelayedBusy(busy);
  useEffect(()=>{
    let active=true;const controller=new AbortController();setBusy(true);setError('');
    const load=async()=>{
      if(active)setBusy(true);
      try {
        const saved=readCache.peek<Json>(cacheKey)?.data;
        const result=saved??await readCache.read<Json>(cacheKey,async()=>({
          ...await api('/api/science/render',{pairs:[pair],t0:start,t1,fmin:390.625,fmax:484.375,kind:quantity,reference:'raw',resolution:'avg8',time_tz:zone,...(layoutId?{layout_id:layoutId}:{})}),
          quantity,zone,t0:start,t1,label:reference.label}),120000);
        await prepareImages((result.images??[]).map((im:Json)=>im.url),controller.signal);
        if(active){setProduct(result);setError('');}
      } catch(e) {if(active)setError((e as Error).message);throw e;}
      finally {if(active)setBusy(false);}
    };
    // This POST only renders a saved-data plot. Operational POSTs never use this loop.
    const stop=startReadLoop(load,{delay:readCache.peek(cacheKey)?0:350});
    return()=>{active=false;controller.abort();stop();};
  },[cacheKey]);
  return <>{busy&&!shown&&<p className="overview-loading" role="status">Loading the reference baseline…</p>}{error&&<Notice>{error}</Notice>}
    {shown&&<><p className="overview-caption">{shown.label} · Raw · 8-channel averaged<br/>{localStamp(shown.t0,shown.zone)} – {localStamp(shown.t1,shown.zone)} <span className="refresh-status" role="status">{updating?'Updating…':''}</span></p>
      {(shown.images??[]).map((im:Json,i:number)=><OverviewImage key={i} src={im.url} title={plotTitle(shown.quantity)}/>)}
      <details className="overview-evidence"><summary>Figure details</summary><p>Native channels are kept for a few days. Choose a recent window of 24 h or less to see them.</p>{(shown.warnings??[]).map((w:string)=><p key={w}>{w}</p>)}<p>{NOTE}</p><a href={shown.metadata_url} target="_blank" rel="noreferrer">Figure metadata</a></details></>}
  </>;
}

export function VisibilityPreview({catalog,t0,t1,zone}:{catalog:Json;t0:string;t1:string;zone:string}) {
  const [quantity,setQuantity]=useTabState('overview.quantity','amplitude_waterfall');
  // The window and its baseline change together, so a refresh never draws a new window with the old pair.
  const [view,setView]=useState<{reference:ReferenceBaseline;t1:string}|null>(null),[error,setError]=useState('');
  useEffect(()=>{
    let active=true;
    referenceBaseline(catalog,t0,t1,id=>cachedApi('/api/science/catalog?layout_id='+encodeURIComponent(id),300000))
      .then(reference=>{if(active){setView({reference,t1});setError('');}},e=>{if(active){setView(null);setError((e as Error).message);}});
    return()=>{active=false;};
  },[catalog,t0,t1]);
  const reference=view?.reference;
  const query=new URLSearchParams({view:'detail',t0:reference?.start??t0,t1:view?.t1??t1,time_tz:zone,reference:'raw',kind:quantity,...(reference?{pairs:reference.pair.join(',')}:{})}).toString();
  const Preview=reference?.native?NativePreview:AveragedPreview;
  return <><div className="overview-panel-heading"><h3>Visibility snapshot</h3><div className="overview-quantity" role="group" aria-label="Visibility quantity">{[['amplitude_waterfall','Amplitude'],['phase_waterfall','Phase']].map(([q,l])=><button key={q} className={quantity===q?'active':''} aria-pressed={quantity===q} onClick={()=>setQuantity(q)}>{l}</button>)}</div></div>
    {error&&<Notice>{error}</Notice>}{view?<Preview reference={view.reference} t1={view.t1} zone={zone} quantity={quantity}/>:!error&&<p className="overview-loading" role="status">Loading the reference baseline…</p>}
    <div className="overview-panel-footer"><Link to={'/vis?'+query}>Visibilities →</Link></div>
  </>;
}
