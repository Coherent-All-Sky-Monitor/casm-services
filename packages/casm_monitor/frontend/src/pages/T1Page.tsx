import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { FigureZoom } from "../components/FigureZoom";
import { initialWindow, isoInput, Json, Notice, TimeWindow, TimeZone, LOCAL } from "../components/Workspace";
import {useCachedResource, useTabState} from '../components/CachedResource';
import {localStamp} from '../components/OverviewPlots';
import "../search.css";
import {useDelayedBusy,usePreparedView} from '../components/RefreshState';
import {SearchConfiguration} from '../components/SearchConfiguration';
import {SearchOverview,SearchPlot,searchPanelTitles} from '../components/SearchPlot';
import type {SearchPanel} from '../components/searchHoverModel';
import {ROLLING_POLL_MS,rollingQuery} from '../lib/rollingSearch';

const searchImages=(data:Json)=>[data.plot_url??`/api/t1/plot.png?${new URLSearchParams({t0:data.t0,t1:data.t1,time_tz:data.time_tz})}`];

function ageText(seconds: number | null | undefined) {
  if (seconds == null) return "no gulps";
  if (seconds < 90) return `${Math.round(seconds)} s`;
  if (seconds < 5400) return `${Math.round(seconds/60)} min`;
  return `${(seconds/3600).toFixed(1)} h`;
}

const STREAM_STATUS_LABEL: Record<string,string> = {ok:"OK",late:"Late",silent:"Silent",unknown:"Unknown"};

export default function T1Page() {
  const [params]=useSearchParams();
  const selectionKey='search.'+params.toString();
  const [window,setWindow]=useTabState(selectionKey+'.window',()=>{
    const t0=Date.parse(params.get('t0')??''),t1=Date.parse(params.get('t1')??'');
    return Number.isFinite(t0+t1)&&t1>t0?{t0:new Date(t0).toISOString().slice(0,-1),t1:new Date(t1).toISOString().slice(0,-1)}:initialWindow();
  });
  const [zone,setZone]=useTabState(selectionKey+'.zone',params.get('time_tz')==='UTC'?'UTC':LOCAL),[rolling,setRolling]=useTabState(selectionKey+'.rolling',!params.has('t0'));
  const [zoom,setZoom]=useState<{url:string;query:string;data:Json;panel?:SearchPanel['kind']}|null>(null);
  const requested=new URLSearchParams({t0:isoInput(window.t0),t1:isoInput(window.t1),time_tz:zone}).toString();
  const {data:loaded,error:readError,busy:reading,refresh:load}=useCachedResource('/api/t1?'+(rolling?rollingQuery(zone):requested),rolling?ROLLING_POLL_MS:0,{maxAge:rolling?ROLLING_POLL_MS:300000,debounce:150,keepPrevious:rolling});
  const {shown:data,preparing,error:imageError}=usePreparedView(loaded,searchImages);
  const busy=reading||preparing,updating=useDelayedBusy(busy),error=readError||imageError;
  const status=useCachedResource('/api/t1/status',30000,{allowStale:false,staleAfter:120000});
  useEffect(()=>{if(!rolling)return;const update=()=>{if(!document.hidden&&Date.now()-Date.parse(isoInput(window.t1))>=300000)setWindow(initialWindow());};update();const timer=globalThis.setInterval(update,30000);return()=>globalThis.clearInterval(timer);},[rolling,window.t1,setWindow]);
  const query=data?new URLSearchParams({t0:data.t0,t1:data.t1,time_tz:data.time_tz}).toString():requested;
  const statusFresh=!status.error&&status.data?.ledger?.last_tick_unix!=null&&Date.now()/1000-status.data.ledger.last_tick_unix<=120;
  const streams:Json[]=(status.data?.streams??data?.streams??[]).map((s:Json)=>({...data?.streams?.find((p:Json)=>p.stream===s.stream),...s,status:statusFresh?s.status:'unknown'}));
  const capHits=streams.reduce((sum,s)=>sum+(s.cap_hits_last_hour??0),0);
  const capStreams=streams.filter(s=>(s.cap_hits_last_hour??0)>0).length;
  const plotUrl=data?.plot_url??`/api/t1/plot.png?${query}`;
  return <div className="workspace-page search-t1-page">
    <div className="page-heading"><h2>Search (T1)</h2><p className="muted">Hella · 8 streams · 64 beams per stream</p></div>
    <div className="search-top-grid"><SearchConfiguration/><div className="control-surface">
      <div className="field-row"><TimeZone value={zone} onChange={setZone}/><button onClick={()=>{setRolling(true);setWindow(initialWindow());}}>Live · rolling 24 h</button><span>{rolling?"Updates every 5 minutes":"Historical interval"}</span></div>
      <TimeWindow value={window} timeZone={zone} onChange={w=>{setRolling(false);setWindow(w);}}/>
      <button className="primary" disabled={busy} onClick={load}>Inspect interval</button><span className="refresh-status" role="status">{updating?'Updating…':''}</span>
    </div></div>
    {error&&<Notice>{error}</Notice>}
    {status.error&&<Notice>Stream status refresh failed. Current state is unknown.</Notice>}
    {streams.length>0&&<>
      <section className="stream-strip" aria-label="Stream status">{streams.map((s:Json)=><article key={s.stream} className={`stream-cell ${s.status}`} aria-label={`Stream ${s.stream}`}>
        <header className="stream-heading"><h3>Stream {s.stream}</h3><span className="stream-node">{s.node}</span></header>
        <div className="stream-age"><span className="stream-label">Last gulp</span><div className="stream-reading">
          <strong>{ageText(s.last_gulp_age_s)}</strong><span className="stream-status">{STREAM_STATUS_LABEL[s.status]??"Unknown"}</span>
        </div></div>
        <dl className="stream-metrics">
          <div><dt>Gulps/h</dt><dd title="Observed / expected gulps in the last hour">{s.gulps_last_hour??'…'}<span className="stream-expected"> / {s.expected_gulps_per_hour==null?'…':Math.round(s.expected_gulps_per_hour)}</span></dd></div>
          <div><dt>Empty gulps</dt><dd>{s.empty_fraction_last_hour==null?"n/a":`${Math.round(100*s.empty_fraction_last_hour)}%`}</dd></div>
        </dl>
      </article>)}</section>
      <p className="muted strip-note">{status.data?.ledger?.last_tick_unix?`Ages are as of the log read ${ageText(Math.max(0,Date.now()/1000-status.data.ledger.last_tick_unix))} ago.`:'Checking the latest log read…'}</p>
    </>}
    {data&&<>
      {(data.truncated||data.status==='unavailable')&&<Notice>{data.reason??'Search counts are incomplete for this interval.'}</Notice>}
      <figure className="plot-surface">
        <figcaption>Stream, beam and DM candidate counts · {localStamp(data.t0,data.time_tz)} – {localStamp(data.t1,data.time_tz)} · {data.time_tz==="UTC"?"UTC":"OVRO local (PDT/PST)"} · drag a rectangle to zoom · hover for values · ↗ to enlarge</figcaption>
        <SearchOverview data={data} url={plotUrl} selection={`${zone}/${rolling?'live':requested}`} onExpand={(saved,url,panel)=>setZoom({url,panel,data:saved,query:new URLSearchParams({t0:saved.t0,t1:saved.t1,time_tz:saved.time_tz}).toString()})}/>
        <button type="button" aria-label="Enlarge Search (T1) plots" onClick={()=>setZoom({url:plotUrl,query,data})}>Expand all panels</button>
        <div className="plot-actions"><a download href={plotUrl}>Download PNG</a><Link to={`/vis?${query}`}>Inspect these times in visibilities</Link></div>
      </figure>
      <section className="control-surface"><p>Cap hits last hour: {capHits} across {capStreams} streams</p>
        <p className="muted">Coverage: {data.ledger?.status??"unknown"} · {data.ledger?.rows_in_window??0} recorded gulps in this interval</p>
      </section>
    </>}
    {!data&&!busy&&<div className="empty-science"><h3>Start with the interval that needs attention</h3><p>Eight streams, 64 beams each. Empty gulps show that a stream ran; no recorded gulps means missing liveness evidence.</p></div>}
    {zoom&&<FigureZoom title={zoom.panel?`${searchPanelTitles[zoom.panel]} · Hella`:'Search (T1) · Hella'} onClose={()=>setZoom(null)} actions={<>
      <a href={zoom.url} target="_blank" rel="noreferrer">Open original PNG ↗</a><a download href={zoom.url}>Download PNG</a>
      <Link to={`/vis?${zoom.query}`}>Inspect these times in visibilities</Link>
    </>}><SearchPlot data={zoom.data} url={zoom.url} panel={zoom.panel}/></FigureZoom>}
  </div>;
}
