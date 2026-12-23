import {useEffect,useState} from 'react';
import {createPortal} from 'react-dom';
import {decodeHover,HoverGrid,previewFrequencies,rasterCell} from './dynamicHoverModel';
import type {Tile} from './ArrayPlots';
import {requestWithDeadline} from '../../lib/monitorApi';
import '../../dynamic-hover.css';

export type Pointer={x:number;y:number;clientX:number;clientY:number;target:HTMLElement};
export function pointerAt(e:React.PointerEvent<HTMLElement>):Pointer {
  const r=e.currentTarget.getBoundingClientRect();
  return {x:(e.clientX-r.left)/r.width,y:(e.clientY-r.top)/r.height,clientX:e.clientX,clientY:e.clientY,target:e.currentTarget};
}
const stampOf=(time:number,zone:string)=>new Intl.DateTimeFormat('en-GB',{timeZone:zone,year:'numeric',month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false,timeZoneName:'short'}).format(new Date(time*1000));
const readoutAt=(pointer:{clientX:number;clientY:number},height:number)=>({left:Math.max(8,Math.min(window.innerWidth-300,pointer.clientX+14)),top:Math.max(8,Math.min(window.innerHeight-height,pointer.clientY+16))});
/** Elevation readout line height, CSS px. */
const ELEVATION_LINE=20;
/** `note`: a line under the value (the panel's delay fit); `elevation`: the
 * source elevation lines at the readout's time, one readout line each. */
export function DynamicReadout({pointer,time,freq,value,label,zone,message,note,elevation}:{pointer:Pointer|null;time:number;freq:number;value:number|null;label:string;zone:string;message?:string;note?:string;elevation?:(t:number)=>string[]}){
  if(!pointer)return null;
  const text=value===null||!Number.isFinite(value)?'No data / undefined':Number(value.toPrecision(6)).toString();
  const sky=elevation?.(time)??[];
  return createPortal(<div className="dynamic-hover-readout" role="tooltip" style={readoutAt(pointer,(note?116:94)+sky.length*ELEVATION_LINE)}>
    <div>{stampOf(time,zone)}</div><div>{freq.toFixed(4)} MHz</div><strong>{message??`${label}: ${text}`}</strong>{note&&<div className="dynamic-hover-note">{note}</div>}
    {sky.map(line=><div className="dynamic-hover-elevation" key={line}>{line}</div>)}
  </div>,pointer.target.closest('dialog')??document.body);
}
/** The readout over the elevation strip: time and the elevation lines. */
export function ElevationReadout({pointer,time,zone,lines}:{pointer:{clientX:number;clientY:number;target:HTMLElement}|null;time:number;zone:string;lines:string[]}){
  if(!pointer||!lines.length)return null;
  return createPortal(<div className="dynamic-hover-readout" role="tooltip" style={readoutAt(pointer,52+lines.length*ELEVATION_LINE)}>
    <div>{stampOf(time,zone)}</div>{lines.map(line=><div className="dynamic-hover-elevation" key={line}>{line}</div>)}
  </div>,pointer.target.closest('dialog')??document.body);
}
const cached=new Map<string,HoverGrid>(),pending=new Map<string,Promise<HoverGrid>>();
function load(url:string){
  const prior=cached.get(url);if(prior)return Promise.resolve(prior);
  const task=pending.get(url);if(task)return task;
  const request=requestWithDeadline(url,undefined,async r=>{
    if(!r.ok)throw new Error(r.status===410?'Hover data expired · refresh snapshot':'Hover data unavailable');
    return r.arrayBuffer();
  }).then(buffer=>{
    const grid=decodeHover(buffer);cached.set(url,grid);
    let bytes=[...cached.values()].reduce((n,g)=>n+g.values.byteLength,0);
    for(const [key,g] of cached){if(bytes<=32*1024**2)break;cached.delete(key);bytes-=g.values.byteLength;}
    return grid;
  }).finally(()=>pending.delete(url));pending.set(url,request);return request;
}
/** Lazily fetch one numeric preview on hover, never on every mouse movement. */
export function TileReadout({tile,freq,zone,label,pointer,t0,t1,note,elevation}:{tile:Tile;freq:number[];zone:string;label:string;pointer:Pointer|null;t0:number;t1:number;note?:string;elevation?:(t:number)=>string[]}){
  const [result,setResult]=useState<{url:string;grid?:HoverGrid;error?:string}|null>(null);
  const url=tile.hover_url,active=!!pointer;
  useEffect(()=>{
    if(!active||!url)return;
    let current=true;const timer=window.setTimeout(()=>{load(url).then(grid=>{if(current)setResult({url,grid});}).catch(e=>{if(current)setResult({url,error:e.message});});},100);
    return()=>{current=false;window.clearTimeout(timer);};
  },[url,active]);
  if(!pointer)return null;
  const cell=rasterCell(pointer.x,pointer.y,tile.width,tile.height);if(!cell)return null;
  const grid=result?.url===url?result?.grid:undefined,row=grid?.columns[cell.column]??-1;
  const time=row>=0?grid!.times[row]:t0+pointer.x*(t1-t0);
  const frequency=previewFrequencies(freq,tile.height)[cell.channel];
  const value=row>=0?grid!.values[row*grid!.channels+cell.channel]:null;
  return <DynamicReadout pointer={pointer} time={time} freq={frequency} value={value} label={label} zone={zone} note={note} elevation={elevation}
    message={!url?'Values unavailable for this saved image':result?.url===url&&result.error?result.error:!grid?'Loading values…':undefined}/>;
}
