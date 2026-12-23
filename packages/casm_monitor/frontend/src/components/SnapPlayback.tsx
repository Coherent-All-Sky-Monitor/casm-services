import {useEffect,useMemo,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {Json,Notice} from './Workspace';
import {FigureZoom} from './FigureZoom';
import {SnapPlot} from './SnapPlot';
import {SpectrumClocks} from './SpectrumClocks';
import {snapRange,SNAP_REFERENCE_POWER} from './snapPower';
import {PowerScale,linearPowerRange,powerLabel} from './powerScale';
import {PowerScaleControl} from './PowerScaleControl';
import {dbToLinear} from '../lib/spectrumUtils';
import {SnapSnapshot,snapDay,useSnapResource} from './SnapHistory';
import {decodePlaybackBatch,PLAYBACK_BATCH_SIZE,playbackColumns,playbackGap,playbackNext,playbackStamp,PlaybackTimeZone} from './snapPlaybackModel';
import '../snap-playback.css';
import {PlaybackCache} from '../lib/playbackBuffer';
import {requestWithDeadline} from '../lib/monitorApi';
import {HistoryGaps} from './HistoryGaps';
import {duration} from '../lib/dataAvailability';
import {usePlaybackBuffer} from './usePlaybackBuffer';
import {useCachedResource,useTabState} from './CachedResource';
import {PlaybackPreparation} from './PlaybackPreparation';
import {selectedPeriod,snapPeriods} from '../lib/historyPeriods';

export type PlaybackInput={key:string;ip:string;adc:number;snap:number;slot:string|null;station:string|null;antenna:number|null;beamforming:boolean|null;label?:string|null};
type Frame={index:number;data:Json};
type Preferences={zone:PlaybackTimeZone;speed:number;loop:boolean;span:number};

const SNAP_BUFFER_BYTES=384*1024**2;
const savedFrames=new PlaybackCache<Json[]>(SNAP_BUFFER_BYTES);
const loadFrames=async(key:string,signal:AbortSignal)=>requestWithDeadline(key,{signal},async r=>{
  if(!r.ok)throw new Error(`Saved reads unavailable (HTTP ${r.status})`);
  const q=new URL(key,location.origin).searchParams,keys=q.get('inputs')!.split(',');
  const expected=q.get('frames')!.split(';').map(ids=>ids.split(',').map(Number));
  const bytes=await r.arrayBuffer(),value=decodePlaybackBatch(bytes,keys);
  if(JSON.stringify(value.map(f=>f.ids))!==JSON.stringify(expected))throw new Error('Playback returned different saved reads');
  return {value,bytes:bytes.byteLength};
},60000);

function useFrames(snapshots:SnapSnapshot[],index:number,manifest:Json|null,inputs:PlaybackInput[],loop:boolean){
  const urls=useMemo(()=>Array.from({length:Math.ceil(snapshots.length/PLAYBACK_BATCH_SIZE)},(_,n)=>{
    const query=new URLSearchParams({frames:snapshots.slice(n*PLAYBACK_BATCH_SIZE,(n+1)*PLAYBACK_BATCH_SIZE).map(s=>s.ids.join(',')).join(';'),inputs:inputs.map(i=>i.key).join(','),shuffle:'true'});
    return `/api/snap-workspace/spectra-playback-frames?${query}`;
  }),[snapshots,inputs]);
  const base=Math.floor(index/PLAYBACK_BATCH_SIZE);
  // Count typed arrays plus the bounded binary metadata, not boxed JS numbers.
  const capacity=Math.max(1,Math.floor(SNAP_BUFFER_BYTES/(PLAYBACK_BATCH_SIZE*inputs.length*4096*4+160000)));
  const complete=urls.length<=capacity;
  const order=complete?[base,...urls.map((_,i)=>i).filter(i=>i!==base)]:Array.from({length:Math.min(capacity,urls.length-base)},(_,i)=>base+i);
  if(loop&&!complete)for(let i=0;i<base&&order.length<capacity;i++)order.push(i);
  const wanted=order.map(i=>urls[i]).filter(Boolean);
  const state=usePlaybackBuffer(savedFrames,complete?wanted:[],loadFrames,6);
  const error=complete?state.error:'This interval is too large to buffer completely. Choose fewer inputs or a shorter interval.';
  const retry=state.retry;
  const previous=useRef<{manifest:Json|null;frame:Frame}|null>(null);
  const data=savedFrames.get(urls[base])?.[index%PLAYBACK_BATCH_SIZE];
  const frame=data?{index,data}:previous.current?.manifest===manifest?previous.current.frame:null;
  if(data)previous.current={manifest,frame:frame!};
  const loaded=urls.reduce((n,url)=>n+(savedFrames.get(url)?.length??0),0);
  const buffered=complete&&wanted.length>0&&wanted.every(url=>!!savedFrames.get(url));
  return {frame,error,retry,loaded,complete,buffered};
}

export function SnapPlayback({day:initialDay,inputs,onClose,onSelect,powerScale,onPowerScale}:{day:string;inputs:PlaybackInput[];onClose:()=>void;onSelect:(s:SnapSnapshot)=>void;powerScale:PowerScale;onPowerScale:(scale:PowerScale)=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const [day,setDay]=useState(initialDay);
  const [preferences,setPreferences]=useTabState<Preferences>('snap.playbackPreferences',{zone:'UTC',speed:1,loop:false,span:1});
  useEffect(()=>{
    const previous=document.activeElement as HTMLElement|null,el=dialog.current!;
    el.showModal();const overflow=document.body.style.overflow;document.body.style.overflow='hidden';
    return()=>{el.close();document.body.style.overflow=overflow;previous?.focus();};
  },[]);
  return createPortal(<dialog ref={dialog} className="snap-movie" aria-label="SNAP history playback" onCancel={e=>{if(e.target===e.currentTarget){e.preventDefault();onClose();}}}>
    <PlaybackDay key={`${day}/${preferences.span}`} day={day} inputs={inputs} onDay={setDay} onClose={onClose} onSelect={onSelect} preferences={preferences} onPreferences={setPreferences} powerScale={powerScale} onPowerScale={onPowerScale}/>
  </dialog>,document.body);
}

function PlaybackDay({day,inputs,onDay,onClose,onSelect,preferences,onPreferences,powerScale,onPowerScale}:{day:string;inputs:PlaybackInput[];onDay:(d:string)=>void;onClose:()=>void;onSelect:(s:SnapSnapshot)=>void;preferences:Preferences;onPreferences:(p:Preferences)=>void;powerScale:PowerScale;onPowerScale:(scale:PowerScale)=>void}){
  const dates=useSnapResource('/api/snap-workspace/spectra-days',60000);
  const periods=snapPeriods(dates.data?.days??[],day,Date.now()/1000),span=selectedPeriod(periods,preferences.span);
  // Fresh when opened, then pinned for the whole session, even across an
  // hourly acquisition. Never replace the sequence or its axes mid-play.
  const manifest=useCachedResource(periods.length?`/api/snap-workspace/spectra-playback?day=${day}&span_days=${span}`:null,0,{maxAge:300000,debounce:250,background:true});
  const snapshots:SnapSnapshot[]=useMemo(()=>(manifest.data?.snapshots??[]).map((s:SnapSnapshot)=>({...s,day:snapDay(s.at)})),[manifest.data]);
  const times=useMemo(()=>snapshots.map(s=>s.at),[snapshots]);
  const [index,setIndex]=useState(0),[playing,setPlaying]=useState(false),[expanded,setExpanded]=useState<PlaybackInput|null>(null);
  const {speed,loop,zone}=preferences;
  const [size,setSize]=useState({width:1200,height:700});
  const stage=useRef<HTMLDivElement>(null), seen=useRef(new Map<string,string>());
  const deadline=useRef<number|null>(null),previousSpeed=useRef(speed),warming=useRef(true);
  const {frame,error,retry,loaded,buffered}=useFrames(snapshots,index,manifest.data,inputs,loop);
  const preparationError=dates.error||manifest.error||error||(dates.data&&!periods.length?'No saved spectra in this period':'');
  const ready=frame?.index===index&&!error&&buffered;
  const shown=frame?snapshots[frame.index]:null;
  const range=useMemo(()=>{
    const values=inputs.flatMap(i=>manifest.data?.limits_db?.[i.key]??[]);
    return powerScale==='linear'?linearPowerRange(values.map(dbToLinear)):snapRange(values,SNAP_REFERENCE_POWER);
  },[manifest.data,inputs,powerScale]);
  const scaleControl=<PowerScaleControl value={powerScale} onChange={v=>{setPlaying(false);onPowerScale(v);}}/>;
  const columns=playbackColumns(inputs.length,size.width,size.height),rows=Math.ceil(inputs.length/columns);
  const days:Json[]=dates.data?.days??[];
  const earlier=days.find(d=>d.day<day)?.day,later=[...days].reverse().find(d=>d.day>day)?.day;
  const pick=(i:number)=>{setPlaying(false);setIndex(i);};
  const toggle=()=>{if(playing)setPlaying(false);else if(ready){if(index===snapshots.length-1)setIndex(0);setPlaying(true);}};
  const closeExpanded=()=>{setPlaying(false);setExpanded(null);};
  useEffect(()=>{
    const el=stage.current!;
    const measure=()=>{if(el.clientWidth&&el.clientHeight)setSize({width:el.clientWidth,height:el.clientHeight});};
    measure();const timer=window.setTimeout(measure,0); // parent opens the dialog after child effects
    const observer=new ResizeObserver(measure);observer.observe(el);window.addEventListener('resize',measure);
    return()=>{observer.disconnect();window.clearTimeout(timer);window.removeEventListener('resize',measure);};
  },[]);
  useEffect(()=>{if(error)setPlaying(false);},[error]);
  useEffect(()=>{
    const hide=()=>{if(document.hidden)setPlaying(false);};document.addEventListener('visibilitychange',hide);
    return()=>document.removeEventListener('visibilitychange',hide);
  },[]);
  useEffect(()=>{
    if(!playing||!ready||document.hidden){deadline.current=null;warming.current=true;return;}
    if(warming.current&&!buffered)return;
    warming.current=false;
    if(previousSpeed.current!==speed){deadline.current=null;previousSpeed.current=speed;}
    const period=1000/speed;
    if(deadline.current===null)deadline.current=performance.now()+period;
    const timer=window.setTimeout(()=>{
      // Include rendering time in the interval, rather than adding it to each
      // frame's dwell. Slow buffers still wait, and no saved read is skipped.
      deadline.current=performance.now()+period;
      const next=playbackNext(index,snapshots.length,loop);
      if(next===null)setPlaying(false);else setIndex(next);
    },Math.max(0,deadline.current-performance.now()));
    return()=>window.clearTimeout(timer);
  },[playing,ready,buffered,index,snapshots.length,speed,loop,expanded]);
  const changed=(frame?.data.boards??[]).filter((b:Json)=>{
    if(b.ts===null)return false;
    const identity=JSON.stringify([b.eq_epoch,b.fft_shift]);
    if(!seen.current.has(b.ip))seen.current.set(b.ip,identity);
    return seen.current.get(b.ip)!==identity;
  });
  const boardFor=(input:PlaybackInput)=>frame?.data.boards.find((b:Json)=>b.ip===input.ip);
  const missing=inputs.filter(i=>!boardFor(i)?.spectra_db?.[i.adc]).length;
  const gap=frame&&frame.index>0?playbackGap(snapshots[frame.index-1].at,snapshots[frame.index].start,manifest.data?.configured_interval_s??3600):null;
  const status=preparationError?'Playback unavailable':!manifest.data?'Preparing fixed axes…':!snapshots.length?'No saved reads in this interval':!ready||(playing&&warming.current&&!buffered)?`Buffering ${loaded} / ${snapshots.length} saved reads…`:playing?'Playing':index===snapshots.length-1?'End of playback':'Paused';
  const bufferLabel=buffered?'Fully buffered · replay ready':`Loading interval · ${loaded} / ${snapshots.length} reads`;
  return <section className="snap-movie-content">
    <header className="snap-movie-header"><div><h2>SNAP history</h2><span>{inputs.length} inputs · current wiring · 30.52 kHz · native channels · fixed axes · {powerLabel(powerScale,'native')}</span></div>
      <div className="snap-movie-clock">{shown?<SpectrumClocks at={shown.at} lst={shown.lst} dark/>:<strong>{day}</strong>}<small>{status}{shown?` · read ${frame!.index+1} / ${snapshots.length}`:''}</small></div>
      <button onClick={onClose} autoFocus aria-label="Close playback">Close ×</button>
    </header>
    <div className="snap-movie-controls">
      {scaleControl}
      <button className="primary snap-movie-play" onClick={toggle} disabled={(!ready&&!playing)||snapshots.length<2} aria-label={playing?'Pause playback':index===snapshots.length-1?'Replay history':'Play playback'}>{playing?'Pause':index===snapshots.length-1?'Replay':'Play'}</button>
      <div className="snap-movie-range" aria-label="Playback interval">{periods.map(({days,label})=><button key={days} aria-pressed={span===days} onClick={()=>onPreferences({...preferences,span:days})}>{label}</button>)}</div>
      <div className="snap-movie-date"><button title="Previous saved day" aria-label="Playback previous day" disabled={!earlier} onClick={()=>onDay(earlier)}>‹</button><label>{span===1?'Day':'Through'} · UTC<input type="date" aria-label="Playback date (UTC)" value={day} min={days[days.length-1]?.day} max={days[0]?.day} onChange={e=>{if(e.target.value)onDay(e.target.value);}}/></label><button title="Next saved day" aria-label="Playback next day" disabled={!later} onClick={()=>onDay(later)}>›</button></div>
      <label>Speed<select aria-label="Playback speed" value={speed} onChange={e=>onPreferences({...preferences,speed:Number(e.target.value)})}>{[.5,1,2,4].map(s=><option key={s} value={s}>{s}×</option>)}</select></label>
      <label>Plot timestamps<select aria-label="Playback time zone" value={zone} onChange={e=>onPreferences({...preferences,zone:e.target.value as PlaybackTimeZone})}><option value="UTC">UTC</option><option value="America/Los_Angeles">OVRO local</option></select></label>
      <label className="snap-movie-loop"><input type="checkbox" checked={loop} onChange={e=>onPreferences({...preferences,loop:e.target.checked})}/>Loop</label>
      <span className="snap-movie-cadence">1× = 1 s per saved read{snapshots.length?` · ${bufferLabel}`:''}</span>
      <button disabled={!ready} onClick={()=>{if(shown){onSelect(shown);onClose();}}}>Open this read</button>
    </div>
    <p className="playback-resolution">Frequency resolution: 30.52 kHz · Integration time: shown per plot from the saved board settings · Scheduled reads: {manifest.data?.configured_interval_s?`${manifest.data.configured_interval_s/60} min`:'unknown'}</p>
    {!expanded&&<PlaybackPreparation preparing={!manifest.data} loaded={loaded} total={snapshots.length} error={preparationError||(!snapshots.length&&manifest.data?'empty':'')} ready={ready} unit="reads"/>}
    {manifest.data&&<HistoryGaps times={times} start={manifest.data.start} end={Math.min(manifest.data.end,Date.now()/1000)} cadence={manifest.data.configured_interval_s} zone={zone}/>}
    <div className="snap-movie-timeline" title={manifest.data?`${playbackStamp(manifest.data.start,zone)} to ${playbackStamp(manifest.data.end,zone)}`:undefined}><button aria-label="Playback previous read" disabled={!ready||index===0} onClick={()=>pick(index-1)}>‹</button><input aria-label="Playback saved time" type="range" min={0} max={Math.max(0,snapshots.length-1)} value={index} disabled={!ready||snapshots.length<2} aria-valuetext={snapshots[index]?playbackStamp(snapshots[index].at,zone):'No saved read'} onChange={e=>pick(Number(e.target.value))}/><button aria-label="Playback next read" disabled={!ready||index===snapshots.length-1} onClick={()=>pick(index+1)}>›</button><span>{gap??'Saved reads only · no interpolation'}{missing&&shown?` · ${missing} inputs without a saved spectrum`:''}{changed.length?` · EQ/FFT differs from first saved setting on SNAP ${changed.map((b:Json)=>b.feng_id).join(', ')}`:''}</span></div>
    {(manifest.error||error)&&<div className="snap-movie-error"><Notice>{manifest.error||error}</Notice>{error&&<button onClick={retry}>Retry saved read</button>}</div>}
    {manifest.data&&!snapshots.length&&<Notice>No saved spectra from {playbackStamp(manifest.data.start,zone)} to {playbackStamp(manifest.data.end,zone)} ({duration(manifest.data.end-manifest.data.start)}). Choose another interval.</Notice>}
    <div className={`snap-movie-stage${!ready?' buffering':''}`} ref={stage} aria-busy={!ready&&!!snapshots.length} data-frame={ready?index:undefined} data-buffered={buffered} data-loaded={loaded}>
      {ready&&frame&&shown&&!expanded?<div className="snap-movie-grid" style={{gridTemplateColumns:`repeat(${columns},minmax(0,1fr))`,gridTemplateRows:`repeat(${rows},minmax(168px,1fr))`}}>{inputs.map(input=>{
        const b=boardFor(input);
        return <article key={input.key} className={`snap-movie-card${input.beamforming?' in-beamforming':''}`} data-input-key={input.key}>
          <header title={b?.before_rewire?`${input.ip} ADC ${input.adc} before the rebuild: another antenna`:undefined}><strong>{b?.before_rewire?`ADC ${input.adc}`:input.label??input.station??`ADC ${input.adc}`}</strong><span>{b?.before_rewire?`${input.ip} · before rebuild`:input.label?`F-engine ${input.snap}`:<>SNAP {input.snap} {input.slot?`· SLOT ${input.slot} `:''}· ADC {input.adc}</>}</span></header>
          <button className="snap-plot-trigger" aria-label={`Expand playback SNAP ${input.snap} ADC ${input.adc}`} onClick={()=>{setPlaying(false);setExpanded(input);}}><SnapPlot compact freq={frame.data.freq_mhz} values={b?.spectra_db?.[input.adc]??null} range={range} powerScale={powerScale}/></button>
          <footer>30.52 kHz · {b?.integration_s!=null?`${Number(b.integration_s).toPrecision(4)} s integration`:'Integration time unavailable'}<br/>{b?.ts!=null?playbackStamp(b.ts,zone):'No board read in this snapshot'}{b?.error?' · unavailable':''}{b?.zero_channels?.[input.adc]?` · ${b.zero_channels[input.adc]} zero channels`:''}{b?.invalid_channels?.[input.adc]?` · ${b.invalid_channels[input.adc]} invalid channels`:''}</footer>
        </article>;
      })}</div>:<div className="snap-movie-empty">{expanded?'Antenna open in zoom':status}</div>}
    </div>
    {expanded&&<FigureZoom title={`${expanded.label??expanded.station??`ADC ${expanded.adc}`} · SNAP ${expanded.snap} · ${shown?playbackStamp(shown.at,zone):day}`} onClose={closeExpanded} onBeforeDownload={()=>setPlaying(false)} downloadDisabled={!ready}
      controls={<div className="snap-zoom-playback" aria-label="Zoomed antenna playback">
        {scaleControl}
        <div><button className="snap-zoom-play" onClick={toggle} disabled={(!ready&&!playing)||snapshots.length<2} aria-label={playing?'Pause antenna playback':'Play antenna playback'}>{playing?'Pause':index===snapshots.length-1?'Replay':'Play'}</button>
          <label>Speed<select aria-label="Zoomed antenna playback speed" value={speed} onChange={e=>onPreferences({...preferences,speed:Number(e.target.value)})}>{[.5,1,2,4].map(s=><option key={s} value={s}>{s}×</option>)}</select></label>
          <label><input type="checkbox" aria-label="Loop zoomed antenna" checked={loop} onChange={e=>onPreferences({...preferences,loop:e.target.checked})}/>Loop</label>
          <span role="status">{status} · read {frame?frame.index+1:'N/A'} / {snapshots.length}</span></div>
        <div><button aria-label="Previous antenna read" disabled={index===0} onClick={()=>pick(index-1)}>‹</button>
          <input type="range" aria-label="Zoomed antenna saved time" min={0} max={Math.max(0,snapshots.length-1)} value={index} disabled={!ready||snapshots.length<2} aria-valuetext={snapshots[index]?playbackStamp(snapshots[index].at,zone):'No saved read'} onChange={e=>pick(Number(e.target.value))}/>
          <button aria-label="Next antenna read" disabled={index>=snapshots.length-1} onClick={()=>pick(index+1)}>›</button></div>
        <p>{gap??'Saved reads only · no interpolation'}{changed.some((b:Json)=>b.ip===expanded.ip)?' · EQ/FFT differs from first saved setting':''}</p>
        {(manifest.error||error)&&<div role="alert">{manifest.error||error}{error&&<button onClick={retry}>Retry antenna read</button>}</div>}
      </div>}>
      <div className="snap-expanded" data-frame={ready?index:undefined} data-buffered={buffered} data-loaded={loaded} data-input-key={expanded.key}><p>{boardFor(expanded)?.before_rewire?`${expanded.ip} · ADC ${expanded.adc} · before the rebuild, another antenna`:<>{expanded.label??expanded.station??'Unassigned input'} · SNAP {expanded.snap} SLOT {expanded.slot} ADC {expanded.adc}</>}</p>
        {ready&&frame?<><SpectrumClocks at={boardFor(expanded)?.ts} lst={boardFor(expanded)?.lst}/><p>Frequency resolution: 30.52 kHz · {boardFor(expanded)?.integration_s!=null?`Integration time: ${Number(boardFor(expanded)?.integration_s).toPrecision(4)} s`:'Integration time unavailable'}</p><SnapPlot freq={frame.data.freq_mhz} values={boardFor(expanded)?.spectra_db?.[expanded.adc]??null} range={range} powerScale={powerScale}/>{boardFor(expanded)?.error&&<p>Saved board read unavailable.</p>}</>:<div className="snap-zoom-buffering"><PlaybackPreparation preparing={!manifest.data} loaded={loaded} total={snapshots.length} error={manifest.error||error||(!snapshots.length&&manifest.data?'empty':'')} ready={ready} unit="reads"/>{(manifest.error||error)&&<p>{status}</p>}</div>}
      </div>
    </FigureZoom>}
  </section>;
}
