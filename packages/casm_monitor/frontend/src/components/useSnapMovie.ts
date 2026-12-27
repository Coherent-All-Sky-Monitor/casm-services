import {useEffect,useMemo,useState} from 'react';
import {foregroundActivity,quietFetch} from '../lib/foregroundActivity';
import {HiddenTab} from '../lib/hiddenTab';
import {PlaybackCache,PlaybackLoader,readWithStall,responseError,transportRetryable} from '../lib/playbackBuffer';
import {decodeSteps,type StepBoard,type StepReads} from '../lib/snapSteps';
import {CHUNK_RETRY_DELAYS,CHUNK_STALL_MS} from './vis/visibilityPlaybackModel';
import {STRIP_AWAY_MS} from './vis/stripSettings';
import {moviePlan,readHere,readsAhead,snapMovie,type SnapMovie} from './snapMovie';
import type {SnapSnapshot} from './SnapHistory';

/** One saved read, ready to draw, with its own times. */
export type SnapFrame={movie:SnapMovie;index:number;snapshot:SnapSnapshot;boards:StepBoard[];spectrum:(key:string)=>Float32Array|null};

const CACHE_BYTES=384*1024**2,DOWNLOADS=4;
// One cache and loader per tab: a closed window goes on loading, one download at
// a time and between the requests of the page that is open, and opens again at once.
const cache=new PlaybackCache<StepReads>(CACHE_BYTES),listeners=new Set<()=>void>();
let viewers=0;
const away=new HiddenTab(STRIP_AWAY_MS);
const downloads=()=>away.rests?0:viewers?DOWNLOADS:foregroundActivity.busy()?0:1;
type Loaded={value:StepReads;bytes:number};
const running=new Map<string,Promise<Loaded>>();
async function load(url:string,signal?:AbortSignal):Promise<Loaded>{
  const early=running.get(url);if(early)return early;
  const r=await readWithStall(url,signal,CHUNK_STALL_MS,viewers?undefined:quietFetch);
  if(!r.ok)throw responseError(r.status,r.bytes,'Saved reads unavailable');
  const value=decodeSteps(r.bytes,new URL(url,location.origin).searchParams.get('inputs')!.split(','));
  return {value,bytes:value.bytes};
}
const loader=new PlaybackLoader(cache,load,()=>listeners.forEach(f=>f()),downloads,{delays:CHUNK_RETRY_DELAYS,retryable:transportRetryable});
const seen=()=>{away.set(document.hidden||!viewers);loader.pump();};
if(typeof document!=='undefined'){
  document.addEventListener('visibilitychange',seen);window.addEventListener('online',()=>loader.retry());
  foregroundActivity.subscribe(()=>{if(!viewers)loader.pump();});
}
const here=(url:string)=>!!cache.get(url);

/** Download one read quietly before its window opens; a window that opens meanwhile waits for it. */
export async function readAhead(url:string){
  if(here(url)||running.has(url))return;
  const reading=load(url);running.set(url,reading);
  try{const {value,bytes}=await reading;cache.put(url,value,bytes,new Set([url]));}finally{running.delete(url);}
}

function frameAt(movie:SnapMovie,index:number):SnapFrame|null{
  const block=movie.blocks[movie.blockOf[index]];if(!block)return null;
  const whole=cache.get(block.url),reads=whole??cache.get(movie.single(index));if(!reads)return null;
  const at=whole?index-block.first:0,held=new Map<string,Float32Array|null>();
  return {movie,index,snapshot:movie.snapshots[index],boards:reads.frames[at].boards,spectrum:key=>{
    if(!held.has(key))held.set(key,reads.spectrum(at,movie.inputs.indexOf(key)));
    return held.get(key)!;
  }};
}

/** The saved reads of a period. `frame` is the read at `index`, or the last one
 * drawn (in `last`, with its own times) until that is here. */
export function useSnapMovie(snapshots:SnapSnapshot[],inputs:string[],freq:number[],index:number,last:{current:SnapFrame|null}){
  const [,render]=useState(0);
  useEffect(()=>{
    const changed=()=>render(n=>n+1);listeners.add(changed);viewers++;seen();
    return()=>{listeners.delete(changed);viewers--;seen();};
  },[]);
  const movie=useMemo(()=>snapMovie(snapshots,inputs,freq),[snapshots,inputs,freq]),plan=moviePlan(movie,index,here,CACHE_BYTES),signature=plan.join(' ');
  useEffect(()=>{if(plan.length)loader.plan(plan);},[signature]);
  const held=last.current,frame=held?.movie===movie&&held.index===index?held:frameAt(movie,index)??held;
  useEffect(()=>{last.current=frame;});
  const loaded=movie.blocks.reduce((n,b)=>n+(here(b.url)?b.count:0),0),wanted=plan.reduce((n,url)=>n+(here(url)?0:1),0);
  return {movie,frame,current:frame?.movie===movie&&frame.index===index,loaded,complete:!wanted&&movie.blocks.length>0,ahead:readsAhead(movie,index,here),has:(i:number)=>readHere(movie,i,here),
    error:loader.error(),retry:()=>loader.retry()};
}
