import {movieFloats} from '../../lib/movieFloats';
import type {Antenna, Quantity} from './ArrayPlots';

export type MovieManifest = {
  prepared?:boolean;
  id:string;version:number;native_resolution?:boolean;channel_width_mhz?:number;requested_start?:number;native_available_start?:number;retained_start?:number;selected_inputs:number[];inputs:Antenna[];pairs:[number,number][];
  times:number[];lst:(string|null)[];first_frame:number;data_first_frame?:number;freq_mhz:number[];preview_freq_mhz:number[];
  start:number;end:number;window_s:number;integration_s:number;
  /** Provisional layout (rebuiltLines); `layout_start`: history clipped at the dated layout boundary, `window_note` says so with the first saved data time. */
  provisional?:{date?:string|null;note?:string|null}|null;positions_note?:string;not_correlated?:{packet_idx:number;label?:string|null;note:string}[];
  rewired?:{ts:number;note?:string|null}|null;reindexed?:{ts:number;note?:string|null}|null;frequency_note?:string|null;layout_start?:number;window_note?:string;
  /** Content-addressed chunks in time order: `times[first, first+count)`. */
  chunks:MovieChunkRef[];
  selection:{mode:string;reference_input:number;reference:string;span_days:number;window_hours:number;end:number;fmin:number;fmax:number};
  limits:{spectrum:Record<Quantity|'amp_log'|'power'|'power_log',[number,number]>;dynamic:Record<Quantity|'power'|'power_db',[number,number]>}[];
  palettes:Record<string,number[][]>;availability:{start:number;end:number};
};
export type MovieChunkRef={first:number;count:number;url:string;v:string};
/** `base` is the chunk's first frame in the manifest that reads it; the same
 * chunk can sit at different frames in a 24 h and a 48 h movie. */
export type MovieChunk={base:number;count:number;pairs:number;channels:number;components:number;values:Float32Array;times:number[];v:string};
export type Encoding='complex'|'preview'|'power';
export type AutoRangeMode='antenna'|'shared'|'history';

/** Union of the saved native-power limits; dB conversion happens in the plot. */
export function sharedSpectrumRange(ranges:[number,number][]):[number,number] {
  const valid=ranges.filter(([lo,hi])=>Number.isFinite(lo)&&Number.isFinite(hi)&&hi>lo);
  return valid.length?[Math.min(...valid.map(r=>r[0])),Math.max(...valid.map(r=>r[1]))]:[1,10];
}

/** Bounded automatic recovery, in ms. Transport retries repeat the same
 * request; renewals fetch a new sequence description after 409/410. A link
 * counts as stalled only when no bytes arrive for the stall time. */
export const CHUNK_RETRY_DELAYS=[1000,3000,8000];
export const MANIFEST_RETRY_DELAYS=[1000,2000,4000,8000];
export const RENEWAL_DELAYS=[0,1000,3000,8000];
export const CHUNK_STALL_MS=45000,READY_STALL_MS=30000,MANIFEST_STALL_MS=30000;
/** Browsers open six HTTP/1.1 connections per host. Chunks use five, so a
 * manifest renewal or preparation request never queues behind them. */
export const CHUNK_CONCURRENCY=5;
/** Manifest format this page reads; the server refuses other pages' requests. */
export const MANIFEST_VERSION=2;
/** Earliest time this movie may show: native retention, minus soon-deleted shards. */
export function retainedStart(m:MovieManifest){return m.retained_start??m.availability.start;}

export const MOVIE_BUFFER_BYTES=768*1024**2;
/** Index of the chunk holding frame `i`: binary search over chunk starts. */
export function chunkAt(m:Pick<MovieManifest,'chunks'>,i:number){
  let lo=0,hi=m.chunks.length-1;
  while(lo<hi){const mid=(lo+hi+1)>>>1;if(m.chunks[mid].first<=i)lo=mid;else hi=mid-1;}
  return lo;
}
/** Decoded bytes of one chunk, from its real integration count. */
export function chunkBytes(m:MovieManifest,k:number,encoding:Encoding){
  return m.chunks[k].count*m.pairs.length*(encoding==='power'?m.freq_mhz.length:encoding==='complex'?m.freq_mhz.length*2:m.preview_freq_mhz.length*3)*4;
}
/** First chunk a movie loads. Latest spectra need no earlier moving-window
 * context: avoid downloading that extra day, so a 48-hour all-wired spectrum
 * movie fits the same cache. */
export const movieStart=(m:MovieManifest,windowed:boolean)=>chunkAt(m,windowed?(m.data_first_frame??0):m.first_frame);
/** Decoded bytes of the whole movie from movieStart: what framePlan loads when it fits. */
export function movieBytes(m:MovieManifest,encoding:Encoding,windowed:boolean){
  let total=0;for(let k=movieStart(m,windowed);k<m.chunks.length;k++)total+=chunkBytes(m,k,encoding);
  return total;
}
/** Reserve a rolling window plus a bounded forward runway, as chunk indices.
 * Small movies preload completely; large matrices stream within the same
 * budget at every speed. Budgets use each chunk's real integration count. */
export function framePlan(m:MovieManifest,index:number,encoding:Encoding,windowed:boolean,loop:boolean,speed:number,budget=MOVIE_BUFFER_BYTES){
  const at=chunkAt(m,index),start=chunkAt(m,windowed?windowFirst(m,index):index),last=m.chunks.length-1;
  const bytes=(k:number)=>chunkBytes(m,k,encoding);
  const needed:number[]=[];let used=0;
  for(let k=start;k<=at;k++){needed.push(k);used+=bytes(k);}
  const beginning=movieStart(m,windowed);
  const complete=movieBytes(m,encoding,windowed)<=budget,wanted=[...needed],taken=new Set(needed);
  const add=(k:number)=>{if(taken.has(k)||used+bytes(k)>budget)return false;wanted.push(k);taken.add(k);used+=bytes(k);return true;};
  // Leave space for the active window; don't evict the very chunks being prefetched.
  const ahead=complete?last-at:Math.max(8,Math.ceil(speed*30/32));
  for(let k=at+1;k<=Math.min(last,at+ahead);k++)if(!add(k))break;
  if(loop)for(let k=chunkAt(m,windowed?windowFirst(m,m.first_frame):m.first_frame);k<=last;k++)if(!add(k)&&!taken.has(k))break;
  // A movie that fits is loaded in full, including earlier frames after a seek.
  if(complete)for(let k=beginning;k<=last;k++)if(!taken.has(k)){wanted.push(k);taken.add(k);}
  const runway=chunkAt(m,Math.min(m.times.length-1,index+Math.ceil(speed*5)));
  const launch=complete?wanted:wanted.filter(k=>k<=runway&&k>=start);
  return {needed,wanted,launch,complete,tooLarge:needed.reduce((s,k)=>s+bytes(k),0)>budget};
}

export const VISIBILITY_SPEEDS=[.5,1,2,4,8,16,32] as const;
/** Readable compact panels: four across at most; scroll instead of shrinking. */
export function visibilityCompactColumns(count:number,width:number):number {
  return Math.max(1,Math.min(count,4,Math.floor((width+8)/308)));
}
/** Nominal wall time; buffering and slow rendering can extend it. */
export function visibilityDuration(frames:number,speed:number){
  const seconds=Math.ceil(Math.max(0,frames)/speed),minutes=Math.floor(seconds/60);
  return minutes?`${minutes}m ${String(seconds%60).padStart(2,'0')}s`:`${seconds}s`;
}

export function lowerBound(times:number[],t:number){
  let lo=0,hi=times.length;while(lo<hi){const mid=(lo+hi)>>>1;if(times[mid]<t)lo=mid+1;else hi=mid;}return lo;
}
export function windowFirst(m:MovieManifest,index:number){return lowerBound(m.times,m.times[index]-m.window_s);}
/** Decode chunk `k` of `m`, checking validator, timestamps, pairs, shape and length. */
export function decodeVisibilityChunk(buffer:ArrayBuffer,m:MovieManifest,k:number,encoding:Encoding):MovieChunk{
  if(buffer.byteLength<4)throw new Error('Incomplete visibility chunk');
  const size=new DataView(buffer).getUint32(0,true),offset=4+size;
  if(offset>buffer.byteLength||offset%4)throw new Error('Invalid visibility header');
  const h=JSON.parse(new TextDecoder().decode(new Uint8Array(buffer,4,size)));
  const channels=encoding==='preview'?m.preview_freq_mhz.length:m.freq_mhz.length,components=encoding==='power'?1:encoding==='complex'?2:3;
  const ref=m.chunks[k],count=ref?.count??0,base=ref?.first??0;
  if(!ref||h.version!==2||h.v!==ref.v||h.encoding!==encoding||h.dtype!=='f32le'
    ||JSON.stringify(h.shape)!==JSON.stringify([count,m.pairs.length,channels,components])
    ||JSON.stringify(h.times)!==JSON.stringify(m.times.slice(base,base+count))
    ||JSON.stringify(h.pairs)!==JSON.stringify(m.pairs)
    ||buffer.byteLength-offset!==count*m.pairs.length*channels*components*4)
    throw new Error('Visibility chunk does not match this saved sequence');
  if(new Uint8Array(new Uint32Array([1]).buffer)[0]!==1)throw new Error('Little-endian float support required');
  return {base,count,pairs:m.pairs.length,channels,components,times:h.times,v:h.v,values:movieFloats(buffer,offset,h.byte_shuffle)};
}
export function component(real:number,imag:number,q:Quantity,amp?:number){
  if(!Number.isFinite(real)||!Number.isFinite(imag))return null;
  return q==='amp'?(amp??Math.hypot(real,imag)):q==='real'?real:q==='imag'?imag:real===0&&imag===0?null:Math.atan2(imag,real);
}
export function chunkValue(c:MovieChunk,index:number,pair:number,channel:number,q:Quantity){
  const k=(((index-c.base)*c.pairs+pair)*c.channels+channel)*c.components;
  return component(c.values[k],c.components===1?0:c.values[k+1],q,c.components===3?c.values[k+2]:undefined);
}

/** Three running sums preserve mean |V| separately from the complex mean. */
export class RollingSpectra {
  private first=-1;private last=-1;private sums:Float64Array;private counts:Uint32Array;
  constructor(private pairs:number,private channels:number){this.sums=new Float64Array(pairs*channels*3);this.counts=new Uint32Array(pairs*channels);}
  update(first:number,last:number,get:(i:number)=>MovieChunk|undefined){
    const adjust=(i:number,sign:number)=>{
      const c=get(i);if(!c)throw new Error('Window is not buffered');
      const start=(i-c.base)*this.pairs*this.channels*c.components;
      for(let k=0;k<this.counts.length;k++){
        const re=c.values[start+c.components*k],im=c.components===1?0:c.values[start+c.components*k+1];
        if(!Number.isFinite(re)||!Number.isFinite(im))continue;
        this.counts[k]+=sign;this.sums[3*k]+=sign*re;this.sums[3*k+1]+=sign*im;this.sums[3*k+2]+=sign*Math.hypot(re,im);
        if(!this.counts[k])this.sums.fill(0,3*k,3*k+3);
      }
    };
    if(last===this.last+1&&first>=this.first&&first<=this.last+1&&get(this.first)){
      for(let i=this.first;i<first;i++)adjust(i,-1);adjust(last,1);
    }else if(first!==this.first||last!==this.last){
      this.sums.fill(0);this.counts.fill(0);for(let i=first;i<=last;i++)adjust(i,1);
    }
    this.first=first;this.last=last;
  }
  spectrum(pair:number,q:Quantity){
    return Array.from({length:this.channels},(_,ch)=>{
      const k=pair*this.channels+ch,n=this.counts[k];
      return n?component(this.sums[k*3]/n,this.sums[k*3+1]/n,q,this.sums[k*3+2]/n):null;
    });
  }
}

export function movieOrder(inputs:Antenna[],selected:number[],order:string){
  // Inputs without positions (a provisional layout) keep slot and ADC order.
  return inputs.filter(a=>selected.includes(a.packet_idx)).sort((a,b)=>a.provisional||b.provisional
    ?(a.slot??'').localeCompare(b.slot??'')||(a.adc??Infinity)-(b.adc??Infinity)||a.packet_idx-b.packet_idx
    :order==='snap'
    ?(a.snap??Infinity)-(b.snap??Infinity)||(a.slot??'').localeCompare(b.slot??'')||(a.adc??Infinity)-(b.adc??Infinity)||a.packet_idx-b.packet_idx
    :b.position_enu_m[1]-a.position_enu_m[1]||a.position_enu_m[0]-b.position_enu_m[0]);
}

/** Bounded renewals per query. Each failure object renews at most once, so a
 * renewed description that arrives while the old failure is still shown does
 * not renew again. */
export class RenewalBudget {
  private counts=new Map<string,number>();private handled=new WeakSet<object>();
  constructor(private delays:readonly number[]=RENEWAL_DELAYS){}
  /** False when this failure was already handled. */
  claim(failure:object){if(this.handled.has(failure))return false;this.handled.add(failure);return true;}
  /** ms before the next renewal of `query`, or null once the bound is spent. */
  next(query:string){
    const count=this.counts.get(query)??0;if(count>=this.delays.length)return null;
    this.counts.set(query,count+1);return this.delays[count];
  }
  settle(query:string){this.counts.delete(query);}
}

/** Where the description for `query` comes from: a cached one, or a request
 * with an optional subset hint. A renewal or reload trusts no cached parent,
 * whose chunk table may be stale: it and its views are dropped and no hint is sent. */
export function manifestSource(query:string,cache:Map<string,MovieManifest>,fresh:boolean,buffered:(m:MovieManifest)=>boolean):{cached?:MovieManifest;parent?:MovieManifest}{
  const cached=cache.get(query),parent=containingMovie(query,cache);
  if(fresh){
    const stale=new Set([cached?.id,parent?.id]);
    for(const [q,m] of [...cache])if(q===query||stale.has(m.id))cache.delete(q);
    return {};
  }
  // An old small manifest can survive after its arrays were evicted by the
  // larger movie. Reuse that larger buffer rather than reload the old ID.
  if(cached&&(!parent||cached.id===parent.id||buffered(cached)))return {cached};
  return {parent};
}

/** Same pinned data selection, with a longer period already described locally. */
export function containingMovie(query:string,manifests:Map<string,MovieManifest>):MovieManifest|undefined {
  const wanted=new URLSearchParams(query),span=Number(wanted.get('span_days'));
  const identity=(q:URLSearchParams)=>JSON.stringify([...q.entries()].filter(([k])=>k!=='span_days').sort(([a],[b])=>a.localeCompare(b)));
  const key=identity(wanted);
  return [...manifests].filter(([q,m])=>m.selection.span_days>span&&identity(new URLSearchParams(q))===key)
    .map(([,m])=>m).sort((a,b)=>a.selection.span_days-b.selection.span_days)[0];
}
