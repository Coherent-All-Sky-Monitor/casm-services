import type {Antenna} from './ArrayPlots';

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
export const CHUNK_STALL_MS=45000,MANIFEST_STALL_MS=30000;
/** Earliest time this movie may show: native retention, minus soon-deleted shards. */
export function retainedStart(m:{retained_start?:number;availability:{start:number}}){return m.retained_start??m.availability.start;}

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

export function movieOrder(inputs:Antenna[],selected:number[],order:string){
  // Inputs without positions (a provisional layout) keep slot and ADC order.
  return inputs.filter(a=>selected.includes(a.packet_idx)).sort((a,b)=>a.provisional||b.provisional
    ?(a.slot??'').localeCompare(b.slot??'')||(a.adc??Infinity)-(b.adc??Infinity)||a.packet_idx-b.packet_idx
    :order==='snap'
    ?(a.snap??Infinity)-(b.snap??Infinity)||(a.slot??'').localeCompare(b.slot??'')||(a.adc??Infinity)-(b.adc??Infinity)||a.packet_idx-b.packet_idx
    :b.position_enu_m[1]-a.position_enu_m[1]||a.position_enu_m[0]-b.position_enu_m[0]);
}
