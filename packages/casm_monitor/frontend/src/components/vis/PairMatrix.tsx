import {baselineDescription} from './baselineGeometry';
import {antennaTag} from './provisionalInputs';
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Antenna, axisLabel, clock, location, Quantity, Snapshot, Tile, wiringLabel } from "./ArrayPlots";
import {prepareImages,useDelayedBusy} from '../RefreshState';
import {Pointer,pointerAt,TileReadout} from './DynamicHover';
import {requestWithDeadline} from '../../lib/monitorApi';
import {sampledRaster,type Raster} from '../../lib/visibilityStrips';
import {StripCanvas,StripReadout} from './StripRaster';
import {useStripMatrix,type StripPanel} from './useStripWaterfalls';
import {matrixFitOf,matrixTileNote,visibleColumns} from './stripMatrixModel';
import {MATRIX_WATERFALLS} from './stripSettings';
import {stripWaterfalls} from './visSelection';
import {nightQuery,sameNight,type NightEstimator,type NightTemplate,type NightWindow} from './nightTemplate';
import {cellProcessing,crossAxisLabel,drawnProcessing,processingOf,processingText,type Processing} from './processingTitles';
import {baselineFlag,baselineOf,delayQuery,delayReportKey,mergedFit,pairNote,sameDelay,type DelayFit,type DelayModel} from './delayModel';

/** One matrix cell: a server tile (tile path) or a strip panel (strip path). */
export type PairTile = {pair:number[];stored_pair:number[];tile?:Tile;strip?:StripPanel;valid_fraction:number};
type ServerTile=PairTile&{tile:Tile};
/** `onBusy`: whether the matrix is loading, for the page's prefetch gate.
 * `night`: cross cells with the night template subtracted (the diagonal autos
 * never), with its statistic and requested window; `onNight` reports the drawn
 * template and `onProcessing` the drawn processing (a held matrix shows the
 * previous one), for the page's titles. `onSelect`'s last argument: the
 * selected cell's processing as drawn. `onError`: the matrix's error text.
 * `delayModel`: cross cells with that delay model removed; `onDelay` reports the drawn fit. */
type MatrixProps={data:Snapshot;selected:number[];quantity:Quantity;zone?:string;hours:string;band:number[];night?:boolean;
  nightEstimator?:NightEstimator;nightWindow?:NightWindow;delayModel?:DelayModel;
  onSelect:(a:Antenna,b:Antenna,p:PairTile,data:Snapshot,quantity:Quantity,processing:Processing)=>void;onBusy?:(busy:boolean)=>void;
  onNight?:(t:NightTemplate|null)=>void;onDelay?:(d:DelayFit|null)=>void;onProcessing?:(p:Processing|null)=>void;onError?:(message:string)=>void};
/** Antennas in matrix order: north to south, then west to east. */
const matrixOrder=(data:Snapshot,selected:number[])=>data.inputs.filter(a=>selected.includes(a.packet_idx)).sort((a,b)=>a.provisional||b.provisional
  ?(a.slot??'').localeCompare(b.slot??'')||(a.adc??0)-(b.adc??0)||a.packet_idx-b.packet_idx
  :location(b).row-location(a).row||location(a).col-location(b).col);
type Batch = {panels:ServerTile[];t0:number;t1:number;freq_mhz:number[];quantity:Quantity;night?:NightTemplate;delay?:DelayFit};
const windows=new Map<string,Map<string,ServerTile>>();
/** The night window and delay model fit each processed entry of `windows` names. */
const nights=new Map<string,NightTemplate>();
const fits=new Map<string,DelayFit>();
const pairKey=(i:number,j:number)=>`${i}:${j}`;
/** Colour-scale and readout label of a cell with its processing; autos (the diagonal) are never processed. */
const cellLabel=(q:Quantity,p:Processing,auto:boolean)=>auto?axisLabel(q):crossAxisLabel(axisLabel(q),q,p)??axisLabel(q);
/** Report the drawn template to the page once per change. */
function useReportNight(t:NightTemplate|null|undefined,onNight?:(t:NightTemplate|null)=>void){
  const key=t?`${t.start},${t.end},${t.integrations},${t.estimator}`:'';
  useEffect(()=>{onNight?.(t??null);},[key]);
  useEffect(()=>()=>onNight?.(null),[]);
}
/** Report the drawn delay model fit to the page once per change (its baselines arrive per batch or column). */
function useReportDelay(d:DelayFit|null|undefined,onDelay?:(d:DelayFit|null)=>void){
  const key=delayReportKey(d);
  useEffect(()=>{onDelay?.(d??null);},[key]);
  useEffect(()=>()=>onDelay?.(null),[]);
}
/** Report the drawn processing (null before anything is drawn) once per change. */
function useReportProcessing(p:Processing|null,onProcessing?:(p:Processing|null)=>void){
  const key=p?`${p.reference},${p.night},${p.estimator},${p.delay}`:'';
  useEffect(()=>{onProcessing?.(p);},[key]);
  useEffect(()=>()=>onProcessing?.(null),[]);
}
/** Report the matrix's error text ('' for none), cleared when it unmounts. */
function useReportError(error:string,onError?:(message:string)=>void){
  useEffect(()=>{onError?.(error);},[error]);
  useEffect(()=>()=>onError?.(''),[]);
}

function PairImage({tile,name,label,data,zone,note}:{tile:Tile;name:string;label:string;data:Snapshot;zone:string;note?:string}){
  const [pointer,setPointer]=useState<Pointer|null>(null);
  return <><img src={tile.src} alt={`${name} ${label} dynamic spectrum`} draggable={false}
    onPointerMove={e=>setPointer(pointerAt(e))} onPointerLeave={()=>setPointer(null)}/>
    <TileReadout tile={tile} freq={data.freq_mhz} zone={zone} label={label} pointer={pointer} t0={tile.time_start??data.t0} t1={tile.time_end??data.t1} note={note}/></>;
}
/** A cross cell's delay fit: its mark (hover gives the delay and r²), title line and hover note. */
function cellDelay(fit:DelayFit|null|undefined,a:number,b:number){
  const flag=baselineFlag(baselineOf(fit,a,b)),note=pairNote(fit,a,b);
  return {flag,note,title:note?`\n${note}`:''};
}
const FLAG_KEY=' ! marks a delay fit of low quality, at the search limit or missing; hover for the delay and r².';

type MatrixView={query:string;tiles:Map<string,ServerTile>;data:Snapshot;quantity:Quantity;ants:Antenna[];complete:boolean;night?:NightTemplate;delay?:DelayFit;proc:Processing};
/** All pairs: strips (MATRIX_WATERFALLS) when the page waterfalls are strips and
 * the matrix fits MATRIX_STRIP_BYTES (decided from the snapshot, before any
 * strip table is read), else server tiles, with a line saying why. */
export function PairMatrix(props:MatrixProps){
  if(MATRIX_WATERFALLS!=='strips'||!stripWaterfalls)return <TilePairMatrix {...props}/>;
  const n=matrixOrder(props.data,props.selected).length,fit=matrixFitOf({data:props.data,quantity:props.quantity,hours:props.hours,band:props.band},n);
  return fit.fits?<StripPairMatrix {...props}/>:<TilePairMatrix {...props} note={matrixTileNote(n,fit.hours,fit.choices)}/>;
}
/** Tiles from /api/science/array/pairs. The snapshot of a strip view carries no
 * images, so every cell is requested here. With `night` every batch names the
 * window chosen for all the matrix's antennas, and with `delayModel` one fit
 * window; a batch naming another is an error. */
function TilePairMatrix({data,selected,quantity,zone='America/Los_Angeles',night=false,nightEstimator,nightWindow=null,delayModel,onSelect,onBusy,onNight,onDelay,onProcessing,onError,note}:MatrixProps&{note?:string}) {
  const ants=matrixOrder(data,selected);
  const pairs=ants.flatMap((a,i)=>ants.slice(i).map(b=>pairKey(a.packet_idx,b.packet_idx)));
  const query=new URLSearchParams({resolution:data.native_resolution?"full":"avg8",t0:String(data.t0),t1:String(data.t1),fmin:String(Math.min(...data.freq_mhz)),fmax:String(Math.max(...data.freq_mhz)),reference:data.reference,quantity,
    ...(night?nightQuery(ants.map(a=>a.packet_idx),nightEstimator,nightWindow):{}),...(delayModel?delayQuery(delayModel,ants.map(a=>a.packet_idx)):{})}).toString();
  const requested=pairs.join(',');
  const [state,setState]=useState<MatrixView|null>(null);
  const [progress,setProgress]=useState({query:'',count:0,total:0});
  const [error,setError]=useState(''),[attempt,setAttempt]=useState(0),[size,setSize]=useState('compact');
  const seeded=useMemo(()=>{
    const found=new Map<string,ServerTile>();
    // Snapshot images never have the night template or a delay model.
    if(night||delayModel)return found;
    for(const p of data.panels){
      if(!p.images[quantity])continue;
      const i=p.input,j=p.is_auto?p.input:data.reference_input;
      found.set(pairKey(i,j),{pair:[i,j],stored_pair:p.pair,tile:p.images[quantity],valid_fraction:p.valid_fraction});
    }
    return found;
  },[data,quantity,night,delayModel]);
  useEffect(()=>{
    const controller=new AbortController();let active=true;
    const cached=windows.get(query)??new Map<string,ServerTile>();
    let window_=nights.get(query),fit=fits.get(query);
    seeded.forEach((p,k)=>cached.set(k,p));windows.set(query,cached);
    while(windows.size>4){const old=windows.keys().next().value!;windows.delete(old);nights.delete(old);fits.delete(old);}
    setError('');
    const publish=()=>{
      if(!active)return;
      const count=pairs.filter(k=>cached.has(k)).length,complete=count===pairs.length;
      setProgress({query,count,total:pairs.length});
      // A complete old matrix remains usable until its complete replacement is ready.
      setState(previous=>previous?.complete&&!complete?previous:{query,tiles:new Map(cached),data,quantity,ants,complete,night:window_,delay:fit,
        proc:processingOf(data.reference,night,nightEstimator,delayModel)});
    };
    setProgress({query,count:0,total:pairs.length});
    const missing=requested.split(',').filter(k=>!cached.has(k));let cursor=0;
    const work=async()=>{
      while(active&&cursor<missing.length){
        const batch=missing.slice(cursor,cursor+16);cursor+=16;
        try{
          const result=await requestWithDeadline(`/api/science/array/pairs?${query}&pairs=${encodeURIComponent(batch.join(','))}`,{signal:controller.signal},async r=>{
            const body=await r.json();if(!r.ok)throw new Error(body.detail??`HTTP ${r.status}`);return body;
          });
          if(!active)return;
          const d=result as Batch;
          if(d.t0!==data.t0||d.t1!==data.t1||d.quantity!==quantity)throw new Error('Snapshot changed; refresh the array');
          if(night){
            if(!d.night||window_&&!sameNight(window_,d.night))throw new Error('Night template window changed between batches; refresh the array');
            window_=d.night;nights.set(query,d.night);
          }
          if(delayModel){
            if(!d.delay||fit&&!sameDelay(fit,d.delay))throw new Error('Delay model fit window changed between batches; refresh the array');
            fit=mergedFit([fit,d.delay])!;fits.set(query,fit);
          }
          await prepareImages(d.panels.flatMap(p=>[p.tile.src,p.tile.scale]),controller.signal);
          if(!active)return;
          d.panels.forEach(p=>cached.set(pairKey(...p.pair as [number,number]),p));
          publish();
        }catch(e){if(active)setError((e as Error).message);return;}
      }
    };
    void prepareImages([...cached.values()].flatMap(p=>[p.tile.src,p.tile.scale]),controller.signal).then(()=>{if(active){publish();void work();void work();}}).catch(e=>{if(active)setError(e.message);});
    return()=>{active=false;controller.abort();};
  },[query,requested,attempt,seeded,data.t0,data.t1,quantity,night,delayModel]);
  const pending=!error&&(progress.query!==query||progress.count<progress.total);
  const updating=useDelayedBusy(pending);
  useEffect(()=>{onBusy?.(pending);},[pending]);
  useEffect(()=>()=>onBusy?.(false),[]);
  useReportError(error,onError);
  const tiles=state?.tiles??new Map<string,ServerTile>(),shownAnts=state?.ants??ants,shownQuantity=state?.quantity??quantity;
  const shownProc:Processing=state?.proc??processingOf(data.reference,night,nightEstimator,delayModel),shownNight=!!shownProc.night;
  useReportNight(shownNight?state?.night:null,onNight);
  useReportDelay(shownProc.delay?state?.delay:null,onDelay);
  useReportProcessing(state?shownProc:null,onProcessing);
  const count=shownAnts.flatMap((a,i)=>shownAnts.slice(i).map(b=>pairKey(a.packet_idx,b.packet_idx))).filter(k=>tiles.has(k)).length;
  if(!shownAnts.length)return null;
  return <div className={`array-matrix pair-dynamics matrix-${size}`}>
    <div className="matrix-heading"><p>Upper triangle · V(row, column) · {shownAnts.length*(shownAnts.length-1)/2} cross-pairs + {shownAnts.length} autos on the diagonal</p>
      <label>Thumbnail size<select value={size} onChange={e=>setSize(e.target.value)}><option value="compact">Compact</option><option value="large">Larger</option></select></label></div>
    {note&&<p className="matrix-note" role="note">{note}</p>}
    <p>Each image: time →, frequency ↑, same rolling window and band. Click to enlarge with axes and colour scale. {cellLabel(shownQuantity,shownProc,false)}{shownQuantity==='phase'?' · fixed −π to π.':' · per-baseline colour limits; compare shapes, not absolute brightness.'}{shownNight?' Diagonal autos: not subtracted.':''}{shownProc.delay?FLAG_KEY:''}</p>
    {state&&<p className="matrix-window">{processingText(shownProc)} · {clock(state.data.t0,zone,true)}–{clock(state.data.t1,zone,true)} · {zone==='UTC'?'UTC':'OVRO local'}</p>}
    <p className="matrix-status" role="status">{count} / {shownAnts.length*(shownAnts.length+1)/2} dynamic spectra ready{updating?' · Updating…':''}{error&&<> · {error} <button onClick={()=>setAttempt(v=>v+1)}>Retry missing tiles</button></>}</p>
    <div className="array-matrix-scroll" tabIndex={0} aria-label="Upper-triangle dynamic spectra. Scroll to see all columns.">
      <table><thead><tr><th>V(row, column)</th>{shownAnts.map(a=><th scope="col" key={a.packet_idx} title={wiringLabel(a)}>{a.station}{antennaTag(a)&&<small>{antennaTag(a)}</small>}</th>)}</tr></thead>
        <tbody>{shownAnts.map((a,i)=><tr key={a.packet_idx}><th scope="row" title={wiringLabel(a)}>{a.station}{antennaTag(a)&&<small>{antennaTag(a)}</small>}</th>
          {shownAnts.map((b,j)=>{
            if(j<i)return <td className="matrix-unused" key={b.packet_idx} aria-hidden="true"/>;
            const p=tiles.get(pairKey(a.packet_idx,b.packet_idx));
            const name=`${a.station} × ${b.station}`,fit=cellDelay(shownProc.delay?state?.delay:null,a.packet_idx,b.packet_idx);
            return <td key={b.packet_idx}><button disabled={!p} className={i===j?'matrix-auto':''} aria-label={`Expand ${name}${fit.flag?`, ${fit.flag}`:''}`} title={`${a.station}: ${wiringLabel(a)}\n${b.station}: ${wiringLabel(b)}\n${baselineDescription(a,b)}${i===j?(shownNight?' (auto, not subtracted)':' (auto)'):''}${fit.title}`} onClick={()=>p&&state&&onSelect(a,b,p,state.data,state.quantity,cellProcessing(shownProc,i===j))}>
              {p&&state?<PairImage tile={p.tile} name={name} label={cellLabel(shownQuantity,shownProc,i===j)} data={state.data} zone={zone} note={fit.note}/>:<span>Loading…</span>}{i===j&&<small>{shownNight?'auto · not subtracted':'auto'}</small>}{fit.flag&&<small className="matrix-flag">!</small>}
            </button></td>;
          })}</tr>)}</tbody>
      </table>
    </div>
    <p>Blank lower triangle is intentionally omitted, not missing data. Dark pixels inside images are missing or undefined samples. Grey loading cells are not observations.</p>
  </div>;
}

// Sampled rasters by full-raster signature and width: every column's table has the same stamps.
const sampledRasters=new Map<string,Raster>();
function sampledOf(r:Raster,width:number){
  const key=`${r.signature}@${width}`;let out=sampledRasters.get(key);
  if(!out){out=sampledRaster(r,width);sampledRasters.set(key,out);while(sampledRasters.size>16)sampledRasters.delete(sampledRasters.keys().next().value!);}
  return out;
}

/** One strip cell: a canvas one column per device pixel of the cell (the page
 * panels' rule) by every channel, and hover from the pair's hover strip. */
const StripCell=memo(function StripCell({panel,columns,label,name,zone,note}:{panel:StripPanel;columns:number;label:string;name:string;zone:string;note?:string}){
  const [pointer,setPointer]=useState<Pointer|null>(null);
  const raster=columns>0?sampledOf(panel.rev.raster,columns):undefined;
  return <><span className="matrix-strip" role="img" aria-label={`${name} ${label} dynamic spectrum`}
    onPointerMove={e=>setPointer(pointerAt(e))} onPointerLeave={()=>setPointer(null)}>
    {raster&&<StripCanvas panel={panel} raster={raster} style={{}}/>}</span>
    <StripReadout panel={panel} zone={zone} label={label} pointer={pointer} t0={panel.rev.raster.start} t1={panel.rev.raster.end} note={note}/></>;
});

/** All pairs from strips: every cell paints as its strips arrive (newest first,
 * visible columns first), with the grey loading shade for missing parts. A
 * refresh keeps the drawn matrix until the new one is complete. */
function StripPairMatrix({data,selected,quantity,zone='America/Los_Angeles',hours,band,night=false,nightEstimator,nightWindow=null,delayModel,onSelect,onBusy,onNight,onDelay,onProcessing,onError}:MatrixProps){
  const ants=matrixOrder(data,selected),order=ants.map(a=>a.packet_idx);
  const candidate=useMemo(()=>({data,quantity,hours,band,night,nightEstimator,nightWindow,...(delayModel?{delayModel}:{})}),
    [data,quantity,hours,band.join(','),night,nightEstimator,nightWindow?.join(','),delayModel]);
  const scroll=useRef<HTMLDivElement>(null);
  const [visible,setVisible]=useState<Set<number>>(()=>new Set(order.map((_,j)=>j)));
  const [columns,setColumns]=useState(0),[size,setSize]=useState('compact');
  // Visible columns and the cell width in device pixels, after layout, scrolling and resizing.
  const measure=useCallback(()=>{
    const root=scroll.current;if(!root)return;
    const next=visibleColumns(root);
    setVisible(old=>[...old].join()===[...next].join()?old:next);
    const cell=root.querySelector<HTMLElement>('td button');
    if(cell)setColumns(Math.ceil(cell.getBoundingClientRect().width*(window.devicePixelRatio||1)));
  },[]);
  const matrix=useStripMatrix(candidate,order,visible);
  // The scroll area is absent while the limit message shows: measure again when it returns.
  const limited=!!matrix.limit;
  useLayoutEffect(()=>{
    let frame=0;const later=()=>{cancelAnimationFrame(frame);frame=requestAnimationFrame(measure);};
    later();const root=scroll.current;
    root?.addEventListener('scroll',later,{passive:true});window.addEventListener('scroll',later,{passive:true});window.addEventListener('resize',later);
    const observer=new ResizeObserver(later);if(root)observer.observe(root);
    return()=>{cancelAnimationFrame(frame);root?.removeEventListener('scroll',later);window.removeEventListener('scroll',later);window.removeEventListener('resize',later);observer.disconnect();};
  },[measure,order.join(','),size,limited]);
  const shown=matrix.shown,updating=useDelayedBusy(matrix.busy);
  useEffect(()=>{onBusy?.(matrix.busy);},[matrix.busy]);
  useEffect(()=>()=>onBusy?.(false),[]);
  useReportError(matrix.error,onError);
  const station=(p:number)=>data.inputs.find(a=>a.packet_idx===p)?.station??`input ${p}`;
  const failedLabel=matrix.failed.length?`${matrix.failed.map(station).join(', ')} column${matrix.failed.length>1?'s':''}: `:'';
  const shownData=shown?.candidate.data??data,shownQuantity=(shown?.quantity??quantity) as Quantity,shownNight=!!(shown?shown.candidate.night:night);
  const shownProc=drawnProcessing(shown?.candidate??{data,night,nightEstimator,delayModel});
  useReportNight(shownNight?matrix.night:null,onNight);
  useReportDelay(shownProc.delay?matrix.delay:null,onDelay);
  useReportProcessing(shown?shownProc:null,onProcessing);
  const shownAnts=shown?shown.order.map(p=>data.inputs.find(a=>a.packet_idx===p)!).filter(Boolean):ants;
  if(!ants.length)return null;
  const pairs=shownAnts.length*(shownAnts.length+1)/2;
  return <div className={`array-matrix pair-dynamics matrix-${size}`}>
    <div className="matrix-heading"><p>Upper triangle · V(row, column) · {shownAnts.length*(shownAnts.length-1)/2} cross-pairs + {shownAnts.length} autos on the diagonal</p>
      <label>Thumbnail size<select value={size} onChange={e=>setSize(e.target.value)}><option value="compact">Compact</option><option value="large">Larger</option></select></label></div>
    <p>Each image: time →, frequency ↑, same rolling window and band. Click to enlarge with axes and colour scale. {cellLabel(shownQuantity,shownProc,false)}{shownQuantity==='phase'?' · fixed −π to π.':' · per-baseline colour limits; compare shapes, not absolute brightness.'}{shownNight?' Diagonal autos: not subtracted.':''}{shownProc.delay?FLAG_KEY:''}</p>
    {matrix.limit?<p className="matrix-status" role="status">{matrix.limit}</p>:<>
    {shown&&<p className="matrix-window">{processingText(shownProc)} · {clock(shownData.t0,zone,true)}–{clock(shownData.t1,zone,true)} · {zone==='UTC'?'UTC':'OVRO local'}</p>}
    <p className="matrix-status" role="status">{shown?.ready??0} / {pairs} dynamic spectra ready{updating?' · Updating…':''}{matrix.error&&<> · {failedLabel}{matrix.error} <button onClick={matrix.retry}>Retry</button></>}</p>
    <div ref={scroll} className="array-matrix-scroll" tabIndex={0} aria-label="Upper-triangle dynamic spectra. Scroll to see all columns.">
      <table><thead><tr><th>V(row, column)</th>{shownAnts.map(a=><th scope="col" key={a.packet_idx} title={wiringLabel(a)}>{a.station}{antennaTag(a)&&<small>{antennaTag(a)}</small>}</th>)}</tr></thead>
        <tbody>{shownAnts.map((a,i)=><tr key={a.packet_idx}><th scope="row" title={wiringLabel(a)}>{a.station}{antennaTag(a)&&<small>{antennaTag(a)}</small>}</th>
          {shownAnts.map((b,j)=>{
            if(j<i)return <td className="matrix-unused" key={b.packet_idx} aria-hidden="true"/>;
            const panel=shown?.cells.get(`${a.packet_idx}:${b.packet_idx}`),name=`${a.station} × ${b.station}`,fit=cellDelay(shownProc.delay?matrix.delay:null,a.packet_idx,b.packet_idx);
            const done=!!panel&&panel.final&&panel.sources.every(Boolean);
            const tile:PairTile|null=panel?{pair:[a.packet_idx,b.packet_idx],stored_pair:[Math.min(a.packet_idx,b.packet_idx),Math.max(a.packet_idx,b.packet_idx)],strip:panel,
              valid_fraction:panel.valid===null?NaN:panel.valid/(panel.rev.m.freq_mhz.length*(panel.rev.m.times.length-panel.rev.m.first))}:null;
            return <td key={b.packet_idx}><button disabled={!done} className={i===j?'matrix-auto':''} aria-label={`Expand ${name}${fit.flag?`, ${fit.flag}`:''}`} title={`${a.station}: ${wiringLabel(a)}\n${b.station}: ${wiringLabel(b)}\n${baselineDescription(a,b)}${i===j?(shownNight?' (auto, not subtracted)':' (auto)'):''}${fit.title}`}
              onClick={()=>tile&&done&&shown&&onSelect(a,b,tile,shown.candidate.data,shownQuantity,cellProcessing(shownProc,i===j))}>
              {panel?<StripCell panel={panel} columns={columns} label={cellLabel(shownQuantity,shownProc,i===j)} name={name} zone={zone} note={fit.note}/>:<span className="matrix-loading"/>}{i===j&&<small>{shownNight?'auto · not subtracted':'auto'}</small>}{fit.flag&&<small className="matrix-flag">!</small>}
            </button></td>;
          })}</tr>)}</tbody>
      </table>
    </div></>}
    <p>Blank lower triangle is intentionally omitted, not missing data. Dark pixels inside images are missing or undefined samples. Grey loading cells are not observations.</p>
  </div>;
}
