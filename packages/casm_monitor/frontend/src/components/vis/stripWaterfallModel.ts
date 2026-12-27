import {coverage,manifestRaster,positionKey,segmentsOf,sketchOf,type Raster,type ScaleKind,type Segment,type Source,type StripCache,type StripEncoding,type StripManifest} from '../../lib/visibilityStrips';
import {SKETCH_MIN_PARTS,STRIP_FIRST_MARGIN} from './stripSettings';

/** What the page asks to draw. `identity` covers everything but the window end,
 * so a refresh keeps it and a control or selection change does not. */
export type StripTarget={identity:string;encoding:StripEncoding;kind:ScaleKind;inputs:number[]};
/** A target resolved against one manifest and the strips held now. `sources`:
 * the full strips. `drawn`: the same, with the sketch where a full strip is not
 * there yet. `sketch`: the sketch strips of an incomplete view; `pictured`: every
 * integration of every antenna has something to draw. */
export type Revision=StripTarget&{mk:string;m:StripManifest;raster:Raster;sources:Map<number,Source[]>;missing:number[][];complete:boolean;covered:number;
  drawn:Map<number,Source[]>;sketch?:{table:StripManifest;sources:Map<number,Source[]>;missing:number[][]};pictured:boolean};
/** Colour limits and the count of cells with a value over the whole window
 * (`valid`, null until every strip is held and counted). */
export type LimitState={limits:[number,number]|null;final:boolean;valid:number|null;job?:{key:string;kind:ScaleKind;segments:Segment[]}};
export type WindowStats={limits:[number,number];valid:number};

// One raster per table; All pairs reads one table per column (at most 48) and
// a refresh doubles that. A raster is at most about 70 kB (8192 columns).
const RASTER_LIMIT=128;
const rasters=new Map<string,Raster>();
function rasterOf(m:StripManifest){
  let r=rasters.get(m.id);
  if(!r){r=manifestRaster(m);rasters.set(m.id,r);while(rasters.size>RASTER_LIMIT)rasters.delete(rasters.keys().next().value!);}
  return r;
}

export function revision(target:StripTarget,m:StripManifest,cache:StripCache):Revision{
  const {sources,missing}=coverage(m,target.encoding,target.inputs,cache);
  const covered=missing.filter(x=>!x.length).length,complete=covered===m.chunks.length;
  const out:Revision={...target,mk:`${m.id}|${target.encoding}|${target.kind}|${target.inputs.join(',')}`,m,raster:rasterOf(m),
    sources,missing,complete,covered,drawn:sources,pictured:complete};
  const s=complete?undefined:sketchOf(m);
  if(!s)return out;
  const held=coverage(s.table,target.encoding,target.inputs,cache),drawn=new Map<number,Source[]>();
  for(const [a,full] of sources){
    const own=held.sources.get(a)!;
    drawn.set(a,full.map((x,k)=>{const y=own[s.chunkOf[k]];return x??(y&&{...y,rows:s.rows[k]});}));
  }
  return {...out,drawn,sketch:{table:s.table,...held},pictured:[...drawn.values()].every(list=>list.every(Boolean))};
}

/** The sketch strips to download, newest first: those that show something of a
 * full strip which is neither here nor in the browser's store (`stored`). None
 * when under SKETCH_MIN_PARTS of these are missing: they arrive as soon. */
export function sketchPlan(rev:Revision,stored:(url:string)=>boolean){
  const urls:string[]=[],contexts=new Map<string,{m:StripManifest;k:number;encoding:StripEncoding}>(),s=rev.sketch&&sketchOf(rev.m);
  if(!s)return {urls,contexts};
  const absent=rev.missing.flatMap((x,k)=>x.length&&!stored(`${rev.m.chunks[k].url}&encoding=${rev.encoding}`)?[k]:[]);
  if(absent.length<SKETCH_MIN_PARTS)return {urls,contexts};
  for(const p of [...new Set(absent.map(k=>s.chunkOf[k]))].sort((a,b)=>b-a)){
    if(!rev.sketch!.missing[p].length)continue;
    const url=`${s.table.chunks[p].url}&encoding=${rev.encoding}`;
    urls.push(url);contexts.set(url,{m:s.table,k:p,encoding:rev.encoding});
  }
  return {urls,contexts};
}

/** Antennas missing where others are already held: fetched as their own subset
 * strips. With a split, the second group is always among them, so its table can
 * be read before the first group's strips arrive. */
export function partialAntennas(rev:Revision,split?:Split){
  const out=new Set<number>();
  for(const miss of rev.missing)if(miss.length&&miss.length<rev.inputs.length)miss.forEach(a=>out.add(a));
  if(split){const first=new Set(split.first);rev.inputs.forEach(a=>{if(!first.has(a))out.add(a);});}
  return [...out].sort((a,b)=>a-b);
}

/** Two antenna groups for a view's first load: `first`, the panels on screen
 * when the view was first planned, and the rest. `table` is the first group's strip table. */
export type Split={first:number[];table?:StripManifest};

/** The first group for `inputs` from the panels on screen: null (no split) when
 * none or all of them are on screen. */
export function firstGroup(inputs:number[],onScreen:number[]){
  const shown=new Set(onScreen),first=inputs.filter(a=>shown.has(a));
  return first.length&&first.length<inputs.length?first:null;
}

/** Whether a table's first load is split: enough parts miss every antenna that
 * loading the panels on screen first saves time (a refresh misses one part). */
export const splitWorthwhile=(rev:Revision,minParts:number)=>rev.missing.filter(x=>x.length&&x.length===rev.inputs.length).length>=minParts;

/** Whether the link is slow enough for the split to pay (it doubles the strip
 * requests and the strips the main thread handles): the page link's measured
 * rate (bytes per second, null while unknown: slow) under `max`. The rate of one
 * connection, not the sum over extra tunnels: the split's extra requests spread
 * over the tunnels too, so it still pays when each connection is slow. */
export const slowLink=(rate:number|null,max:number)=>rate===null||rate<max;

/** A recorded first group still valid for `inputs`: some of them, not all. */
export const validFirst=(first:number[],inputs:number[])=>first.length>0&&first.length<inputs.length&&first.every(a=>inputs.includes(a));

/** A table's first plan: split or not, and with which first group (undefined:
 * chosen from the panels on screen once the view is drawn). A refresh of the
 * view on screen never splits (its picture is held until complete, so the split
 * only adds requests). Otherwise the view's recorded family decides, so the
 * browser's HTTP cache holds the URLs; without a record, enough missing parts
 * on a slow link split. `unsplit`: the table's group table failed this session. */
export function splitChoice({screenFirst,refresh,unsplit,record,inputs,worthwhile,slow}:{screenFirst:boolean;refresh:boolean;unsplit:boolean;
  record:{first:number[]|null}|undefined;inputs:number[];worthwhile:boolean;slow:boolean}):{split:boolean;first?:number[]}{
  if(!screenFirst||refresh||unsplit)return {split:false};
  if(record&&(record.first===null||validFirst(record.first,inputs)))return record.first?{split:true,first:record.first}:{split:false};
  return {split:worthwhile&&slow};
}

/** The page's waterfall error: the first failed table (the view's, its first
 * group's, the rest's), else the strips' failure once renewals are used up. */
export const stripError=(tableErrors:(string|undefined)[],failure:string)=>tableErrors.find(Boolean)||failure;

/** One render's view of a table's load. `refresh`: the view on screen has this
 * identity. `groupUrl` gives a group's table URL; `table`/`failed` that
 * table's state. `record` (the view's recorded family) and `slow` are asked
 * only at the table's first plan. */
export type SplitInputs={rev:Revision;refresh:boolean;screenFirst:boolean;record:()=>{first:number[]|null}|undefined;slow:()=>boolean;minParts:number;
  groupUrl:(group:number[])=>string;table:(url:string)=>StripManifest|undefined;failed:(url:string)=>boolean};
/** `choosing`: the first group is measured from the screen before any strip is
 * planned. `family`: what to record now (null: nothing yet, or a refresh). */
export type SplitState={choosing:boolean;split?:Split;firstUrl:string|null;family:{first:number[]|null}|null};

/** Split decisions of one tab, per table (`Revision.mk`) and view identity,
 * each map FIFO-bounded (`limit` tables, `groups` identities). A table decides
 * once, at its first plan (splitChoice). A table whose first-group table fails
 * loads all-antenna strips for the rest of the session, so its load never
 * waits again for that table. */
export class SplitSession {
  private decisions=new Map<string,{split:boolean;record:boolean}>();private unsplit=new Map<string,true>();
  private recorded=new Map<string,true>();readonly firstGroups=new Map<string,number[]|null>();
  constructor(private limit=64,private groups=32){}
  private remember<V>(map:Map<string,V>,key:string,value:V,limit:number){map.set(key,value);while(map.size>limit)map.delete(map.keys().next().value!);}
  state(x:SplitInputs):SplitState{
    const {rev}=x;
    let d=this.decisions.get(rev.mk);
    if(!d){
      const plain=!x.screenFirst||x.refresh||this.unsplit.has(rev.mk);
      const choice=splitChoice({screenFirst:x.screenFirst,refresh:x.refresh,unsplit:this.unsplit.has(rev.mk),record:plain?undefined:x.record(),inputs:rev.inputs,
        worthwhile:splitWorthwhile(rev,x.minParts),slow:!plain&&x.slow()});
      d={split:choice.split,record:!x.refresh};this.remember(this.decisions,rev.mk,d,this.limit);
      if(choice.first)this.remember(this.firstGroups,rev.identity,choice.first,this.groups);
    }
    const first=this.firstGroups.get(rev.identity);
    let firstUrl=d.split&&first?x.groupUrl(first):null;
    if(firstUrl&&x.failed(firstUrl)){
      this.remember(this.unsplit,rev.mk,true,this.limit);d={...d,split:false};this.decisions.set(rev.mk,d);firstUrl=null;
    }
    const choosing=d.split&&first===undefined;
    const split=firstUrl?{first:first!,table:x.table(firstUrl)}:undefined;
    const family=d.record&&!this.recorded.has(rev.mk)&&!choosing?(!split?{first:null}:split.table?{first:split.first}:null):null;
    return {choosing,split,firstUrl,family};
  }
  /** The first group of `identity`, from the panels on screen; once. */
  choose(identity:string,first:number[]|null){if(!this.firstGroups.has(identity))this.remember(this.firstGroups,identity,first,this.groups);}
  /** `mk`'s family was recorded. */
  recordedFor(mk:string){this.remember(this.recorded,mk,true,this.limit);}
}

/** Strip downloads for the missing cells. Chunks missing every antenna use the
 * revision's own strip, or with a split the first group's strip (the rest of
 * the chunk then follows as a subset strip). Partly held chunks wait for the
 * subset manifest. Order: every strip that brings a missing first-group antenna,
 * newest first, then the others, newest first; without a split, all newest
 * first. Returns each URL's manifest and chunk for decoding. */
export function plan(rev:Revision,subset?:StripManifest,split?:Split){
  const urls:string[]=[],later:string[]=[],contexts=new Map<string,{m:StripManifest;k:number;encoding:StripEncoding}>();
  const index=(m?:StripManifest)=>{const out=new Map<string,number>();m?.chunks.forEach((c,k)=>out.set(positionKey(`${c.url}&encoding=${rev.encoding}`),k));return out;};
  const bySubset=index(subset),byFirst=index(split?.table),first=new Set(split?.first??rev.inputs);
  const add=(list:string[],m:StripManifest,j:number)=>{const url=`${m.chunks[j].url}&encoding=${rev.encoding}`;list.push(url);contexts.set(url,{m,k:j,encoding:rev.encoding});};
  for(let k=rev.m.chunks.length-1;k>=0;k--){
    const miss=rev.missing[k];if(!miss.length)continue;
    const own=positionKey(`${rev.m.chunks[k].url}&encoding=${rev.encoding}`);
    if(miss.length===rev.inputs.length){
      if(!split){add(urls,rev.m,k);continue;}
      const j=byFirst.get(own);if(split.table&&j!==undefined)add(urls,split.table,j);
      continue;
    }
    const j=bySubset.get(own);
    if(subset&&j!==undefined)add(miss.some(a=>first.has(a))?urls:later,subset,j);
  }
  return {urls:[...urls,...later],contexts};
}

/** Packet IDs of the page panels in or near the viewport (`margin`: a fraction
 * of the viewport height added above and below), in page order. */
export function panelsOnScreen(root:ParentNode|null,margin=STRIP_FIRST_MARGIN,
  view=typeof window==='undefined'?{width:0,height:0}:{width:window.innerWidth,height:window.innerHeight}){
  if(!root)return [];
  const pad=margin*view.height,out:number[]=[];
  root.querySelectorAll<HTMLElement>('.antenna-plot[data-packet]').forEach(a=>{
    const r=a.getBoundingClientRect();
    if(r.width>0&&r.bottom>-pad&&r.top<view.height+pad&&r.right>0&&r.left<view.width)out.push(Number(a.dataset.packet));
  });
  return out;
}

/** 64-bit hash of a string (two 32-bit lanes) as 16 hex digits. */
export function hashKey(text:string){
  let h1=0xdeadbeef,h2=0x41c6ce57;
  for(let i=0;i<text.length;i++){const c=text.charCodeAt(i);h1=Math.imul(h1^c,2654435761);h2=Math.imul(h2^c,1597334677);}
  h1=Math.imul(h1^(h1>>>16),2246822507)^Math.imul(h2^(h2>>>13),3266489909);
  h2=Math.imul(h2^(h2>>>16),2246822507)^Math.imul(h1^(h1>>>13),3266489909);
  return (h2>>>0).toString(16).padStart(8,'0')+(h1>>>0).toString(16).padStart(8,'0');
}
/** Hash of each strip's URL, once per strip object: limit keys are asked for
 * every panel on every render (120 cells in All pairs). */
const urlHashes=new WeakMap<object,string>();
function urlHash(strip:{url:string}){
  let h=urlHashes.get(strip);if(h===undefined){h=hashKey(strip.url);urlHashes.set(strip,h);}
  return h;
}
/** Memo key of one window's limits: the kind and a hash of its segments (strip
 * URL hashes, pair and first row). */
export const limitKey=(kind:ScaleKind,segments:Segment[])=>kind+'|'+hashKey(segments.map(s=>`${urlHash(s.strip)}#${s.pair}@${s.start}`).join('|'));

/** Chunks holding the newest `span` seconds of the window. */
export function newestChunks(m:StripManifest,span:number){
  const from=m.end-span,out:number[]=[];
  m.chunks.forEach((c,k)=>{if(m.times[c.first+c.count-1]>=from&&c.first+c.count>m.first)out.push(k);});
  return out;
}

/** Final limits once every chunk is held; until then provisional limits from the
 * sketch of the whole window, or without one from the newest `span`, fixed for
 * this manifest so colours do not shift while older strips arrive. Unknown limits come back with the job that computes them.
 * Phase limits are fixed; its job only counts cells with a value. */
export function panelLimits(rev:Revision,antenna:number,memo:Map<string,WindowStats>,span:number):LimitState{
  const src=rev.sources.get(antenna)!,kind=rev.kind,phase=kind==='phase';
  let job:LimitState['job'];
  if(src.every(Boolean)){
    const segments=segmentsOf(rev.m,src),key=limitKey(kind,segments),known=memo.get(key);
    if(known)return {limits:known.limits,final:true,valid:known.valid};
    job={key,kind,segments};
  }
  if(phase)return {limits:[-Math.PI,Math.PI],final:true,valid:null,job};
  const sketch=rev.sketch?.sources.get(antenna);
  if(sketch?.every(Boolean)){
    const segments=segmentsOf(rev.sketch!.table,sketch),key=limitKey(kind,segments),known=memo.get(key);
    if(known)return {limits:known.limits,final:false,valid:null,job};
    job??={key,kind,segments};
    return {limits:null,final:false,valid:null,job};
  }
  const newest=newestChunks(rev.m,span);
  if(newest.every(k=>src[k])){
    const segments=segmentsOf(rev.m,src.map((s,k)=>newest.includes(k)?s:undefined)),key=limitKey(kind,segments),known=memo.get(key);
    if(known)return {limits:known.limits,final:false,valid:null,job};
    job??={key,kind,segments};
  }
  return {limits:null,final:false,valid:null,job};
}

/** Footer "No samples". Strip waterfalls count cells with a value over the
 * displayed window from the strips (null while unknown: not shown); other views
 * use the snapshot's valid fraction. */
export const noSamples=(fromStrips:boolean,valid:number|null|undefined,validFraction:number|null|undefined)=>
  fromStrips?valid===0:validFraction===0;

/** Whether to show `target` now. Same manifest: always (progress). Ready
 * (held and limits known): always. A refresh of the same view, or a held view
 * still computing limits, keeps the current picture; anything else that must
 * download fills in progressively. A refresh also replaces a picture that is
 * still filling in once it is `drawable`: all of it drawn, with limits. */
export function shouldCommit(shown:Pick<Revision,'mk'|'identity'|'complete'>|null,target:Pick<Revision,'mk'|'identity'|'complete'>|null,ready:boolean,
  held=false,drawable=false){
  if(!target)return false;
  if(!shown||shown.mk===target.mk||ready)return true;
  if(drawable&&!shown.complete&&shown.identity===target.identity)return true;
  // A refresh, or a `held` change (the night statistic), keeps the drawn view until the new one is final.
  if(shown.identity===target.identity||held||target.complete)return false;
  return true;
}

/** Expanded-panel pin. The pin follows the live view while the pinned view is
 * still loading or has provisional limits, then holds it, so an inspection does
 * not follow the rolling refresh. A new key (panel, power scale) pins the live
 * view again. */
export function repin<V>(pin:{key:string;view:V|null}|null,key:string,live:V|null,settled:(view:V|null)=>boolean){
  return pin&&pin.key===key&&settled(pin.view)?pin:{key,view:live};
}
