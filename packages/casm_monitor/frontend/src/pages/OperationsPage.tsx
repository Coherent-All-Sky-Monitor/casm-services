import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Evidence, initialWindow, isoInput, Json, LOCAL, Notice, TimeWindow, TimeZone } from "../components/Workspace";
import {useCachedResource, useTabState} from '../components/CachedResource';
import {usePreparedView} from '../components/RefreshState';

import { InjectionPanel, localStamp, OverviewImage, VisibilityPreview } from "../components/OverviewPlots";
import { FigureZoom } from "../components/FigureZoom";
import { snapHealthLabel } from "../components/SnapHealth";
import { readBoards, readOnly, readOnlyLabel } from "../lib/snapLabels";
import { injectionRecovery } from "../components/injectionRecovery";
import { location, wiringLabel } from "../components/vis/ArrayPlots";
import { boards as boardsOf, type PolChoice } from "../components/vis/provisionalInputs";
import { antennaMap, clickAntenna, togglePair, type MapView } from "../components/vis/antennaMap";
import { VIS_DEFAULTS, visStateKey } from "../components/vis/visSelection";
import { ArrayMap, type MapInput } from "../components/vis/ArrayMap";
import { isPlaced, noPositions, rowName } from "../components/vis/stations";
import { ROLLING_POLL_MS, rollingQuery } from "../lib/rollingSearch";
// The photo is a site file served by the monitor. The thumbnail is 2x the
// 220 CSS px box; the dialog and link use the original.
const telescopePhoto="/api/site/telescope-photo";
const telescopeThumbnail="/api/site/telescope-photo?size=thumbnail";
import "../overview.css";

const activityImages=(value:Json)=>value.activity_plot_url?[value.activity_plot_url]:[];

type Health = "ok"|"late"|"silent"|"unknown"|"yellow"|"orange";
function useLive(url:string,period=30000) {
  return useCachedResource(url,period,{allowStale:false,staleAfter:120000});
}
function secondsSince(value:string|number|null|undefined,now:number) {if(value==null)return null;const t=typeof value==='number'?value*1000:Date.parse(value);return Number.isFinite(t)?Math.max(0,(now-t)/1000):null;}
function ageText(seconds:number|null) {return seconds==null?'Unknown':seconds<90?`${Math.round(seconds)} s`:`${Math.round(seconds/60)} min`;}
function Stat({title,value,note,status,label,to}:{title:string;value:string;note:string;status:Health;label:string;to:string}) {
  return <Link className={`overview-stat ${status}`} to={to}><span>{title}</span><strong>{value}</strong><small>{note}</small><b className="overview-status">{label}</b></Link>;
}

/** The antennas on the ground, and the way to the plots of the ones picked. */
function MappedArray({inputs,others}:{inputs:MapInput[];others:Json[]}) {
  const [picked,setPicked]=useState<string[]>([]),antennas=useMemo(()=>antennaMap(inputs)?.antennas??[],[inputs]);
  const [mode,setMode]=useTabState(visStateKey('mode'),VIS_DEFAULTS.mode),[view,setView]=useTabState(visStateKey('view'),VIS_DEFAULTS.view);
  const [,setSelected]=useTabState(visStateKey('selected'),VIS_DEFAULTS.selected),[reference,setReference]=useTabState(visStateKey('referenceInput'),VIS_DEFAULTS.referenceInput);
  const [,setPol]=useTabState<PolChoice>('vis.pol','both');
  // The same clicks on the Visibilities map, from every antenna shown.
  const open=()=>{
    if(!picked.length)return;
    let v:MapView={mode:'auto',view:mode==='cross'?'spectrum':view,selected:null,referenceInput:reference,pol:'both'};
    for(const name of picked)v={...v,...clickAntenna(antennas,v,name)};
    setMode(v.mode);setView(v.view);setSelected(v.selected);setReference(v.referenceInput);setPol(v.pol);
  };
  const idle=[...new Set(others.map(readOnlyLabel))].map(label=>`SNAP ${others.filter(b=>readOnlyLabel(b)===label).map(b=>b.slot??'?').join(', ')}: ${label}`);
  return <><div className="overview-panel-heading"><h3>Array</h3><span className="overview-now">{antennas.length} antennas · {inputs.filter(isPlaced).length} inputs</span></div>
    <ArrayMap inputs={inputs} zone={LOCAL} picked={picked} onPick={name=>setPicked(p=>togglePair(p,name))} hint={picked.length?'Click another antenna for the baseline.':'Click an antenna, or two for their baseline.'}/>
    {idle.length>0&&<p className="overview-caption">{idle.join(' · ')}</p>}
    <div className="overview-panel-footer"><Link to="/vis" onClick={open}>{picked.length?`Plots of ${picked.join(' × ')} →`:'Inspect inputs →'}</Link><Link to="/snaps">SNAPs →</Link></div>
  </>;
}

/** Provisional map without positions: the
 * correlated inputs by board, then boards read but not correlated (TX off,
 * spectra only); no deployed membership (the deployed weights belong to the
 * array before the rebuild). */
function ProvisionalArray({inputs,others}:{inputs:Json[];others:Json[]}) {
  const known=inputs as MapInput[],groups=boardsOf(known),mapped=!noPositions(known);
  if(mapped)return <MappedArray inputs={known} others={others}/>;
  return <><div className="overview-panel-heading"><h3>Array & calibration</h3><span className="overview-now">Now</span></div>
    <div className="overview-array-counts"><strong>{groups.length}</strong><span>boards</span><b>{inputs.length}</b><span>inputs</span></div>
    <ul className="overview-board-list">{groups.map(([slot,members])=><li key={slot}><strong>Slot {slot}</strong><span>{members[0]?.plank?`${members[0].plank} · `:''}{members.length} input{members.length===1?'':'s'}</span></li>)}
      {others.map(b=><li key={b.ip}><strong>Slot {b.slot??'?'}</strong><span>{readOnlyLabel(b)}</span></li>)}</ul>
    <div className="overview-panel-footer"><Link to="/vis">Inspect inputs →</Link><Link to="/snaps">SNAPs →</Link></div>
  </>;
}

function ArrayContext({catalog,observation,snaps}:{catalog:Json;observation:Json|null;snaps:Json|null}) {
  const inputs=catalog.inputs??[],known=observation?.deployment?.inspection_state==='complete';
  if(inputs.some((a:Json)=>a.provisional))return <ProvisionalArray inputs={inputs} others={(snaps?.boards??[]).filter(readOnly)}/>;
  const selected=new Set<number>(known?(observation?.layout?.points??[]).filter((p:Json)=>p.deployed===true).map((p:Json)=>p.packet_idx):[]);
  const rows=[...new Set<number>(inputs.map((a:Json)=>location(a as any).row))].sort((a,b)=>b-a);
  const [focus,setFocus]=useState<number|null>(null);
  const antenna=inputs.find((a:Json)=>a.packet_idx===focus),cal=catalog.transit_calibrations?.[0];
  return <><div className="overview-panel-heading"><h3>Array & calibration</h3><span className="overview-now">Now</span></div>
    <div className="overview-array-counts"><strong>{known?selected.size:'?'}</strong><span>beamforming</span><b>{inputs.length}</b><span>wired</span></div>
    <div className="overview-map" aria-label="Current station layout; north up, east right"><div className="overview-map-direction"><span>North ↑</span><span>East →</span></div><div className="overview-map-grid"><span/>{[1,2,3,4,5,6].map(c=><span key={c}>E{c}</span>)}{rows.map(row=><div className="overview-map-row" key={row}><span>{rowName(row)}</span>{[1,2,3,4,5,6].map(col=>{const a=inputs.find((i:Json)=>location(i as any).row===row&&location(i as any).col===col);return a?<button key={col} className={selected.has(a.packet_idx)?'beamforming':''} aria-pressed={focus===a.packet_idx} aria-label={`${a.station}, antenna ${a.antenna}${selected.has(a.packet_idx)?', beamforming':''}`} title={`${a.station} · ant ${a.antenna} · ${!known?'Membership unknown':selected.has(a.packet_idx)?'In deployed CB weights':'Other wired input'}`} onClick={()=>setFocus(a.packet_idx)}>{a.antenna}{selected.has(a.packet_idx)&&<small>BF</small>}</button>:<span className="overview-map-empty" key={col} title={`${rowName(row)}E${col}: no wired antenna`}>×</span>;})}</div>)}</div></div>
    <p className="overview-caption">Green / BF: beamforming · blue: other wired · × empty{!known?' · membership unknown':''}</p>
    <p className="overview-antenna-detail">{antenna?`${antenna.station} · ant ${antenna.antenna} · ${wiringLabel(antenna as any)}`:'Select an antenna for wiring details.'}</p>
    <div className="overview-panel-footer"><Link to="/vis">Inspect antennas →</Link><Link to="/cal">Calibration →</Link></div>
    <details className="overview-evidence"><summary>Calibration & configuration</summary><div className="overview-calibration"><span>Current ledger calibration</span><strong>{cal?.path?.split('/').pop()??'Unavailable'}</strong></div><p>Green follows the inspected nonzero payload of the latest recorded deployment, across all coherent beams. Visibilities and SNAPs default to this membership; layout intent is separate. Runtime readback is unverified.</p><Evidence value={{layout:catalog.current_layout,calibration:cal,deployment:observation?.deployment}}/></details>
  </>;
}

export default function OperationsPage() {
  const [photoOpen,setPhotoOpen]=useState(false);
  const [photoMissing,setPhotoMissing]=useState(false);
  const live=useLive('/api/observation'),search=useLive('/api/t1/status'),catalog=useCachedResource('/api/science/catalog',300000),snaps=useLive('/api/snap-workspace/health');
  const [now,setNow]=useState(Date.now()),[window,setWindow]=useTabState('overview.window',initialWindow),[zone,setZone]=useTabState('overview.zone',LOCAL),[rolling,setRolling]=useTabState('overview.rolling',true);
  const t0=isoInput(window.t0),t1=isoInput(window.t1),query=new URLSearchParams({t0,t1,time_tz:zone}).toString();
  useEffect(()=>{const timer=globalThis.setInterval(()=>{if(!document.hidden)setNow(Date.now());},10000);return()=>globalThis.clearInterval(timer);},[]);
  useEffect(()=>{if(!rolling)return;const update=()=>{if(!document.hidden&&Date.now()-Date.parse(isoInput(window.t1))>=120000)setWindow(initialWindow());};update();const timer=globalThis.setInterval(update,30000);return()=>globalThis.clearInterval(timer);},[rolling,window.t1,setWindow]);
  const {data:history,error:historyError}=useCachedResource('/api/observation/injections?'+query,0,{maxAge:120000,debounce:150,keepPrevious:rolling});
  const {data:loadedActivity,error:activityReadError}=useCachedResource('/api/t1?compact=true&activity_only=true&'+(rolling?rollingQuery(zone):query),rolling?ROLLING_POLL_MS:0,{maxAge:rolling?ROLLING_POLL_MS:120000,debounce:150,keepPrevious:rolling});
  const {shown:activity,error:activityImageError}=usePreparedView(loadedActivity,activityImages);
  const activityError=activityReadError||activityImageError;
  const data=live.data,inj=data?.injections,c=inj?.counts??{};
  const liveAge=secondsSince(data?.clock?.utc,now),stateAge=secondsSince(data?.observation?.state?.observed_at,now),state=data?.observation?.state?.value;
  const obsHealth:Health=live.error?'late':stateAge==null||state==null?'unknown':stateAge>120?'late':state==='running'?'ok':state==='off'?'silent':state==='partial'?'late':'unknown';
  const obsLabel=({running:'Running',off:'Off',partial:'Partially running',unknown:'Unknown'} as Record<string,string>)[state]??'Unknown';
  const streams:Json[]=search.data?.streams??[],tickAge=secondsSince(search.data?.ledger?.last_tick_unix,now);
  const searchFresh=!search.error&&tickAge!=null&&tickAge<=120,healthy=streams.filter(s=>s.status==='ok').length;
  const searchHealth:Health=search.error?'late':!streams.length||tickAge==null?'unknown':!searchFresh?'late':streams.some(s=>s.status==='silent')?'silent':streams.some(s=>s.status==='late')?'late':healthy===8?'ok':'unknown';
  const failures=c.fire_failed??0,injFresh=!live.error&&liveAge!=null&&liveAge<=120;
  const {health:recoveryHealth,label:recoveryLabel}=injectionRecovery(inj,injFresh);
  const vis=data?.observation?.vis_age,visMeasureAge=secondsSince(vis?.observed_at,now);
  const visAge=typeof vis?.value==='number'&&visMeasureAge!=null?vis.value+visMeasureAge:null;
  const visHealth:Health=live.error?'late':visAge==null?'unknown':visAge>600?'late':'ok';
  const snapState=(key:string)=>snaps.error?'unknown':snaps.data?.[key]?.state??'unknown';
  const snapTone=(key:string):Health=>snapState(key)==='ok'?'ok':snapState(key)==='warning'?'yellow':snapState(key)==='attention'?(key==='timing'?'silent':'late'):'unknown';
  const alerts:{text:string;to:string}[]=[];
  if((data||live.error)&&obsHealth!=='ok')alerts.push({text:live.error?'Live observation refresh failed.':stateAge==null?'Observation state unavailable.':stateAge>120?'Observation state is stale.':`Observation state: ${state??'unknown'}.`,to:'/readiness'});
  if((search.data||search.error)&&searchHealth!=='ok')alerts.push({text:!searchFresh?'Search status unavailable or stale.':`${8-healthy} search streams need checking.`,to:'/search'});
  if(inj?.status==='ok'&&injFresh&&(recoveryHealth==='yellow'||recoveryHealth==='silent'))alerts.push({text:`Last 24 h: ${c.recovered??0} recovered · ${c.missed_t1??0} T1 misses · ${c.missed_t2??0} T2 misses · ${failures} firing failures.`,to:'/injections'});
  if((data||live.error)&&recoveryHealth==='unknown')alerts.push({text:inj?.status==='unavailable'?'Injection ledger unavailable.':'No completed injection trials in the last 24 h.',to:'/injections'});
  if(data&&visHealth!=='ok')alerts.push({text:`Cached visibility age: ${ageText(visAge)}.`,to:'/vis'});
  return <div className="workspace-page overview-page">
    <div className="overview-heading">
      <div className="overview-heading-copy"><h2>Overview</h2><p className="overview-observation-id"><span>Observation</span><strong>{obsHealth==='silent'?'No active observation':data?.observation?.id==='none'?'Unknown':data?.observation?.id??'unknown'}</strong></p>
        <div className="overview-clocks" aria-label="Observation clocks">{[LOCAL,'UTC'].map(tz=><div className="overview-clock" key={tz}><span>{tz===LOCAL?'OVRO local time':'Universal time · UTC'}</span><time dateTime={data?.clock?.utc}>{data?localStamp(data.clock.utc,tz):'Loading…'}</time><small>{tz===LOCAL?'Big Pine, California':'Coordinated Universal Time'}</small></div>)}<div className="overview-clock overview-clock--sidereal"><span>Local sidereal time · LST</span><time>{data?.clock?.lst??'Loading…'}</time><small>Owens Valley Radio Observatory</small></div></div>
      </div>
      {!photoMissing&&<button className="overview-photo" aria-label="Enlarge CASM telescope photo" onClick={()=>setPhotoOpen(true)}>
        <img src={telescopeThumbnail} width="440" height="330" alt="Coherent All Sky Monitor antennas at Owens Valley Radio Observatory" loading="lazy" decoding="async" onError={()=>setPhotoMissing(true)}/>
        <span>CASM <span aria-hidden="true">↗</span></span>
      </button>}
    </div>
    {photoOpen&&<FigureZoom title="Coherent All Sky Monitor (CASM)" onClose={()=>setPhotoOpen(false)} actions={<><span>Owens Valley Radio Observatory · Big Pine, California</span><a href={telescopePhoto} target="_blank" rel="noreferrer">Original photo</a></>}><img src={telescopePhoto} width="4032" height="3024" alt="Coherent All Sky Monitor antennas at Owens Valley Radio Observatory"/></FigureZoom>}
    <div className="overview-section-label"><span>Live snapshot · Now <span className="refresh-status" role="status">{live.updating||search.updating||snaps.updating?'Updating…':''}</span></span><span>Checked every 30 s while visible</span></div>
    <section className="overview-stats" aria-label="Live status">
      <Stat title="Observation" value={live.error||stateAge==null||stateAge>120?'Unknown':obsLabel} note={`State checked ${ageText(stateAge)} ago`} status={obsHealth} label={obsHealth==='ok'?'Running':obsHealth==='late'?'Check status':obsHealth==='silent'?'Observation off':'Unknown'} to="/readiness"/>
      <Stat title="Search streams" value={searchFresh?`${healthy} / 8`:'Unknown'} note="Streams with recent gulp evidence" status={searchHealth} label={searchHealth==='ok'?'All reporting':searchHealth==='late'?'Late / stale':searchHealth==='silent'?'Stream silent':'Unknown'} to="/search"/>
      <Stat title="Injection recovery · last 24 h" value={inj&&inj.status!=='unavailable'?`${c.recovered} / ${c.completed_fired}`:'Unavailable'} note="Recovered / completed fired trials" status={recoveryHealth} label={recoveryLabel} to="/injections"/>
      <Stat title="Visibility data age" value={ageText(visAge)} note="Newest cached visibility · fresh ≤ 10 min" status={visHealth} label={visHealth==='ok'?'Recent data':visHealth==='late'?'Stale / check':'Unknown'} to="/vis"/>
      <Stat title="SNAP streaming" value={snaps.data&&!snaps.error?`${snaps.data.streaming.ok} / ${snaps.data.streaming.total}`:'Unknown'} note={`${readBoards(snaps.data)} · changing correlator data`} status={snapTone('streaming')} label={snapHealthLabel(snapState('streaming'))} to="/snaps"/>
      <Stat title="SNAP PPS timing" value={snaps.data&&!snaps.error?`${(snaps.data.timing??snaps.data.pps).ok} / ${snaps.data.pps.total}`:'Unknown'} note={`${readBoards(snaps.data,'pps')} · within accepted offset range`} status={snapTone(snaps.data?.timing?'timing':'pps')} label={snapState(snaps.data?.timing?'timing':'pps')==='ok'?'Within tolerance':snapHealthLabel(snapState(snaps.data?.timing?'timing':'pps'))} to="/snaps"/>
    </section>
    {alerts.length>0&&<section className="overview-attention" aria-label="Needs attention"><strong>Needs attention</strong>{alerts.map(a=><Link key={a.text} to={a.to}>{a.text} →</Link>)}</section>}
    <section className="overview-controls"><div className="overview-control-line"><strong>{rolling?'Rolling 24 hours':'Historical interval'}</strong><span>{localStamp(t0,zone)} – {localStamp(t1,zone)}</span><div className="overview-history-actions"><TimeZone value={zone} onChange={setZone}/><button className={rolling?'active':''} onClick={()=>{setRolling(true);setWindow(initialWindow());}}>Live · rolling 24 h</button></div></div>
      <details><summary>Change history interval</summary><TimeWindow value={window} timeZone={zone} onChange={w=>{setRolling(false);setWindow(w);}}/></details><p>{rolling?'History plots refresh every 2 min.':'History is paused.'} Live status and configuration remain current.</p>
    </section>
    <div className="overview-main-grid"><section className="overview-panel overview-injections" aria-label="Injection recovery history">{historyError&&<Notice>{historyError}{history?' Showing the last successful interval.':''}</Notice>}{history?<InjectionPanel data={history} zone={zone}/>:!historyError&&<p className="overview-loading">Loading injection history…</p>}</section>
      <section className="overview-panel overview-array">{catalog.data?<ArrayContext catalog={catalog.data} observation={live.error||catalog.error?null:data} snaps={snaps.error?null:snaps.data}/>:<Notice>{catalog.error||'Loading array configuration…'}</Notice>}{catalog.error&&catalog.data&&<Notice>Configuration refresh failed; the map may be stale.</Notice>}</section></div>
    <div className="overview-diagnostics"><section className="overview-panel overview-search"><div className="overview-panel-heading"><h3>Search activity</h3><span>8 streams</span></div>
      {activityError&&<Notice>{activityError}</Notice>}{!activity&&!activityError&&<p className="overview-loading">Loading search activity…</p>}
      {activity&&<>{activity.activity_plot_url?<OverviewImage src={activity.activity_plot_url} title="Search activity"/>:<Notice>Search figure unavailable.</Notice>}{activity.status==='partial'&&<Notice>{activity.reason}</Notice>}</>}
      <div className="overview-panel-footer"><span>Purple: counts · red strips: cap warnings</span><Link to={'/search?'+(activity?new URLSearchParams({t0:activity.t0,t1:activity.t1,time_tz:activity.time_tz}):query)}>Search (T1) →</Link></div>
    </section><section className="overview-panel overview-visibility">{catalog.data?<VisibilityPreview catalog={catalog.data} t0={t0} t1={t1} zone={zone}/>:<Notice>{catalog.error||'Loading visibility context…'}</Notice>}</section></div>
    <details className="overview-records"><summary>Observation records</summary><Evidence value={{observation:data?.observation,injection_ledger:inj?.source,history_complete:history?.counts_complete,history_start:history?.window_start_utc,history_end:history?.window_end_utc,search_ledger:search.data?.ledger}}/><Link to="/cands">Candidates →</Link></details>
  </div>;
}
