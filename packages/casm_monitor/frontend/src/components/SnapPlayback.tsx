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
import {playbackColumns,playbackGap,playbackNext,playbackStamp,PlaybackTimeZone} from './snapPlaybackModel';
import '../snap-playback.css';
import {HistoryGaps} from './HistoryGaps';
import {duration} from '../lib/dataAvailability';
import {useSnapMovie,type SnapFrame} from './useSnapMovie';
import {RESUME_S} from './snapMovie';
import {limitsUrl,playbackUrl} from './SnapHistoryAhead';
import {SnapMoviePlot} from './SnapMoviePlot';
import type {StepBoard} from '../lib/snapSteps';
import {useCachedResource,useTabState} from './CachedResource';
import {selectedPeriod,snapPeriods} from '../lib/historyPeriods';

export type PlaybackInput={key:string;ip:string;adc:number;snap:number;slot:string|null;station:string|null;antenna:number|null;beamforming:boolean|null;label?:string|null};
type Preferences={zone:PlaybackTimeZone;speed:number;loop:boolean;span:number};

const NONE:SnapSnapshot[]=[],NO_FREQ:number[]=[];

export function SnapPlayback({day:initialDay,inputs,onClose,onSelect,powerScale,onPowerScale}:{day:string;inputs:PlaybackInput[];onClose:()=>void;onSelect:(s:SnapSnapshot)=>void;powerScale:PowerScale;onPowerScale:(scale:PowerScale)=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const [day,setDay]=useState(initialDay),keys=useMemo(()=>inputs.map(i=>i.key),[inputs]);
  // The last read drawn stays, with its own times, while another period opens.
  const last=useRef<SnapFrame|null>(null);
  const [preferences,setPreferences]=useTabState<Preferences>('snap.playbackPreferences',{zone:'UTC',speed:1,loop:false,span:1});
  useEffect(()=>{
    const previous=document.activeElement as HTMLElement|null,el=dialog.current!;
    el.showModal();const overflow=document.body.style.overflow;document.body.style.overflow='hidden';
    return()=>{el.close();document.body.style.overflow=overflow;previous?.focus();};
  },[]);
  return createPortal(<dialog ref={dialog} className="snap-movie" aria-label="SNAP history playback" onCancel={e=>{if(e.target===e.currentTarget){e.preventDefault();onClose();}}}>
    <PlaybackDay key={`${day}/${preferences.span}`} day={day} inputs={inputs} keys={keys} last={last} onDay={setDay} onClose={onClose} onSelect={onSelect} preferences={preferences} onPreferences={setPreferences} powerScale={powerScale} onPowerScale={onPowerScale}/>
  </dialog>,document.body);
}

function PlaybackDay({day,inputs,keys,last,onDay,onClose,onSelect,preferences,onPreferences,powerScale,onPowerScale}:{day:string;inputs:PlaybackInput[];keys:string[];last:{current:SnapFrame|null};onDay:(d:string)=>void;onClose:()=>void;onSelect:(s:SnapSnapshot)=>void;preferences:Preferences;onPreferences:(p:Preferences)=>void;powerScale:PowerScale;onPowerScale:(scale:PowerScale)=>void}){
  const dates=useSnapResource('/api/snap-workspace/spectra-days',60000);
  const periods=snapPeriods(dates.data?.days??[],day,Date.now()/1000),span=selectedPeriod(periods,preferences.span);
  // Fresh when opened, then pinned for the whole session, even across an
  // hourly acquisition. Never replace the sequence or its axes mid-play.
  const manifest=useCachedResource(periods.length?playbackUrl(day,span):null,0,{maxAge:300000,background:true});
  const limits=useCachedResource(manifest.data?.snapshots.length?limitsUrl(manifest.data):null,0,{maxAge:300000,keepPrevious:true,background:true});
  const snapshots:SnapSnapshot[]=useMemo(()=>manifest.data?.snapshots.map((s:SnapSnapshot)=>({...s,day:snapDay(s.at)}))??NONE,[manifest.data]);
  const times=useMemo(()=>snapshots.map(s=>s.at),[snapshots]);
  const [index,setIndex]=useState(0),[playing,setPlaying]=useState(false),[expanded,setExpanded]=useState<PlaybackInput|null>(null);
  const {speed,loop,zone}=preferences;
  const [size,setSize]=useState({width:1200,height:700});
  const stage=useRef<HTMLDivElement>(null), seen=useRef(new Map<string,string>());
  const deadline=useRef<number|null>(null),previousSpeed=useRef(speed),waiting=useRef(false);
  const {frame,current,loaded,complete,ahead,has,error,retry}=useSnapMovie(snapshots,keys,manifest.data?.freq_mhz??NO_FREQ,index,last);
  const failure=dates.error||manifest.error||error||(dates.data&&!periods.length?'No saved spectra in this period':'');
  const shown=frame?.snapshot??null,ready=current;
  // The extremes of the whole period; until they are here, those of the reads
  // drawn so far. The axes settle once and stay.
  const seenRange=useRef<Record<string,[number,number]>>({});
  const range=useMemo(()=>{
    const known=limits.data?.limits_db;
    if(!known&&frame)for(const key of keys)for(const v of frame.spectrum(key)??[]){
      const held=seenRange.current[key]??=[Infinity,-Infinity];if(v<held[0])held[0]=v;if(v>held[1])held[1]=v;
    }
    const values:number[]=keys.flatMap(key=>known?known[key]??[]:seenRange.current[key]??[]);
    return powerScale==='linear'?linearPowerRange(values.map(dbToLinear)):snapRange(values,SNAP_REFERENCE_POWER);
  },[limits.data,limits.data?null:frame,keys,powerScale]);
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
  useEffect(()=>{
    const hide=()=>{if(document.hidden)setPlaying(false);};document.addEventListener('visibilitychange',hide);
    return()=>document.removeEventListener('visibilitychange',hide);
  },[]);
  const next=playbackNext(index,snapshots.length,loop),nextHere=next===null||has(next),enough=nextHere&&(complete||ahead>=Math.min(Math.ceil(RESUME_S*speed),snapshots.length-1-index));
  // Play waits only for the reads about to be drawn. Once it had to, it goes on
  // when some seconds are here, not to stop again at once.
  if(!playing)waiting.current=false;else if(waiting.current)waiting.current=!enough;else if(!nextHere)waiting.current=true;
  const stopped=waiting.current;
  useEffect(()=>{
    if(!playing||!ready||stopped||document.hidden){deadline.current=null;return;}
    if(previousSpeed.current!==speed){deadline.current=null;previousSpeed.current=speed;}
    const period=1000/speed;
    if(deadline.current===null)deadline.current=performance.now()+period;
    const timer=window.setTimeout(()=>{
      // Include rendering time in the interval, rather than adding it to each
      // frame's dwell. No saved read is skipped.
      deadline.current=performance.now()+period;
      if(next===null)setPlaying(false);else setIndex(next);
    },Math.max(0,deadline.current-performance.now()));
    return()=>window.clearTimeout(timer);
  },[playing,ready,stopped,next,speed]);
  const changed=(frame?.boards??[]).filter(b=>{
    if(b.ts===null)return false;
    const identity=JSON.stringify([b.eq_epoch,b.fft_shift]);
    if(!seen.current.has(b.ip))seen.current.set(b.ip,identity);
    return seen.current.get(b.ip)!==identity;
  });
  const boardFor=(input:PlaybackInput)=>frame?.boards.find(b=>b.ip===input.ip),saved=(b:StepBoard|undefined)=>!!b&&b.ts!==null&&!b.error;
  const missing=frame?inputs.filter(i=>!saved(boardFor(i))).length:0;
  const gap=frame&&frame.index>0?playbackGap(frame.movie.snapshots[frame.index-1].at,frame.snapshot.start,manifest.data?.configured_interval_s??3600):null;
  const progress=complete?'All reads loaded':`Loading · ${loaded} / ${snapshots.length} reads`;
  const status=failure&&!ready?'Playback unavailable':!manifest.data?'Opening saved history…':!snapshots.length?'No saved reads in this interval':!ready?'Loading this read…':stopped?'Playing · waiting for the next reads':playing?'Playing':index===snapshots.length-1?'End of playback':'Paused';
  return <section className="snap-movie-content">
    <header className="snap-movie-header"><div><h2>SNAP history</h2><span>{inputs.length} inputs · current wiring · 30.52 kHz · native channels · fixed axes · {powerLabel(powerScale,'native')}</span></div>
      <div className="snap-movie-clock">{shown?<SpectrumClocks at={shown.at} lst={shown.lst} dark/>:<strong>{day}</strong>}<small>{status}{snapshots.length?` · read ${index+1} / ${snapshots.length}`:''}</small></div>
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
      <span className="snap-movie-cadence">1× = 1 s per saved read{snapshots.length?` · ${progress}`:''}</span>
      <button disabled={!ready} onClick={()=>{if(shown){onSelect(shown);onClose();}}}>Open this read</button>
    </div>
    <p className="playback-resolution">Frequency resolution: 30.52 kHz · Integration time: shown per plot from the saved board settings · Scheduled reads: {manifest.data?.configured_interval_s?`${manifest.data.configured_interval_s/60} min`:'unknown'}</p>
    {manifest.data&&<HistoryGaps times={times} start={manifest.data.start} end={Math.min(manifest.data.end,Date.now()/1000)} cadence={manifest.data.configured_interval_s} zone={zone}/>}
    <div className="snap-movie-timeline" title={manifest.data?`${playbackStamp(manifest.data.start,zone)} to ${playbackStamp(manifest.data.end,zone)}`:undefined}><button aria-label="Playback previous read" disabled={index===0} onClick={()=>pick(index-1)}>‹</button><input aria-label="Playback saved time" type="range" min={0} max={Math.max(0,snapshots.length-1)} value={index} disabled={snapshots.length<2} aria-valuetext={snapshots[index]?playbackStamp(snapshots[index].at,zone):'No saved read'} onChange={e=>pick(Number(e.target.value))}/><button aria-label="Playback next read" disabled={index>=snapshots.length-1} onClick={()=>pick(index+1)}>›</button><span>{gap??'Saved reads only · no interpolation'}{missing&&shown?` · ${missing} inputs without a saved spectrum`:''}{changed.length?` · EQ/FFT differs from first saved setting on SNAP ${changed.map(b=>b.feng_id).join(', ')}`:''}</span></div>
    {failure&&<div className="snap-movie-error"><Notice>{failure}</Notice>{error&&<button onClick={retry}>Retry saved read</button>}</div>}
    {manifest.data&&!snapshots.length&&<Notice>No saved spectra from {playbackStamp(manifest.data.start,zone)} to {playbackStamp(manifest.data.end,zone)} ({duration(manifest.data.end-manifest.data.start)}). Choose another interval.</Notice>}
    <div className="snap-movie-stage" ref={stage} aria-busy={!ready&&!failure} data-frame={ready?index:undefined} data-buffered={complete} data-loaded={loaded}>
      {frame&&!expanded&&(ready||!manifest.data||snapshots.length)?<div className="snap-movie-grid" style={{gridTemplateColumns:`repeat(${columns},minmax(0,1fr))`,gridTemplateRows:`repeat(${rows},minmax(168px,1fr))`}}>{inputs.map(input=>{
        const b=boardFor(input);
        return <article key={input.key} className={`snap-movie-card${input.beamforming?' in-beamforming':''}`} data-input-key={input.key}>
          <header title={b?.before_rewire?`${input.ip} ADC ${input.adc} before the rebuild: another antenna`:undefined}><strong>{b?.before_rewire?`ADC ${input.adc}`:input.label??input.station??`ADC ${input.adc}`}</strong><span>{b?.before_rewire?`${input.ip} · before rebuild`:input.label?`F-engine ${input.snap}`:<>SNAP {input.snap} {input.slot?`· SLOT ${input.slot} `:''}· ADC {input.adc}</>}</span></header>
          <button className="snap-plot-trigger" aria-label={`Expand playback SNAP ${input.snap} ADC ${input.adc}`} onClick={()=>{setPlaying(false);setExpanded(input);}}><SnapMoviePlot freq={frame.movie.freq} values={frame.spectrum(input.key)} range={range} powerScale={powerScale}/></button>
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
          <span role="status">{status} · read {index+1} / {snapshots.length}</span></div>
        <div><button aria-label="Previous antenna read" disabled={index===0} onClick={()=>pick(index-1)}>‹</button>
          <input type="range" aria-label="Zoomed antenna saved time" min={0} max={Math.max(0,snapshots.length-1)} value={index} disabled={snapshots.length<2} aria-valuetext={snapshots[index]?playbackStamp(snapshots[index].at,zone):'No saved read'} onChange={e=>pick(Number(e.target.value))}/>
          <button aria-label="Next antenna read" disabled={index>=snapshots.length-1} onClick={()=>pick(index+1)}>›</button></div>
        <p>{gap??'Saved reads only · no interpolation'}{changed.some(b=>b.ip===expanded.ip)?' · EQ/FFT differs from first saved setting':''}</p>
        {(manifest.error||error)&&<div role="alert">{manifest.error||error}{error&&<button onClick={retry}>Retry antenna read</button>}</div>}
      </div>}>
      <div className="snap-expanded" data-frame={ready?index:undefined} data-buffered={complete} data-loaded={loaded} data-input-key={expanded.key}><p>{boardFor(expanded)?.before_rewire?`${expanded.ip} · ADC ${expanded.adc} · before the rebuild, another antenna`:<>{expanded.label??expanded.station??'Unassigned input'} · SNAP {expanded.snap} SLOT {expanded.slot} ADC {expanded.adc}</>}</p>
        {frame?<><SpectrumClocks at={boardFor(expanded)?.ts} lst={boardFor(expanded)?.lst}/><p>Frequency resolution: 30.52 kHz · {boardFor(expanded)?.integration_s!=null?`Integration time: ${Number(boardFor(expanded)?.integration_s).toPrecision(4)} s`:'Integration time unavailable'}</p><SnapPlot freq={frame.movie.freq} values={frame.spectrum(expanded.key)} range={range} powerScale={powerScale}/>{boardFor(expanded)?.error&&<p>Saved board read unavailable.</p>}</>:<p role="status">{status}</p>}
      </div>
    </FigureZoom>}
  </section>;
}
