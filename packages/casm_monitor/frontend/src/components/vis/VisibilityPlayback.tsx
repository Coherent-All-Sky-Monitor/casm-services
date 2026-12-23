import {CSSProperties,memo,useCallback,useEffect,useMemo,useRef,useState,type ReactNode,type RefObject} from 'react';
import {createPortal} from 'react-dom';
import {FigureZoom} from '../FigureZoom';
import {SpectrumClocks} from '../SpectrumClocks';
import {Notice} from '../Workspace';
import {useCachedResource,useTabState} from '../CachedResource';
import {HistoryCoverage,selectedPeriod,visibilityPeriods} from '../../lib/historyPeriods';
import {playbackColumns,playbackNext,playbackStamp,PlaybackTimeZone} from '../snapPlaybackModel';
import {Antenna,BaselineLabel,LayoutMap,location,QUANTITIES,Quantity,Spectrum,wiringLabel} from './ArrayPlots';
import {AutoRangeMode,CHUNK_CONCURRENCY,chunkAt,chunkValue,Encoding,framePlan,lowerBound,MANIFEST_RETRY_DELAYS,MANIFEST_STALL_MS,MANIFEST_VERSION,manifestSource,MovieChunk,MovieManifest,MOVIE_BUFFER_BYTES,movieBytes,movieOrder,READY_STALL_MS,RenewalBudget,retainedStart,RollingSpectra,sharedSpectrumRange,VISIBILITY_SPEEDS,visibilityCompactColumns,visibilityDuration,windowFirst} from './visibilityPlaybackModel';
import {visibilityFrames,useVisibilityFrames} from './useVisibilityFrames';
import {VisibilityDynamic} from './VisibilityDynamic';
import {PowerScale} from '../powerScale';
import {PowerScaleControl} from '../PowerScaleControl';
import '../../snap-playback.css';
import '../../visibility-playback.css';
import {HistoryGaps} from '../HistoryGaps';
import {PlaybackPreparation} from '../PlaybackPreparation';
import {PlaybackRequestError,readJson,SlotPool,withRetries} from '../../lib/playbackBuffer';
import {REFERENCE_LABELS,referenceLabel} from './processingTitles';
import {baselineDescription} from './baselineGeometry';
import {admitBlocks,antennaTag,blockLoad,boardBlocks,boards,isProvisional,PAGE_LIMIT,pageOf,rebuiltLines,type BoardBlock} from './provisionalInputs';
import {useBlockSight} from './useBlockSight';
import {BOARD_NEAR_SCREENS} from './stripSettings';
const savedManifests=new Map<string,MovieManifest>();

export type MovieOptions={mode:string;view:string;quantity:Quantity;reference:string;referenceInput:number;arrangement:string;windowHours:number;statistic:'latest'|'mean';log:boolean;powerScale:PowerScale;zone:PlaybackTimeZone;band:number[];selected:number[];end:number};
/** `block`: the board whose movie holds the pair (all-boards History). */
type Expanded={pair:number;a:Antenna;b:Antenna;conjugate:boolean;block?:string};
const MemoSpectrum=memo(Spectrum);

async function loadManifest(requestQuery:string,signal:AbortSignal){
  const d=await withRetries(()=>readJson<MovieManifest>('/api/science/array/playback?'+requestQuery,signal,MANIFEST_STALL_MS,'History unavailable'),MANIFEST_RETRY_DELAYS,signal);
  if(d.version!==MANIFEST_VERSION||!d.chunks?.length||!d.times?.length||d.first_frame>=d.times.length)throw new Error('Empty visibility sequence');
  return d;
}
async function loadPrepared(d:MovieManifest,signal:AbortSignal){
  const prepared=await withRetries(()=>readJson<MovieManifest>('/api/science/array/playback-ready?id='+d.id,signal,READY_STALL_MS,'History preparation unavailable'),MANIFEST_RETRY_DELAYS,signal);
  if(prepared.id!==d.id||prepared.prepared===false)throw new Error('History preparation returned a different sequence');
  return prepared;
}

/** Renewal re-requests the same query after 409/410, keeping the current
 * description on screen; unchanged chunk URLs stay buffered. Bounded per
 * query until the movie is ready again. Renewals and reloads send no subset
 * hint, so a stale longer-period parent cannot answer them. */
function useManifest(query:string,cache:Map<string,MovieManifest>,attempt:number,encoding:Encoding){
  const [result,setResult]=useState<{query:string;data:MovieManifest}|null>(null),[error,setError]=useState('');
  const [token,setToken]=useState(0),[generation,setGeneration]=useState(0);
  const keep=useRef(false),renewals=useRef(new RenewalBudget()),timer=useRef<number|undefined>(),reloaded=useRef(attempt);
  const renew=useCallback((reason:string,failure:object)=>{
    if(!renewals.current.claim(failure)||timer.current!==undefined)return;
    const delay=renewals.current.next(query);
    if(delay===null){setError(reason);return;}
    cache.delete(query);
    timer.current=window.setTimeout(()=>{timer.current=undefined;keep.current=true;setToken(n=>n+1);},delay);
  },[query,cache]);
  const settle=useCallback(()=>{renewals.current.settle(query);},[query]);
  useEffect(()=>()=>{window.clearTimeout(timer.current);timer.current=undefined;},[query]);
  useEffect(()=>{
    if(!query){setResult(null);setError('');return;}
    const renewing=keep.current;keep.current=false;
    const reload=reloaded.current!==attempt;reloaded.current=attempt;
    const params=new URLSearchParams(query);
    setError('');
    const {cached,parent}=manifestSource(query,cache,renewing||reload,m=>{
      const plan=framePlan(m,m.first_frame,encoding,params.get('include_context')==='true',false,1);
      return plan.complete&&plan.wanted.every(k=>!!visibilityFrames.chunk(m,k,encoding));
    });
    if(cached){setResult({query,data:cached});return;}
    if(!renewing)setResult(null);
    const controller=new AbortController();
    if(parent){params.set('reuse_id',parent.id);params.set('end',String(parent.selection.end));}
    const requestQuery=params.toString();
    const run=async()=>{
      let d=await loadManifest(requestQuery,controller.signal);
      if(controller.signal.aborted)return;
      // Download the native chunks while the server computes fixed scales.
      setResult({query,data:d});if(renewing)setGeneration(n=>n+1);
      if(d.prepared===false)d=await loadPrepared(d,controller.signal);
      if(!controller.signal.aborted){cache.set(query,d);while(cache.size>8)cache.delete(cache.keys().next().value!);setResult({query,data:d});}
    };
    // Let rapid period/input choices settle before starting the expensive disk read.
    const delay=window.setTimeout(()=>run().catch(e=>{
      if(controller.signal.aborted)return;
      if(e instanceof PlaybackRequestError&&e.renewable)renew(e.message,e);else setError(e.message);
    }),parent||renewing?0:150);
    return()=>{window.clearTimeout(delay);controller.abort();};
  },[query,cache,attempt,encoding,token,renew]);
  return {data:result?.query===query?result.data:null,error,generation,renew,settle};
}

/** A buffered movie at one integration: the moving window's chunks and the spectra. */
type Frame={m:MovieManifest;index:number;chunks:MovieChunk[];spectra:(number|null)[][]};
/** One board of the all-boards History, as the dialog sees it. */
type BoardMovie={m:MovieManifest|null;bytes:number|null;priority:number;ready:boolean;loaded:number;total:number;error:string};
/** Chunk downloads of all History boards together: one connection stays free
 * for manifests, boards on screen go first. */
const boardSlots=new SlotPool(CHUNK_CONCURRENCY);
const WAITING='Loads when scrolled into view';

/** The frame of `m` at `index` once it is buffered (`ready`). */
function useMovieFrame(m:MovieManifest|null,ready:boolean,index:number,encoding:Encoding,windowed:boolean,view:string,statistic:string,quantity:Quantity,autoPower:boolean):Frame|null{
  const cache=visibilityFrames;
  const first=m?windowFirst(m,index):0;
  const chunks=useMemo(()=>{
    if(!m||!ready)return [];
    const out=[];for(let k=chunkAt(m,windowed?first:index);k<=chunkAt(m,index);k++){const c=cache.chunk(m,k,encoding);if(c)out.push(c);}return out;
  },[m,ready,first,index,windowed,encoding,cache]);
  const rolling=useMemo(()=>m?new RollingSpectra(m.pairs.length,m.freq_mhz.length):null,[m,encoding]);
  const spectra=useMemo(()=>{
    if(!m||!ready||view!=='spectrum')return [];
    const q=autoPower?'real':quantity;
    if(statistic==='mean'){
      rolling!.update(first,index,i=>cache.get(m,i,encoding));
      return m.pairs.map((_,p)=>rolling!.spectrum(p,q));
    }
    const c=cache.get(m,index,encoding)!;
    return m.pairs.map((_,p)=>m.freq_mhz.map((_,ch)=>chunkValue(c,index,p,ch,q)));
  },[m,ready,index,first,encoding,view,statistic,quantity,autoPower,rolling,cache]);
  return useMemo(()=>m&&ready?{m,index,chunks,spectra}:null,[m,ready,index,chunks,spectra]);
}

/** One board of the all-boards History: its own manifest, read once the board
 * comes within BOARD_NEAR_SCREENS of the stage's view, and its chunks while the
 * dialog admits it (admitBlocks). Cards are drawn only near the view. */
function HistoryBoard({block,query,attempt,encoding,windowed,loop,speed,at,admitted,waiting,stage,height,columns,view,statistic,quantity,autoPower,expanded,card,zoom,onMovie}:{
  block:BoardBlock;query:string;attempt:number;encoding:Encoding;windowed:boolean;loop:boolean;speed:number;at:number|undefined;admitted:boolean;waiting:string;
  stage:RefObject<HTMLDivElement|null>;height:number;columns:number;view:string;statistic:string;quantity:Quantity;autoPower:boolean;expanded:Expanded|null;
  card:(id:number,frame:Frame,block:string)=>ReactNode;zoom:(m:MovieManifest,index:number,frame:Frame|null,buffered:boolean)=>ReactNode;onMovie:(key:string,movie:BoardMovie|null)=>void}){
  const ref=useRef<HTMLElement>(null);
  const sight=useBlockSight(ref,BOARD_NEAR_SCREENS,stage),load=blockLoad(sight);
  const manifest=useManifest(load.on?query:'',savedManifests,attempt,encoding),m=manifest.data;
  const index=m?Math.max(m.first_frame,Math.min(m.times.length-1,lowerBound(m.times,at??m.times[m.first_frame]))):0;
  const buffer=useVisibilityFrames(m,index,encoding,windowed,loop,visibilityFrames,speed,manifest.generation,{pool:boardSlots,priority:load.priority,admitted});
  const {renew,settle}=manifest;
  useEffect(()=>{if(m&&buffer.renewal)renew(buffer.renewal.message,buffer.renewal);},[m,buffer.renewal,renew]);
  const ready=!!m&&m.prepared!==false&&buffer.fullyReady;
  useEffect(()=>{if(ready)settle();},[ready,settle]);
  useEffect(()=>{if(attempt)buffer.retry();},[attempt]);
  const frame=useMovieFrame(m,ready,index,encoding,windowed,view,statistic,quantity,autoPower);
  const error=manifest.error||buffer.error,bytes=m?movieBytes(m,encoding,windowed):null;
  useEffect(()=>{onMovie(block.key,{m,bytes,priority:load.priority,ready,loaded:buffer.loaded,total:buffer.total,error});},[m,bytes,load.priority,ready,buffer.loaded,buffer.total,error]);
  useEffect(()=>()=>onMovie(block.key,null),[block.key]);
  const open=expanded?.block===block.key;
  // Out of range a board loads nothing; its chunks stay until another board needs the room.
  const status=error?`Playback unavailable · ${error}`:!load.on||load.parked&&!ready?WAITING:!m?'Preparing saved sequence & fixed scales…':ready?''
    :!admitted?waiting:m.prepared===false&&buffer.fullyReady?'Finalizing fixed scales…':`Loading whole interval · ${buffer.loaded} / ${buffer.total} batches`;
  const rows=Math.ceil(block.inputs.length/columns);
  return <section ref={ref} className="vis-movie-board" id={`history-${block.id}`} data-board={block.key} data-buffered={ready} aria-busy={!ready}>
    <header><h3>{block.label}</h3>{status&&<span role="status">{status}</span>}</header>
    {frame&&sight.near&&!open?<div className="snap-movie-grid" style={{gridTemplateColumns:`repeat(${columns},minmax(0,1fr))`,gridTemplateRows:`repeat(${rows},minmax(170px,1fr))`,height} as CSSProperties}>
      {block.inputs.map(id=>card(id,frame,block.key))}</div>
      :<div className="snap-movie-empty" style={{height}}>{open?'Baseline open in zoom':status||block.label}</div>}
    {open&&m&&zoom(m,frame?.index??index,frame,buffer.ready)}
  </section>;
}

export function VisibilityPlayback({initial,inputs,onClose}:{initial:MovieOptions;inputs:Antenna[];onClose:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const [options,setOptions]=useState(initial),[cursor,setCursor]=useState<number|null>(null);
  const [savedSpan,setSpan]=useTabState<number>('vis.playbackSpan',1);
  const coverage=useCachedResource<HistoryCoverage>('/api/science/array/history?resolution=full',0,{maxAge:60000,background:true});
  const periods=visibilityPeriods(coverage.data,options.end),span=selectedPeriod(periods,savedSpan);
  const [autoRange,setAutoRange]=useTabState<AutoRangeMode>('vis.playbackAutoRange','history');
  const [speed,setSpeed]=useState(1),[loop,setLoop]=useState(false),[playing,setPlaying]=useState(false),[expanded,setExpanded]=useState<Expanded|null>(null);
  const [attempt,setAttempt]=useState(0),[size,setSize]=useState({width:1200,height:700});
  const cache=visibilityFrames,manifests=savedManifests;
  const stage=useRef<HTMLDivElement>(null),deadline=useRef<number|null>(null),previousSpeed=useRef(speed);
  const mode=options.view==='matrix'?'matrix':options.mode;
  const autoPower=mode==='auto'&&options.quantity==='amp';
  const encoding:Encoding=autoPower?'power':'complex';
  const windowed=options.view!=='spectrum'||options.statistic==='mean';
  // Above PAGE_LIMIT inputs (one manifest's limit): Spectrum and Dynamic spectrum
  // open one manifest per board as it scrolls into view; All pairs shows one board.
  const [matrixBoard,setMatrixBoard]=useState<string|null>(null);
  const groups=useMemo(()=>options.view!=='matrix'&&options.selected.length>PAGE_LIMIT?boardBlocks(options.selected,inputs):null,[options.view,options.selected,inputs]);
  const matrixPage=options.view==='matrix'?pageOf(options.selected,inputs,matrixBoard):null;
  const shownIds=matrixPage?.paged?matrixPage.shown:options.selected;
  const queryOf=(ids:number[])=>periods.length?new URLSearchParams({resolution:'full',include_context:String(windowed),inputs:ids.join(','),mode,reference_input:String(mode==='cross'?options.referenceInput:0),reference:options.reference,
    span_days:String(span),window_hours:String(options.windowHours),end:String(options.end),fmin:String(options.band[0]),fmax:String(options.band[1]),
    defer_limits:'true',buffer_bytes:String(MOVIE_BUFFER_BYTES),encoding,version:String(MANIFEST_VERSION)}).toString():'';
  const query=groups?'':queryOf(shownIds);
  const manifest=useManifest(query,manifests,attempt,encoding);
  // Board movies (all-boards History): the first board with a manifest gives the timeline.
  const [movies,setMovies]=useState<Map<string,BoardMovie>>(()=>new Map());
  const onMovie=useCallback((key:string,movie:BoardMovie|null)=>setMovies(old=>{const next=new Map(old);if(movie)next.set(key,movie);else next.delete(key);return next;}),[]);
  const boardMovies=groups?groups.map(g=>movies.get(g.key)):[];
  const admitted=groups?admitBlocks(groups.map((g,j)=>({key:g.key,priority:boardMovies[j]?.priority??2,bytes:boardMovies[j]?.bytes??null})),MOVIE_BUFFER_BYTES):null;
  const held=groups?boardMovies.filter((b,j)=>b&&admitted!.has(groups[j].key)):[];
  const m=groups?boardMovies.find(b=>b?.m)?.m??null:manifest.data;
  const requestedIndex=m?Math.max(m.first_frame,Math.min(m.times.length-1,lowerBound(m.times,cursor??m.times[m.first_frame]))):0;
  const buffer=useVisibilityFrames(groups?null:m,requestedIndex,encoding,windowed,loop,cache,speed,manifest.generation);
  const {renew,settle}=manifest;
  // A changed (409) or forgotten (410) sequence renews its description quietly.
  useEffect(()=>{if(!groups&&m&&buffer.renewal)renew(buffer.renewal.message,buffer.renewal);},[m,buffer.renewal,renew]);
  // All boards: playable once every admitted board is buffered.
  const fullyReady=groups?held.length>0&&held.every(b=>b!.ready):!!m&&m.prepared!==false&&buffer.fullyReady;
  const loaded=groups?held.reduce((n,b)=>n+b!.loaded,0):buffer.loaded,total=groups?held.reduce((n,b)=>n+b!.total,0):buffer.total;
  const committed=useRef<{m:MovieManifest;encoding:Encoding;windowed:boolean;index:number}|null>(null),warming=useRef(true);
  if(m&&fullyReady)committed.current={m,encoding,windowed,index:requestedIndex};
  const ready=!!m&&fullyReady&&committed.current?.m===m&&committed.current?.encoding===encoding&&committed.current?.windowed===windowed;
  useEffect(()=>{if(!groups&&ready)settle();},[ready,settle]);
  const index=ready?committed.current!.index:requestedIndex;
  const frame=useMovieFrame(groups?null:m,ready,index,encoding,windowed,options.view,options.statistic,options.quantity,autoPower);
  // One scale for all selected autos: every board's saved limits.
  const limitSets=groups?boardMovies.flatMap(b=>b?.m?[b.m]:[]):m?[m]:[];
  const sharedPowerRange=autoPower&&limitSets.length?sharedSpectrumRange(limitSets.flatMap(x=>x.limits.map(l=>l.spectrum[options.powerScale==='db'?'power_log':'power']))):undefined;
  const rangeControl=autoPower&&options.view==='spectrum'&&<div className="snap-movie-range vis-auto-range" role="group" aria-label="Auto power Y-axis range"><span>Y-axis</span>{([['antenna','Fit each antenna'],['shared','Shared across antennas'],['history','Fixed through history']] as const).map(([value,label])=><button key={value} type="button" aria-pressed={autoRange===value} onClick={()=>{setPlaying(false);setAutoRange(value);}}>{label}</button>)}</div>;
  const change=(delta:Partial<MovieOptions>)=>{setPlaying(false);setExpanded(null);if(m)setCursor(m.times[index]);setOptions(o=>({...o,...delta}));};
  const seek=(i:number)=>{if(m){setPlaying(false);setCursor(m.times[i]);}};
  const toggle=()=>{if(playing)setPlaying(false);else if(ready){if(m&&index===m.times.length-1)setCursor(m.times[m.first_frame]);setPlaying(true);}};
  useEffect(()=>{
    const previous=document.activeElement as HTMLElement|null,el=dialog.current!;el.showModal();
    const overflow=document.body.style.overflow;document.body.style.overflow='hidden';
    return()=>{el.close();document.body.style.overflow=overflow;previous?.focus();};
  },[]);
  useEffect(()=>{
    const measure=()=>{const el=stage.current;if(el?.clientWidth&&el.clientHeight)setSize({width:el.clientWidth,height:el.clientHeight});};
    measure();const timer=window.setTimeout(measure,0),observer=new ResizeObserver(measure);observer.observe(stage.current!);
    return()=>{observer.disconnect();window.clearTimeout(timer);};
  },[]);
  const boardError=held.find(b=>b!.error)?.error??boardMovies.find(b=>b?.error)?.error??'';
  const error=coverage.error||(coverage.data&&!periods.length?'No saved visibility data in this period':'')||(groups?boardError:manifest.error||buffer.error);
  useEffect(()=>{if(error)setPlaying(false);},[error]);
  useEffect(()=>{
    const hide=()=>{if(document.hidden)setPlaying(false);};document.addEventListener('visibilitychange',hide);return()=>document.removeEventListener('visibilitychange',hide);
  },[]);
  const runway=groups?fullyReady:buffer.runwayReady;
  useEffect(()=>{
    if(!playing||!ready||!m||document.hidden){deadline.current=null;warming.current=true;return;}
    if(previousSpeed.current!==speed){deadline.current=null;previousSpeed.current=speed;warming.current=true;}
    if(warming.current&&!runway)return;
    warming.current=false;
    const period=1000/speed;if(deadline.current===null)deadline.current=performance.now()+period;
    const timer=window.setTimeout(()=>{
      deadline.current=performance.now()+period;
      const next=playbackNext(index-m.first_frame,m.times.length-m.first_frame,loop);
      if(next===null)setPlaying(false);else setCursor(m.times[m.first_frame+next]);
    },Math.max(0,deadline.current-performance.now()));return()=>window.clearTimeout(timer);
  },[playing,ready,runway,m,index,speed,loop,expanded]);
  const antennas=m?.inputs??inputs,provisional=isProvisional(antennas);
  // Without antenna positions, and with one block per board, only SNAP order applies.
  const arrangement=provisional||groups?'snap':options.arrangement,ordered=movieOrder(antennas,shownIds,arrangement);
  const ref=antennas.find(a=>a.packet_idx===options.referenceInput);
  const compact=arrangement==='compact';
  const columns=compact?visibilityCompactColumns(ordered.length,size.width):playbackColumns(ordered.length||1,size.width,size.height),rows=Math.ceil(ordered.length/columns);
  const at=m?.times[index],label=autoPower?'Power':QUANTITIES.find(q=>q[0]===options.quantity)![1];
  const day=new Date(options.end*1000).toISOString().slice(0,10);
  const waitingLine=`Waiting: the boards nearer the view fill the ${Math.round(MOVIE_BUFFER_BYTES/1024**2)} MiB browser buffer`;
  const status=error?'Playback unavailable':!m?(groups?`Preparing saved sequences · ${groups.length} boards, each as it scrolls into view`:'Preparing saved sequence & fixed scales…')
    :!ready?`Loading whole interval${groups?` · ${held.length} board${held.length===1?'':'s'}`:''} · ${loaded} / ${total} batches`:playing?'Playing · fully buffered':'Ready · fully buffered';
  const resolution=m?`Frequency resolution: ${((m.channel_width_mhz??Math.abs(m.freq_mhz[1]-m.freq_mhz[0]))*1000).toFixed(2)} kHz · Integration time: ${m.integration_s.toFixed(2)} s`:'';
  const gap=m&&index>m.first_frame&&m.times[index]-m.times[index-1]>m.integration_s*1.5;
  const pairFor=(mm:MovieManifest,a:Antenna,b:Antenna,block?:string):Expanded|null=>{
    let pair=mm.pairs.findIndex(([i,j])=>i===a.packet_idx&&j===b.packet_idx);let conjugate=false;
    if(pair<0){pair=mm.pairs.findIndex(([i,j])=>i===b.packet_idx&&j===a.packet_idx);conjugate=true;}
    return pair<0?null:{pair,a,b,conjugate,...(block?{block}:{})};
  };
  const open=(p:Expanded)=>{setPlaying(false);setExpanded(p);};
  const closeExpanded=()=>{setPlaying(false);setExpanded(null);};
  const plot=(p:Expanded,f:Frame,mini=false)=>options.view==='spectrum'
    ?<MemoSpectrum key={autoPower?autoRange:'default'} values={f.spectra[p.pair]??[]} freq={f.m.freq_mhz} quantity={options.quantity} log={!autoPower&&options.log&&options.quantity==='amp'} powerScale={autoPower?options.powerScale:undefined} range={autoPower&&autoRange==='antenna'?undefined:autoPower&&autoRange==='shared'?sharedPowerRange:f.m.limits[p.pair].spectrum[autoPower?(options.powerScale==='db'?'power_log':'power'):options.quantity==='amp'&&options.log?'amp_log':options.quantity]}/>
    :<VisibilityDynamic manifest={f.m} chunks={f.chunks} index={f.index} pair={p.pair} quantity={options.quantity} zone={options.zone} mini={mini} conjugate={p.conjugate} powerScale={autoPower?options.powerScale:undefined}/>;
  const card=(a:Antenna,f:Frame,block?:string)=>{
    const b=mode==='auto'?a:ref,p=b?pairFor(f.m,a,b,block):null;if(!p)return null;
    return <article className={`snap-movie-card vis-movie-card${a.beamforming?' in-beamforming':''}`} key={a.packet_idx} data-input={a.packet_idx}>
      <header><strong>{a.station}{antennaTag(a)&&<small>{antennaTag(a)}</small>}<BaselineLabel antenna={a} reference={b}/></strong><span>{a.packet_idx===b!.packet_idx?'auto':`× ${b!.station}`}<small>{wiringLabel(a)}</small></span></header>
      <button className="vis-movie-trigger" aria-label={`Enlarge playback ${a.station}`} onClick={()=>open(p)}>{plot(p,f)}</button>
      <footer>{label} · {((f.m.channel_width_mhz??Math.abs(f.m.freq_mhz[1]-f.m.freq_mhz[0]))*1000).toFixed(2)} kHz · {f.m.integration_s.toFixed(2)} s{windowed?` · ${options.windowHours} h ${options.view==='spectrum'?'average':'window'}`:''}</footer>
    </article>;
  };
  const boardCard=(id:number,f:Frame,block:string)=>{const a=f.m.inputs.find(x=>x.packet_idx===id)??antennas.find(x=>x.packet_idx===id);return a?card(a,f,block):null;};
  const matrix=(f:Frame)=> <div className="vis-movie-matrix"><table><thead><tr><th>V(row, column)</th>{ordered.map(a=><th key={a.packet_idx} scope="col">{a.station}</th>)}</tr></thead><tbody>{ordered.map((a,i)=><tr key={a.packet_idx}><th scope="row">{a.station}</th>{ordered.map((b,j)=>{const p=j>=i?pairFor(f.m,a,b):null;return <td key={b.packet_idx}>{p&&<button aria-label={`Enlarge playback ${a.station} × ${b.station}`} title={baselineDescription(a,b)} onClick={()=>open(p)}>{plot(p,f,true)}{i===j&&<small>auto</small>}</button>}</td>;})}</tr>)}</tbody></table></div>;
  const physical=(f:Frame)=> <div className="vis-movie-stations">{[...new Set(antennas.map(a=>location(a).row))].sort((a,b)=>b-a).map(row=><section key={row}><h4>N{String(row).padStart(2,'0')}</h4><div>{[1,2,3,4,5,6].map(col=>{const a=antennas.find(a=>location(a).row===row&&location(a).col===col);return a&&shownIds.includes(a.packet_idx)?card(a,f):<div className="vis-movie-empty-station" key={col}>E{col}<span>{a?'Hidden':'× No antenna'}</span></div>;})}</div></section>)}</div>;
  const reopen=()=>{if(query)manifests.delete(query);settle();setAttempt(n=>n+1);buffer.retry();};
  // The zoomed baseline of `zm` at `zi`; `zf` once that movie is buffered there.
  const zoom=(z:Expanded,zm:MovieManifest,zi:number,zf:Frame|null,buffered:boolean)=>{
    const zat=zm.times[zi],zseek=(i:number)=>{setPlaying(false);setCursor(zm.times[i]);};
    return <FigureZoom title={`${z.a.station}${z.a.packet_idx===z.b.packet_idx?'':` × ${z.b.station}`} · ${label} · ${playbackStamp(zat,options.zone)}`} onClose={closeExpanded} onBeforeDownload={()=>setPlaying(false)} downloadDisabled={!buffered}
      controls={<div className="vis-zoom-playback" aria-label="Zoomed baseline playback">
        {autoPower&&<PowerScaleControl value={options.powerScale} onChange={powerScale=>{setPlaying(false);setOptions(o=>({...o,powerScale}));}}/>}
        {rangeControl}
        <div><button className="vis-zoom-play" onClick={toggle} disabled={!!error||(!ready&&!playing)} aria-label={playing?'Pause baseline playback':'Play baseline playback'}>{playing?'Pause':zi===zm.times.length-1?'Replay':'Play'}</button>
          <label>Speed<select aria-label="Zoomed baseline playback speed" value={speed} onChange={e=>setSpeed(Number(e.target.value))}>{VISIBILITY_SPEEDS.map(s=><option key={s} value={s}>{s}× · ~{visibilityDuration(zm.times.length-zm.first_frame,s)}</option>)}</select></label>
          <label><input type="checkbox" aria-label="Loop zoomed baseline" checked={loop} onChange={e=>setLoop(e.target.checked)}/>Loop</label>
          <span role="status">{status} · {zi-zm.first_frame+1} / {zm.times.length-zm.first_frame}</span></div>
        <div><button aria-label="Previous baseline frame" disabled={zi<=zm.first_frame} onClick={()=>zseek(zi-1)}>‹</button>
          <input type="range" aria-label="Zoomed baseline saved time" min={zm.first_frame} max={zm.times.length-1} value={zi} aria-valuetext={playbackStamp(zat,options.zone)} onChange={e=>zseek(Number(e.target.value))}/>
          <button aria-label="Next baseline frame" disabled={zi>=zm.times.length-1} onClick={()=>zseek(zi+1)}>›</button></div>
        {!!error&&<div role="alert">{error}<button onClick={reopen}>Reload saved sequence</button></div>}
      </div>}
      >
      <div className="vis-movie-expanded"><SpectrumClocks at={zat} lst={zm.lst[zi]}/><p>{z.a.station}{antennaTag(z.a)&&` · ${antennaTag(z.a)}`} <BaselineLabel antenna={z.a} reference={z.b}/> · {wiringLabel(z.a)}{z.a.packet_idx!==z.b.packet_idx&&<><br/>{z.b.station} · ant {z.b.antenna} · {wiringLabel(z.b)}</>} · {referenceLabel(options.reference)}<br/>{resolution}{windowed?` · ${options.windowHours} h ${options.view==='spectrum'?'average':'window'}`:''}</p>{zf?plot(z,zf):<div className="vis-zoom-buffering"><PlaybackPreparation finalizing={(groups?buffered:buffer.fullyReady)&&zm.prepared===false} preparing={false} loaded={loaded} total={total} error={error} ready={false}/>{error&&<p>{status}</p>}</div>}</div>
    </FigureZoom>;
  };
  // Every board block's card grid fills the stage height, at least 170 px per row.
  const boardHeight=(n:number,cols:number)=>Math.max(size.height-34,Math.ceil(n/cols)*178);
  return createPortal(<dialog ref={dialog} className="snap-movie vis-movie" aria-label="Visibility history playback" onCancel={e=>{if(e.target===e.currentTarget){e.preventDefault();onClose();}}}>
    <section className="snap-movie-content">
      <header className="snap-movie-header"><div><h2>Visibility history</h2><span>{ordered.length} {provisional?'inputs':'antennas'}{groups?` · ${groups.length} boards`:''} · {referenceLabel(options.reference)} · {m?`${((m.channel_width_mhz??Math.abs(m.freq_mhz[1]-m.freq_mhz[0]))*1000).toFixed(2)} kHz · ${m.integration_s.toFixed(2)} s per integration`:'native channels'}</span></div>
        <div className="snap-movie-clock">{m&&at!==undefined?<SpectrumClocks at={at} lst={m.lst[index]} dark/>:<strong>{day}</strong>}<small role="status">{status}{m?` · integration ${index-m.first_frame+1} / ${m.times.length-m.first_frame}`:''}</small></div>
        <button onClick={onClose} autoFocus aria-label="Close visibility playback">Close ×</button></header>
      {m&&(rebuiltLines(m).length>0||m.layout_start!==undefined)&&<div className="array-rebuilt-notes" role="note">{rebuiltLines(m).map(line=><p key={line}>{line}</p>)}{m.layout_start!==undefined&&<p>{m.window_note??`History starts at ${playbackStamp(m.layout_start,options.zone)}, the layout change. Earlier saved data are other inputs and are not joined.`}</p>}</div>}
      {m?.native_resolution&&m.start<retainedStart(m)-m.integration_s&&<Notice>Available native history starts at {playbackStamp(retainedStart(m),options.zone)}. Playback excludes the oldest data that are about to expire.</Notice>}
      <div className="snap-movie-controls">
        <button className="snap-movie-play" onClick={toggle} disabled={!m||!!error||(!ready&&!playing)} aria-label={playing?'Pause visibility playback':'Play visibility playback'}>{playing?'Pause':m&&index===m.times.length-1?'Replay':'Play'}</button>
        <div className="snap-movie-range" aria-label="Visibility playback period">{periods.map(({days,label})=><button key={days} aria-pressed={span===days} onClick={()=>{setPlaying(false);setSpan(days);setCursor(null);}}>{label}</button>)}</div>
        <label>Through · UTC<input type="date" aria-label="Visibility playback date (UTC)" value={day} min={m?new Date(m.availability.start*1000).toISOString().slice(0,10):undefined} max={new Date((m?.availability.end??initial.end)*1000).toISOString().slice(0,10)} onChange={e=>{if(e.target.value){setPlaying(false);setCursor(null);setOptions(o=>({...o,end:Math.min(initial.end,Date.parse(e.target.value+'T00:00:00Z')/1000+86400-.001)}));}}}/></label>
        <label>Speed<select aria-label="Visibility playback speed" title="Estimated full movie duration, excluding buffering. Every saved integration is retained." value={speed} onChange={e=>setSpeed(Number(e.target.value))}>{VISIBILITY_SPEEDS.map(s=><option key={s} value={s}>{s}×{m?` · ~${visibilityDuration(m.times.length-m.first_frame,s)}`:''}</option>)}</select></label>
        <label className="snap-movie-loop"><input type="checkbox" checked={loop} onChange={e=>setLoop(e.target.checked)}/>Loop</label><span className="snap-movie-cadence" title="Estimated at the selected speed; buffering or slow rendering adds time. 1× = 1 integration per second.">{m?`~${visibilityDuration(m.times.length-index,speed)} remaining`:'1× = 1 s per integration'}</span>
      </div>
      {m&&<p className="playback-resolution">{resolution} · Playback speed changes screen timing only.</p>}
      {!(expanded&&m)&&!groups&&<PlaybackPreparation finalizing={buffer.fullyReady&&m?.prepared===false} preparing={!m} loaded={buffer.loaded} total={buffer.total} error={error} ready={ready}/>}
      <div className="snap-movie-controls vis-movie-choices">
        <label>Correlation<select aria-label="Playback correlation" value={options.mode} onChange={e=>change({mode:e.target.value,...(options.view==='matrix'&&e.target.value==='auto'?{view:'spectrum'}:{})})}><option value="auto">Autocorrelations</option><option value="cross">Cross-correlations</option></select></label>
        {options.mode==='cross'&&options.view!=='matrix'&&<label>Reference<select aria-label="Playback reference antenna" value={options.referenceInput} onChange={e=>change({referenceInput:Number(e.target.value)})}>{antennas.map(a=><option key={a.packet_idx} value={a.packet_idx}>{a.station}{antennaTag(a)?` · ${antennaTag(a)}`:''}</option>)}</select></label>}
        <div className="snap-movie-range" aria-label="Playback quantity">{QUANTITIES.map(([q,l])=><button key={q} aria-pressed={q===options.quantity} onClick={()=>change({quantity:q})}>{options.mode==='auto'&&q==='amp'?'Power':l}</button>)}</div>
        {autoPower&&<PowerScaleControl value={options.powerScale} onChange={powerScale=>change({powerScale})}/>}
        {rangeControl}
        <label>View<select aria-label="Playback view" value={options.view} onChange={e=>change({view:e.target.value,...(e.target.value==='matrix'?{mode:'cross'}:{})})}><option value="spectrum">Spectrum</option><option value="dynamic">Dynamic spectrum</option><option value="matrix">All pairs</option></select></label>
        <label>Order<select aria-label="Playback arrangement" value={arrangement} disabled={provisional||!!groups} title={provisional?'Station order needs antenna positions':groups?'Every board is drawn as its own block':undefined} onChange={e=>change({arrangement:e.target.value})}><option value="compact">Compact panels</option><option value="snap">SNAP order</option><option value="physical">Station grid</option></select></label>
        {matrixPage?.paged&&<div className="snap-movie-range" role="group" aria-label="Board shown">{matrixPage.boards.map(b=><button key={b} aria-pressed={b===matrixPage.board} onClick={()=>{setPlaying(false);setExpanded(null);setMatrixBoard(b);}}>Board {b}</button>)}</div>}
        {groups&&<div className="snap-movie-range" role="group" aria-label="Jump to board">{groups.map(g=><button key={g.key} onClick={()=>document.getElementById(`history-${g.id}`)?.scrollIntoView({block:'start'})}>Board {g.key}</button>)}</div>}
        <details className="vis-movie-settings"><summary>Plot options & antennas</summary><div>
          <label>Panel window<select aria-label="Playback panel window" value={options.windowHours} onChange={e=>change({windowHours:Number(e.target.value)})}>{[[.5,'30 min'],[2,'2 h'],[6,'6 h'],[24,'24 h']].map(([v,l])=><option value={v} key={v}>{l}</option>)}</select></label>
          <label>Processing<select value={options.reference} onChange={e=>change({reference:e.target.value})}>{Object.entries(REFERENCE_LABELS).map(([v,l])=><option value={v} key={v} disabled={provisional&&v!=='raw'}>{l}</option>)}</select></label>
          {options.view==='spectrum'&&<><label>Spectrum<select aria-label="Playback spectrum statistic" value={options.statistic} onChange={e=>change({statistic:e.target.value as 'latest'|'mean'})}><option value="latest">One integration</option><option value="mean">Window average</option></select></label>{!autoPower&&options.quantity==='amp'&&<label>Amplitude scale<select value={options.log?'log':'linear'} onChange={e=>change({log:e.target.value==='log'})}><option value="log">Logarithmic</option><option value="linear">Linear</option></select></label>}</>}
          <label>Time labels<select aria-label="Visibility playback time zone" value={options.zone} onChange={e=>change({zone:e.target.value as PlaybackTimeZone})}><option value="America/Los_Angeles">OVRO local</option><option value="UTC">UTC</option></select></label>
          <p>Fit each antenna follows the displayed auto-power spectrum. Shared across antennas uses one scale for all selected autos over the saved history; Fixed through history keeps a separate history-wide scale for each antenna. Spectra and dynamic spectra retain every native frequency channel. No time interpolation or channel normalization. Auto power uses Re(Vᵢᵢ); non-positive power is blank in dB.{groups?` More than ${PAGE_LIMIT} inputs: each board has its own saved sequence, read as it scrolls into view; boards play together once every board near the view is buffered.`:''}</p>
          <LayoutMap inputs={antennas} selected={options.selected} reference={options.referenceInput} mode={options.mode} onToggle={id=>{const selected=options.selected.includes(id)?options.selected.filter(i=>i!==id):[...options.selected,id];if(selected.length)change({selected});}}/>
          {provisional?boards(antennas).map(([slot,members])=><button key={slot} onClick={()=>change({selected:members.map(a=>a.packet_idx)})}>Board {slot}</button>)
            :<><button onClick={()=>change({selected:antennas.filter(a=>a.beamforming).map(a=>a.packet_idx)})} disabled={!antennas.some(a=>a.beamforming)}>Beamforming</button><button onClick={()=>change({selected:antennas.map(a=>a.packet_idx)})}>All wired</button></>}
        </div></details>
      </div>
      {m&&<HistoryGaps times={m.times} start={Math.max(m.start,retainedStart(m))} end={m.end} cadence={m.integration_s} zone={options.zone}/>}
      <div className="snap-movie-timeline"><button aria-label="Previous visibility frame" disabled={!ready||!m||index<=m.first_frame} onClick={()=>seek(index-1)}>‹</button><input key={`${m?.id}/${m?.start}`} type="range" aria-label="Visibility saved time" min={m?.first_frame??0} max={m?m.times.length-1:0} value={index} disabled={!ready} aria-valuetext={at===undefined?'No saved integration':playbackStamp(at,options.zone)} onChange={e=>seek(Number(e.target.value))}/><button aria-label="Next visibility frame" disabled={!ready||!m||index>=m.times.length-1} onClick={()=>seek(index+1)}>›</button><span>{gap?`Gap between saved integrations: ${((m!.times[index]-m!.times[index-1])/3600).toFixed(2)} h · `:''}{options.view==='spectrum'?(options.statistic==='mean'?`${options.windowHours} h average · mean |V|, phase of complex mean`:'One saved integration'):`${options.windowHours} h moving window · dark pixels: missing/undefined`}</span></div>
      {error&&<div className="snap-movie-error"><Notice>{error}</Notice><button onClick={reopen}>Reload saved sequence</button></div>}
      <div className="snap-movie-stage" ref={stage} aria-busy={!ready} data-buffered={ready} data-loaded={loaded} data-total={total} data-frame={ready?index:undefined}>
        {groups?<div className="vis-movie-boards">{groups.map(g=>{const cols=playbackColumns(g.inputs.length,size.width,size.height-34);
          return <HistoryBoard key={g.key} block={g} query={queryOf(g.inputs)} attempt={attempt} encoding={encoding} windowed={windowed} loop={loop} speed={speed} at={at} admitted={admitted!.has(g.key)}
            waiting={waitingLine} stage={stage} height={boardHeight(g.inputs.length,cols)} columns={cols} view={options.view} statistic={options.statistic} quantity={options.quantity} autoPower={autoPower}
            expanded={expanded} card={boardCard} zoom={(zm,zi,zf,buffered)=>zoom(expanded!,zm,zi,zf,buffered)} onMovie={onMovie}/>;})}</div>
        :frame&&!expanded?(options.view==='matrix'?matrix(frame):arrangement==='physical'?physical(frame):<div className="snap-movie-grid" style={{gridTemplateColumns:`repeat(${columns},minmax(0,1fr))`,gridTemplateRows:`repeat(${rows},minmax(${compact?240:170}px,1fr))`} as CSSProperties}>{ordered.map(a=>card(a,frame))}</div>):<div className="snap-movie-empty">{expanded?'Baseline open in zoom':status}</div>}
      </div>
      {!groups&&expanded&&m&&zoom(expanded,m,index,frame,buffer.ready)}
    </section>
  </dialog>,document.body);
}
