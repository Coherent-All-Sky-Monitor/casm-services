import type {Antenna,Quantity} from './ArrayPlots';
import type {PowerScale} from '../powerScale';
import {codeBins,phaseBins,phaseBin,scaleKind,sketchOf,stripEncoding,type ScaleKind,type Strip,type StripEncoding,type StripManifest} from '../../lib/visibilityStrips';

/** The History window from the live page's strips: the table of a whole saved
 * period (`/api/science/array/history-strips`), what to download first, colour
 * and axis limits over the period, and the pixels and spectra to draw. Pure
 * functions and classes; useHistoryStrips.ts holds the hook. */

/** What the History window reads of a saved period, besides its strips. */
export type HistoryMovie={id:string;inputs:Antenna[];pairs:[number,number][];times:number[];lst:(string|null)[];
  first_frame:number;data_first_frame:number;start:number;end:number;window_s:number;integration_s:number;freq_mhz:number[];channel_width_mhz:number;
  native_resolution?:boolean;requested_start?:number;native_available_start?:number;retained_start?:number;availability:{start:number;end:number};
  selection:{mode:string;reference_input:number;reference:string;span_days:number;window_hours:number;end:number;fmin:number;fmax:number};
  /** Provisional layout (rebuiltLines); `layout_start`: history clipped at the dated layout boundary, `window_note` says so with the first saved data time. */
  provisional?:{date?:string|null;note?:string|null}|null;positions_note?:string;not_correlated?:{packet_idx:number;label?:string|null;note:string}[];
  rewired?:{ts:number;note?:string|null}|null;reindexed?:{ts:number;note?:string|null}|null;frequency_note?:string|null;layout_start?:number;window_note?:string;
  strips:StripManifest};
const movies=new WeakMap<StripManifest,HistoryMovie>();
/** The period a History strip table describes. */
export function movieOf(table:StripManifest):HistoryMovie{
  let m=movies.get(table);
  if(!m){
    const {pairs,times,integration_s,freq_mhz,channel_width_mhz}=table;
    m={...(table as any).movie,pairs,times,integration_s,freq_mhz,channel_width_mhz,strips:table} as HistoryMovie;
    if(!times.length||!(m.first_frame<times.length)||m.lst?.length!==times.length)throw new Error('Empty visibility sequence');
    movies.set(table,m);
  }
  return m;
}

/** What one History view draws. `mean`: the average over the panel window. */
export type HistoryView={mode:string;quantity:Quantity;powerScale:PowerScale;spectrum:boolean;mean:boolean};
/** The colour scale kind of the drawn quantity. */
export const viewKind=(v:HistoryView):ScaleKind=>scaleKind(stripEncoding(v.mode,v.quantity),v.powerScale);
/** Strips a view reads: the quantity's own; the phase of a mean needs the real
 * and imaginary parts. */
export const viewEncodings=(v:HistoryView):StripEncoding[]=>v.spectrum&&v.mean&&v.quantity==='phase'?['real','imag']:[stripEncoding(v.mode,v.quantity)];
/** Full strips of a single integration's spectrum come in the finer steps
 * (0.05 dB of a cross amplitude): a line shows steps a colour does not. */
export const FINE_FORMAT=2;
export const viewFormat=(v:HistoryView,m:StripManifest)=>v.spectrum&&!v.mean?FINE_FORMAT:m.format;

export function lowerBound(times:number[],t:number){
  let lo=0,hi=times.length;while(lo<hi){const mid=(lo+hi)>>>1;if(times[mid]<t)lo=mid+1;else hi=mid;}return lo;
}
/** First integration of the panel window that ends at `index`. */
export const windowFirst=(m:Pick<HistoryMovie,'times'|'window_s'>,index:number)=>lowerBound(m.times,m.times[index]-m.window_s);

/** A drawn integration: the strip that holds it, its row there, and whether it
 * is the integration itself (`full`) or the nearest one of the sketch. */
export type Row={strip:Strip;row:number;full:boolean};
type Cache={peek:(url:string)=>Strip|undefined};
/** A table's strips of one encoding, by integration. Full strips are drawn over
 * the sketch as they arrive. */
export class MovieStrips {
  /** Full strip and sketch strip of each integration. */
  readonly chunkOf:Int32Array;readonly bucketOf:Int32Array;
  /** Saved buckets (one sketch strip each): their first integration and count. */
  readonly buckets:{first:number;count:number}[]=[];
  readonly full:string[];readonly sketch:string[];
  /** Tables the loader decodes the strips with. */
  readonly contexts=new Map<string,{m:StripManifest;k:number;encoding:StripEncoding}>();
  private rows:Int32Array[];
  constructor(readonly m:StripManifest,readonly encoding:StripEncoding,readonly format:number,private cache:Cache){
    const quick=sketchOf(m);if(!quick)throw new Error('History table without quick pictures');
    this.rows=quick.rows;this.chunkOf=new Int32Array(m.times.length);this.bucketOf=new Int32Array(m.times.length);
    m.chunks.forEach((c,k)=>{
      const p=quick.chunkOf[k],b=this.buckets[p];
      this.chunkOf.fill(k,c.first,c.first+c.count);this.bucketOf.fill(p,c.first,c.first+c.count);
      if(b)b.count+=c.count;else this.buckets[p]={first:c.first,count:c.count};
    });
    this.full=m.chunks.map((c,k)=>this.context(`${c.url.replace(`format=${m.format}`,`format=${format}`)}&encoding=${encoding}`,m,k));
    this.sketch=quick.table.chunks.map((c,k)=>this.context(`${c.url}&encoding=${encoding}`,quick.table,k));
  }
  private context(url:string,m:StripManifest,k:number){this.contexts.set(url,{m,k,encoding:this.encoding});return url;}
  at(i:number):Row|undefined{
    const k=this.chunkOf[i],row=i-this.m.chunks[k].first,own=this.cache.peek(this.full[k]);
    if(own)return {strip:own,row,full:true};
    const strip=this.cache.peek(this.sketch[this.bucketOf[i]]);
    return strip?{strip,row:this.rows[k][row],full:false}:undefined;
  }
  peek(url:string){return this.cache.peek(url);}
  hasFull(k:number){return !!this.cache.peek(this.full[k]);}
  hasSketch(p:number){return !!this.cache.peek(this.sketch[p]);}
  /** Full strips of a bucket: [first, last]. */
  chunks(p:number):[number,number]{const b=this.buckets[p];return [this.chunkOf[b.first],this.chunkOf[b.first+b.count-1]];}
  /** Whether bucket `p` can be drawn: its sketch or every full strip is here. */
  pictured(p:number){
    if(this.hasSketch(p))return true;
    const [a,b]=this.chunks(p);for(let k=a;k<=b;k++)if(!this.hasFull(k))return false;return true;
  }
}

/** Full strips asked for ahead of the cursor: this many seconds of playing, at
 * least AHEAD_STRIPS. */
const AHEAD_S=30,AHEAD_STRIPS=6,ROWS=8;
/** Full strips beyond that, while nothing else loads. */
const IDLE_STRIPS=80;
/** What a History view downloads, in turns (downloadOrder): `sketch` the drawn
 * picture; `next` the pictures a step, a seek or playing needs; `foreground` the
 * full strips of the drawn window, those about to be drawn first; `background`
 * the full strips after them. `first`: the first drawn integration. */
export function historyPlan(strips:MovieStrips[],first:number,index:number,from:number,speed:number,single:boolean){
  const out={sketch:[] as string[],next:[] as string[],foreground:[] as string[],background:[] as string[]};
  for(const s of strips){
    const at=s.chunkOf[index],last=s.full.length-1,bucket=s.bucketOf[index],quick=(p:number)=>s.pictured(p)?[]:[s.sketch[p]],own=(k:number)=>s.hasFull(k)?[]:[s.full[k]];
    const ahead=Math.min(last,at+Math.max(AHEAD_STRIPS,Math.ceil(speed*AHEAD_S/ROWS)));
    if(single)out.sketch.push(...own(at));
    else for(let p=bucket;p>=s.bucketOf[first];p--)out.sketch.push(...quick(p));
    if(single)for(let k=at+1;k<=Math.min(last,at+2);k++)out.next.push(...own(k));
    for(let p=bucket+(single?0:1);p<s.sketch.length;p++)out.next.push(...quick(p));
    for(let p=(single?bucket:s.bucketOf[first])-1;p>=s.bucketOf[from];p--)out.next.push(...quick(p));
    for(let k=at;k<=ahead;k++)out.foreground.push(...own(k));
    if(!single)for(let k=at-1;k>=s.chunkOf[first];k--)out.foreground.push(...own(k));
    for(let k=ahead+1;k<=Math.min(last,ahead+IDLE_STRIPS);k++)out.background.push(...own(k));
  }
  return out;
}
/** Strips the view may draw from: the window's and those after it, and every sketch. */
export function historyKeep(strips:MovieStrips[],first:number,index:number,speed:number){
  const keep=new Set<string>();
  for(const s of strips){
    s.sketch.forEach(u=>keep.add(u));
    const last=Math.min(s.full.length-1,s.chunkOf[index]+Math.max(AHEAD_STRIPS,Math.ceil(speed*AHEAD_S/ROWS))+IDLE_STRIPS);
    for(let k=s.chunkOf[first];k<=last;k++)keep.add(s.full[k]);
  }
  return keep;
}

export type Limits=[number,number];
/** Colour and axis limits of every pair over a saved period, from the strips
 * that arrived: 2nd and 98th percentiles for colours, the extremes for axes.
 * Each strip is counted once as it comes, so a limit costs the same for a day
 * or a week. */
export class MovieScales {
  private counts:Uint32Array[];private codes:{signed:boolean;step:number;origin:number;factor:number}[]=[];
  private seen=new Set<string>();
  constructor(readonly pairs:number){this.counts=Array.from({length:pairs},()=>new Uint32Array(0));}
  has(url:string){return this.seen.has(url);}
  get strips(){return this.seen.size;}
  add(url:string,s:Strip){
    if(this.seen.has(url))return;
    this.seen.add(url);
    if(!s.codes)return;  // phase: fixed limits
    const per=s.channels*s.count;
    for(let p=0;p<this.pairs;p++){
      const t=s.tables![p];this.codes[p]??=t;
      const n=this.counts[p].length?this.counts[p]:this.counts[p]=new Uint32Array(65536);
      for(let i=p*per,end=i+per;i<end;i++)n[s.codes[i]]++;
    }
  }
  /** Counted magnitude codes in increasing order, `sign` 0 of both signs. */
  private ordered(p:number,sign:0|1|-1){
    const n=this.counts[p],signed=this.codes[p]?.signed,out:[number,number][]=[];
    if(!n.length)return out;
    for(let m=2;m<(signed?0x8000:65536);m++){
      const c=(sign<0?0:n[m])+(signed&&sign<=0?n[m+0x8000]:0);
      if(c)out.push([m,c]);
    }
    return out;
  }
  private value(p:number,m:number){const {factor,step,origin}=this.codes[p];return 10**((origin+(m-2)*step)/factor);}
  /** The q-th percentile, linear in dB within the step of the code that holds it. */
  private percentile(p:number,list:[number,number][],q:number){
    const total=list.reduce((a,[,c])=>a+c,0),rank=(total-1)*q/100;let below=0;
    for(const [m,c] of list){if(rank<below+c)return this.value(p,m-.5+(rank-below+.5)/c);below+=c;}
    return this.value(p,list[list.length-1][0]);
  }
  dynamic(p:number,kind:ScaleKind):Limits{
    if(kind==='phase')return [-Math.PI,Math.PI];
    if(kind==='signed'){const all=this.ordered(p,0),h=Math.max(all.length?this.percentile(p,all,98):1,1e-12);return [-h,h];}
    const up=this.ordered(p,1);
    if(kind==='amp'){if(!up.length)return [1,10];const lo=this.percentile(p,up,2);return [lo,Math.max(this.percentile(p,up,98),lo*1.01)];}
    if(kind==='db'){
      if(!up.length)return [0,1];
      const lo=10*Math.log10(this.percentile(p,up,2)),hi=10*Math.log10(this.percentile(p,up,98));return [lo,Math.max(hi,lo+Math.max(Math.abs(lo)*.01,1e-12))];
    }
    const down=this.ordered(p,-1).reverse(),count=(l:[number,number][])=>l.reduce((a,[,c])=>a+c,0),n=count(up)+count(down);
    if(!n)return [0,1];
    // Linear power: negative values, largest first, come before the positive ones.
    const at=(q:number)=>{let rank=(n-1)*q/100;for(const [m,c] of down){if(rank<c)return -this.value(p,m);rank-=c;}for(const [m,c] of up){if(rank<c)return this.value(p,m);rank-=c;}return this.value(p,up[up.length-1]?.[0]??2);};
    const lo=at(2);return [lo,Math.max(at(98),lo+Math.max(Math.abs(lo)*.01,1e-12))];
  }
  spectrum(p:number,kind:ScaleKind,log:boolean):Limits{
    if(kind==='phase')return [-Math.PI,Math.PI];
    const up=this.ordered(p,1),top=up.length?this.value(p,up[up.length-1][0]+.5):0;
    if(kind==='signed'){const all=this.ordered(p,0),h=Math.max(all.length?this.value(p,all[all.length-1][0]+.5)*1.05:0,1e-12);return [-h,h];}
    if(!up.length)return log||kind==='db'?[1,10]:[0,1];
    const low=this.value(p,up[0][0]-.5);
    // The dB axis takes powers and converts them itself.
    if(log||kind==='db')return [low*.95,Math.max(top*1.05,low*1.01)];
    const pad=Math.max((top-low)*.05,top*.01,1e-12);return [Math.max(0,low-pad),top+pad];
  }
}
/** `range` widened to hold every value, with some room; the same array while it
 * does. Without a range, that of the values. */
export function widened(range:Limits|null,values:Float32Array,kind:ScaleKind,log:boolean):Limits{
  if(kind==='phase')return range??[-Math.PI,Math.PI];
  const positive=log||kind==='db';let lo=Infinity,hi=-Infinity;
  for(const v of values)if(Number.isFinite(v)&&(!positive||v>0)){if(v<lo)lo=v;if(v>hi)hi=v;}
  if(hi<lo)return range??[positive?1:0,positive?10:1];
  if(range&&lo>=range[0]&&hi<=range[1])return range;
  if(kind==='signed'){const h=Math.max(Math.max(-lo,hi)*1.05,range?.[1]??1e-12);return [-h,h];}
  const pad=Math.max((hi-lo)*.05,hi*.01,1e-12);
  const low=range&&lo>=range[0]?range[0]:positive?lo*.95:lo-pad,high=range&&hi<=range[1]?range[1]:positive?hi*1.05:hi+pad;
  return [low,Math.max(high,low*1.01)];
}

/** One pair's spectrum of an integration; null without its strip. */
export function rowSpectrum(r:Row|undefined,pair:number):Float32Array|null{
  if(!r)return null;
  const {strip:s,row}=r,C=s.channels,T=s.count,out=new Float32Array(C);
  let k=pair*C*T+row;
  if(s.codes){const v=s.tables![pair].values;for(let ch=0;ch<C;ch++,k+=T)out[ch]=v[s.codes[k]];}
  else if(s.bins8){const L=s.levels!;for(let ch=0;ch<C;ch++,k+=T){const c=s.bins8[k];out[ch]=c===L?NaN:((2*c+1)/L-1)*Math.PI;}}
  else throw new Error('Waterfall strip cannot give a spectrum');
  return out;
}

/** Channel drawn on each of `height` pixel rows: the one nearest-neighbour
 * scaling of all channels to that height shows. */
export function drawnChannels(channels:number,height:number):Int32Array{
  return Int32Array.from({length:height},(_,y)=>Math.min(channels-1,Math.floor((y+.5)*channels/height)));
}
/** RGBA words of one pair for `rows` (one column each) and `channels` (one pixel
 * row each); a row without a strip has the loading colour. */
export function rowPixels(rows:(Row|undefined)[],pair:number,channels:Int32Array,kind:ScaleKind,limits:Limits,colours:Uint32Array,conjugate:boolean,out:Uint32Array){
  const n=colours.length-2,w=rows.length,H=channels.length;
  rows.forEach((r,x)=>{
    if(!r){for(let y=0;y<H;y++)out[y*w+x]=colours[n+1];return;}
    const s=r.strip,T=s.count,base=pair*s.channels*T+r.row;
    if(s.bins8){
      const L=s.levels!,bins=phaseBins(L,n),B=s.bins8;
      for(let y=0;y<H;y++){const c=B[base+channels[y]*T];out[y*w+x]=colours[conjugate&&c<L?phaseBin(L-1-c,L,n):bins[c]];}
      return;
    }
    const codes=s.codes!,bins=codeBins(s.tables![pair],kind,limits,n),flip=conjugate&&s.encoding==='imag'?0x8000:0;
    for(let y=0;y<H;y++){const c=codes[base+channels[y]*T];out[y*w+x]=colours[bins[c>1?c^flip:c]];}
  });
}

/** Mean spectra over a moving window from strips. Integrations whose full strip
 * is not here count with the nearest one of the sketch, and are exchanged when it
 * comes. */
export class WindowMean {
  private sums:Float64Array;private counts:Uint32Array;private held=new Map<number,Row>();
  constructor(private pairs:number,private channels:number){this.sums=new Float64Array(pairs*channels);this.counts=new Uint32Array(pairs*channels);}
  private apply(r:Row,sign:number){
    const {strip:s,row}=r,T=s.count,C=this.channels,codes=s.codes!;
    for(let p=0,k=0;p<this.pairs;p++){
      const v=s.tables![p].values;
      for(let ch=0,i=p*C*T+row;ch<C;ch++,k++,i+=T){const x=v[codes[i]];if(x===x){this.sums[k]+=sign*x;this.counts[k]+=sign;if(!this.counts[k])this.sums[k]=0;}}
    }
  }
  update(first:number,last:number,at:(i:number)=>Row|undefined){
    if([...this.held.keys()].filter(i=>i<first||i>last).length*2>this.held.size){this.sums.fill(0);this.counts.fill(0);this.held.clear();}
    for(const [i,r] of this.held)if(i<first||i>last){this.apply(r,-1);this.held.delete(i);}
    for(let i=first;i<=last;i++){
      const old=this.held.get(i),r=at(i);
      if(!r||old&&old.strip===r.strip&&old.row===r.row)continue;
      if(old)this.apply(old,-1);
      this.apply(r,1);this.held.set(i,r);
    }
  }
  spectrum(pair:number):Float32Array{
    const C=this.channels;return Float32Array.from({length:C},(_,ch)=>{const k=pair*C+ch;return this.counts[k]?this.sums[k]/this.counts[k]:NaN;});
  }
}
