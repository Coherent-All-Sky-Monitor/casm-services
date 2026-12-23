import {useCallback,useRef} from 'react';
import {CHUNK_CONCURRENCY,CHUNK_RETRY_DELAYS,CHUNK_STALL_MS,chunkAt,decodeVisibilityChunk,Encoding,framePlan,MovieChunk,MovieManifest,MOVIE_BUFFER_BYTES} from './visibilityPlaybackModel';
import {PlaybackCache,PlaybackRequestError,readWithStall,responseError,RetryPolicy,SlotPool,transportRetryable} from '../../lib/playbackBuffer';
import {usePlaybackBuffer} from '../usePlaybackBuffer';

/** Byte-bounded tab-session cache keyed by content-addressed chunk URL, so
 * reopened movies, later end times and longer or shorter periods share it. */
export class MovieBuffer {
  store=new PlaybackCache<MovieChunk>(MOVIE_BUFFER_BYTES);
  private views=new WeakMap<MovieChunk,Map<number,MovieChunk>>();
  key(m:MovieManifest,k:number,e:Encoding){return `${m.chunks[k].url}&${new URLSearchParams({encoding:e,shuffle:'true'})}`;}
  /** Chunk `k` of `m`, re-based to this manifest's frame numbers; values are shared. */
  chunk(m:MovieManifest,k:number,e:Encoding){
    const stored=this.store.get(this.key(m,k,e)),base=m.chunks[k].first;
    if(!stored||stored.base===base)return stored;
    let views=this.views.get(stored);if(!views){views=new Map();this.views.set(stored,views);}
    let view=views.get(base);if(!view){view={...stored,base};views.set(base,view);}
    return view;
  }
  get(m:MovieManifest,i:number,e:Encoding){return this.chunk(m,chunkAt(m,i),e);}
}
export const visibilityFrames=new MovieBuffer();
const CHUNK_RETRY:RetryPolicy={delays:CHUNK_RETRY_DELAYS,retryable:transportRetryable};

/** One History board's share of the page's chunk downloads: `pool` limits them
 * over every board, `priority` orders this board's waiting requests (0 on
 * screen), `admitted` false loads nothing and reads only what is cached. */
export type FrameShare={pool:SlotPool;priority:number;admitted:boolean};

/** `generation` changes when the sequence description was renewed after 409/410. */
export function useVisibilityFrames(m:MovieManifest|null,index:number,encoding:Encoding,windowed:boolean,loop:boolean,cache:MovieBuffer,speed=1,generation=0,share?:FrameShare){
  const current=useRef(m);current.current=m;
  const rank=useRef(0);rank.current=share?.priority??0;
  const pool=share?.pool;
  const {needed,wanted,tooLarge,complete}=m?framePlan(m,index,encoding,windowed,loop,speed):{needed:[],wanted:[],tooLarge:false,complete:true};
  const load=useCallback(async(key:string,signal:AbortSignal)=>{
    const release=pool?await pool.acquire(()=>rank.current,signal):undefined;
    try{
      const r=await readWithStall(key,signal,CHUNK_STALL_MS);
      if(!r.ok)throw responseError(r.status,r.bytes,'Saved chunk unavailable');
      const manifest=current.current!,k=manifest.chunks.findIndex((_,i)=>cache.key(manifest,i,encoding)===key);
      return {value:decodeVisibilityChunk(r.bytes,manifest,k,encoding),bytes:r.bytes.byteLength};
    }finally{release?.();}
  },[m?.id,encoding,cache,pool]);
  const loading=!!m&&!tooLarge&&complete&&(share?.admitted??true);
  const state=usePlaybackBuffer(cache.store,loading?wanted.map(k=>cache.key(m!,k,encoding)):[],load,CHUNK_CONCURRENCY,CHUNK_RETRY,generation);
  // A changed or forgotten sequence is renewed by the caller, not shown as a failure.
  const renewal=state.failure instanceof PlaybackRequestError&&state.failure.renewable?state.failure:undefined;
  const error=tooLarge||!complete?'This selection is too large to buffer completely in this browser. Select fewer antennas or a shorter history interval.':renewal?'':state.error;
  const ready=!!m&&!error&&needed.every(k=>!!cache.chunk(m,k,encoding));
  const fullyReady=ready&&complete&&wanted.length>0&&wanted.every(k=>!!cache.chunk(m!,k,encoding));
  return {ready,fullyReady,error,renewal,revision:state.revision,complete,runwayReady:fullyReady,
    loaded:wanted.filter(k=>m&&cache.chunk(m,k,encoding)).length,total:wanted.length,
    retry:state.retry,get:(i:number)=>m?cache.get(m,i,encoding):undefined};
}
