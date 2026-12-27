import {CSSProperties,memo,useCallback,useEffect,useLayoutEffect,useMemo,useRef,useState,type ReactNode,type RefObject} from 'react';
import {createPortal} from 'react-dom';
import {FigureZoom} from '../FigureZoom';
import {SpectrumClocks} from '../SpectrumClocks';
import {Notice} from '../Workspace';
import {useCachedResource,useTabState} from '../CachedResource';
import {HistoryCoverage,selectedPeriod,visibilityPeriods} from '../../lib/historyPeriods';
import {playbackColumns,playbackNext,playbackStamp,PlaybackTimeZone} from '../snapPlaybackModel';
import {Antenna,BaselineLabel,LayoutMap,QUANTITIES,Quantity,Spectrum,wiringLabel} from './ArrayPlots';
import {AutoRangeMode,movieOrder,retainedStart,sharedSpectrumRange,VISIBILITY_SPEEDS,visibilityCompactColumns,visibilityDuration} from './visibilityPlaybackModel';
import {VisibilityDynamic} from './VisibilityDynamic';
import {historyUrl,useHistoryStrips,type HistoryFrame} from './useHistoryStrips';
import {carried,type HistoryRequest} from './carriedHistory';
import {AHEAD_FIRST} from './useStripWaterfalls';
import {lowerBound,type HistoryMovie,type HistoryView,type Limits} from './historyStrips';
import {PowerScale} from '../powerScale';
import {PowerScaleControl} from '../PowerScaleControl';
import '../../snap-playback.css';
import '../../visibility-playback.css';
import {HistoryGaps} from '../HistoryGaps';
import {REFERENCE_LABELS,referenceLabel} from './processingTitles';
import {isPlaced,noPositions,stationRows} from './stations';
import {antennaTag,blockLoad,boardBlocks,boards,isProvisional,PAGE_LIMIT,rebuiltLines,type BoardBlock} from './provisionalInputs';
import {ArrayMap,type MapInput} from './ArrayMap';
import {antennaMap,clickAntenna,pickedAntennas,type MapView} from './antennaMap';
import {PairMap,PairMapAhead,type PairCell} from './PairMap';
import type {PairQuantity} from '../../lib/pairMap';
import {useBlockSight} from './useBlockSight';
import {BOARD_NEAR_SCREENS} from './stripSettings';

export type MovieOptions={mode:string;view:string;quantity:Quantity;reference:string;referenceInput:number;arrangement:string;windowHours:number;statistic:'latest'|'mean';log:boolean;powerScale:PowerScale;zone:PlaybackTimeZone;band:number[];selected:number[];end:number};
/** `block`: the board whose movie holds the pair (all-boards History); `cell`: how the All pairs map drew it. */
type Expanded={pair:number;a:Antenna;b:Antenna;conjugate:boolean;block?:string;cell?:PairCell};
const MemoSpectrum=memo(Spectrum);

/** One board of the all-boards History, as the dialog sees it. `current`: its
 * picture is that of the chosen view; `until`: it can be drawn up to this saved
 * time without waiting; `full` of `total` parts of its panels are drawn from
 * every integration, the others from every fourth. */
type BoardMovie={m:HistoryMovie|null;limits:Limits[]|null;current:boolean;pictured:boolean;until:number;full:number;total:number;priority:number;error:string};
type Shown=ReturnType<typeof useHistoryStrips>;
const report=(h:Shown,priority:number):BoardMovie=>({m:h.m,limits:h.frame?.limits??null,current:h.current,pictured:h.pictured,until:h.m&&h.current?h.m.times[h.ahead]:-Infinity,full:h.full,total:h.total,priority,error:h.error});
const progress=(full:number,total:number)=>full<total?`Every 4th integration drawn, filling in the others · ${full} of ${total} parts`:'';
const dayOf=(t:number)=>new Date(t*1000).toISOString().slice(0,10);
const quantityName=(v:HistoryView)=>v.mode==='auto'&&v.quantity==='amp'?'Power':QUANTITIES.find(q=>q[0]===v.quantity)![1];
const LOADING='Loading the first picture…',WAITING='Loads when scrolled into view';

/** One board of the all-boards History: its strip table and strips, read once the
 * board comes within BOARD_NEAR_SCREENS of the stage's view, or its first picture
 * only while it is out of view (`quiet`). Cards are drawn only near the view. */
function HistoryBoard({block,url,quiet,options,at,speed,attempt,stage,height,columns,expanded,card,zoom,onMovie}:{
  block:BoardBlock;url:string;quiet:boolean;options:{view:HistoryView;log:boolean};at:number|undefined;speed:number;attempt:number;stage:RefObject<HTMLDivElement|null>;height:number;columns:number;
  expanded:Expanded|null;card:(id:number,frame:HistoryFrame,block:string)=>ReactNode;zoom:(m:HistoryMovie,index:number,frame:HistoryFrame|null)=>ReactNode;onMovie:(key:string,movie:BoardMovie|null)=>void}){
  const ref=useRef<HTMLElement>(null);
  const sight=useBlockSight(ref,BOARD_NEAR_SCREENS,stage),load=blockLoad(sight,false,false,quiet);
  const shown=useHistoryStrips({url:load.on?url:'',view:options.view,log:options.log,at,speed,priority:load.priority,parked:load.parked,aside:load.sketchOnly?'picture':undefined,attempt});
  const {m,frame,current,full,total,error}=shown,now=report(shown,load.priority);
  useEffect(()=>{onMovie(block.key,now);},[now.m,now.limits,now.current,now.pictured,now.until,now.full,now.total,now.priority,now.error]);
  useEffect(()=>()=>onMovie(block.key,null),[block.key]);
  const open=expanded?.block===block.key;
  const status=error?`Playback unavailable · ${error}`:!sight.near&&!current?WAITING:!current?LOADING:progress(full,total);
  const rows=Math.ceil(block.inputs.length/columns);
  return <section ref={ref} className="vis-movie-board" id={`history-${block.id}`} data-board={block.key} data-buffered={current} data-complete={current&&full===total} aria-busy={!current}>
    <header><h3>{block.label}</h3>{status&&<span role="status">{status}</span>}</header>
    {frame&&sight.near&&!open?<div className="snap-movie-grid" style={{gridTemplateColumns:`repeat(${columns},minmax(0,1fr))`,gridTemplateRows:`repeat(${rows},minmax(170px,1fr))`,height} as CSSProperties}>
      {block.inputs.map(id=>card(id,frame,block.key))}</div>
      :<div className="snap-movie-empty" style={{height}}>{open?'Baseline open in zoom':status||block.label}</div>}
    {open&&m&&zoom(m,frame?.index??shown.index,frame)}
  </section>;
}

/** The saved periods, the chosen one, and the days to ask for (0: not known yet). */
function useHistoryPeriod(end:number){
  const [saved,setSpan]=useTabState<number>('vis.playbackSpan',1);
  const coverage=useCachedResource<HistoryCoverage>('/api/science/array/history?resolution=full',0,{maxAge:60000,background:true});
  const periods=visibilityPeriods(coverage.data,end),span=selectedPeriod(periods,saved);
  // The saved periods are known a round trip later: the first day needs none of them.
  return {coverage,periods,span,setSpan,days:periods.length?span:!coverage.error&&!coverage.data&&saved===1?1:0};
}
const drawingOf=(o:MovieOptions)=>{
  const mode=o.view==='matrix'?'matrix':o.mode,spectrum=o.view==='spectrum',autoPower=mode==='auto'&&o.quantity==='amp';
  return {view:{mode,quantity:o.quantity,powerScale:o.powerScale,spectrum,mean:spectrum&&o.statistic==='mean'} as HistoryView,log:!autoPower&&o.log&&o.quantity==='amp'};
};
const tableUrl=(o:MovieOptions,ids:number[],days:number,end=o.end)=>{
  const {mode}=drawingOf(o).view;
  return days?historyUrl({inputs:ids,mode,referenceInput:mode==='cross'?o.referenceInput:0,reference:o.reference,spanDays:days,windowHours:o.windowHours,context:true,end,band:o.band}):'';
};

/** Draws nothing: the first picture of a History choice a click away downloads
 * already. `onDone`: it is here, or cannot be read. */
function FirstPicture({url,view,priority,onDone}:{url:string;view:HistoryView;priority:number;onDone?:()=>void}){
  const {pictured,error}=useHistoryStrips({url,view,log:false,at:undefined,speed:1,priority,aside:'picture',attempt:0}),done=pictured||!!error;
  useEffect(()=>{if(done)onDone?.();},[done]);
  return null;
}
/** Draws nothing: the saved times of a period. */
function SavedTimes({url,view}:{url:string;view:HistoryView}){
  useHistoryStrips({url,view,log:false,at:undefined,speed:1,aside:'table',attempt:0});
  return null;
}
/** What the All pairs map draws in History. It downloads the whole period and the window before it, coarsely. */
const mapOf=(o:MovieOptions,days:number)=>({quantity:o.quantity as PairQuantity,reference:o.reference,hours:o.windowHours,band:o.band,span:{hours:Math.min(168,days*24+o.windowHours),end:o.end}});
/** The History dialog as it would open now, for the boards on screen (`sets`), or the map of `inputs`.
 * `asked`: the pointer is on its button. */
export function HistoryAhead({options,sets,inputs,width,asked}:{options:MovieOptions;sets:number[][];inputs:Antenna[];width:number;asked:boolean}){
  const {days}=useHistoryPeriod(options.end),{view}=drawingOf(options);
  if(options.view==='matrix')return days&&inputs.length?<><SavedTimes url={tableUrl(options,[inputs[0].packet_idx],days)} view={view}/>
    <PairMapAhead {...mapOf(options,days)} inputs={inputs} width={width}/></>:null;
  return <>{sets.map((ids,k)=><FirstPicture key={k} url={tableUrl(options,ids,days)} view={view} priority={asked?0:AHEAD_FIRST}/>)}</>;
}

export function VisibilityPlayback({initial,inputs,onClose}:{initial:MovieOptions;inputs:Antenna[];onClose:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const [options,setOptions]=useState(initial),[cursor,setCursor]=useState<number|null>(null);
  const {coverage,periods,span,setSpan,days}=useHistoryPeriod(options.end);
  const [autoRange,setAutoRange]=useTabState<AutoRangeMode>('vis.playbackAutoRange','history');
  const [speed,setSpeed]=useState(1),[loop,setLoop]=useState(false),[playing,setPlaying]=useState(false),[expanded,setExpanded]=useState<Expanded|null>(null);
  const [attempt,setAttempt]=useState(0),[size,setSize]=useState({width:1200,height:700});
  const stage=useRef<HTMLDivElement>(null),deadline=useRef<number|null>(null),previousSpeed=useRef(speed);
  const mode=options.view==='matrix'?'matrix':options.mode;
  const autoPower=mode==='auto'&&options.quantity==='amp';
  const spectrum=options.view==='spectrum',mean=spectrum&&options.statistic==='mean',windowed=!spectrum||mean;
  const drawing=useMemo(()=>drawingOf(options),[mode,options.quantity,options.powerScale,options.log,spectrum,mean]);
  // Fringe-stopping needs a position: inputs without one are left out of it.
  const selected=useMemo(()=>options.reference==='raw'?options.selected:options.selected.filter(id=>inputs.some(a=>a.packet_idx===id&&isPlaced(a))),[options.reference,options.selected,inputs]);
  // Above PAGE_LIMIT inputs (one table's limit) Spectrum and Dynamic spectrum
  // read one table per board as it scrolls into view.
  const groups=useMemo(()=>options.view!=='matrix'&&selected.length>PAGE_LIMIT?boardBlocks(selected,inputs):null,[options.view,selected,inputs]);
  // All pairs is one map of the whole array with its own data (PairMap). Of the
  // strips it needs the saved times, and those of the pair in the zoom.
  const whole=options.view==='matrix',cell=whole?expanded?.cell:undefined,[mapReady,setMapReady]=useState(false),[mapError,setMapError]=useState('');
  const mapInputs=useMemo(()=>inputs.filter(a=>selected.includes(a.packet_idx)),[inputs,selected]);
  const urlOf=(ids:number[])=>tableUrl(options,ids,days);
  const pairOptions=useMemo<MovieOptions|null>(()=>cell?{...options,mode:'cross',view:cell.kind==='1d'?'spectrum':'dynamic',statistic:cell.statistic,referenceInput:cell.b.packet_idx}:null,[cell,options]);
  const pairDrawing=useMemo(()=>pairOptions?drawingOf(pairOptions):drawing,[pairOptions,drawing]);
  const own=useHistoryStrips({url:cell?tableUrl(pairOptions!,[cell.a.packet_idx],days):groups||whole?'':urlOf(selected),view:pairDrawing.view,log:pairDrawing.log,at:cursor??undefined,speed,attempt});
  const saved=useHistoryStrips({url:whole&&selected.length?urlOf(selected.slice(0,1)):'',view:drawing.view,log:false,at:cursor??undefined,speed,attempt,aside:'table'});
  // Board movies (all-boards History): the first board with a table gives the timeline.
  const [movies,setMovies]=useState<Map<string,BoardMovie>>(()=>new Map());
  const onMovie=useCallback((key:string,movie:BoardMovie|null)=>setMovies(old=>{const next=new Map(old);if(movie)next.set(key,movie);else next.delete(key);return next;}),[]);
  const mapMovie:BoardMovie={m:saved.m,limits:null,current:mapReady,pictured:mapReady,until:mapReady?Infinity:-Infinity,full:0,total:0,priority:0,error:saved.error||mapError};
  const found=(groups?groups.map(g=>movies.get(g.key)):[whole&&!cell?mapMovie:report(own,0)]).filter((b):b is BoardMovie=>!!b);
  // The boards on screen decide; the ones just out of it follow.
  const watched=found.some(b=>b.priority===0)?found.filter(b=>b.priority===0):found.filter(b=>b.priority<2);
  // While another period or choice loads its table, the last one keeps the timeline.
  const table=found.find(b=>b.m)?.m??null,lastTable=useRef<HistoryMovie|null>(null);
  if(table)lastTable.current=table;
  const m=table??lastTable.current;
  const index=m?cursor===null?m.first_frame:Math.max(m.first_frame,Math.min(m.times.length-1,lowerBound(m.times,cursor))):0;
  const ready=!!table&&watched.length>0&&watched.every(b=>b.current),until=Math.min(...watched.map(b=>b.until));
  const full=watched.reduce((n,b)=>n+b.full,0),total=watched.reduce((n,b)=>n+b.total,0);
  // Boards out of view read their first picture once those in view have theirs.
  const quiet=watched.length>0&&watched.every(b=>b.pictured||b.error);
  const frame=groups?null:own.frame;
  // One scale for all selected autos: every board's limits.
  const sharedPowerRange=autoPower&&spectrum?sharedSpectrumRange(found.flatMap(b=>b.limits??[])):undefined;
  const rangeControl=autoPower&&options.view==='spectrum'&&<div className="snap-movie-range vis-auto-range" role="group" aria-label="Auto power Y-axis range"><span>Y-axis</span>{([['antenna','Fit each antenna'],['shared','Shared across antennas'],['history','Fixed through history']] as const).map(([value,label])=><button key={value} type="button" aria-pressed={autoRange===value} onClick={()=>{setPlaying(false);setAutoRange(value);}}>{label}</button>)}</div>;
  // Closed or left for another page, this window goes on loading (CarriedHistory).
  const leaving=useRef<HistoryRequest[]>([]);
  useEffect(()=>{leaving.current=(groups?groups.map(g=>({ids:g.inputs,on:movies.get(g.key)?.priority===0})):whole?[]:[{ids:selected,on:true}]).sort((a,b)=>Number(b.on)-Number(a.on))
    .map(({ids,on})=>({url:urlOf(ids),view:drawing.view,at:cursor??undefined,speed,reads:on?'all' as const:'picture' as const})).filter(r=>r.url);});
  useLayoutEffect(()=>{carried.set([]);return()=>carried.set(leaving.current);},[]);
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
  const error=coverage.error||(coverage.data&&!periods.length?'No saved visibility data in this period':'')||watched.find(b=>b.error)?.error||found.find(b=>b.error)?.error||'';
  useEffect(()=>{if(error)setPlaying(false);},[error]);
  useEffect(()=>{
    const hide=()=>{if(document.hidden)setPlaying(false);};document.addEventListener('visibilitychange',hide);return()=>document.removeEventListener('visibilitychange',hide);
  },[]);
  // Playing goes on while the next integration can be drawn on every board on screen.
  const step=m&&playbackNext(index-m.first_frame,m.times.length-m.first_frame,loop),next=m&&step!==null?m.first_frame+step!:null;
  const waiting=playing&&(!ready||!!m&&next!==null&&next>index&&m.times[next]>until);
  useEffect(()=>{
    if(!playing||waiting||!m||document.hidden){deadline.current=null;return;}
    if(previousSpeed.current!==speed){deadline.current=null;previousSpeed.current=speed;}
    const period=1000/speed;if(deadline.current===null)deadline.current=performance.now()+period;
    const timer=window.setTimeout(()=>{
      // A frame later than its time does not make the next ones late too.
      deadline.current=Math.max(deadline.current!+period,performance.now());
      if(next===null)setPlaying(false);else setCursor(m.times[next]);
    },Math.max(0,deadline.current-performance.now()));return()=>window.clearTimeout(timer);
  },[playing,waiting,m,index,next,speed]);
  const antennas=m?.inputs??inputs,provisional=isProvisional(antennas),unplaced=noPositions(antennas);
  // The map to scale holds every input of the page, also those the movie leaves out.
  const marks=useMemo(()=>isProvisional(inputs)?antennaMap(inputs)?.antennas??null:null,[inputs]);
  const everyInput=inputs.map(a=>a.packet_idx);
  const mapView:MapView={mode:options.mode,view:options.view,selected:everyInput.every(p=>options.selected.includes(p))?null:options.selected,referenceInput:options.referenceInput,pol:'both'};
  // Without antenna positions, and with one block per board, only SNAP order applies.
  const arrangement=unplaced||groups?'snap':options.arrangement,ordered=movieOrder(antennas,selected,arrangement);
  const ref=antennas.find(a=>a.packet_idx===options.referenceInput);
  const compact=arrangement==='compact';
  const columns=compact?visibilityCompactColumns(ordered.length,size.width):playbackColumns(ordered.length||1,size.width,size.height),rows=Math.ceil(ordered.length/columns);
  const at=m?.times[index],label=quantityName(drawing.view);
  const day=dayOf(options.end),endOf=(day:string)=>Math.min(initial.end,Date.parse(day+'T00:00:00Z')/1000+86400-.001);
  // The choices a click away, for the boards on screen, once every integration
  // shown is here: the day before, then the other periods, one after another. The
  // period under the pointer comes at once.
  const [hinted,setHinted]=useState(0),[read,setRead]=useState<ReadonlySet<string>>(()=>new Set());
  const onRead=useCallback((url:string)=>setRead(old=>old.has(url)?old:new Set(old).add(url)),[]);
  const before=Date.parse(day+'T00:00:00Z')/1000-1,onStage=groups?groups.filter(g=>movies.get(g.key)?.priority===0).map(g=>g.inputs):whole?[]:[selected];
  const choices=[...before>(m?.availability.start??Infinity)?[{end:endOf(dayOf(before)),days:span}]:[],...periods.filter(p=>p.days!==span).map(p=>({end:options.end,days:p.days}))]
    .map(c=>({...c,urls:onStage.map(ids=>tableUrl(options,ids,c.days,c.end))}));
  const waits=choices.findIndex(c=>c.urls.some(u=>!read.has(u))),settled=ready&&full===total&&!playing;
  const ahead=choices.filter((c,k)=>settled&&(waits<0||k<=waits)||c.days===hinted&&c.end===options.end);
  const status=error?'Playback unavailable':!m?'Opening saved history…':!ready?LOADING:waiting?'Playing · waiting for the next pictures':playing?'Playing':progress(full,total)||'Ready · every integration drawn';
  const resolution=m?`Frequency resolution: ${((m.channel_width_mhz??Math.abs(m.freq_mhz[1]-m.freq_mhz[0]))*1000).toFixed(2)} kHz · Integration time: ${m.integration_s.toFixed(2)} s`:'';
  const gap=m&&index>m.first_frame&&m.times[index]-m.times[index-1]>m.integration_s*1.5;
  const pairFor=(mm:HistoryMovie,a:Antenna,b:Antenna,block?:string):Expanded|null=>{
    let pair=mm.pairs.findIndex(([i,j])=>i===a.packet_idx&&j===b.packet_idx);let conjugate=false;
    if(pair<0){pair=mm.pairs.findIndex(([i,j])=>i===b.packet_idx&&j===a.packet_idx);conjugate=true;}
    return pair<0?null:{pair,a,b,conjugate,...(block?{block}:{})};
  };
  const open=(p:Expanded)=>{setPlaying(false);setExpanded(p);};
  const openCell=(c:PairCell)=>open({pair:-1,a:c.a,b:c.b,conjugate:false,cell:c});
  const map=useMemo(()=>mapOf(options,days),[options,days]);
  const closeExpanded=()=>{setPlaying(false);setExpanded(null);};
  // A held frame keeps the quantity it was drawn for.
  const plot=(p:Expanded,f:HistoryFrame,mini=false)=>{
    const {spectrum,quantity,powerScale,mode}=f.view,power=mode==='auto'&&quantity==='amp';
    if(!spectrum)return <VisibilityDynamic frame={f} pair={p.pair} zone={options.zone} mini={mini} conjugate={p.conjugate}/>;
    return <MemoSpectrum key={power?autoRange:'default'} values={f.spectra![p.pair]} freq={f.m.freq_mhz} quantity={quantity} log={!power&&options.log&&quantity==='amp'} powerScale={power?powerScale:undefined}
      range={power&&autoRange==='antenna'?undefined:power&&autoRange==='shared'?sharedPowerRange:f.limits[p.pair]}/>;
  };
  const card=(a:Antenna,f:HistoryFrame,block?:string)=>{
    const b=mode==='auto'?a:ref,p=b?pairFor(f.m,a,b,block):null;if(!p)return null;
    return <article className={`snap-movie-card vis-movie-card${a.beamforming?' in-beamforming':''}`} key={a.packet_idx} data-input={a.packet_idx}>
      <header><strong>{a.station}{antennaTag(a)&&<small>{antennaTag(a)}</small>}<BaselineLabel antenna={a} reference={b}/></strong><span>{a.packet_idx===b!.packet_idx?'auto':`× ${b!.station}`}<small>{wiringLabel(a)}</small></span></header>
      <button className="vis-movie-trigger" aria-label={`Enlarge playback ${a.station}`} onClick={()=>open(p)}>{plot(p,f)}</button>
      <footer>{quantityName(f.view)} · {(f.m.channel_width_mhz*1000).toFixed(2)} kHz · {f.m.integration_s.toFixed(2)} s{windowed?` · ${options.windowHours} h ${options.view==='spectrum'?'average':'window'}`:''}</footer>
    </article>;
  };
  const boardCard=(id:number,f:HistoryFrame,block:string)=>{const a=f.m.inputs.find(x=>x.packet_idx===id)??antennas.find(x=>x.packet_idx===id);return a?card(a,f,block):null;};
  const stations=stationRows(antennas);
  const physical=(f:HistoryFrame)=> <div className="vis-movie-stations">{stations.rows.map(({name,cells})=><section key={name}><h4>{name}</h4><div>{cells.map((members,i)=>{const drawn=members.filter(a=>selected.includes(a.packet_idx));return drawn.length?<div className="vis-movie-station" key={i}>{drawn.map(a=>card(a,f))}</div>:<div className="vis-movie-empty-station" key={i}>E{i+1}<span>{members.length?'Hidden':'× No antenna'}</span></div>;})}</div></section>)}
    {ordered.some(a=>!isPlaced(a))&&<section><h4>No antenna</h4><div>{ordered.filter(a=>!isPlaced(a)).map(a=>card(a,f))}</div></section>}</div>;
  const reopen=()=>setAttempt(n=>n+1);
  // The zoomed baseline of `zm` at `zi`; `zf` once that movie is buffered there.
  const zoom=(z:Expanded,zm:HistoryMovie,zi:number,zf:HistoryFrame|null)=>{
    const lines=(z.cell?pairOptions!:options).view==='spectrum',over=lines&&(z.cell?pairOptions!:options).statistic==='latest'?'':` · ${options.windowHours} h ${lines?'average':'window'}`;
    const zat=zm.times[zi],zseek=(i:number)=>{setPlaying(false);setCursor(zm.times[i]);};
    return <FigureZoom title={`${z.a.station}${z.a.packet_idx===z.b.packet_idx?'':` × ${z.b.station}`} · ${label} · ${playbackStamp(zat,options.zone)}`} onClose={closeExpanded} onBeforeDownload={()=>setPlaying(false)} downloadDisabled={!zf}
      controls={<div className="vis-zoom-playback" aria-label="Zoomed baseline playback">
        {autoPower&&<PowerScaleControl value={options.powerScale} onChange={powerScale=>{setPlaying(false);setOptions(o=>({...o,powerScale}));}}/>}
        {rangeControl}
        {z.cell&&<div className="pair-plot-choice" role="group" aria-label="Plot of this pair">{([['2d','2D waterfall'],['1d','1D spectrum']] as const).map(([v,l])=><button key={v} aria-pressed={z.cell!.kind===v} onClick={()=>open({...z,cell:{...z.cell!,kind:v}})}>{l}</button>)}</div>}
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
      <div className="vis-movie-expanded"><SpectrumClocks at={zat} lst={zm.lst[zi]}/><p>{z.a.station}{antennaTag(z.a)&&` · ${antennaTag(z.a)}`} <BaselineLabel antenna={z.a} reference={z.b}/> · {wiringLabel(z.a)}{z.a.packet_idx!==z.b.packet_idx&&<><br/>{z.b.station}{antennaTag(z.b)&&` · ${antennaTag(z.b)}`} · {wiringLabel(z.b)}</>} · {referenceLabel(options.reference)}<br/>{resolution}{over}</p>{zf?plot(z,zf):<div className="vis-zoom-buffering"><p role="status">{status}</p></div>}</div>
    </FigureZoom>;
  };
  // Every board block's card grid fills the stage height, at least 170 px per row.
  const boardHeight=(n:number,cols:number)=>Math.max(size.height-34,Math.ceil(n/cols)*178);
  return createPortal(<dialog ref={dialog} className="snap-movie vis-movie" aria-label="Visibility history playback" onCancel={e=>{if(e.target===e.currentTarget){e.preventDefault();onClose();}}}>
    <section className="snap-movie-content">
      <header className="snap-movie-header"><div><h2>Visibility history</h2><span>{ordered.length} {provisional?'input':'antenna'}{ordered.length===1?'':'s'}{groups?` · ${groups.length} boards`:''} · {referenceLabel(options.reference)} · {m?`${((m.channel_width_mhz??Math.abs(m.freq_mhz[1]-m.freq_mhz[0]))*1000).toFixed(2)} kHz · ${m.integration_s.toFixed(2)} s per integration`:'native channels'}</span></div>
        <div className="snap-movie-clock">{m&&at!==undefined?<SpectrumClocks at={at} lst={m.lst[index]} dark/>:<strong>{day}</strong>}<small role="status">{status}{m?` · integration ${index-m.first_frame+1} / ${m.times.length-m.first_frame}`:''}</small></div>
        <button onClick={onClose} autoFocus aria-label="Close visibility playback">Close ×</button></header>
      {m&&(rebuiltLines(m).length>0||m.layout_start!==undefined)&&<div className="array-rebuilt-notes" role="note">{rebuiltLines(m).map(line=><p key={line}>{line}</p>)}{m.layout_start!==undefined&&<p>{m.window_note??`History starts at ${playbackStamp(m.layout_start,options.zone)}, the layout change. Earlier saved data are other inputs and are not joined.`}</p>}</div>}
      {m?.native_resolution&&m.start<retainedStart(m)-m.integration_s&&<Notice>Available native history starts at {playbackStamp(retainedStart(m),options.zone)}. Playback excludes the oldest data that are about to expire.</Notice>}
      <div className="snap-movie-controls">
        <button className="snap-movie-play" onClick={toggle} disabled={!m||!!error||(!ready&&!playing)} aria-label={playing?'Pause visibility playback':'Play visibility playback'}>{playing?'Pause':m&&index===m.times.length-1?'Replay':'Play'}</button>
        <div className="snap-movie-range" aria-label="Visibility playback period">{periods.map(({days,label})=><button key={days} aria-pressed={span===days} onPointerEnter={()=>setHinted(days)} onFocus={()=>setHinted(days)} onClick={()=>{setPlaying(false);setSpan(days);setCursor(null);}}>{label}</button>)}</div>
        <label>Through · UTC<input type="date" aria-label="Visibility playback date (UTC)" value={day} min={m?dayOf(m.availability.start):undefined} max={dayOf(m?.availability.end??initial.end)} onChange={e=>{if(e.target.value){const end=endOf(e.target.value);setPlaying(false);setCursor(null);setOptions(o=>({...o,end}));}}}/></label>
        <label>Speed<select aria-label="Visibility playback speed" title="Estimated full movie duration, excluding buffering. Every saved integration is retained." value={speed} onChange={e=>setSpeed(Number(e.target.value))}>{VISIBILITY_SPEEDS.map(s=><option key={s} value={s}>{s}×{m?` · ~${visibilityDuration(m.times.length-m.first_frame,s)}`:''}</option>)}</select></label>
        <label className="snap-movie-loop"><input type="checkbox" checked={loop} onChange={e=>setLoop(e.target.checked)}/>Loop</label><span className="snap-movie-cadence" title="Estimated at the selected speed; buffering or slow rendering adds time. 1× = 1 integration per second.">{m?`~${visibilityDuration(m.times.length-index,speed)} remaining`:'1× = 1 s per integration'}</span>
      </div>
      {m&&<p className="playback-resolution">{resolution} · Playback speed changes screen timing only.</p>}
      <div className="snap-movie-controls vis-movie-choices">
        <label>Correlation<select aria-label="Playback correlation" value={options.mode} onChange={e=>change({mode:e.target.value,...(options.view==='matrix'&&e.target.value==='auto'?{view:'spectrum'}:{})})}><option value="auto">Autocorrelations</option><option value="cross">Cross-correlations</option></select></label>
        {options.mode==='cross'&&options.view!=='matrix'&&<label>Reference<select aria-label="Playback reference antenna" value={options.referenceInput} onChange={e=>change({referenceInput:Number(e.target.value)})}>{antennas.map(a=><option key={a.packet_idx} value={a.packet_idx}>{a.station}{antennaTag(a)?` · ${antennaTag(a)}`:''}</option>)}</select></label>}
        <div className="snap-movie-range" aria-label="Playback quantity">{QUANTITIES.map(([q,l])=><button key={q} aria-pressed={q===options.quantity} onClick={()=>change({quantity:q})}>{options.mode==='auto'&&q==='amp'?'Power':l}</button>)}</div>
        {autoPower&&<PowerScaleControl value={options.powerScale} onChange={powerScale=>change({powerScale})}/>}
        {rangeControl}
        <label>View<select aria-label="Playback view" value={options.view} onChange={e=>change({view:e.target.value,...(e.target.value==='matrix'?{mode:'cross'}:{})})}><option value="spectrum">Spectrum</option><option value="dynamic">Dynamic spectrum</option><option value="matrix">All pairs</option></select></label>
        {!whole&&<label>Order<select aria-label="Playback arrangement" value={arrangement} disabled={unplaced||!!groups} title={unplaced?'Station order needs antenna positions':groups?'Every board is drawn as its own block':undefined} onChange={e=>change({arrangement:e.target.value})}><option value="compact">Compact panels</option><option value="snap">SNAP order</option><option value="physical">Station grid</option></select></label>}
        {groups&&<div className="snap-movie-range" role="group" aria-label="Jump to board">{groups.map(g=><button key={g.key} onClick={()=>document.getElementById(`history-${g.id}`)?.scrollIntoView({block:'start'})}>Board {g.key}</button>)}</div>}
        <details className="vis-movie-settings"><summary>Plot options & antennas</summary><div>
          <label>Panel window<select aria-label="Playback panel window" value={options.windowHours} onChange={e=>change({windowHours:Number(e.target.value)})}>{[[.5,'30 min'],[2,'2 h'],[6,'6 h'],[24,'24 h']].map(([v,l])=><option value={v} key={v}>{l}</option>)}</select></label>
          <label>Processing<select value={options.reference} onChange={e=>change({reference:e.target.value})}>{Object.entries(REFERENCE_LABELS).map(([v,l])=><option value={v} key={v} disabled={unplaced&&v!=='raw'}>{l}</option>)}</select></label>
          {options.view==='spectrum'&&<><label>Spectrum<select aria-label="Playback spectrum statistic" value={options.statistic} onChange={e=>change({statistic:e.target.value as 'latest'|'mean'})}><option value="latest">One integration</option><option value="mean">Window average</option></select></label>{!autoPower&&options.quantity==='amp'&&<label>Amplitude scale<select value={options.log?'log':'linear'} onChange={e=>change({log:e.target.value==='log'})}><option value="log">Logarithmic</option><option value="linear">Linear</option></select></label>}</>}
          <label>Time labels<select aria-label="Visibility playback time zone" value={options.zone} onChange={e=>change({zone:e.target.value as PlaybackTimeZone})}><option value="America/Los_Angeles">OVRO local</option><option value="UTC">UTC</option></select></label>
          {marks?<ArrayMap inputs={inputs as MapInput[]} live={false} picked={pickedAntennas(marks,mapView)} shown={mapView.selected}
              hint={options.view==='matrix'?'Click antennas to choose the pairs to show.':'Click an antenna to see it alone, and a second one to see the pair.'}
              onPick={name=>{const {pol:_,selected,...next}=clickAntenna(marks,mapView,name);change({...next,...(selected===undefined?{}:{selected:selected??everyInput})});}}
              onShow={ids=>change({selected:ids??everyInput})}/>
            :<LayoutMap inputs={antennas} selected={options.selected} reference={options.referenceInput} mode={options.mode} onToggle={id=>{const selected=options.selected.includes(id)?options.selected.filter(i=>i!==id):[...options.selected,id];if(selected.length)change({selected});}}/>}
          {marks?null:provisional?boards(antennas).map(([slot,members])=><button key={slot} onClick={()=>change({selected:members.map(a=>a.packet_idx)})}>Board {slot}</button>)
            :<><button onClick={()=>change({selected:antennas.filter(a=>a.beamforming).map(a=>a.packet_idx)})} disabled={!antennas.some(a=>a.beamforming)}>Beamforming</button><button onClick={()=>change({selected:antennas.map(a=>a.packet_idx)})}>All wired</button></>}
          <p>Fit each antenna follows the displayed auto-power spectrum. Shared across antennas uses one scale for all selected autos over the saved history; Fixed through history keeps a separate history-wide scale for each antenna. Spectra and dynamic spectra retain every native frequency channel. No time interpolation or channel normalization. Auto power uses Re(Vᵢᵢ); non-positive power is blank in dB.{groups?` More than ${PAGE_LIMIT} inputs: each board has its own saved sequence, read as it scrolls into view; boards play together once every board near the view is buffered.`:''}</p>
        </div></details>
      </div>
      {m&&<HistoryGaps times={m.times} start={Math.max(m.start,retainedStart(m))} end={m.end} cadence={m.integration_s} zone={options.zone}/>}
      <div className="snap-movie-timeline"><button aria-label="Previous visibility frame" disabled={!m||index<=m.first_frame} onClick={()=>seek(index-1)}>‹</button><input key={`${m?.id}/${m?.start}`} type="range" aria-label="Visibility saved time" min={m?.first_frame??0} max={m?m.times.length-1:0} value={index} disabled={!m} aria-valuetext={at===undefined?'No saved integration':playbackStamp(at,options.zone)} onChange={e=>seek(Number(e.target.value))}/><button aria-label="Next visibility frame" disabled={!m||index>=m.times.length-1} onClick={()=>seek(index+1)}>›</button><span>{gap?`Gap between saved integrations: ${((m!.times[index]-m!.times[index-1])/3600).toFixed(2)} h · `:''}{options.view==='spectrum'?(options.statistic==='mean'?`${options.windowHours} h average · mean |V|, phase of complex mean`:'One saved integration'):`${options.windowHours} h moving window · dark pixels: missing/undefined`}</span></div>
      {error&&<div className="snap-movie-error"><Notice>{error}</Notice><button onClick={reopen}>Reload saved sequence</button></div>}
      <div className="snap-movie-stage" ref={stage} aria-busy={!ready} data-buffered={ready} data-complete={ready&&full===total} data-loaded={full} data-total={total} data-frame={ready?index:undefined}>
        {groups?<div className="vis-movie-boards">{groups.map(g=>{const cols=playbackColumns(g.inputs.length,size.width,size.height-34);
          return <HistoryBoard key={g.key} block={g} url={urlOf(g.inputs)} quiet={quiet} options={drawing} at={cursor??undefined} speed={speed} attempt={attempt} stage={stage} height={boardHeight(g.inputs.length,cols)} columns={cols}
            expanded={expanded} card={boardCard} zoom={(zm,zi,zf)=>zoom(expanded!,zm,zi,zf)} onMovie={onMovie}/>;})}</div>
        :whole?m&&days>0&&<PairMap inputs={mapInputs} {...map} zone={options.zone} end={at} height={Math.max(360,size.height-118)} onOpen={openCell} onReady={setMapReady} onError={setMapError}/>
        :frame&&!expanded?(arrangement==='physical'?physical(frame):<div className="snap-movie-grid" style={{gridTemplateColumns:`repeat(${columns},minmax(0,1fr))`,gridTemplateRows:`repeat(${rows},minmax(${compact?240:170}px,1fr))`} as CSSProperties}>{ordered.map(a=>card(a,frame))}</div>):<div className="snap-movie-empty">{expanded?'Baseline open in zoom':status}</div>}
      </div>
      {!groups&&expanded&&m&&zoom(cell&&frame?{...expanded,...pairFor(frame.m,expanded.a,expanded.b)}:expanded,m,index,frame)}
      {ahead.flatMap(c=>c.urls.map(url=><FirstPicture key={url} url={url} view={drawing.view} priority={c.days===hinted?1:2} onDone={()=>onRead(url)}/>))}
    </section>
  </dialog>,document.body);
}
