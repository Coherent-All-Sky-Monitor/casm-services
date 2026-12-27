import {useEffect,useMemo,useRef,useState} from 'react';
import {RENEWAL_DELAYS} from './visibilityPlaybackModel';
import {BOARD_CACHE_BYTES,STRIP_CACHE_BYTES} from './stripSettings';
import {NEXT_QUANTITY,useStripReads} from './useStripWaterfalls';
import {stripError} from './stripWaterfallModel';
import {stripEncoding,type ScaleKind,type StripEncoding,type StripManifest} from '../../lib/visibilityStrips';
import {historyKeep,historyPlan,lowerBound,movieOf,MovieScales,MovieStrips,rowSpectrum,viewEncodings,viewFormat,viewKind,widened,WindowMean,windowFirst,
  type HistoryMovie,type HistoryView,type Limits,type Row} from './historyStrips';

/** One board of the History window at one integration, ready to draw. The same
 * object while nothing it shows changed. `rows`: the strip row of every
 * integration of the panel window (Dynamic spectrum). */
export type HistoryFrame={m:HistoryMovie;index:number;first:number;view:HistoryView;kind:ScaleKind;strips:MovieStrips;rows:(Row|undefined)[];
  limits:Limits[];spectra:Float32Array[]|null};

/** Decoded strips, counted scales and mean windows of a table live as long as the table. */
type Held={strips:Map<string,MovieStrips>;scales:Map<StripEncoding,MovieScales>;limits:Map<string,{limits:Limits[];from:number}>;means:Map<string,WindowMean>};
const held=new WeakMap<StripManifest,Held>();
function heldOf(table:StripManifest){
  let h=held.get(table);if(!h)held.set(table,h={strips:new Map(),scales:new Map(),limits:new Map(),means:new Map()});return h;
}
function once<K,V>(map:Map<K,V>,key:K,make:()=>V){let v=map.get(key);if(v===undefined)map.set(key,v=make());return v;}

export const historyUrl=(q:{inputs:number[];mode:string;referenceInput:number;reference:string;spanDays:number;windowHours:number;context:boolean;end:number;band:number[]})=>
  '/api/science/array/history-strips?'+new URLSearchParams({inputs:q.inputs.join(','),mode:q.mode,reference_input:String(q.referenceInput),reference:q.reference,
    span_days:String(q.spanDays),window_hours:String(q.windowHours),include_context:String(q.context),end:String(q.end),fmin:String(q.band[0]),fmax:String(q.band[1])});

/** What colour limits come from: the parts of the window that are here, the
 * whole window, the whole period. */
const PARTS=0,WINDOW=1,PERIOD=2;
/** Limits of every pair, counted again only when they can come from more
 * (`from`), so colours settle in at most two steps. None before the first sketch
 * (a spectrum drawn from its own strip). */
function limitsOf(held:Map<string,{limits:Limits[];from:number}>,key:string,scales:MovieScales,from:number,kind:ScaleKind,spectrum:boolean,log:boolean){
  const old=held.get(key);
  if(old&&old.from>=from)return old;
  const limits=scales.strips?Array.from({length:scales.pairs},(_,p)=>spectrum?scales.spectrum(p,kind,log):scales.dynamic(p,kind)):[];
  const now={limits,from};held.set(key,now);return now;
}

/** One History view: its strip table, downloads and the frame to draw at the
 * saved time `at` (undefined: the first one). The last frame stays, with its own
 * times and quantity, until the picture of a new view is here (a waterfall with
 * no last frame starts with its newest part); from then on every seek draws at
 * once, parts still on their way in the loading shade.
 * `aside`: a view that is not drawn reads its first picture, or all it would, or only its table of saved times. */
export function useHistoryStrips({url,view,at,log,speed,priority=0,parked=false,aside,attempt}:{url:string;view:HistoryView;at:number|undefined;log:boolean;speed:number;
  priority?:number;parked?:boolean;aside?:'table'|'picture'|'all';attempt:number}){
  const reads=useStripReads(!!aside),{cache,tables,loader,renewable}=reads;
  const table=url?tables.get(url):undefined;
  const [m,broken]=useMemo(():[HistoryMovie|null,string]=>{try{return [table?movieOf(table):null,''];}catch(e){return [null,(e as Error).message];}},[table]);
  const encodings=viewEncodings(view),windowed=!view.spectrum||view.mean,kind=viewKind(view);
  const single=view.spectrum&&!view.mean;
  const list=useMemo(()=>{
    if(!table)return [];const h=heldOf(table),format=viewFormat(view,table);
    return encodings.map(e=>once(h.strips,`${e}|${format}`,()=>new MovieStrips(table,e,format,cache)));
  },[table,encodings.join(),single]);
  const next=useMemo(()=>{
    if(!table||view.mode==='auto')return null;
    const e=stripEncoding(view.mode,NEXT_QUANTITY[view.quantity]),format=viewFormat(view,table);
    return once(heldOf(table).strips,`${e}|${format}`,()=>new MovieStrips(table,e,format,cache));
  },[table,view.mode,view.quantity,single]);
  const index=m?Math.max(m.first_frame,Math.min(m.times.length-1,at===undefined?m.first_frame:lowerBound(m.times,at))):0;
  const first=m?(windowed?windowFirst(m,index):index):0,from=m?(windowed?m.data_first_frame:m.first_frame):0;

  // What to draw: the strips of the window, then (once pictured) any seek.
  const here=(s:MovieStrips,i:number)=>single?!!s.at(i):s.pictured(s.bucketOf[i]);
  const pictured=list.length>0&&list.every(s=>{if(single)return s.hasFull(s.chunkOf[index])||s.pictured(s.bucketOf[index]);
    for(let p=s.bucketOf[first];p<=s.bucketOf[index];p++)if(!s.pictured(p))return false;return true;});
  const identity=`${table?.id}|${encodings.join()}|${single}|${view.mode}`,started=useRef('');
  const last=useRef<HistoryFrame|null>(null);
  if(pictured||!aside&&!last.current&&!view.spectrum&&list.length>0&&list.every(s=>here(s,index)))started.current=identity;
  let frame=last.current,ahead=index;
  if(m&&table&&!aside&&started.current===identity){
    frame=draw(m,table,list,index,first,view,kind,log,last.current,list.every(s=>here(s,index)),pictured);
    while(ahead+1<m.times.length&&list.every(s=>here(s,ahead+1)))ahead++;
  }
  useEffect(()=>{last.current=frame;});

  const all=m&&!parked&&aside!=='table'?historyPlan(list,first,index,from,speed,single):null,none:string[]=[];
  const plan=all&&aside!=='picture'?all:{sketch:all?.sketch??none,next:none,foreground:none,background:none};
  if(m&&!parked&&(!aside||aside==='all')&&next){
    if(single){const k=next.chunkOf[index];if(!next.hasFull(k))plan.next.push(next.full[k]);}
    else for(let p=next.bucketOf[index];p>=next.bucketOf[first];p--)if(!next.pictured(p))plan.next.push(next.sketch[p]);
  }
  useEffect(()=>{
    if(url&&!parked)tables.want(url);
    const keep=m&&!parked?historyKeep(list,first,index,speed):new Set<string>();
    plan.next.forEach(u=>keep.add(u));
    reads.want({...plan,keep,contexts:new Map([...next?.contexts??[],...list.flatMap(s=>[...s.contexts])]),busy:!aside&&!parked&&!!url&&tables.reading(url),priority,bound:aside?STRIP_CACHE_BYTES:BOARD_CACHE_BYTES});
  });

  // Changed or expired strips: read the table again, a bounded number of times.
  const [renewals,setRenewals]=useState({url:'',count:0}),count=renewals.url===url?renewals.count:0;
  // A part that is not drawn yet shows its failure when its turn to be drawn comes.
  const later=loader.failure(plan.next),failure=loader.failure([...plan.sketch,...plan.foreground])??(renewable(later)?later:undefined),renewal=renewable(failure)&&!parked;
  useEffect(()=>{
    if(!renewal||count>=RENEWAL_DELAYS.length)return;
    const timer=setTimeout(()=>{tables.forget(url);loader.retry();setRenewals({url,count:count+1});},RENEWAL_DELAYS[count]);
    return()=>clearTimeout(timer);
  },[renewal,count,url]);
  useEffect(()=>{if(!attempt||!url)return;tables.forget(url);tables.clearErrors();loader.retry();setRenewals({url:'',count:0});},[attempt]);

  const error=broken||stripError([url?tables.error(url)?.message:undefined],failure&&(!renewal||count>=RENEWAL_DELAYS.length)?failure.message:'');
  // Integrations of the window drawn from their own strip.
  let total=0,full=0;
  if(m)for(const s of list)for(let k=s.chunkOf[first];k<=s.chunkOf[index];k++){total++;if(s.hasFull(k))full++;}
  // Nothing left to read.
  const idle=!!all&&![plan.sketch,plan.next,plan.foreground,plan.background].some(l=>l.length);
  const current=!!m&&!!frame&&frame.m===m&&started.current===identity;
  return {m,index,frame,current,pictured,idle,ahead,full,total,error};
}

const drawnRows=new WeakMap<HistoryFrame,(Row|undefined)[]>();
/** The frame at `index`; `old` itself when it would show the same. */
function draw(m:HistoryMovie,table:StripManifest,list:MovieStrips[],index:number,first:number,view:HistoryView,kind:ScaleKind,log:boolean,old:HistoryFrame|null,here:boolean,pictured:boolean):HistoryFrame|null{
  const h=heldOf(table),[strips]=list,pairs=m.pairs.length;
  const scales=once(h.scales,strips.encoding,()=>new MovieScales(pairs));
  for(const url of strips.sketch)if(!scales.has(url)){const s=strips.peek(url);if(s)scales.add(url,s);}
  // A spectrum with nothing here yet: the last one stays.
  if(view.spectrum&&!here)return old;
  const rowsOf=(s:MovieStrips)=>Array.from({length:index-first+1},(_,j)=>s.at(first+j)),rows=rowsOf(strips),read=[...rows,...list.slice(1).flatMap(rowsOf)];
  const key=`${kind}|${view.spectrum}|${log}`;
  const held=limitsOf(h.limits,key,scales,scales.strips>=strips.sketch.length?PERIOD:pictured?WINDOW:PARTS,kind,view.spectrum,log);
  const before=old&&drawnRows.get(old);
  if(old&&before&&old.m===m&&old.index===index&&old.first===first&&old.limits===held.limits&&old.kind===kind&&old.view.mode===view.mode&&old.view.quantity===view.quantity
    &&old.view.spectrum===view.spectrum&&old.view.mean===view.mean&&before.length===read.length&&before.every((r,j)=>r?.strip===read[j]?.strip&&r?.row===read[j]?.row))return old;
  let spectra:Float32Array[]|null=null,limits=held.limits;
  if(view.spectrum){
    if(!view.mean)spectra=m.pairs.map((_,p)=>rowSpectrum(rows[0],p)!);
    else{
      const [re,im]=list.map(s=>{const w=once(h.means,s.encoding,()=>new WindowMean(pairs,m.freq_mhz.length));w.update(first,index,i=>s.at(i));return w;});
      spectra=m.pairs.map((_,p)=>{const a=re.spectrum(p);if(!im)return a;const b=im.spectrum(p);return a.map((x,ch)=>Math.atan2(b[ch],x));});
    }
    // The axis holds the period's extremes as far as they are known and never cuts a drawn line.
    const wide=spectra.map((v,p)=>widened(limits[p]??null,v,kind,log));
    if(wide.some((r,p)=>r!==limits[p]))h.limits.set(key,{limits:limits=wide,from:held.from});
  }
  const frame:HistoryFrame={m,index,first,view,kind,strips,rows,limits,spectra};
  drawnRows.set(frame,read);return frame;
}
