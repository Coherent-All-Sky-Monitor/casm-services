import {useEffect,useRef,useState,type CSSProperties} from 'react';
import {binPixels,colourBins,decodeHover,hoverSource,hoverUrl,hoverValue,hoverView,type HoverSource,type HoverStrip,type Raster} from '../../lib/visibilityStrips';
import {readWithStall,responseError} from '../../lib/playbackBuffer';
import {DynamicReadout,type Pointer} from './DynamicHover';
import {rasterCell} from './dynamicHoverModel';
import {HOVER_CACHE_BYTES} from './stripSettings';
import type {StripPanel} from './useStripWaterfalls';

// Paint jobs run one per task in arrival order, so many panels never block input.
const paints:{run:()=>void;cancelled:boolean}[]=[];
let painting:ReturnType<typeof setTimeout>|undefined;
function paintNext(){
  painting=undefined;
  let job=paints.shift();while(job?.cancelled)job=paints.shift();
  job?.run();
  if(paints.length)painting=setTimeout(paintNext,0);
}
function paintLater(run:()=>void){
  const job={run,cancelled:false};paints.push(job);
  if(painting===undefined)painting=setTimeout(paintNext,0);
  return()=>{job.cancelled=true;};
}

/** One antenna's waterfall: one canvas pixel per column of `raster` (the full
 * raster, as the server tile, unless a narrower sampled one is given) and
 * channel. Only columns whose strips changed are repainted; new limits or a new
 * raster repaint everything once. */
export function StripCanvas({panel,style,raster}:{panel:StripPanel;style:CSSProperties;raster?:Raster}){
  const ref=useRef<HTMLCanvasElement>(null);
  const painted=useRef<{base:string;ids:(string|undefined)[]}|null>(null);
  const {rev}=panel,r=raster??rev.raster,width=r.columns.length,height=rev.m.freq_mhz.length;
  useEffect(()=>{
    const canvas=ref.current;if(!canvas)return;
    const ids=panel.drawn.map(s=>s?`${s.strip.url}#${s.pair}`:undefined);
    const base=`${width}x${height}|${r.signature}|${rev.kind}|${panel.limits?.join(',')??'-'}`;
    const before=painted.current;
    if(before?.base===base&&before.ids.length===ids.length&&before.ids.every((id,k)=>id===ids[k]))return;
    return paintLater(()=>{
      const context=canvas.getContext('2d');if(!context)return;
      const draw=(c0:number,c1:number)=>{
        if(c1<=c0)return;
        // Without limits every loaded cell still shows the loading shade.
        const bins=colourBins(r,rev.m,panel.limits?panel.drawn:[],rev.kind,panel.limits??[0,1],panel.bins,c0,c1);
        const image=new ImageData(c1-c0,height);
        binPixels(bins,panel.colours,new Uint32Array(image.data.buffer));
        context.putImageData(image,c0,0);
      };
      const old=painted.current;
      if(!old||old.base!==base||old.ids.length!==ids.length)draw(0,width);
      else ids.forEach((id,k)=>{if(id!==old.ids[k])draw(r.spans[2*k],r.spans[2*k+1]);});
      painted.current={base,ids};
    });
  },[panel,r,width,height]);
  return <canvas ref={ref} width={width} height={height} style={style} aria-hidden="true"/>;
}

const hovers=new Map<string,HoverStrip>(),hoverReads=new Map<string,Promise<HoverStrip>>();
let hoverBytes=0;
function loadHover(strip:HoverSource,pair:number,view:string){
  const url=hoverUrl(strip,pair,view),held=hovers.get(url);
  if(held){hovers.delete(url);hovers.set(url,held);return Promise.resolve(held);}
  const pending=hoverReads.get(url);if(pending)return pending;
  const read=readWithStall(url,undefined,30000).then(r=>{
    if(!r.ok)throw responseError(r.status,r.bytes,'Hover values unavailable');
    const values=decodeHover(r.bytes,strip,pair,view);
    hovers.set(url,values);hoverBytes+=values.values.byteLength;
    for(const [key,e] of hovers){if(hoverBytes<=HOVER_CACHE_BYTES)break;hovers.delete(key);hoverBytes-=e.values.byteLength;}
    return values;
  }).finally(()=>hoverReads.delete(url));
  hoverReads.set(url,read);return read;
}

/** Exact float32 values of one pair and strip, read on demand: undefined while
 * they load or without a source. */
export function useHoverValues(source:{strip:HoverSource;pair:number}|undefined,view:string){
  const key=source?hoverUrl(source.strip,source.pair,view):'';
  const [result,setResult]=useState<{key:string;values?:HoverStrip;error?:string}|null>(null);
  useEffect(()=>{
    if(!source)return;
    let current=true;
    const timer=window.setTimeout(()=>{loadHover(source.strip,source.pair,view).then(values=>{if(current)setResult({key,values});})
      .catch(e=>{if(current)setResult({key,error:(e as Error).message});});},100);
    return()=>{current=false;window.clearTimeout(timer);};
  },[key]);
  return result?.key===key?result:null;
}

/** Hover readout from the tile's own float32 hover values, fetched for one pair
 * and strip on demand: the strips hold display codes only. */
export function StripReadout({panel,zone,label,pointer,t0,t1,note,elevation}:{panel:StripPanel;zone:string;label:string;pointer:Pointer|null;t0:number;t1:number;note?:string;elevation?:(t:number)=>string[]}){
  const {rev}=panel,width=rev.raster.columns.length,channels=rev.m.freq_mhz.length;
  const cell=pointer?rasterCell(pointer.x,pointer.y,width,channels):null;
  const sample=cell?rev.raster.columns[cell.column]:-1,row=sample>=0?rev.raster.first+sample:-1;
  const k=row>=0?rev.raster.chunkOf[row]:-1,source=k>=0?panel.sources[k]??hoverSource(rev.m,k,rev.encoding,panel.antenna):undefined;
  const held=useHoverValues(source,hoverView(rev.kind,panel.quantity));
  if(!pointer||!cell)return null;
  const time=row>=0?rev.m.times[row]:t0+pointer.x*(t1-t0),freq=rev.m.freq_mhz[cell.channel];
  if(row<0)return <DynamicReadout pointer={pointer} time={time} freq={freq} value={null} label={label} zone={zone} note={note} elevation={elevation}/>;
  if(!source)return <DynamicReadout pointer={pointer} time={time} freq={freq} value={null} label={label} zone={zone} note={note} elevation={elevation} message="Loading values…"/>;
  const value=held?.values?hoverValue(held.values,row-rev.m.chunks[k].first,cell.channel):null;
  return <DynamicReadout pointer={pointer} time={time} freq={freq} value={value} label={label} zone={zone} note={note} elevation={elevation}
    message={held?.error??(held?.values?undefined:'Loading values…')}/>;
}
