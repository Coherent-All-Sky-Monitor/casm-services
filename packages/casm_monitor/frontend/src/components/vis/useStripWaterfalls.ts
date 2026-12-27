import {useEffect,useMemo,useRef,useState} from 'react';
import {CHUNK_RETRY_DELAYS,CHUNK_STALL_MS,MANIFEST_RETRY_DELAYS,MANIFEST_STALL_MS,RENEWAL_DELAYS} from './visibilityPlaybackModel';
import {HiddenTab} from '../../lib/hiddenTab';
import {carried} from './carriedHistory';
import {PlaybackRequestError,readWithStall,responseError,withRetries} from '../../lib/playbackBuffer';
import {foregroundActivity,quietFetch} from '../../lib/foregroundActivity';
import {readCache} from '../../lib/readCache';
import {loopbackPage,StripTunnels} from '../../lib/stripTunnels';
import {colourWords,decodeStrip,fullTable,paletteName,scaleKind,StripCache,StripLoader,stripEncoding,StripTables,STRIP_RETRY_MS,TABLE_VERSION,windowLimits,windowValid,type StripGroups,
  type ScaleKind,type Segment,type Source,type Strip,type StripEncoding,type StripManifest} from '../../lib/visibilityStrips';
import {canGunzip,groupUrl,gunzip,StripFrames} from '../../lib/stripGroups';
import {StripStore} from '../../lib/stripStore';
import {LinkFlow} from '../../lib/linkFlow';
import {linkRate} from '../../lib/linkRate';
import {StripFamilies,type FamilyRecord,type FamilyView} from '../../lib/stripFamilies';
import {userInput} from '../../lib/userInput';
import {firstGroup,panelLimits,partialAntennas,plan,revision,shouldCommit,sketchPlan,slowLink,SplitSession,stripError,
  type Revision,type SplitState,type StripTarget,type WindowStats} from './stripWaterfallModel';
import {columnOrder,matrixColumns,matrixCommit,matrixFitOf,matrixLimitMessage,matrixPlan,type MatrixCandidate} from './stripMatrixModel';
import {MATRIX_CACHE_BYTES,MATRIX_CAP_RATE,MATRIX_CONCURRENCY,MATRIX_FILL,MATRIX_STRIP_BYTES,PROVISIONAL_S,STRIP_AWAY_MS,STRIP_CACHE_BYTES,STRIP_CONCURRENCY,STRIP_EARLY_INPUT_MS,STRIP_EARLY_PREFETCH,STRIP_EARLY_REFRESH_MS,STRIP_EARLY_VIEWS,STRIP_EXTRA_CONCURRENCY,
  STRIP_EXTRA_PORTS,STRIP_EXTRA_TUNNELS,STRIP_GROUP_CELLS,STRIP_GROUP_MAX,STRIP_STORE,STRIP_STORE_ANTENNAS,STRIP_LOOPBACK_NAMES,STRIP_NAME_CONCURRENCY,STRIP_FAMILY_KEY,STRIP_FAMILY_LIMIT,STRIP_FAMILY_MAX_AGE_MS,STRIP_FLOW,STRIP_LINGER_MS,STRIP_PREFETCH,STRIP_PREFETCH_BYTES_PER_MINUTE,STRIP_QUIET_CONCURRENCY,
  STRIP_PREFETCH_IDLE_MS,STRIP_PROBE_EVENT_MS,STRIP_PROBE_INTERVAL_MS,STRIP_PROBE_MAX_INTERVAL_MS,STRIP_PROBE_SILENT_MS,STRIP_PROBE_TIMEOUT_MS,STRIP_SCREEN_FIRST,STRIP_SPLIT_MAX_RATE,
  STRIP_SPLIT_MIN_PARTS,STRIP_TOTAL_CONCURRENCY} from './stripSettings';
import {EarlyStripPrefetch,type EarlyItem,type EarlyView} from './earlyStripPrefetch';
import {arraySnapshotUrl,stripWaterfalls} from './visSelection';
import {nightIdentity,nightQuery,sameNight,UNAVAILABLE as NIGHT_UNAVAILABLE,type NightEstimator,type NightTemplate,type NightWindow} from './nightTemplate';
import {delayIdentity,delayQuery,mergedFit,sameDelay,type DelayFit,type DelayModel} from './delayModel';
import type {Quantity} from './ArrayPlots';
import type {PowerScale} from '../powerScale';

/** Minimum of the page view these waterfalls need. `night`: cross strips with
 * the night template subtracted (nightTemplate.ts), with its statistic
 * (default mean) and requested window (default the automatic one).
 * `delayModel`: cross strips with that delay model removed (delayModel.ts). */
export type StripCandidate={data:{mode:string;reference:string;reference_input:number;t1:number};quantity:string;view:string;powerScale:string;hours:string;band:number[];
  night?:boolean;nightEstimator?:NightEstimator;nightWindow?:NightWindow;delayModel?:DelayModel};
/** `drawn`: the full strips (`sources`), with the sketch where one is not there yet. */
export type StripPanel={key:string;rev:Revision;antenna:number;sources:Source[];drawn:Source[];limits:[number,number]|null;final:boolean;
  valid:number|null;colours:Uint32Array;bins:number;scale:string;log:boolean;quantity:string};
export type StripView={rev:Revision;panels:Map<number,StripPanel>};

// One cache, loader and manifest table per tab: they outlive page visits.
const listeners=new Set<()=>void>();
let notifyTimer:ReturnType<typeof setTimeout>|undefined,notifyAt=Infinity,notifiedAt=-Infinity,asked=false;
/** Coalesced re-render of every user, 40 ms after a change and at least `gap` ms
 * after the last one. */
function notify(gap=0){
  // Browsers run the timers of a hidden tab only once a second to once a minute:
  // there each finished download asks for the next ones itself.
  if(hidden()){
    if(!asked){asked=true;queueMicrotask(()=>{asked=false;listeners.forEach(f=>f());});}
    return;
  }
  const now=performance.now(),at=Math.max(now+40,notifiedAt+gap);
  if(at>=notifyAt)return;
  clearTimeout(notifyTimer);notifyAt=at;
  notifyTimer=setTimeout(()=>{notifyAt=Infinity;notifiedAt=performance.now();listeners.forEach(f=>f());},at-now);
}
/** Strips the browser kept arrive tens per second, and redrawing a board costs
 * more than decoding a strip: redraw at most this often for them (ms). */
const STRIP_REDRAW_MS=250;
const cache=new StripCache(STRIP_CACHE_BYTES);
type Context={m:StripManifest;k:number;encoding:StripEncoding};
type LimitJobs=Map<string,{kind:ScaleKind;segments:Segment[]}>;
let contexts=new Map<string,Context>(),keep=new Set<string>();
const hidden=()=>typeof document!=='undefined'&&document.hidden;
const away=new HiddenTab(STRIP_AWAY_MS);away.set(hidden());
const cellBytes=(m:StripManifest,e:StripEncoding)=>(e==='phase'?1:2)*(m.format>=2?1:2);

/** The other loopback name of the page's port (STRIP_LOOPBACK_NAMES) and extra
 * SSH tunnels to the same server (STRIP_EXTRA_PORTS): only for a page at
 * 127.0.0.1 or localhost, probed while a plot drawn from strips is shown. */
const tunnels=STRIP_EXTRA_TUNNELS&&typeof window!=='undefined'&&loopbackPage(window.location)?new StripTunnels({
  page:{protocol:window.location.protocol,hostname:window.location.hostname,port:window.location.port},ports:STRIP_EXTRA_PORTS,names:STRIP_LOOPBACK_NAMES,fetch:quietFetch,
  timeoutMs:STRIP_PROBE_TIMEOUT_MS,silentMs:STRIP_PROBE_SILENT_MS,intervalMs:STRIP_PROBE_INTERVAL_MS,maxIntervalMs:STRIP_PROBE_MAX_INTERVAL_MS,eventMs:STRIP_PROBE_EVENT_MS}):null;

/** Background strips read quietly: they never count as a page's foreground work.
 * `origin` is '' (the page's own) or a live extra port. */
async function loadStrip(url:string,signal:AbortSignal,background:boolean,origin:string){
  const c=contexts.get(url);if(!c)throw new PlaybackRequestError('Waterfall strip is not in the current table',410);
  const read=async()=>{
    const r=await readWithStall(origin+url,signal,CHUNK_STALL_MS,background?quietFetch:undefined);
    if(!r.ok)throw responseError(r.status,r.bytes,'Waterfall strip unavailable');
    return r;
  };
  // An extra port gets one attempt: a transport failure goes back to the page's origin at once.
  const r=origin?await read():await withRetries(read,CHUNK_RETRY_DELAYS,signal);
  const strip=decodeStrip(r.bytes,c.m,c.k,c.encoding,url);strip.wire=r.wire;return strip;
}
/** Strips this browser downloaded before. */
const store=typeof caches!=='undefined'&&canGunzip()?new StripStore(()=>caches.open(STRIP_STORE),STRIP_STORE_ANTENNAS):null;
async function openStrip(url:string,c:Context,gzip:Uint8Array){
  const strip=decodeStrip(await gunzip(gzip),c.m,c.k,c.encoding,url);strip.wire=gzip.byteLength;return strip;
}
/** Strips of one table: those the store holds from there, the others in one
 * reply. A strip that does not arrive is asked for by itself (loadStrip), which
 * retries it or gives the reason. */
async function loadGroup(urls:string[],signal:AbortSignal,background:boolean,origin:string,arrived:(url:string,strip:Strip)=>void){
  await store!.ready;
  const table=new Map(urls.map(u=>[u,contexts.get(u)])),missing:string[]=[];
  await Promise.all(urls.map(async url=>{
    const c=table.get(url),held=c&&await store!.get(url);
    if(!held){missing.push(url);return;}
    try{arrived(url,{...await openStrip(url,c,held),wire:0});}catch{store!.forget(url);missing.push(url);}
  }));
  if(!missing.length)return;
  const asked=urls.filter(u=>missing.includes(u)&&table.get(u)),work:Promise<void>[]=[];let next=0;
  const frames=new StripFrames(gzip=>{
    const url=asked[next++];if(!url)return;
    work.push(openStrip(url,table.get(url)!,gzip).then(strip=>{void store!.put(url,gzip);arrived(url,strip);}));
  });
  const r=await readWithStall(origin+groupUrl(asked),signal,CHUNK_STALL_MS,background?quietFetch:undefined,undefined,part=>frames.push(part)).finally(()=>Promise.allSettled(work));
  if(!r.ok)throw responseError(r.status,r.bytes,'Waterfall strips unavailable');
}
const groups:StripGroups={
  size:url=>{
    const c=contexts.get(url);if(!store?.usable||!c||!STRIP_GROUP_CELLS)return 0;
    const chunk=c.m.chunks[c.k];
    // Without a sketch the newest full strips set the first colours: they come one by one.
    if(!c.m.sampled&&!c.m.sketch&&c.m.times[chunk.first+chunk.count-1]>=c.m.end-PROVISIONAL_S)return 1;
    return Math.max(1,Math.min(STRIP_GROUP_MAX,Math.floor(STRIP_GROUP_CELLS/(c.m.pairs.length*c.m.freq_mhz.length*c.m.strip_rows))));
  },
  same:(a,b)=>{const x=contexts.get(a),y=contexts.get(b);return !!x&&!!y&&x.m===y.m&&x.encoding===y.encoding;},
  load:loadGroup};
// 409 and 410 need a new table (the renewal below), not a retry of the same URL.
const renewable=(e:unknown)=>e instanceof PlaybackRequestError&&e.renewable;
// A 422 refusal (night template layout or channels) is final: no timed retry. Refresh
// asks again, and so does another request (refusals are forgotten when the view changes).
const refused=(e:unknown)=>e instanceof PlaybackRequestError&&e.refused;
/** A table refused for its request: 422, or a night template refusal (404 'Night template unavailable: ...').
 * Kept until its URL or the view changes, or Refresh; other failures are tried again. */
export const tableRefused=(e:unknown)=>refused(e)||e instanceof PlaybackRequestError&&e.status===404&&e.message.startsWith(`${NIGHT_UNAVAILABLE}:`);
/** Whether the loader retries a failed strip on its timer and on a new table. */
export const stripRetryable=(e:Error)=>!renewable(e)&&!refused(e);
const flow=new LinkFlow(STRIP_FLOW);
// Prefetch yields to foreground requests of whichever page is shown.
const loader=new StripLoader(cache,loadStrip,()=>notify(STRIP_REDRAW_MS),{concurrency:STRIP_CONCURRENCY,quiet:STRIP_QUIET_CONCURRENCY,prefetch:STRIP_PREFETCH||STRIP_EARLY_PREFETCH,paused:()=>away.rests,unseen:hidden,elsewhere:()=>!pages,keep:()=>keep,
  pacing:{idleMs:STRIP_PREFETCH_IDLE_MS,bytesPerMinute:STRIP_PREFETCH_BYTES_PER_MINUTE},retryable:stripRetryable,activity:foregroundActivity,
  estimate:url=>{const c=contexts.get(url);return c?c.m.pairs.length*c.m.freq_mhz.length*c.m.chunks[c.k].count*cellBytes(c.m,c.encoding):0;},
  flow,groups,origins:tunnels?{of:url=>tunnels.originFor(url),live:()=>tunnels.live(),limit:origin=>tunnels.named(origin)?STRIP_NAME_CONCURRENCY:STRIP_EXTRA_CONCURRENCY,total:STRIP_TOTAL_CONCURRENCY,fault:(origin,e)=>tunnels.failed(origin,e),
    ok:origin=>tunnels.ok(origin)}:undefined});
foregroundActivity.subscribe(()=>loader.pump());
// Snapshot timings taken while strips download read low.
linkRate.setBusy(()=>loader.active>0);
// A retired port's running strips start again elsewhere; a new port takes strips at once.
tunnels?.subscribe(retired=>{for(const origin of retired)loader.leave(origin);loader.pump();notify();});

/** Prefetch table reads (the other mode's, the early download's): quiet, on the
 * background connection, their bytes counted against the prefetch cap. */
const prefetchTables=new Set<string>();
async function readTable(url:string,signal:AbortSignal){
  const label='Waterfall table',prefetch=prefetchTables.has(url);
  const read=async()=>{
    const r=await withRetries(async()=>{
      const r=await readWithStall(url,signal,MANIFEST_STALL_MS,prefetch?quietFetch:undefined);
      if(!r.ok)throw responseError(r.status,r.bytes,label);
      return r;
    },MANIFEST_RETRY_DELAYS,signal);
    if(prefetch)loader.spend(r.wire);
    let m:any;
    try{m=JSON.parse(new TextDecoder().decode(r.bytes));}catch{throw new PlaybackRequestError(`${label}: invalid reply`,r.status);}
    if(m&&typeof m.status==='number'&&typeof m.detail==='string'&&m.id===undefined)throw new PlaybackRequestError(m.detail,m.status);
    if(m?.version!==TABLE_VERSION||!Array.isArray(m.chunks))throw new Error('Waterfall table format is not supported by this page; reload it');
    return fullTable(m);
  };
  try{return await (prefetch?loader.track(read()):read());}finally{prefetchTables.delete(url);}
}
/** Strip tables by URL; a renewal drops one so it is read again. A failed read
 * is tried again after 30 s, or at once when the tab is shown or goes online.
 * A refused one (tableRefused) is asked again only for another URL or view, or on Refresh. */
// All pairs wants a table per column and a subset table per column with added
// rows: at most 2 x 48 with the page's own few (the shown matrix keeps its tables).
const tables=new StripTables(readTable,notify,{limit:128,errorMs:30_000,kept:tableRefused});
function retryNow(){tables.clearErrors(true);loader.retryFailures();tunnels?.trigger();notify();}
if(typeof document!=='undefined')document.addEventListener('visibilitychange',()=>{away.set(hidden());if(!hidden())retryNow();else loader.pump();});
if(typeof window!=='undefined'){window.addEventListener('online',retryNow);window.addEventListener('focus',()=>tunnels?.trigger());}

/** Limits and value counts computed one antenna per task, so painting and input stay responsive. */
const limitMemo=new Map<string,WindowStats>();
// Final and provisional limits of every panel of two windows (a refresh): All
// pairs has up to 1,176 cells (48 antennas, a short window).
const LIMIT_MEMO=8192;
let limitJobs:LimitJobs=new Map(),limitTimer:ReturnType<typeof setTimeout>|undefined;
/** Mounted strip users (the page's waterfalls, All pairs, the Overview plot). The
 * early download waits while one of them is on the Visibilities page (`pages`). */
let users=0,pages=0;
/** What each mounted user wants now. They are merged into one loader plan,
 * keep set, decoding contexts, busy flag, limit queue and cache bound
 * (applyWants). `large`: All pairs is drawing from strips (MATRIX_CACHE_BYTES).
 * `foreground`: the full strips, `sketch`: the view's sketch, `next`: the sketch
 * of the quantity a click would show. `priority`: 0 a view on screen, 1 near it,
 * 2 not open yet, (downloadOrder). `bound`: the cache bound this user needs. */
type Want={foreground:string[];sketch:string[];next:string[];background:string[];keep:Set<string>;contexts:Map<string,Context>;busy:boolean;jobs:LimitJobs;large:boolean;
  priority:number;bound:number};
/** Priority of a view that is not open yet but comes before the others of these. */
export const AHEAD_FIRST=1.5;
/** Download turns by priority. Every picture on or near the screen comes
 * before any full strip, then the picture of the next click; what is not open
 * yet waits for all of that (from turn QUIET_TURN on: `quietFrom`). */
const TURNS={sketch:[0,1,5],next:[2,6,6],foreground:[3,4,7]},QUIET_TURN=5;
export function downloadOrder(wants:Iterable<Pick<Want,'foreground'|'sketch'|'next'|'priority'>>){
  const turns:string[][]=Array.from({length:8},()=>[]);
  for(const w of wantOrder(wants))for(const part of ['sketch','next','foreground'] as const)turns[TURNS[part][Math.min(2,Math.ceil(w.priority))]].push(...w[part]);
  return {urls:turns.flat(),quietFrom:turns.slice(0,QUIET_TURN).flat().length};
}
const wants=new Map<object,Want>();
/** The early download's place in `wants`: background strips only. */
const EARLY={};
/** The last page user left: cancel strip and table reads (every origin), stop
 * probing extra ports, drop queued limit work and the keep set, return the
 * cache to STRIP_CACHE_BYTES, let the early download go on. */
function stopWork(){
  tunnels?.stop();loader.setBusy(false);loader.plan([],[]);tables.abort();prefetchTables.clear();
  limitJobs=new Map();if(limitTimer!==undefined){clearTimeout(limitTimer);limitTimer=undefined;}
  wants.delete(EARLY);keep=new Set();cache.resize(STRIP_CACHE_BYTES,keep);loader.setCap(Infinity);
  notify();
}
/** Users in foreground order: by priority, then in mount order. */
export const wantOrder=<W extends {priority:number}>(list:Iterable<W>)=>[...list].sort((a,b)=>a.priority-b.priority);
function applyWants(){
  const background:string[]=[],kept=new Set<string>(),merged=new Map<string,Context>(),jobs:LimitJobs=new Map();
  let busy=false,large=false,bound=STRIP_CACHE_BYTES;
  const order=downloadOrder(wants.values());
  for(const w of wantOrder(wants.values())){
    background.push(...w.background);busy||=w.busy;large||=w.large;bound=Math.max(bound,w.bound);
    w.keep.forEach(u=>kept.add(u));w.contexts.forEach((c,u)=>merged.set(u,c));w.jobs.forEach((j,k)=>jobs.set(k,j));
  }
  keep=kept;contexts=merged;loader.setBusy(busy);loader.setCap(large&&!slowLink(linkRate.rate(),MATRIX_CAP_RATE)?MATRIX_CONCURRENCY:Infinity);loader.plan(order.urls,background,true,order.quietFrom);queueLimits(jobs);
  // Shrinking evicts the least recently used strips outside the merged keep set.
  if(large)bound=Math.max(bound,MATRIX_CACHE_BYTES);
  if(cache.limit!==bound)cache.resize(bound,keep);
}
/** A strip user mounts (`render` re-renders it); the first starts probing extra
 * ports. One that is not `aside` takes the early download's place. */
function join(render:()=>void,aside=false){
  listeners.add(render);if(++users===1)tunnels?.start();
  if(!aside){pages++;wants.delete(EARLY);}
}
/** A strip user unmounts: its wants go, the last one stops all work. Either
 * order of unmounting leaves the same cache bound and keep set. */
function leave(token:object,render:()=>void,aside=false){
  listeners.delete(render);if(!aside)pages--;
  // A History window left behind reads on (CarriedHistory), so its downloads must not be cut.
  if(--users===0&&!carried.list.length){wants.clear();stopWork();return;}
  // The view a click opens may want the same strips (Dynamic spectrum after
  // StripsAhead) a few renders later: dropping them now would cut their downloads.
  const own=wants.get(token);
  if(!own)return;
  wants.set(token,{...own,priority:2,busy:false,background:[],jobs:new Map(),large:false});
  setTimeout(()=>{if(!wants.delete(token))return;if(users>0)applyWants();else stopWork();},STRIP_LINGER_MS);
}
function runLimits(){
  limitTimer=undefined;
  const next=limitJobs.entries().next();if(next.done)return;
  const [key,job]=next.value;limitJobs.delete(key);
  limitMemo.set(key,{limits:windowLimits(job.kind,job.segments),valid:windowValid(job.segments)});
  while(limitMemo.size>LIMIT_MEMO)limitMemo.delete(limitMemo.keys().next().value!);
  notify(limitJobs.size?STRIP_REDRAW_MS:0);
  if(limitJobs.size)limitTimer=setTimeout(runLimits,0);
}
function queueLimits(jobs:LimitJobs){
  limitJobs=jobs;
  if(limitJobs.size&&limitTimer===undefined)limitTimer=setTimeout(runLimits,0);
}

/** Strip reads of a view with its own plan (the History window): the tab's
 * cache, tables and loader, in the same download order as the page's waterfalls.
 * The view re-renders when strips or tables arrive. */
export function useStripReads(aside=false){
  const [,setTick]=useState(0),token=useRef({});
  useEffect(()=>{const f=()=>setTick(n=>n+1);join(f,aside);return()=>leave(token.current,f,aside);},[]);
  return {cache,tables,loader,renewable,stored:(url:string)=>!!store?.has(url),
    want(w:Pick<Want,'foreground'|'sketch'|'next'|'background'|'keep'|'contexts'|'busy'|'priority'|'bound'>){wants.set(token.current,{...w,jobs:new Map(),large:false});applyWants();}};
}

/** The tab's strip cache, merged keep set, loader and its limit (tests). */
export const stripInternals={cache,keep:()=>keep,loader,flow};

const palettes=new Map<string,Uint32Array>();
export function colours(m:StripManifest,name:string){
  let words=palettes.get(name);
  if(!words){words=colourWords(m.palettes[name],m.missing_rgb);palettes.set(name,words);}
  return words;
}

const subtracted=(c:StripCandidate,mode:string)=>!!c.night&&mode==='cross';
const delayed=(c:StripCandidate,mode:string)=>!!c.delayModel&&mode==='cross';
/** Strip table URL of `inputs`. A subtracted view's tables carry the night
 * query for all of the view's antennas (`view`), so groups and subsets share
 * its window, and a delay model view its model (one fit window per view end);
 * without them the URL is as before the options. */
export function manifestUrl(c:StripCandidate,inputs:number[],mode=c.data.mode,view=inputs){
  const q:Record<string,string>={inputs:inputs.join(','),mode,reference_input:String(c.data.reference_input),
    reference:c.data.reference,hours:c.hours,end:String(c.data.t1),fmin:String(c.band[0]),fmax:String(c.band[1])};
  if(subtracted(c,mode))Object.assign(q,nightQuery([...view,c.data.reference_input],c.nightEstimator,c.nightWindow??null));
  if(delayed(c,mode))Object.assign(q,delayQuery(c.delayModel!,[...view,c.data.reference_input]));
  return '/api/science/array/strips?'+new URLSearchParams(q);
}
/** A subtracted view is another identity (per statistic and window), and so is
 * each delay model: its own family record and split. */
export function targetOf(c:StripCandidate,inputs:number[],mode=c.data.mode):StripTarget{
  const encoding=stripEncoding(mode,c.quantity),kind=scaleKind(encoding,c.powerScale);
  return {encoding,kind,inputs,identity:JSON.stringify([mode,c.data.reference,mode==='cross'?c.data.reference_input:null,c.hours,c.band,encoding,kind,inputs,
    ...(subtracted(c,mode)?nightIdentity(c.nightEstimator,c.nightWindow??null):[]),...(delayed(c,mode)?delayIdentity(c.delayModel!):[])])};
}
/** Whether two views differ only in the night statistic: the drawn one is then
 * held until the new one is complete with final limits, as on a refresh. */
export function estimatorSwitch(a:StripCandidate|undefined,b:StripCandidate,inputsA:number[],inputsB:number[],mode=b.data.mode){
  if(!a||!subtracted(a,mode)||!subtracted(b,mode)||(a.nightEstimator??'mean')===(b.nightEstimator??'mean'))return false;
  return targetOf({...a,nightEstimator:'mean'},inputsA,mode).identity===targetOf({...b,nightEstimator:'mean'},inputsB,mode).identity;
}

/** Split decisions per table, and the first antenna group per view identity
 * (fixed when the view first needs a split, or taken from its record, so
 * scrolling never moves antennas between groups). */
const splits=new SplitSession(64,32);
/** The strip family each view last downloaded, shared by the tabs of this browser. */
const families=new StripFamilies({storage:()=>typeof window==='undefined'?null:window.localStorage,key:STRIP_FAMILY_KEY,limit:STRIP_FAMILY_LIMIT});

/** Keep panels whose sources and limits did not change, so their canvases skip work. */
function panelsOf(rev:Revision,quantity:string,previous:Map<number,StripPanel>|undefined,jobs:LimitJobs){
  const name=paletteName(rev.kind),words=colours(rev.m,name),panels=new Map<number,StripPanel>();
  for(const a of rev.inputs){
    const sources=rev.sources.get(a)!,drawn=rev.drawn.get(a)!,state=panelLimits(rev,a,limitMemo,PROVISIONAL_S);
    if(state.job)jobs.set(state.job.key,{kind:state.job.kind,segments:state.job.segments});
    const old=previous?.get(a);
    if(old&&old.rev.raster===rev.raster&&old.rev.kind===rev.kind&&old.quantity===quantity&&old.final===state.final&&old.valid===state.valid
      &&old.limits?.[0]===state.limits?.[0]&&old.limits?.[1]===state.limits?.[1]
      &&old.drawn.length===drawn.length&&old.drawn.every((s,k)=>s?.strip===drawn[k]?.strip&&s?.pair===drawn[k]?.pair)){
      panels.set(a,old);continue;
    }
    panels.set(a,{key:`${rev.mk}|${a}`,rev,antenna:a,sources,drawn,limits:state.limits,final:state.final,valid:state.valid,colours:words,
      bins:rev.m.palettes[name].length,scale:rev.m.scales[name],log:rev.kind==='amp',quantity});
  }
  return panels;
}

/** One board block of the all-boards page (boardBlocks, blockLoad). `parked`:
 * out of range after it loaded: no table or strip read; its drawn view stays
 * while it is the same view (a later window end), else none is shown.
 * `priority`: its strips' place in the shared download order. `cacheBytes`:
 * strip cache bound while it is mounted. `aside` (fixed while mounted): a plot
 * outside the Visibilities page. It does not hold the early download back, is
 * not recorded as an opened view, and prefetches no other view.
 * `sketchOnly`: reads the table and the sketch, no full strip. */
export type StripOptions={parked?:boolean;priority?:number;cacheBytes?:number;aside?:boolean;sketchOnly?:boolean};

/** The quantity whose sketch follows the drawn one's: the likely next click. */
export const NEXT_QUANTITY:Record<string,string>={amp:'phase',phase:'amp',real:'imag',imag:'real'};

/** Live page waterfalls from immutable strips. Returns the view to draw (with the
 * page candidate it belongs to), progress text, errors and a retry action. */
export function useStripWaterfalls<T extends StripCandidate>(candidate:T|null,selected:number[],pageBusy:boolean,onScreen?:()=>number[],paused=false,
  options:StripOptions={}){
  const [,setTick]=useState(0);
  const token=useRef({});
  const parked=!!options.parked,sketchOnly=!!options.sketchOnly;paused||=parked;
  // The last table read for this user: a new one retries strips that failed for other reasons.
  const lastMain=useRef<StripManifest|undefined>(undefined);
  const aside=!!options.aside;
  useEffect(()=>{const f=()=>setTick(n=>n+1);join(f,aside);return()=>leave(token.current,f,aside);},[]);
  const active=!!candidate&&candidate.view==='dynamic'&&selected.length>0;
  const inputs=useMemo(()=>[...selected].sort((a,b)=>a-b),[selected.join(',')]);
  const [renewals,setRenewals]=useState<{url:string;count:number}>({url:'',count:0});
  // Committed view: a page candidate with the manifest it was drawn from.
  const [committed,setCommitted]=useState<{candidate:T;target:StripTarget;m:StripManifest}|null>(null);
  const mainUrl=active?manifestUrl(candidate!,inputs):null;
  const m=mainUrl?tables.get(mainUrl):undefined;
  const target=active?targetOf(candidate!,inputs):null;
  const rev=m&&target?revision(target,m,cache):null;
  // Panels on screen first: the first group's strips, then the rest as subset
  // strips. The view's recorded family decides, else many missing parts on a slow
  // link; a refresh of the view on screen never splits.
  const {choosing,split,firstUrl,family}:SplitState=rev?splits.state({rev,refresh:committed?.target.identity===rev.identity,
    screenFirst:STRIP_SCREEN_FIRST&&!!onScreen,record:()=>families.get(rev.identity,STRIP_FAMILY_MAX_AGE_MS),slow:()=>slowLink(linkRate.rate(),STRIP_SPLIT_MAX_RATE),
    minParts:STRIP_SPLIT_MIN_PARTS,groupUrl:group=>manifestUrl(candidate!,group,undefined,inputs),table:url=>tables.get(url),failed:url=>!!tables.error(url)})
    :{choosing:false,firstUrl:null,family:null};
  const partial=rev?partialAntennas(rev,split):[];
  // With a split, the second table is read after the first: concurrent derives slow both.
  const subsetUrl=partial.length&&!(split&&!split.table)?manifestUrl(candidate!,partial,undefined,inputs):null;
  const subset=subsetUrl?tables.get(subsetUrl):undefined;
  // Paused (the page now asks for another view): the drawn view stays; its strip reads stop.
  const none={urls:[] as string[],contexts:new Map<string,Context>()};
  const foreground=rev&&!choosing&&!paused&&!sketchOnly?plan(rev,subset,split):none;
  const stored=(url:string)=>!!store?.has(url);
  const sketch=rev&&!paused?sketchPlan(rev,stored):none;
  // Its table is this one, unless a delay model applies to one quantity only.
  const nextCandidate=m&&!paused&&!sketchOnly&&candidate!.data.mode==='cross'&&!candidate!.delayModel?{...candidate!,quantity:NEXT_QUANTITY[candidate!.quantity]}:null;
  const nextRev=nextCandidate?revision(targetOf(nextCandidate,inputs),m!,cache):null;
  const next=nextRev?sketchPlan(nextRev,stored):none;
  // Recorded once fixed: all-antenna strips, or the first group once its table is read.
  const familyView:FamilyView|null=active?{mode:candidate!.data.mode,reference:candidate!.data.reference,referenceInput:candidate!.data.reference_input,
    hours:candidate!.hours,band:candidate!.band,quantity:candidate!.quantity,powerScale:candidate!.powerScale,inputs,
    ...(subtracted(candidate!,candidate!.data.mode)?{night:true,nightEstimator:candidate!.nightEstimator??'mean',
      ...(candidate!.nightWindow?{nightWindow:candidate!.nightWindow}:{})}:{}),
    ...(delayed(candidate!,candidate!.data.mode)?{delayModel:candidate!.delayModel}:{})}:null;

  const shownRev=active&&committed?revision(committed.target,committed.m,cache):null;
  const viewRef=useRef<StripView|null>(null);
  const jobs:LimitJobs=new Map();
  const shownPanels=shownRev?panelsOf(shownRev,committed!.candidate.quantity,viewRef.current?.panels,jobs):undefined;
  // A held view swaps only once the target's final limits are known.
  const targetPanels=rev&&rev.mk!==shownRev?.mk?panelsOf(rev,candidate!.quantity,undefined,jobs):shownPanels;
  const ready=!!rev&&rev.complete&&!!targetPanels&&[...targetPanels.values()].every(p=>p.final);
  const drawable=!!rev?.pictured&&!!targetPanels&&[...targetPanels.values()].every(p=>p.limits);
  let view:StripView|null=null;
  if(shownRev&&shownPanels){
    const old=viewRef.current;
    const same=!!old&&old.rev.mk===shownRev.mk&&old.panels.size===shownPanels.size&&[...shownPanels].every(([a,p])=>old.panels.get(a)===p);
    view=same?old:{rev:shownRev,panels:shownPanels};
  }

  // Idle prefetch of the other correlation mode once this view is complete.
  const otherMode=candidate?.data.mode==='cross'?'auto':'cross';
  const prefetchUrl=active&&!paused&&!aside&&STRIP_PREFETCH&&rev?.complete?manifestUrl(candidate!,inputs,otherMode):null;
  const other=prefetchUrl?tables.get(prefetchUrl):undefined;
  const background=other?plan(revision(targetOf(candidate!,inputs,otherMode),other,cache)):none;

  const nextKeep=new Set<string>([...foreground.urls,...sketch.urls,...next.urls]);
  for(const r of [shownRev,rev,nextRev])r?.drawn.forEach(list=>list.forEach(s=>{if(s)nextKeep.add(s.strip.url);}));
  useEffect(()=>{
    viewRef.current=view;
    if(!parked)for(const url of sketchOnly?[mainUrl]:[mainUrl,firstUrl,subsetUrl])if(url)tables.want(url);
    wants.set(token.current,{foreground:foreground.urls,sketch:sketch.urls,next:next.urls,background:background.urls,keep:nextKeep,
      contexts:new Map([...background.contexts,...next.contexts,...sketch.contexts,...foreground.contexts]),
      busy:!parked&&!sketchOnly&&(pageBusy||!!mainUrl&&tables.reading(mainUrl)),jobs,large:false,priority:options.priority??0,bound:options.cacheBytes??STRIP_CACHE_BYTES});
    applyWants();
    // A new table: strips that failed for other reasons are tried again now.
    if(m&&m!==lastMain.current){if(lastMain.current)loader.retryFailures();lastMain.current=m;}
    // The other mode's table is prefetch work: same idle, byte and visibility rules.
    if(prefetchUrl&&!tables.get(prefetchUrl)&&!tables.reading(prefetchUrl)&&!tables.error(prefetchUrl)&&loader.prefetchReady()){
      prefetchTables.add(prefetchUrl);tables.want(prefetchUrl);
    }
    if(!parked&&!aside&&family&&rev&&familyView){families.put(rev.identity,family.first,familyView);splits.recordedFor(rev.mk);}
  });

  // Another view: its refused strips and tables (and those of a view left earlier) are asked for again once.
  useEffect(()=>{loader.forget(refused);tables.forgetKept();},[target?.identity]);
  // Renew the table when the server reports changed or forgotten strips.
  // The full strips come anyway: a sketch matters only when it says the table is old.
  const sketchFailure=loader.failure(sketch.urls),failure=loader.failure(foreground.urls)??(renewable(sketchFailure)?sketchFailure:undefined);
  const renewal=renewable(failure)&&!!mainUrl&&!parked;
  const renewCount=renewals.url===mainUrl?renewals.count:0;
  useEffect(()=>{
    if(!renewal||renewCount>=RENEWAL_DELAYS.length)return;
    const timer=setTimeout(()=>{for(const url of [mainUrl,firstUrl,subsetUrl])if(url)tables.forget(url);loader.retry();
      setRenewals({url:mainUrl!,count:renewCount+1});},RENEWAL_DELAYS[renewCount]);
    return()=>clearTimeout(timer);
  },[renewal,renewCount,mainUrl,firstUrl,subsetUrl]);

  // The first group: panels on screen once the new view is drawn, two frames
  // later (a new figure takes its final height after its first resize), fixed
  // for this view identity.
  const drawn=!!committed&&!!target&&committed.target.identity===target.identity;
  const identity=target?.identity;
  useEffect(()=>{
    if(!choosing||!drawn||!identity)return;
    let frame=requestAnimationFrame(()=>{frame=requestAnimationFrame(()=>{
      if(splits.firstGroups.has(identity))return;
      splits.choose(identity,firstGroup(inputs,onScreen?.()??[]));
      setTick(n=>n+1);
    });});
    return()=>cancelAnimationFrame(frame);
  },[choosing,drawn,identity]);

  useEffect(()=>{
    if(!active){if(committed)setCommitted(null);return;}
    if(!rev||!m||!target)return;
    if(committed?.candidate===candidate&&committed.m===m&&committed.target.identity===target.identity)return;
    const held=estimatorSwitch(committed?.candidate,candidate!,committed?.target.inputs??[],inputs);
    if(shouldCommit(shownRev,rev,ready,held,drawable))setCommitted({candidate:candidate!,target,m});
  });

  // A parked block shows its drawn view only while it is the same view.
  const stale=parked&&!!committed&&committed.target.identity!==target?.identity;
  const shown=useMemo(()=>active&&committed&&view&&!stale?{...committed.candidate,strips:view}:null,[active,committed,view,stale]);
  const error=stripError([mainUrl,firstUrl,subsetUrl].map(url=>url?tables.error(url)?.message:undefined),
    failure&&(!renewal||renewCount>=RENEWAL_DELAYS.length)?failure.message:'');
  // A held view (an estimator switch) reports the new view's progress.
  const loading=shownRev&&!shownRev.complete?shownRev:rev&&!rev.complete&&committed&&estimatorSwitch(committed.candidate,candidate!,committed.target.inputs,inputs)?rev:null;
  const status=loading&&!parked&&!sketchOnly?`${loading.pictured?`Every ${loading.m.sketch!.step}th integration drawn, filling in the others`:'Loading waterfalls'} · ${loading.covered} of ${loading.m.chunks.length} parts`:'';
  // Busy from the first render of a new candidate until it is committed; an error ends it.
  const busy=active&&!parked&&!sketchOnly&&!error&&(!m||foreground.urls.some(u=>loader.isPending(u))||!!rev&&!ready||committed?.candidate!==candidate);
  const retry=()=>{tables.clearErrors();loader.retry();setRenewals({url:'',count:0});notify();};
  // Live extra tunnels, for the page's status line.
  const extra=tunnels?.active?tunnels.live().filter(origin=>!tunnels.named(origin)).length:0;
  return {active,shown,status,error,busy,retry,extra};
}

/** A drawn matrix: cells by `row:column` packet IDs, V(row, column). */
export type StripMatrix<T>={candidate:T;identity:string;order:number[];quantity:string;cells:Map<string,StripPanel>;ready:number;total:number;complete:boolean};
/** Column tables drawn; undefined: a column whose table was not read at the commit. */
type MatrixCommit<T>={candidate:T;identity:string;hold:string;order:number[];quantity:string;targets:StripTarget[];ms:(StripManifest|undefined)[]};
const matrixMk=(revs:(Revision|undefined)[])=>revs.map(r=>r?.mk??'').join('/');

/** All pairs from cross strips: one strip table per column (matrixColumns),
 * strips in matrixPlan order (MATRIX_FILL), visible columns (`visible`) first.
 * Columns draw as their tables arrive (matrixCommit); a failed table leaves its
 * column blank and is reported in `error` and `failed` (column packet IDs). A
 * refresh of the same matrix keeps the drawn one until the new one is complete
 * with final limits. Rows added to a held column load as its subset strips. A
 * matrix over MATRIX_STRIP_BYTES returns `limit` (a message) and reads no
 * table. While active the strip cache may hold MATRIX_CACHE_BYTES. */
export function useStripMatrix<T extends MatrixCandidate>(candidate:T|null,order:number[],visible:Set<number>){
  const [,setTick]=useState(0);
  const token=useRef({});
  useEffect(()=>{const f=()=>setTick(n=>n+1);join(f);return()=>leave(token.current,f);},[]);
  const encoding=stripEncoding('cross',candidate?.quantity??'amp'),kind=scaleKind(encoding);
  const columns=useMemo(()=>matrixColumns(order),[order.join(',')]);
  const pageOf=(c:T,reference:number):StripCandidate=>({data:{mode:'cross',reference:c.data.reference,reference_input:reference,t1:c.data.t1},
    quantity:c.quantity,view:'dynamic',powerScale:'db',hours:c.hours,band:c.band,night:c.night,nightEstimator:c.nightEstimator,nightWindow:c.nightWindow,
    ...(c.delayModel?{delayModel:c.delayModel}:{})});
  // Every column's window is chosen for the whole matrix.
  const urls=candidate?columns.map(col=>manifestUrl(pageOf(candidate,col.reference),col.rows,'cross',order)):[];
  const ms=urls.map(u=>tables.get(u));
  const fit=candidate&&order.length?matrixFitOf(candidate,order.length,ms.find(Boolean)?.format):null;
  const limit=fit&&!fit.fits?matrixLimitMessage(order.length,fit.hours,fit.need,MATRIX_STRIP_BYTES,fit.choices):'';
  const active=!!candidate&&order.length>0&&!!fit?.fits;
  const targets=active?columns.map(col=>targetOf(pageOf(candidate!,col.reference),col.rows)):[];
  const nightPart=(c:T,estimator=c.nightEstimator)=>[...(c.night?nightIdentity(estimator,c.nightWindow??null):[]),...(c.delayModel?delayIdentity(c.delayModel):[])];
  const identity=active?JSON.stringify([candidate!.data.reference,candidate!.hours,candidate!.band,encoding,kind,order,...nightPart(candidate!)]):'';
  // The identity without the statistic: a Mean / Median switch keeps the drawn matrix until the new one is complete.
  const holdIdentity=active?JSON.stringify([candidate!.data.reference,candidate!.hours,candidate!.band,encoding,kind,order,...nightPart(candidate!,'mean')]):'';
  const revs=active?ms.map((m,j)=>m?revision(targets[j],m,cache):undefined):[];
  // Rows missing where the column's other rows are held: one subset table per such column.
  const subsetUrls=revs.map((r,j)=>{const rows=r?partialAntennas(r):[];return rows.length?manifestUrl(pageOf(candidate!,columns[j].reference),rows,'cross',order):null;});
  const subsets=subsetUrls.map(u=>u?tables.get(u):undefined);
  const failures=revs.map((_,j)=>tables.error(urls[j])??(subsetUrls[j]?tables.error(subsetUrls[j]!):undefined));
  const [committed,setCommitted]=useState<MatrixCommit<T>|null>(null);
  const shownRevs=active&&committed?committed.ms.map((m,j)=>m?revision(committed.targets[j],m,cache):undefined):null;

  // Limit jobs of visible columns first.
  const viewRef=useRef<{mk:string;columns:Map<number,StripPanel>[]}|null>(null);
  const jobs:LimitJobs=new Map();
  const panelsFor=(rs:(Revision|undefined)[],quantity:string,previous?:Map<number,StripPanel>[])=>{
    const out:Map<number,StripPanel>[]=rs.map(()=>new Map());
    for(const j of columnOrder(rs.length,visible)){const r=rs[j];if(r)out[j]=panelsOf(r,quantity,previous?.[j],jobs);}
    return out;
  };
  const shownMk=shownRevs?matrixMk(shownRevs):'',targetMk=active?matrixMk(revs):'';
  const shownColumns=shownRevs?panelsFor(shownRevs,committed!.quantity,viewRef.current?.columns.length===shownRevs.length?viewRef.current.columns:undefined):undefined;
  const targetColumns=active?(targetMk===shownMk?shownColumns:panelsFor(revs,candidate!.quantity)):undefined;
  const complete=active&&revs.every(r=>r?.complete);
  const ready=complete&&!!targetColumns&&targetColumns.every(c=>[...c.values()].every(p=>p.final));

  const foreground=active?matrixPlan(revs,columnOrder(order.length,visible),PROVISIONAL_S,MATRIX_FILL,subsets):{urls:[] as string[],contexts:new Map<string,Context>()};
  const nextKeep=new Set<string>(foreground.urls);
  for(const list of [shownRevs,revs])list?.forEach(r=>r?.sources.forEach(sources=>sources.forEach(s=>{if(s)nextKeep.add(s.strip.url);})));
  const wanted=active?[...urls,...subsetUrls.filter((u):u is string=>!!u)]:[];
  useEffect(()=>{
    viewRef.current=shownColumns?{mk:shownMk,columns:shownColumns}:null;
    for(const url of wanted)tables.want(url);
    wants.set(token.current,{foreground:foreground.urls,sketch:[],next:[],background:[],keep:nextKeep,contexts:foreground.contexts,busy:wanted.some(u=>tables.reading(u)),jobs,large:active,
      priority:0,bound:STRIP_CACHE_BYTES});
    applyWants();
  });

  // Another matrix: refused strips and tables are asked for again once.
  useEffect(()=>{loader.forget(refused);tables.forgetKept();},[identity]);
  // Renew the column tables when the server reports changed or forgotten strips.
  const [renewals,setRenewals]=useState<{key:string;count:number}>({key:'',count:0});
  const failure=loader.failure(foreground.urls);
  const renewal=renewable(failure)&&active;
  const renewKey=urls.join('|'),renewCount=renewals.key===renewKey?renewals.count:0;
  useEffect(()=>{
    if(!renewal||renewCount>=RENEWAL_DELAYS.length)return;
    const timer=setTimeout(()=>{for(const url of wanted)tables.forget(url);loader.retry();setRenewals({key:renewKey,count:renewCount+1});},RENEWAL_DELAYS[renewCount]);
    return()=>clearTimeout(timer);
  },[renewal,renewCount,renewKey]);

  useEffect(()=>{
    if(!active){if(committed)setCommitted(null);return;}
    if(committed?.candidate===candidate&&shownMk===targetMk)return;
    const shown=committed&&shownRevs?{identity:committed.identity,mks:shownRevs.map(r=>r?.mk)}:null;
    const held=!!committed&&committed.identity!==identity&&committed.hold===holdIdentity;
    if(matrixCommit(shown,{identity,mks:revs.map(r=>r?.mk),failed:failures.map(Boolean),complete},ready,held))
      setCommitted({candidate:candidate!,identity,hold:holdIdentity,order,quantity:candidate!.quantity,targets,ms:revs.map(r=>r?.m)});
  });

  // The drawn matrix object changes only when a cell's panel does, so unchanged cells skip work.
  const shownRef=useRef<StripMatrix<T>|null>(null);
  let shown:StripMatrix<T>|null=null;
  if(committed&&shownRevs&&shownColumns){
    const cells=new Map<string,StripPanel>();let done=0;
    committed.order.forEach((b,j)=>committed.order.slice(0,j+1).forEach(a=>{
      const p=shownColumns[j].get(a);if(!p)return;cells.set(`${a}:${b}`,p);if(p.final&&p.sources.every(Boolean))done++;
    }));
    const total=committed.order.length*(committed.order.length+1)/2;
    const old=shownRef.current;
    shown=old&&old.candidate===committed.candidate&&old.identity===committed.identity&&old.cells.size===cells.size&&[...cells].every(([k,p])=>old.cells.get(k)===p)?old
      :{candidate:committed.candidate,identity:committed.identity,order:committed.order,quantity:committed.quantity,cells,ready:done,total,
        complete:shownRevs.every(r=>r?.complete)};
  }
  useEffect(()=>{shownRef.current=shown;});
  const failed=columns.filter((_,j)=>failures[j]).map(c=>c.reference);
  // The drawn columns' night window; columns naming different windows (retention passed a night between reads) are an error.
  const drawnTables=committed?.ms.filter((m):m is StripManifest=>!!m)??[];
  const night:NightTemplate|null=drawnTables[0]?.night??null;
  // One fit window for every column, each column's baselines together.
  const delay:DelayFit|null=mergedFit(drawnTables.map(m=>m.delay));
  const mixed=!!night&&drawnTables.some(m=>!sameNight(m.night,night))?'Night template windows differ between columns; refresh'
    :!!delay&&drawnTables.some(m=>!sameDelay(m.delay,delay))?'Delay model fit windows differ between columns; refresh':'';
  const error=failures.find(Boolean)?.message||mixed||(failure&&(!renewal||renewCount>=RENEWAL_DELAYS.length)?failure.message:'');
  const busy=active&&!error&&(revs.some(r=>!r)||foreground.urls.some(u=>loader.isPending(u))||!ready||committed?.candidate!==candidate);
  const retry=()=>{if(mixed)wanted.forEach(u=>tables.forget(u));tables.clearErrors();loader.retry();setRenewals({key:'',count:0});notify();};
  return {shown,busy,error,failed,retry,limit,night,delay};
}

/** The early download's views: the strip views this browser opened lately, as
 * recorded, with their recorded family (one table, or the two groups' tables). */
function earlyItems():EarlyItem[]{
  return families.recent(STRIP_FAMILY_MAX_AGE_MS,STRIP_EARLY_VIEWS).map(r=>({
    snapshot:arraySnapshotUrl({mode:r.view.mode,quantity:r.view.quantity as Quantity,view:'dynamic',reference:r.view.reference,
      referenceInput:r.view.referenceInput,hours:r.view.hours,band:r.view.band,powerScale:r.view.powerScale as PowerScale,statistic:'latest'}),
    views:(data:StripCandidate['data']&{inputs?:{packet_idx:number}[]})=>recordedViews(r,data)}));
}
export function recordedViews(r:FamilyRecord,data:StripCandidate['data']&{inputs?:{packet_idx:number}[]}):EarlyView[]{
  // A set night window can fall out of retention (404) while its record lives: never asked for early.
  if(r.view.nightWindow)return [];
  // A subtracted or delay model variant only when the recorded view had it, with its statistic or model.
  const c:StripCandidate={data,quantity:r.view.quantity,view:'dynamic',powerScale:r.view.powerScale,hours:r.view.hours,band:r.view.band,
    ...(r.view.night===true?{night:true,nightEstimator:r.view.nightEstimator,nightWindow:null}:{}),
    ...(r.view.delayModel?{delayModel:r.view.delayModel}:{})};
  const all=r.view.inputs;
  // The snapshot must give the recorded view: the same identity, every input still wired.
  if(targetOf(c,all).identity!==r.identity||!all.every(a=>data.inputs?.some(i=>i.packet_idx===a)))return [];
  const groups=r.first?[r.first,all.filter(a=>!r.first!.includes(a))]:[all];
  return groups.map(g=>({table:manifestUrl(c,g,undefined,all),target:targetOf(c,g)}));
}
async function readEarlySnapshot(url:string,maxAgeMs=0){
  // Shared with the page through its read cache; a failure is not shown as the page's error.
  return readCache.read(url,async()=>{
    const r=await readWithStall(url,undefined,MANIFEST_STALL_MS,quietFetch);
    loader.spend(r.wire);
    if(!r.ok)throw responseError(r.status,r.bytes,'Array snapshot');
    return JSON.parse(new TextDecoder().decode(r.bytes));
  },maxAgeMs,false);
}

/** Whether a strip download runs. */
export const stripsLoading=()=>loader.active>0;

/** Re-render `f` whenever strip work changes (strips, tables, the end of a pacing wait). */
export function onStripChange(f:()=>void){listeners.add(f);return()=>{listeners.delete(f);};}
/** Snapshot prefetch failures by URL (ms clock); tried again a minute later. */
const snapshotFailures=new Map<string,number>();
const SNAPSHOT_RETRY_MS=60_000;
/** Read the snapshot `url` into the page's read cache as prefetch work, unless
 * a copy younger than `maxAgeMs` is held, a read runs or the tab is hidden.
 * Quiet, its wire bytes against the prefetch cap, holding the one background
 * connection. `paced`: under the strip prefetch rules (STRIP_PREFETCH_IDLE_MS
 * without foreground work, the byte cap); else as soon as no strip download runs. */
export function prefetchSnapshot(url:string,maxAgeMs:number,paced=true){
  const now=Date.now(),held=readCache.peek(url),failed=snapshotFailures.get(url);
  if(held&&now-held.at<maxAgeMs||failed!==undefined&&now-failed<SNAPSHOT_RETRY_MS||readCache.reading(url)||hidden())return;
  if(paced?!loader.prefetchReady():loader.active>0)return;
  return loader.track(readEarlySnapshot(url,maxAgeMs)).then(()=>{snapshotFailures.delete(url);},()=>{
    snapshotFailures.set(url,Date.now());while(snapshotFailures.size>16)snapshotFailures.delete(snapshotFailures.keys().next().value!);});
}

/** For the tab's lifetime: while no Visibilities page is mounted, download the
 * strip views this browser opened lately under the prefetch rules (STRIP_EARLY_PREFETCH). */
export function useEarlyStripPrefetch(){
  useEffect(()=>{
    let needed=new Map<string,Context>();
    // Its strips join the other users' wants as background, so a plot on this page keeps its own.
    const plan=(_foreground:string[],background:string[],abort=true)=>{
      if(!abort){loader.plan([],[],false);return;}
      if(background.length)wants.set(EARLY,{foreground:[],sketch:[],next:[],background,keep:new Set(),contexts:needed,busy:false,jobs:new Map(),large:false,
        priority:Infinity,bound:STRIP_CACHE_BYTES});
      else wants.delete(EARLY);
      applyWants();
    };
    const early=new EarlyStripPrefetch({enabled:STRIP_EARLY_PREFETCH&&stripWaterfalls,paused:()=>pages>0,
      loader:{plan,prefetchReady:()=>loader.prefetchReady(),track:read=>loader.track(read)},cache,tables,items:earlyItems,
      held:url=>readCache.peek(url),readSnapshot:readEarlySnapshot,
      prefetchTable:url=>{prefetchTables.add(url);},setContexts:c=>{needed=c;},lastInput:userInput.last,
      refreshMs:STRIP_EARLY_REFRESH_MS,inputMs:STRIP_EARLY_INPUT_MS,retryMs:STRIP_RETRY_MS[STRIP_RETRY_MS.length-1]});
    const run=()=>early.update();
    listeners.add(run);const quiet=userInput.subscribe(run);run();
    return()=>{listeners.delete(run);quiet();early.stop();};
  },[]);
}
