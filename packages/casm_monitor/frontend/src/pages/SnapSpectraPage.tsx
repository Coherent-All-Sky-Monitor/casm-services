import { Component, ReactNode, useEffect, useMemo, useRef, useState } from 'react';
import { api, Json, Notice, stamp } from '../components/Workspace';
import {useCachedResource, useTabState} from '../components/CachedResource';
import { FigureZoom } from '../components/FigureZoom';
import { SnapPlot, SnapTrend } from '../components/SnapPlot';
import { dbOffset, snapRange, SNAP_REFERENCE_POWER } from '../components/snapPower';
import { SnapHealth, snapReadCadence } from '../components/SnapHealth';
import { SnapPlayback, PlaybackInput } from '../components/SnapPlayback';
import {useSnapHistoryAhead} from '../components/SnapHistoryAhead';
import { SpectrumClocks } from '../components/SpectrumClocks';
import {PowerScale,linearPowerRange,powerLabel} from '../components/powerScale';
import {PowerScaleControl} from '../components/PowerScaleControl';
import {dbToLinear} from '../lib/spectrumUtils';
import {ChangeEvidence, previousSnapshot, SavedReadPicker, snapDay, SnapChanges, SnapSnapshot, snapshotForRead, snapshotUrl, useSnapResource} from '../components/SnapHistory';
import '../snap-spectra.css';
import {SnapReadSchedule} from '../components/SnapReadSchedule';
import {CasmLoadingFact} from '../components/CasmLoadingFact';
import {InlinePlot} from '../components/PlotRange';
import {LIVE_SPECTRA_URL, liveRefresh} from '../lib/snapLiveSpectra';
import {boardSpectrum} from '../lib/spectrumCodes';
import {location as stationAt,rowName} from '../components/vis/stations';
import {boardHeading, inputSubtitle, inputTitle, notReadLine, provisionalLine} from '../lib/snapLabels';

type Input = {key:string;ip:string;snap:number;slot:string|null;adc:number;station:string|null;antenna:number|null;functional:boolean;show_by_default?:boolean;packet_idx:number|null;board:Json;beamforming:boolean|null;label?:string|null;wiring?:string|null};
/** Inputs without a station name (an outrigger, an unwired ADC) come after every row. */
const location=(i:Input)=>/[NSC]\d+E\d+/.test(i.station??'')?stationAt(i):{row:-Infinity,col:-1};
const useSelection=<T,>(key:string,initial:T)=>useTabState('snaps.'+key,initial);

function Expanded(props:{input:Input;frame:Json;reference:Json|null;days:number;range:[number,number];powerReference:number;onClose:()=>void;onPick:(id:number,ts:number)=>void;historical:boolean;powerScale:PowerScale;onPowerScale:(scale:PowerScale)=>void}) {
  const {days,powerReference,onClose,onPick,historical,powerScale,onPowerScale}=props;
  // Explicit saved-read/scale changes replace the inspection; hourly refresh does not.
  const {input,frame,reference,range}=useMemo(()=>props,[props.input.key,historical,historical?props.input.board.ts:0,powerScale]);
  const end=historical&&input.board.ts?`&at=${(Math.floor(input.board.ts/86400)+1)*86400-1}&archive=true`:'';
  const {data:loadedTrend,error}=useSnapResource(`/api/snap-workspace/spectra-trend?ip=${encodeURIComponent(input.ip)}&adc=${input.adc}&days=${days}${end}`,0);
  const data=loadedTrend?.days===days&&loadedTrend?.ip===input.ip&&loadedTrend?.adc===input.adc?loadedTrend:null;
  const powers:number[]=(data?.points??[]).map((p:Json)=>p.power_db).filter((v:number|null)=>v!==null&&Number.isFinite(v)).map((v:number)=>powerScale==='linear'?dbToLinear(v)!:v+dbOffset(powerReference));
  const trendRange:[number,number]=powerScale==='linear'?linearPowerRange(powers):powers.length?[Math.floor(Math.min(...powers)/5)*5-2.5,Math.ceil(Math.max(...powers)/5)*5+2.5]:range;
  return <FigureZoom title={input.board.before_rewire?`${input.ip} · ADC ${input.adc} · before the rebuild`:input.label?`${input.label} · F-engine ${input.snap}`:`${input.station??'Unwired input'} · SNAP ${input.snap} ${input.slot?`SLOT ${input.slot} `:''}ADC ${input.adc}`} onClose={onClose} controls={<PowerScaleControl value={powerScale} onChange={onPowerScale}/> }>
    <div className="snap-expanded"><SpectrumClocks at={input.board.ts} lst={input.board.lst}/>
      {reference&&<p className="snap-comparison-caption">Blue: {stamp(input.board.ts)} · orange dashed: {reference.ts?stamp(reference.ts):'No comparison read for this board'}{reference.ts&&input.board.ts&&reference.eq_epoch!==input.board.eq_epoch?' · EQ/FFT settings differ':''}</p>}
      <SnapPlot freq={frame.freq_mhz} values={boardSpectrum(frame,input.board,input.adc)} reference={boardSpectrum(frame,reference,input.adc)} range={range} powerReference={powerReference} powerScale={powerScale}/>
      <h4>Full-band power · {days}-day history</h4><p>Mean power across all 4096 channels · {powerScale==='db'?'dB':'native power'} · click a point to open its spectrum</p>
      {data?.history_start&&<p className="muted">History since {stamp(data.history_start)}</p>}
      {data?.rewired&&<p className="muted">{data.rewired.note} The dashed purple line marks the rebuild.</p>}
      {error?<Notice>{error}</Notice>:data?<><SnapPlot freq={[]} values={null} trend={data as SnapTrend} range={trendRange} powerReference={powerReference} powerScale={powerScale} selectedAt={input.board.ts} onSelect={onPick}/><p>{data.points.length} saved reads · {data.points.filter((p:Json)=>p.power_db===null).length} incomplete / zero-power samples</p></>:<><p>Reading saved history…</p><CasmLoadingFact/></>}
    </div>
  </FigureZoom>;
}

/** Keeps its content as it was while `held`: the page under the full-window
 * History player is not drawn again for each of its changes. */
class Held extends Component<{held:boolean;children:ReactNode}>{
  shouldComponentUpdate(next:{held:boolean}){return !next.held;}
  render(){return this.props.children;}
}

export default function SnapSpectraPage() {
  const [layout,setLayout]=useSelection('layout','snap'),[scope,setScope]=useSelection('scope','beamforming'),[overrides,setOverrides]=useSelection<Record<string,boolean>>('overrides',{}),[expanded,setExpanded]=useState<string|null>(null);
  const days=30,powerReference=SNAP_REFERENCE_POWER;
  const [powerScale,setPowerScale]=useSelection<PowerScale>('powerScale','db');
  const [mode,setMode]=useSelection<'live'|'history'>('mode','live'),[selected,setSelected]=useSelection<SnapSnapshot|null>('selected',null);
  const [comparing,setComparing]=useSelection('comparing',false),[comparison,setComparison]=useSelection<SnapSnapshot|null>('comparison',null);
  const [comparisonLoading,setComparisonLoading]=useState(false),[changeEvidence,setChangeEvidence]=useState<Json|null>(null);
  const [playback,setPlayback]=useState<{day:string;inputs:PlaybackInput[]}|null>(null);
  const allAdcs=scope==='all';
  // A provisional map has no stations or weights: show every input in board order.
  const [reading,setReading]=useState(false),[receipt,setReceipt]=useState(''),[error,setError]=useState('');
  const {data:acquisition,error:statusError}=useCachedResource('/api/snap-workspace/acquisition',10000);
  const health=useCachedResource('/api/snap-workspace/health',30000,{allowStale:false,staleAfter:120000});
  const membership=useCachedResource('/api/snap-workspace/beamforming',30000,{allowStale:false,staleAfter:120000});
  const membershipKnown=!membership.error&&membership.data?.status==='complete';
  const beamformingKeys=useMemo(()=>new Set<string>(membershipKnown?(membership.data?.inputs??[]).filter((i:Json)=>i.beamforming===true).map((i:Json)=>`${i.ip}/${i.adc}`):[]),[membershipKnown,membership.data]);
  // Retain selection on failures too, but expire the membership claim separately
  // from routine revalidation so an hourly spectra update doesn't flash gray.
  const previousMembers=useRef(new Set<string>());
  if(membershipKnown)previousMembers.current=beamformingKeys;
  // Live spectra load at once; a newly finished read job forces a re-read.
  const {data:frame,error:frameError,updating:frameUpdating,refresh:refreshFrame}=useSnapResource(mode==='live'?LIVE_SPECTRA_URL:selected?snapshotUrl(selected):null,mode==='live'&&!playback?60000:0,mode==='live');
  const finished=acquisition?(acquisition.latest_job?.finished??null):undefined;
  const seenJob=useRef<number|null|undefined>(undefined);
  useEffect(()=>{
    if(mode!=='live'){seenJob.current=undefined;return;}
    const step=liveRefresh(seenJob.current,finished,frame);
    seenJob.current=step.seen;if(step.refresh)refreshFrame();
  },[mode,finished,frame,refreshFrame]);
  const compare=useSnapResource(comparing&&comparison?snapshotUrl(comparison):null);
  const referenceFor=(ip:string)=>comparing?compare.data?.boards?.find((b:Json)=>b.ip===ip)??null:null;
  const changes=useSnapResource('/api/snap-workspace/changes',60000);
  const inputs:Input[]=useMemo(()=>(frame?.boards??[]).flatMap((board:Json)=>board.inputs.map((i:Json)=>({...i,key:`${board.ip}/${i.adc}`,ip:board.ip,snap:board.feng_id,slot:board.slot,board,beamforming:membershipKnown?beamformingKeys.has(`${board.ip}/${i.adc}`):null}))),[frame,membershipKnown,beamformingKeys]);
  const provisional=frame?.provisional??null,view=provisional?'snap':layout;
  // Configured note lines only; an unset note shows nothing.
  const mapLine=provisional?provisionalLine(provisional):'';
  const mapNotes:string[]=[provisional?.order_note,(frame?.reindexed??frame?.rewired)?.note,frame?.frequency_note].filter((v:unknown):v is string=>typeof v==='string'&&v.length>0);
  const wired=inputs.filter(i=>i.functional&&i.station);
  const isVisible=(i:Input)=>overrides[i.key]??(!!provisional||allAdcs||i.show_by_default===true||(scope==='wired'?i.functional:membershipKnown?i.beamforming===true:previousMembers.current.has(i.key)));
  const visible=inputs.filter(isVisible),visibleKeys=visible.map(i=>i.key).join();
  const rows=[...new Set(wired.map(i=>location(i).row).filter(Number.isFinite))].sort((a,b)=>b-a);
  const sharedRange=useMemo(()=>{
    const values:(number|null)[]=[];
    for(const input of visible){values.push(...(boardSpectrum(frame,input.board,input.adc)??[]));values.push(...(boardSpectrum(frame,referenceFor(input.ip),input.adc)??[]));}
    return powerScale==='linear'?linearPowerRange(values.map(dbToLinear)):snapRange(values,powerReference);
  },[visibleKeys,frame,powerReference,powerScale,compare.data,comparing]);
  const pick=async(id:number,ts:number)=>{setError('');try{const snapshot=await snapshotForRead(id,ts);setSelected(snapshot);setMode('history');}catch(e){setError((e as Error).message);}};
  const inspectChange=(item:Json)=>setChangeEvidence(item);
  const toggleCompare=async()=>{
    if(comparing){setComparing(false);return;}
    setComparing(true);if(comparison)return;
    setComparisonLoading(true);setError('');
    try{
      const board=frame?.boards?.find((b:Json)=>b.shard_id);
      const primary=mode==='history'&&selected?selected:board?await snapshotForRead(board.shard_id,board.ts):null;
      const prior=primary?await previousSnapshot(primary):null;
      if(prior)setComparison(prior);else{setComparing(false);setError('No earlier saved read is available for comparison.');}
    }catch(e){setError((e as Error).message);setComparing(false);}finally{setComparisonLoading(false);}
  };
  const toggle=(key:string)=>{const i=inputs.find(i=>i.key===key);if(i)setOverrides(v=>({...v,[key]:!isVisible(i)}));};
  const selectScope=(value:string)=>{setScope(value);setOverrides({});};
  const acquire=async()=>{setReading(true);setError('');try{
    const status=await api('/api/snap-workspace/acquisition');
    const ips=(frame?.boards??[]).map((b:Json)=>b.ip);if(!ips.length)throw new Error('No configured antenna boards');
    const result=await api('/api/snap-workspace/acquire',{ips,confirm:true},{'X-CASM-Snap-CSRF':status.csrf_token});
    setReceipt(`Read queued · job ${result.job_id}. Latest spectra update when it finishes.`);
  }catch(e){setError((e as Error).message);}finally{setReading(false);}};
  const card=(input:Input)=>{
    const b=input.board;
    const stale=b.stale||(!b.historical&&b.ts!=null&&Date.now()/1000-b.ts>1.5*(frame?.configured_interval_s??3600));
    const reference=referenceFor(input.ip);
    const change=mode==='live'?changes.data?.inputs?.find((i:Json)=>i.ip===input.ip&&i.adc===input.adc):null;
    return <article className={`snap-spectrum-card${input.beamforming?' in-beamforming':''}`} data-input-key={input.key} key={input.key}>
      <header><div><h4>{inputTitle(input)} {input.beamforming&&<span className="snap-bf-badge">Beamforming</span>}</h4><span>{inputSubtitle(input,b)}</span></div><button title="Hide this input" aria-label={`Hide SNAP ${input.snap} ADC ${input.adc}`} onClick={()=>toggle(input.key)}>−</button></header>
      <InlinePlot key={`${mode}/${powerScale}/${powerReference}/${comparing}/${reference?.ts??''}/${mode==='live'?'live':b.ts}`} onExpand={()=>setExpanded(input.key)}>
        <SnapPlot freq={frame?.freq_mhz??[]} values={boardSpectrum(frame,b,input.adc)} reference={boardSpectrum(frame,reference,input.adc)} range={sharedRange} powerReference={powerReference} powerScale={powerScale}/>
      <footer className={b.ts===null||b.error||stale?'snap-warning':''}>{b.ts===null?'No read in this snapshot':`${stamp(b.ts)}${stale?' · STALE':''}`}
        {!!b.zero_channels?.[input.adc]&&<span> · {b.zero_channels[input.adc]} zero-power channels</span>}
        {!!b.invalid_channels?.[input.adc]&&<span> · {b.invalid_channels[input.adc]} invalid channels</span>}
        {b.error&&<span> · Saved spectrum unavailable</span>}
        {comparing&&<span className="snap-reference-caption">Orange: {reference?.ts?stamp(reference.ts):'no comparison read'}{reference?.ts&&b.ts&&reference.eq_epoch!==b.eq_epoch?' · EQ/FFT differs':''}</span>}
        {change&&input.functional&&!['stable','info'].includes(change.state)&&<button className={`snap-change-badge ${change.state}`} onClick={()=>inspectChange(change)}>{change.state==='attention'?'Repeated · ':''}{change.label}</button>}
      </footer>
      </InlinePlot>
    </article>;
  };
  const expandedInput=inputs.find(i=>i.key===expanded);
  // What the History button opens: the newest saved day, or the day shown, and the panels in their order.
  const historyChoice=()=>{
    const savedTimes=(frame?.boards??[]).map((b:Json)=>b.ts).filter((t:unknown):t is number=>typeof t==='number'&&Number.isFinite(t));
    const day=mode==='history'&&selected?selected.day:snapDay(savedTimes.length?Math.max(...savedTimes):Date.now()/1000);
    const ordered=[...visible];
    if(view!=='snap')ordered.sort((a,b)=>location(b).row-location(a).row||location(a).col-location(b).col);
    return {day,inputs:ordered.map(({key,ip,adc,snap,slot,station,antenna,beamforming,label})=>({key,ip,adc,snap,slot,station,antenna,beamforming,label}))};
  };
  const openPlayback=()=>{if(visible.length)setPlayback(historyChoice());};
  const ahead=historyChoice();
  useSnapHistoryAhead(ahead.day,ahead.inputs.map(i=>i.key),frame?.at,!frame||!!playback);
  return <div className="workspace-page snap-spectra-page"><Held held={!!playback}>
    <div className="page-heading"><h2>SNAPs</h2><p className="muted">375–500 MHz · 4096 native channels · 30.52 kHz · {mode==='live'?'latest spectra':'saved spectra'}</p></div>
    <section className="snap-history-bar control-surface" aria-label="Spectrum history controls">
      <div className="field-row"><div className="choice-row" aria-label="Spectrum mode"><button className={mode==='live'&&!playback?'active':''} aria-pressed={mode==='live'&&!playback} onClick={()=>{setPlayback(null);setMode('live');}}>Live</button><button className={mode==='history'||playback?'active':''} aria-pressed={mode==='history'||!!playback} disabled={!visible.length} onClick={openPlayback}>History</button></div>
      <span className="muted">{mode==='live'?`Latest saved spectra · every ${snapReadCadence(acquisition?.configured_interval_s)}`:selected?`${selected.day} · ${stamp(selected.at).slice(11,16)} UTC`:'Choose a date, then slide through saved times'}</span>
      <button className={`snap-compare-toggle${comparing?' active':''}`} aria-pressed={comparing} disabled={comparisonLoading||(!frame&&!comparing)} onClick={()=>void toggleCompare()}>{comparing?'Close comparison':'Compare with…'}</button></div>
      {mode==='history'&&frame&&<SpectrumClocks at={frame.at} lst={frame.lst} dark/>}
      {mode==='history'&&selected&&!frame&&!frameError&&!playback&&<CasmLoadingFact/>}
      {mode==='history'&&<SavedReadPicker label="Spectrum" value={selected} onChange={setSelected}/>}
      {comparing&&<div className="snap-comparison-disclosure">{comparisonLoading?<p>Finding the previous saved read…</p>:<SavedReadPicker label="Comparison" value={comparison} onChange={setComparison}/>}<p className="snap-comparison-caption">Blue: {mode==='live'?'latest':'selected'} read · orange dashed: comparison</p>{compare.error&&<Notice>{compare.error}</Notice>}</div>}
    </section>
    {mode==='live'&&<SnapReadSchedule status={acquisition} boards={frame?.boards??[]}/>}
    {(mapLine||mapNotes.length>0)&&<section className="snap-map-notes" aria-label="Map notes">{mapLine&&<p><strong>{mapLine}</strong></p>}{mapNotes.map(line=><p key={line}>{line}</p>)}</section>}
    {[error,statusError,frameError?frameError+(frame?' Showing the last successful spectrum at its labelled time.':''):''].filter(Boolean).map((e,i)=><Notice key={i}>{e}</Notice>)}
    <SnapHealth data={health.data} error={health.error} expired={health.expired}/>
    <div className="snap-arrangement"><div className="snap-toolbar control-surface"><div className="snap-controls"><div className="field-row">
      <button className="primary" onClick={acquire} disabled={reading||!frame||!acquisition?.manual_enabled||!!acquisition?.manual_refusal}>{reading?'Queuing read…':'Ping now · get spectra'}</button>
      <span className="muted">Every {snapReadCadence(acquisition?.configured_interval_s)} · page refresh 60 s</span><span className="refresh-status" role="status">{frameUpdating||health.updating||membership.updating?'Updating…':''}</span>
    </div><div className="snap-job-status">{acquisition?.manual_refusal&&<span>{acquisition.manual_refusal.detail}</span>}{receipt&&<span role="status">{receipt}</span>}</div></div><div className="field-row">
      {provisional?<span className="muted">All 12 ADCs of every board that is read · board order</span>:<>
      <div className="choice-row" aria-label="Panel order">{[['snap','Compact · SNAP order'],['station','Compact · station order'],['grid','Station grid']].map(([v,label])=><button key={v} aria-pressed={layout===v} className={layout===v?'active':''} onClick={()=>setLayout(v)}>{label}</button>)}</div>
      <PowerScaleControl value={powerScale} onChange={setPowerScale}/>
      <div className="choice-row" aria-label="Input selection"><button className={scope==='beamforming'?'active':''} aria-pressed={scope==='beamforming'} onClick={()=>selectScope('beamforming')}>Beamforming{inputs.some(i=>i.show_by_default)?' + outrigger':''} · {membershipKnown?beamformingKeys.size:'unknown'}</button><button className={scope==='wired'?'active':''} aria-pressed={scope==='wired'} onClick={()=>selectScope('wired')}>All wired · {wired.length}</button></div>
      <button className={`snap-adc-toggle${allAdcs?' active':''}`} role="switch" aria-checked={allAdcs} onClick={()=>selectScope(allAdcs?'beamforming':'all')}><span className="snap-switch-track" aria-hidden="true"/><span>All 12 ADCs per SNAP<small>Include every input, wired or unwired</small></span><b>{allAdcs?'ON':'OFF'}</b></button>
      </>}
      {Object.keys(overrides).length>0&&<button onClick={()=>setOverrides({})}>Reset selection</button>}
    </div>
    <SnapChanges data={changes.data} error={changes.error} onInspect={item=>void inspectChange(item)}/>
    <p className="muted">{visible.length} panels · click a plot to enlarge and see its power trend.</p>
    </div>
    {provisional?<details className="snap-layout-key" open><summary>Boards <span>· {(frame?.boards??[]).filter((b:Json)=>b.role==='antenna').length} read · {(frame?.not_read??[]).length} not read</span></summary><ul className="snap-board-list">{(frame?.boards??[]).filter((b:Json)=>b.role==='antenna').map((b:Json)=><li key={b.ip}>{boardHeading(b).title} · {b.ip} · {boardHeading(b).detail}</li>)}</ul><p>Not read</p><ul className="snap-board-list snap-not-read">{(frame?.not_read??[]).map((b:Json)=><li key={b.ip}>{notReadLine(b)}</li>)}</ul></details>:
    <details className="snap-layout-key" open><summary>Array layout <span>· {wired.length} wired · {membershipKnown?beamformingKeys.size:'?'} beamforming</span></summary><div className="snap-station-map"><div className="snap-map-columns"><strong>N ↑</strong>{[1,2,3,4,5,6].map(col=><span key={col}>E{col}</span>)}</div>{rows.map(row=><div key={row}><strong>{rowName(row)}</strong>{[1,2,3,4,5,6].map(col=>{const i=wired.find(a=>location(a).row===row&&location(a).col===col);return <button key={col} disabled={!i} aria-label={i?`${i.station} · Ant ${i.antenna}`:`${rowName(row)}E${col} · no antenna`} aria-pressed={!!i&&isVisible(i)} className={i?`${isVisible(i)?'shown':'panel-hidden'}${i.beamforming?' in-beamforming':''}`:''} onClick={()=>i&&toggle(i.key)} title={i?`${i.station} · Ant ${i.antenna} · SNAP ${i.snap} SLOT ${i.slot} ADC ${i.adc} · ${i.ip} · ${i.beamforming===null?'Beamforming unknown':i.beamforming?'In deployed CB weights':'Wired, outside deployed CB weights'}`:'No wired antenna'}>{i?i.antenna:'×'}</button>;})}</div>)}</div><p className="snap-map-legend"><span>Green: beamforming</span> · blue: other wired · faded: hidden · × empty</p></details>}
    </div>
    {!membershipKnown&&!provisional&&<Notice>Checking deployed beamforming membership. {previousMembers.current.size?'Keeping the previous panel selection; green membership marks return after a successful check.':'Select All wired or All 12 ADCs to inspect spectra while membership is unavailable.'} {membership.error}</Notice>}
    {(frame?.boards??[]).filter((b:Json)=>Object.keys(b.latest_errors??{}).length).map((b:Json)=><details className="snap-board-errors" key={b.ip}><summary>SNAP {b.feng_id} · {b.ip} · control-read details · {stamp(b.latest_attempt)}</summary><p>A failed management read does not establish that the board is unprogrammed or has stopped sending data. Firmware and PPS alignment remain unverified when the control interface cannot be read.</p><pre>{JSON.stringify(b.latest_errors,null,2)}</pre><p>Original reader messages are preserved above. Spectra below retain their actual successful-read timestamps; no hardware recovery is attempted.</p></details>)}
    {!frame?<Notice>{mode==='history'&&!selected?'Choose a date with saved reads, then select a time above.':'Loading saved full-band spectra…'}</Notice>:<>
      {view==='snap'?(frame.boards??[]).map((b:Json)=><section className="snap-panel-group" key={b.ip}><header><h3>{boardHeading(b).title} <span>{boardHeading(b).detail}</span></h3><span>{b.ip} · ADC order →</span></header><div className="snap-panel-grid">{visible.filter(i=>i.ip===b.ip).map(card)}</div></section>):rows.map(row=><section className="snap-panel-group" key={row}><header><h3>N{String(row).padStart(2,'0')}</h3><span>West → east · E1–E6</span></header><div className={`snap-panel-grid ${view==='grid'?'snap-physical-grid':''}`}>{view==='grid'?[1,2,3,4,5,6].map(col=>{const i=visible.find(a=>location(a).row===row&&location(a).col===col);return i?card(i):<div className="snap-empty" key={col}>E{col} · {wired.some(a=>location(a).row===row&&location(a).col===col)?'Hidden':'No antenna'}</div>;}):visible.filter(i=>location(i).row===row).sort((a,b)=>location(a).col-location(b).col).map(card)}</div></section>)}
      {view!=='snap'&&visible.some(i=>i.board.role==='outrigger'&&i.functional)&&<section className="snap-panel-group"><header><h3>Outrigger · SNAP {frame.boards.find((b:Json)=>b.role==='outrigger')?.feng_id}</h3></header><div className="snap-panel-grid">{visible.filter(i=>i.board.role==='outrigger'&&i.functional).map(card)}</div></section>}
      {view!=='snap'&&allAdcs&&<section className="snap-panel-group"><header><h3>Unwired ADCs · SNAP order</h3></header><div className="snap-panel-grid">{visible.filter(i=>!i.functional||!i.station).map(card)}</div></section>}
    </>}
    <details className="snap-membership-evidence"><summary>Beamforming & plot details</summary><p>{membership.data?.note}</p><p>{membership.data?.path}</p><p>Deployment event: {membership.data?.live_event_utc??'unknown'} · payload inspected: {membership.data?.inspected_at??'not available'}</p><p>{membership.data?.evidence}</p><p>Shared axes: 374.9–500.1 MHz · {powerLabel(powerScale,'native')}. Full data range, updated with the saved spectra and selection. Fixed dB reference: 10⁻¹⁰ native power, not dBm. Linear shows native power without this reference offset. Unavailable channels stay blank in both views. History uses saved reads only.</p></details>
    {expandedInput&&frame&&<Expanded input={expandedInput} frame={frame} reference={referenceFor(expandedInput.ip)} days={days} range={sharedRange} powerReference={powerReference} powerScale={powerScale} onPowerScale={setPowerScale} historical={mode==='history'} onPick={(id,ts)=>void pick(id,ts)} onClose={()=>setExpanded(null)}/>}
    {changeEvidence&&<ChangeEvidence item={changeEvidence} onClose={()=>setChangeEvidence(null)}/>}
    </Held>{playback&&<SnapPlayback {...playback} powerScale={powerScale} onPowerScale={setPowerScale} onClose={()=>setPlayback(null)} onSelect={s=>{setSelected(s);setMode('history');}}/>}
  </div>;
}
