import type {SnapSnapshot} from './SnapHistory';
import {CHANNELS} from '../lib/snapSteps';

/** Saved reads are downloaded in blocks of this much time, so the periods of one
 * selection share them, and of at most BLOCK_READS. */
export const BLOCK_S=1800,BLOCK_READS=4;
/** A stopped playback goes on when this many seconds of playing are here. */
export const RESUME_S=3;

const framesUrl=(reads:SnapSnapshot[],inputs:string[])=>
  `/api/snap-workspace/spectra-playback-frames?${new URLSearchParams({frames:reads.map(s=>s.ids.join(',')).join(';'),inputs:inputs.join(','),steps:'true'})}`;

export type SnapBlock={first:number;count:number;url:string};
/** The saved reads of a period for some inputs, and where each is downloaded from. */
export type SnapMovie={snapshots:SnapSnapshot[];inputs:string[];freq:number[];blocks:SnapBlock[];blockOf:number[];
  /** The read alone: the quickest picture of a place that is not here yet. */
  single:(index:number)=>string};

export function snapMovie(snapshots:SnapSnapshot[],inputs:string[],freq:number[]=[]):SnapMovie{
  const bounds:{first:number;count:number;slot:number}[]=[],blockOf:number[]=[];
  snapshots.forEach((s,i)=>{
    const slot=Math.floor(s.start/BLOCK_S),last=bounds[bounds.length-1];
    if(last&&last.slot===slot&&last.count<BLOCK_READS)last.count++;else bounds.push({first:i,count:1,slot});
    blockOf.push(bounds.length-1);
  });
  return {snapshots,inputs,freq,blockOf,blocks:bounds.map(({first,count})=>({first,count,url:framesUrl(snapshots.slice(first,first+count),inputs)})),
    single:index=>framesUrl([snapshots[index]],inputs)};
}

type Here=(url:string)=>boolean;
export const readHere=(m:SnapMovie,index:number,here:Here)=>here(m.blocks[m.blockOf[index]].url)||here(m.single(index));
/** What to download, in turn: a place without a picture gets its read alone and
 * first; then the blocks from there on, and those before it. `bytes`: what the
 * browser keeps; a longer period keeps the blocks that come next. */
export function moviePlan(m:SnapMovie,index:number,here:Here,bytes:number):string[]{
  if(!m.snapshots.length)return [];
  if(!readHere(m,index,here))return [m.single(index)];
  const at=m.blockOf[index],order=[...m.blocks.slice(at),...m.blocks.slice(0,at).reverse()];
  let left=Math.floor(bytes/(CHANNELS*m.inputs.length));
  return order.filter(b=>(left-=b.count)>=0).map(b=>b.url);
}
/** Saved reads from `index` on that can be drawn without a stop. */
export function readsAhead(m:SnapMovie,index:number,here:Here):number{
  let n=0;while(index+n+1<m.snapshots.length&&readHere(m,index+n+1,here))n++;return n;
}
