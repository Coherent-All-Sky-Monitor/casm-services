import {useEffect,useState} from 'react';
import {SOURCE_LABELS} from '../../lib/sourceLabels';
import {requestWithDeadline} from '../../lib/monitorApi';

/** Sun, Cyg A, Cas A and Tau A at OVRO (server sky_events): geometric elevation of the
 * source centre, no refraction, sampled every 5 min; rise and set at 0 deg; a
 * transit is the elevation maximum, a lower transit the minimum. */
export type SkySource='sun'|'cyg-a'|'cas-a'|'tau-a';
export type SkyKind='rise'|'transit'|'set'|'lower_transit';
export type SkyEvent={source:SkySource;kind:SkyKind;time:number;elevation_deg:number};
/** Elevations (deg) every `step_s` from `start`, covering the reply's [start, end]. */
export type SkyElevation={start:number;step_s:number;deg:Record<SkySource,number[]>};
/** `up`: each source's intervals above the horizon, clipped to [start, end]. */
export type SkyEvents={version:number;start:number;end:number;events:SkyEvent[];up:Partial<Record<SkySource,[number,number][]>>;elevation:SkyElevation};
export const SKY_SOURCES:SkySource[]=['sun','cyg-a','cas-a','tau-a'];

export const SKY_DAY_S=86400;
/** Seconds added each side of the window before rounding out to whole UTC days
 * (the raster's cell edges sit up to one integration outside the snapshot times). */
const SKY_MARGIN_S=600;
/** Whole UTC days around [t0, t1]: a rolling view asks again only when it enters a new day. */
export function skySpan(t0:number,t1:number):[number,number]{
  return [Math.floor((t0-SKY_MARGIN_S)/SKY_DAY_S)*SKY_DAY_S,(Math.floor((t1+SKY_MARGIN_S)/SKY_DAY_S)+1)*SKY_DAY_S];
}
export const skyEventsUrl=(t0:number,t1:number)=>{const [a,b]=skySpan(t0,t1);return `/api/science/sky-events?start=${a}&end=${b}&v=3`;};

/** Elevation (deg) of `source` at `t`, linear between the samples; undefined outside them. */
export function elevationAt(e:SkyElevation|undefined,source:SkySource,t:number){
  const v=e?.deg[source];
  if(!e||!v?.length)return undefined;
  const k=(t-e.start)/e.step_s;
  if(!(k>=0&&k<=v.length-1))return undefined;
  if(v.length===1)return v[0];
  const i=Math.min(Math.floor(k),v.length-2);
  return v[i]+(v[i+1]-v[i])*(k-i);
}
/** 'Sun 30 deg, Cyg A down, Cas A 41 deg' at `t` (whole degrees; down: below
 * the horizon); '' outside the samples. Short enough for one readout line. */
export function elevationText(sky:SkyEvents|null|undefined,t:number,sources:readonly SkySource[]=SKY_SOURCES){
  if(!sky?.elevation)return '';
  return sources.flatMap(s=>{
    const d=elevationAt(sky.elevation,s,t);
    return d===undefined?[]:[`${SOURCE_LABELS[s]} ${d<0?'down':`${Math.round(d)} deg`}`];
  }).join(', ');
}
/** Part of the plotted range [t0, t1] (fractions, from and to) that has samples; null for none. */
export function elevationCover(e:SkyElevation|undefined,t0:number,t1:number):[number,number]|null{
  const n=e?.deg.sun?.length??0;
  if(!e||n<2||!(t1>t0))return null;
  const from=Math.max(0,(e.start-t0)/(t1-t0)),to=Math.min(1,(e.start+(n-1)*e.step_s-t0)/(t1-t0));
  return to>from?[from,to]:null;
}
/** The hover note of a panel whose plotted range runs past the held samples. */
export const ELEVATION_GAP='Elevation not loaded for part of this range';
/** Hover lines at `t` for the plotted range [t0, t1]: the elevations, then the
 * gap note when part of the range has no samples. */
export function elevationLines(sky:SkyEvents|null|undefined,t0:number,t1:number,t:number,sources:readonly SkySource[]=SKY_SOURCES):string[]{
  if(!sky?.elevation)return [];
  const cover=elevationCover(sky.elevation,t0,t1),text=elevationText(sky,t,sources);
  const values=text?text.split(', '):[];
  const lines=values.length>2?[values.slice(0,2).join(', '),values.slice(2).join(', ')]:values.length?[text]:[];
  return [...lines,...(!cover||cover[0]>0||cover[1]<1?[ELEVATION_GAP]:[])];
}

/** Strip heights in CSS px, bottom border included: panels, compact panels
 * (raster narrower than COMPACT_BELOW px) and enlarged plots. */
export const STRIP_H={normal:60,compact:60,expanded:90};
export const COMPACT_BELOW=320;
export const stripHeight=(expanded:boolean,width:number)=>expanded?STRIP_H.expanded:width<COMPACT_BELOW?STRIP_H.compact:STRIP_H.normal;
/** Space above 90 deg and below the horizon line (0 deg), CSS px. */
export const STRIP_PAD={top:2,bottom:3};
/** Height `h` px (the strip's drawing area): px from its top of elevation `deg`. */
export const elevationY=(deg:number,h:number)=>STRIP_PAD.top+(h-STRIP_PAD.top-STRIP_PAD.bottom)*(1-deg/90);

/** SVG path (CSS px from the strip's top left) of one source over the plotted
 * range [t0, t1] on a strip `width` x `h`, with the raster's own mapping
 * x = (t - t0) / (t1 - t0) * width: the samples inside the range and the
 * interpolated ends. Nothing is drawn below the horizon; each piece ends on it
 * at the interpolated crossing. */
export function elevationPath(e:SkyElevation|undefined,source:SkySource,t0:number,t1:number,width:number,h:number){
  const v=e?.deg[source];
  if(!e||!v||v.length<2||!(t1>t0)||!(width>0))return '';
  const a=Math.max(t0,e.start),b=Math.min(t1,e.start+(v.length-1)*e.step_s);
  if(!(b>a))return '';
  const x=(t:number)=>((t-t0)/(t1-t0)*width).toFixed(1),y=(deg:number)=>elevationY(deg,h).toFixed(1);
  const points:[number,number][]=[[a,elevationAt(e,source,a)!]];
  for(let k=Math.floor((a-e.start)/e.step_s)+1;e.start+k*e.step_s<b;k++)points.push([e.start+k*e.step_s,v[k]]);
  points.push([b,elevationAt(e,source,b)!]);
  let path='',open=points[0][1]>=0;
  if(open)path=`M${x(points[0][0])} ${y(points[0][1])}`;
  for(let i=1;i<points.length;i++){
    const [ta,ea]=points[i-1],[tb,eb]=points[i],cross=()=>x(ta+(tb-ta)*ea/(ea-eb));
    if(eb>=0){
      if(!open){path+=`M${cross()} ${y(0)}`;open=true;}
      path+=`L${x(tb)} ${y(eb)}`;
    }else if(open){path+=`L${cross()} ${y(0)}`;open=false;}
  }
  return path;
}

/** Why the strip does not apply to a view ('' when it does): the Spectrum view has no time axis. */
export const skyBlocked=(view:string)=>view==='spectrum'?'Dynamic spectrum and All pairs only':'';
/** What a plot gets: undefined (no strip: toggle off) or the reply (null while
 * loading or after a failed read: the strip keeps its height, so the plots do not move). */
export const skyShown=(on:boolean,s:{events:SkyEvents|null|undefined;error:string})=>!on?undefined:s.error?null:s.events??null;

type Fetcher=(url:string)=>Promise<SkyEvents>;
const read:Fetcher=url=>requestWithDeadline(url,undefined,async r=>{
  if(!r.ok)throw new Error(`HTTP ${r.status}`);
  const body=await r.json() as SkyEvents;
  if(!body?.elevation?.deg)throw new Error('no elevation samples');
  return body;
});
/** Replies held by URL (whole UTC days, so a page holds one or two). */
const held=new Map<string,SkyEvents>();
const HELD=8;
/** The sky reply for the window [t0, t1] (s); `enabled` false asks nothing. A
 * failed read is tried again once per new `renewal` (the page's next
 * snapshot), never in a loop. `events` is null while loading; `error` the
 * failure. */
export function useSkyEvents(enabled:boolean,t0:number|undefined,t1:number|undefined,renewal:unknown,fetcher:Fetcher=read){
  const url=enabled&&t0!==undefined&&t1!==undefined&&Number.isFinite(t0)&&Number.isFinite(t1)?skyEventsUrl(t0,t1):null;
  const [state,setState]=useState<{url:string;events?:SkyEvents;error?:string;renewal?:unknown}|null>(null);
  const failed=!!url&&state?.url===url&&!!state.error;
  useEffect(()=>{
    if(!url)return;
    const have=held.get(url);
    if(have){setState({url,events:have});return;}
    // After a failure only a new renewal asks again.
    if(failed&&state?.renewal===renewal)return;
    let live=true;
    fetcher(url).then(events=>{
      held.set(url,events);while(held.size>HELD)held.delete(held.keys().next().value!);
      if(live)setState({url,events});
    }).catch(e=>{if(live)setState({url,error:(e as Error).message||'unavailable',renewal});});
    return()=>{live=false;};
  },[url,failed?renewal:null]);
  if(!url)return {events:undefined,error:''};
  const now=held.get(url)??(state?.url===url?state.events:undefined);
  return {events:now??null,error:state?.url===url&&!now?state.error??'':''};
}
/** Forget held replies (tests). */
export const clearSkyEvents=()=>held.clear();
