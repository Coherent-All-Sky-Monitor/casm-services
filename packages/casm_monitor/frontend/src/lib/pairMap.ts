/** The All pairs map: samples of every baseline, and what to download next.
 *
 * The server (casm_monitor/web/pair_map.py) sends blocks of saved samples:
 * single native channels of single saved integrations, never averages. Channels
 * and integrations are taken on grids whose finer steps hold the coarser ones,
 * so a finer picture only adds samples. A block becomes a `Sheet`; a cell is
 * drawn by the nearest downloaded sample of each of its pixels. */
import {phaseBin} from './visibilityStrips';

export const PAIR_MAP_FORMAT=1;
/** Channels a grid of step s holds: this one modulo s, so every step has samples inside the band's edges. */
export const CHANNEL_OFFSET=85;
/** Coarsest grid of integrations: every 2**6th, about 2.4 h apart. */
export const TOP_LEVEL=6;
/** One log unit: 0.025 dB of 20 log10 |V|. Every step the server uses is a multiple of it. */
export const LOG_UNIT_DB=0.025;
export const MISSING=0,NEGATIVE=0x8000;
/** Colour bins of phase over one turn (twilight_shifted). */
export const PHASE_BINS=510;

export type PairQuantity='amp'|'phase'|'real'|'imag';
export type PairTable={version:number;inputs:number[];segments:{obs:string;start:number;n:number[]}[];end:number;window_start:number;hours:number;
  integration_s:number;channels:number;freq_top_mhz:number;channel_width_mhz:number;window_note?:string};
/** A stored pair as one number, lower packet input first. */
export const pairId=(i:number,j:number)=>i<=j?i*256+j:j*256+i;
export const pairOf=(id:number):[number,number]=>[id>>8,id&255];

/** Samples of some pairs [pair][channel][time], as codes (0 for a sample that is missing).
 * `mean`: one spectrum per pair, the mean of `integrations` integrations; its time is the last one's. */
export type Sheet={id:number;data:Uint16Array;channels:Int32Array;times:Float64Array;slots:Map<number,number>;stride:number;used:number;mean:boolean;integrations?:number};

/** Pairs as the server reads them: `0:0-3.7;2:5`. */
export function pairsText(ids:number[]){
  const rows=new Map<number,number[]>();
  for(const id of ids){const [i,j]=pairOf(id);const row=rows.get(i);if(row)row.push(j);else rows.set(i,[j]);}
  return [...rows].map(([i,columns])=>{
    const parts:string[]=[];
    for(let k=0;k<columns.length;){let e=k;while(columns[e+1]===columns[e]+1)e++;parts.push(e>k?`${columns[k]}-${columns[e]}`:`${columns[k]}`);k=e+1;}
    return `${i}:${parts.join('.')}`;
  }).join(';');
}
/** Decode one block. `starts`: time of integration 0 of each observation. */
export function decodeBlock(buffer:ArrayBuffer,ids:number[],starts:Map<string,number>,integration:number,sheet:number):Sheet{
  if(buffer.byteLength<4)throw new Error('Incomplete All pairs block');
  const size=new DataView(buffer).getUint32(0,true),body=4+size;
  if(body>buffer.byteLength)throw new Error('Incomplete All pairs block');
  const h=JSON.parse(new TextDecoder().decode(new Uint8Array(buffer,4,size)));
  const [P,C,T]=h.shape as number[],count=P*C*T,raw=new Uint8Array(buffer,body),phase=h.code==='bin8';
  if(h.version!==PAIR_MAP_FORMAT||h.layout!=='pair,channel,time'||P!==ids.length||C!==h.channels.length||raw.length!==count*(phase?1:2))
    throw new Error('This page and the server do not match; reload the page');
  const saved=(h.at as [string,number[]][]).flatMap(([obs,n])=>n.map(k=>starts.get(obs)!+k*integration)),times=h.integrations?[Math.max(...saved)]:saved;
  if(times.length!==T)throw new Error('Unexpected integrations in an All pairs block');
  const data=new Uint16Array(count);
  if(phase){
    const levels=h.levels as number,bins=Uint16Array.from({length:levels+1},(_,c)=>c===levels?MISSING:phaseBin(c,levels,PHASE_BINS)+1);
    for(let p=0;p<P;p++)for(let c=0,first=0;c<C;c++){
      let i=(p*C+c)*T,v=first=(first+raw[i])&levels;data[i]=bins[v];
      for(const e=i+T;++i<e;){v=(v+raw[i])&levels;data[i]=bins[v];}
    }
  }else{
    const units=(h.steps as number[]).map(s=>Math.round(s/LOG_UNIT_DB)),signed=h.signed as boolean;
    for(let p=0;p<P;p++){
      const unit=units[(ids[p]>>8)===(ids[p]&255)?1:0];
      for(let c=0,first=0;c<C;c++){
        let i=(p*C+c)*T,v=first;
        for(let t=0;t<T;t++,i++){
          const z=raw[i]<<8|raw[count+i];v=(v+((z>>>1)^-(z&1)))&0xffff;
          if(!t)first=v;
          const m=signed?v&0x7fff:v;
          // Magnitudes stay below the sign bit: 189 dB above one count are 9,200 units.
          data[i]=m<2?m:(2+(m-2)*unit)|(signed?v&NEGATIVE:0);
        }
      }
    }
  }
  return {id:sheet,data,channels:Int32Array.from(h.channels),times:Float64Array.from(times),slots:new Map(ids.map((id,k)=>[id,k])),stride:C*T,used:0,
    mean:!!h.integrations,...(h.integrations?{integrations:h.integrations}:{})};
}

/** Two sheets of the same pairs and channels as one, times in order; null when they differ. */
export function joined(a:Sheet,b:Sheet,id:number):Sheet|null{
  if(a.mean||b.mean||a.slots.size!==b.slots.size||a.channels.length!==b.channels.length||a.channels.some((c,k)=>c!==b.channels[k]))return null;
  for(const [pair,slot] of a.slots)if(b.slots.get(pair)!==slot)return null;
  const [p,q]=a.times[0]<b.times[0]?[a,b]:[b,a],T=p.times.length+q.times.length,rows=p.slots.size*p.channels.length,data=new Uint16Array(rows*T);
  for(let r=0;r<rows;r++){
    data.set(p.data.subarray(r*p.times.length,(r+1)*p.times.length),r*T);
    data.set(q.data.subarray(r*q.times.length,(r+1)*q.times.length),r*T+p.times.length);
  }
  return {id,data,channels:p.channels,times:Float64Array.from([...p.times,...q.times]),slots:p.slots,stride:p.channels.length*T,used:Math.max(a.used,b.used),mean:false};
}

// -- what is here ------------------------------------------------------------
/** Integrations from..to (numbers within one observation) of one grid, at every 2**a-th channel. */
export type Interval={from:number;to:number;a:number};
/** What of from..to at channel step 2**a is missing: `have`, the coarser step already here. */
export function missingParts(have:Interval[]|undefined,from:number,to:number,a:number):{from:number;to:number;have:number|null}[]{
  const out:{from:number;to:number;have:number|null}[]=[];let at=from;
  for(const h of [...have??[]].sort((x,y)=>x.from-y.from)){
    if(h.to<at||h.from>to)continue;
    if(h.from>at)out.push({from:at,to:h.from-1,have:null});
    if(h.a>a)out.push({from:Math.max(at,h.from),to:Math.min(to,h.to),have:h.a});
    at=Math.max(at,h.to+1);
  }
  if(at<=to)out.push({from:at,to,have:null});
  return out;
}
/** `have` with an interval added; it replaces what it covers. */
export function covered(have:Interval[]|undefined,add:Interval):Interval[]{
  const out:Interval[]=[];
  for(const h of have??[]){
    if(h.to<add.from||h.from>add.to){out.push(h);continue;}
    if(h.from<add.from)out.push({...h,to:add.from-1});
    if(h.to>add.to)out.push({...h,from:add.to+1});
  }
  out.push(add);out.sort((x,y)=>x.from-y.from);
  // Neighbours at the same step become one.
  return out.reduce<Interval[]>((l,h)=>{const p=l[l.length-1];if(p&&p.a===h.a&&p.to+1>=h.from)p.to=Math.max(p.to,h.to);else l.push({...h});return l;},[]);
}
/** First integration >= from of grid `b`: multiples of 2**6 for the top one, else the odd multiples of 2**b. */
export function gridStart(from:number,b:number){
  const step=b===TOP_LEVEL?2**b:2**(b+1),first=b===TOP_LEVEL?0:2**b;
  return {first:from+((first-from)%step+step)%step,step};
}

// -- what to draw ------------------------------------------------------------
/** The coarsest step 2**k of `total` samples that still gives `pixels` pixels most of a sample each. */
export function stepFor(total:number,pixels:number,top:number){
  let k=0;while(k<top&&total/2**(k+1)>=.7*pixels)k++;return k;
}
/** Nearest value of a sorted list. */
export function nearestIndex(list:ArrayLike<number>,v:number){
  let lo=0,hi=list.length-1;
  while(lo<hi){const m=(lo+hi)>>1;if(list[m]<v)lo=m+1;else hi=m;}
  return lo>0&&v-list[lo-1]<=list[lo]-v?lo-1:lo;
}
/** Where each pixel of a cell comes from: a sheet (0 none here yet, 255 nothing
 * saved then, else its place + 1) and the sample's offset within the pair's block of that sheet. */
export type Lookup={width:number;height:number;sheet:Uint8Array;offset:Int32Array};
export type CellAxes={t0:number;t1:number;c0:number;c1:number;integration:number};
/** Part x0..x1, y0..y1 of a cell of `width` x `height` pixels: time to the right,
 * channel c0 at the top. `saved`: start times of all saved integrations. */
export function cellLookup(sheets:Sheet[],axes:CellAxes,saved:ArrayLike<number>,width:number,height:number,x0=0,x1=width,y0=0,y1=height):Lookup{
  const w=x1-x0,h=y1-y0,sheet=new Uint8Array(w*h),offset=new Int32Array(w*h);
  // Integrations with samples, and which sheets have them.
  const at=new Map<number,[number,number][]>();
  sheets.forEach((s,k)=>{if(!s.mean)s.times.forEach((t,i)=>{const l=at.get(t);if(l)l.push([k,i]);else at.set(t,[[k,i]]);});});
  const loaded=Float64Array.from(at.keys()).sort(),half=axes.integration/2;
  const channelRows=new Map<string,{from:Int32Array;index:Int32Array}>();
  const rowsOf=(ks:number[])=>{
    const key=ks.join();let r=channelRows.get(key);
    if(!r){
      const all:[number,number,number][]=[];ks.forEach((k,m)=>sheets[k].channels.forEach((c,i)=>all.push([c,m,i])));all.sort((a,b)=>a[0]-b[0]);
      const channels=Int32Array.from(all,x=>x[0]),from=new Int32Array(h),index=new Int32Array(h);
      for(let y=0;y<h;y++){const e=all[nearestIndex(channels,axes.c0+(y+y0+.5)/height*(axes.c1-axes.c0)-.5)];from[y]=e[1];index[y]=e[2];}
      channelRows.set(key,r={from,index});
    }
    return r;
  };
  for(let x=0;x<w;x++){
    const t=axes.t0+(x+x0+.5)/width*(axes.t1-axes.t0)-half;
    const s=saved.length?saved[nearestIndex(saved,t)]:NaN;
    if(!(Math.abs(s-t)<=axes.integration*1.01)){for(let y=0;y<h;y++)sheet[y*w+x]=255;continue;}
    if(!loaded.length)continue;
    // The coarsest grid has a sample within this; a farther one is of another part of the period.
    const near=loaded[nearestIndex(loaded,s)];if(Math.abs(near-s)>2**TOP_LEVEL*axes.integration)continue;
    const found=at.get(near)!,r=rowsOf(found.map(f=>f[0]));
    for(let y=0;y<h;y++){const [k,i]=found[r.from[y]];sheet[y*w+x]=k+1;offset[y*w+x]=r.index[y]*sheets[k].times.length+i;}
  }
  return {width:w,height:h,sheet,offset};
}
/** One spectrum of a pair: the newest integration at or before `t`, or the mean of the window that ends there.
 * Channels in order, with the place of each in its sheet; `step`: only those of that grid. */
export type SpectrumSource={channels:Int32Array;sheet:Uint8Array;offset:Int32Array;time:number;integrations?:number};
export function spectrumSource(sheets:Sheet[],mean:boolean,t:number,step=1):SpectrumSource|null{
  let time=-Infinity;
  for(const s of sheets)if(s.mean===mean)for(const x of s.times)if(x<=t+1&&x>time)time=x;
  const all:[number,number,number][]=[];let integrations:number|undefined;
  sheets.forEach((s,k)=>{
    const i=s.mean===mean?s.times.indexOf(time):-1;if(i<0)return;
    if(s.integrations)integrations=s.integrations;
    s.channels.forEach((c,m)=>{if(c%step===CHANNEL_OFFSET%step)all.push([c,k,m*s.times.length+i]);});
  });
  if(!all.length)return null;
  // Of two samples of one channel (a mean asked for again), the later download.
  all.sort((a,b)=>a[0]-b[0]||b[1]-a[1]);const kept=all.filter((x,k)=>!k||x[0]!==all[k-1][0]);all.splice(0,all.length,...kept);
  return {channels:Int32Array.from(all,x=>x[0]),sheet:Uint8Array.from(all,x=>x[1]),offset:Int32Array.from(all,x=>x[2]),time,...(integrations?{integrations}:{})};
}

// -- values ------------------------------------------------------------------
/** |V| or |x| in counts of a log code. */
export const magnitudeOf=(code:number)=>{const m=code&0x7fff;return m===1?0:10**((-40+(m-2)*LOG_UNIT_DB)/20);};
export function valueOf(quantity:PairQuantity,code:number,conjugate:boolean):number|null{
  if(code===MISSING)return null;
  if(quantity==='phase'){const a=((code-.5)/PHASE_BINS*2-1)*Math.PI;return conjugate?-a:a;}
  const v=magnitudeOf(code);
  return quantity==='amp'?v:(code&NEGATIVE?-v:v)*(conjugate&&quantity==='imag'?-1:1);
}
/** Middle magnitude code of a pair from at most `most` of its samples; 0 without any. */
export function medianCode(sheets:Sheet[],pair:number,most=256){
  let total=0;for(const s of sheets)total+=s.stride;
  const step=Math.max(1,Math.floor(total/most)),out:number[]=[];
  for(const s of sheets){const base=s.slots.get(pair)!*s.stride;for(let i=step>>1;i<s.stride;i+=step){const m=s.data[base+i]&0x7fff;if(m>1)out.push(m);}}
  if(!out.length)return 0;
  out.sort((a,b)=>a-b);return out[out.length>>1];
}
