import stripColours from './stripColours.json';
import {movieFloats} from './movieFloats';
import type {LinkFlow} from './linkFlow';
import type {NightTemplate} from '../components/vis/nightTemplate';
import type {DelayFit} from '../components/vis/delayModel';

/** Page waterfall strips: fixed display codes from `/api/science/array/strip`.
 * Pure functions and caches; the React hook lives in useStripWaterfalls. */
export const TABLE_VERSION=4;
/** A table as the page uses it: with the colours, which the page carries itself
 * (stripColours.json, written by scripts/make_strip_fixtures.py), and the
 * frequency of every channel, sent as first, step and count (`freq_axis`). */
export function fullTable(m:any):StripManifest{
  const {freq_axis,...table}=m;
  if(freq_axis){const [first,step,count]=freq_axis;table.freq_mhz=Array.from({length:count},(_,k)=>first+k*step);}
  return {...table,palettes:PALETTES,scales:stripColours.scales};
}
export const PALETTES:Record<string,number[][]>=Object.fromEntries(Object.entries(stripColours.palettes).map(([name,hex])=>
  [name,Array.from({length:hex.length/6},(_,i)=>[0,2,4].map(k=>parseInt(hex.slice(6*i+k,6*i+k+2),16)))]));
/** Strip formats this page decodes: 3 compact codes, coarse steps (default);
 * 2 compact codes, fine steps; 1 float32 values; 4 sketches (coarser steps,
 * sampled integrations). Steps come in each strip header. */
export const STRIP_FORMATS=[1,2,3,4];
/** Format 1 phase bins (uint16): no data. */
export const PHASE_MISSING=0xffff;
/** One byte phase codes (formats 2 to 4) have this many levels unless the
 * header says otherwise; the code after the last level is no data. */
export const PHASE_LEVELS=255;
/** Not-yet-loaded integrations; distinct from the dark missing-data colour. */
export const LOADING_RGB=[206,211,218];
/** No data; the server's MISSING_RGB. */
export const MISSING_RGB=[29,35,43];

export type StripEncoding='amp'|'power'|'real'|'imag'|'phase';
export type ScaleKind='amp'|'db'|'linear'|'signed'|'phase';
/** `source`: the chunk's stamps, source shards and parameters other than the
 * antenna set; equal for strips of every set built from the same data. */
export type StripChunk={first:number;count:number;url:string;v:string;source:string};
/** `night`: present on a table whose cross strips have the night template
 * subtracted; `delay`: on a table whose cross strips have a delay model removed. */
export type StripManifest={version:number;id:string;inputs:number[];pairs:[number,number][];mode:string;reference_input:number|null;reference:string;
  times:number[];first:number;end:number;window_start:number;hours:number;integration_s:number;freq_mhz:number[];channel_width_mhz:number;
  chunks:StripChunk[];strip_rows:number;palettes:Record<string,number[][]>;scales:Record<string,string>;missing_rgb:number[];
  format:number;codes:{phase_missing:number;phase_missing8:number};night?:NightTemplate;delay?:DelayFit;
  /** Strips of every `step`-th integration, one per 32-integration bucket, drawn until the full strips arrive. */
  sketch?:{step:number;times:number[];chunks:StripChunk[]};
  /** This table lists sketch strips (sketchTable). */
  sampled?:boolean};
/** Decoded value of every uint16 code of one (factor, signedness, step), as float32. */
export type CodeTable={values:Float32Array;bits:Uint32Array;factor:number;signed:boolean;step:number;origin:number};
/** Formats 2 to 4: amplitude, power, real and imaginary strips hold uint16 log codes
 * (`codes`, decoded per pair through `tables`); phase strips hold one byte codes
 * (`bins8`) of `levels` levels (phaseBin: zero phase stays exact). Format 1: float32 values (`floats`, `bits` viewing the same
 * words) and phase bins as two byte lanes, most significant first (`lanes`).
 * `finite`: cells with a finite visibility per pair and row [pair*count + row],
 * from the header; `source` is the table chunk's. */
export type Strip={url:string;v:string;source?:string;encoding:StripEncoding;code:'f32'|'bin16'|'log16'|'bin8';times:number[];targets:number[];
  pairs:number;channels:number;count:number;cells:number;finite:Uint16Array;lanes?:Uint8Array;floats?:Float32Array;bits?:Uint32Array;
  codes?:Uint16Array;tables?:CodeTable[];bins8?:Uint8Array;levels?:number;bytes:number;wire?:number};
/** One pair's hover values [time][channel], float32 as the tile's hover companion. */
export type HoverStrip={times:number[];channels:number;values:Float32Array};

export const stripEncoding=(mode:string,quantity:string):StripEncoding=>mode==='auto'&&quantity==='amp'?'power':quantity as StripEncoding;
export function scaleKind(encoding:StripEncoding,powerScale?:string):ScaleKind{
  return encoding==='power'?(powerScale==='linear'?'linear':'db'):encoding==='amp'?'amp':encoding==='phase'?'phase':'signed';
}
export const paletteName=(kind:ScaleKind)=>kind==='phase'?'twilight_shifted':kind==='signed'?'RdBu_r':'magma';

function header(buffer:ArrayBuffer){
  if(buffer.byteLength<4)throw new Error('Incomplete waterfall strip');
  const size=new DataView(buffer).getUint32(0,true),offset=4+size;
  if(offset>buffer.byteLength||offset%4)throw new Error('Invalid waterfall strip header');
  return {h:JSON.parse(new TextDecoder().decode(new Uint8Array(buffer,4,size))),offset};
}
const same=(a:unknown,b:unknown)=>JSON.stringify(a)===JSON.stringify(b);

const tables=new Map<string,CodeTable>();
/** Values of all 65,536 codes: 0 missing, 1 zero, else ±10^((origin + (magnitude - 2)*step)/factor). */
export function codeTable(factor:number,signed:boolean,step:number,origin:number):CodeTable{
  const key=`${factor}|${signed}|${step}|${origin}`;let t=tables.get(key);
  if(!t){
    const values=new Float32Array(65536);
    for(let c=0;c<65536;c++){
      const negative=signed&&c>=0x8000,m=signed?c&0x7fff:c;
      values[c]=c===0||m<2&&negative?NaN:m===1?0:(negative?-1:1)*10**((origin+(m-2)*step)/factor);
    }
    t={values,bits:new Uint32Array(values.buffer),factor,signed,step,origin};tables.set(key,t);
  }
  return t;
}

/** Undo the server's channel residuals (modulo `mask` + 1) in place: layout [pair][channel][time]. */
function undoChannelResiduals(out:Uint16Array|Uint8Array,pairs:number,channels:number,count:number,zigzag:boolean,mask:number){
  for(let p=0;p<pairs;p++){
    const base=p*channels*count;
    for(let ch=0;ch<channels;ch++){
      const row=base+ch*count,prev=row-count;
      for(let t=0;t<count;t++){
        let d=out[row+t];
        if(zigzag)d=(d>>>1)^-(d&1);
        out[row+t]=((ch?out[prev+t]:0)+d)&mask;
      }
    }
  }
}

/** Header `finite` counts as [pair*count + row], or null when malformed. */
function finiteCounts(finite:unknown,pairs:number,count:number,channels:number){
  if(!Array.isArray(finite)||finite.length!==pairs)return null;
  const out=new Uint16Array(pairs*count);
  for(let p=0;p<pairs;p++){
    const row=finite[p];if(!Array.isArray(row)||row.length!==count)return null;
    for(let t=0;t<count;t++){const n=row[t];if(!Number.isInteger(n)||n<0||n>channels)return null;out[p*count+t]=n;}
  }
  return out;
}

/** Check version, validator, timestamps, pairs, shape and byte length against the manifest. */
export function decodeStrip(buffer:ArrayBuffer,m:StripManifest,k:number,encoding:StripEncoding,url:string):Strip{
  const {h,offset}=header(buffer),ref=m.chunks[k];
  const pairs=m.pairs.length,channels=m.freq_mhz.length,count=ref?.count??0,cells=pairs*channels*count;
  const format=h.version,phase=encoding==='phase';
  const code=format>=2?(phase?'bin8':'log16'):phase?'bin16':'f32',width={f32:4,bin16:2,log16:2,bin8:1}[code];
  if(!ref||!STRIP_FORMATS.includes(format)||h.v!==ref.v||h.encoding!==encoding||h.code!==code||h.layout!=='pair,channel,time'
    ||!same(h.shape,[pairs,channels,count])||!same(h.times,m.times.slice(ref.first,ref.first+count))||!same(h.pairs,m.pairs)
    ||phase&&h.bins!==m.palettes.twilight_shifted?.length||format>=2&&h.predictor!=='channel'
    ||code==='log16'&&(!Array.isArray(h.steps)||h.steps.length!==pairs||!(h.db_factor>0)||typeof h.signed!=='boolean'||!Number.isFinite(h.origin_db))
    ||buffer.byteLength-offset!==cells*width)throw new Error('Waterfall strip does not match this snapshot');
  const levels=h.levels??PHASE_LEVELS;
  if(code==='bin8'&&levels!==PHASE_LEVELS&&levels!==63)throw new Error('Waterfall strip does not match this snapshot');
  const finite=finiteCounts(h.finite,pairs,count,channels);
  if(!finite)throw new Error('Waterfall strip does not match this snapshot');
  const strip:Strip={url,v:ref.v,source:ref.source,encoding,code,times:h.times,targets:m.pairs.map(p=>p[0]),pairs,channels,count,cells,finite,
    bytes:cells*width};
  if(code==='f32'||code==='log16'){
    if(new Uint8Array(new Uint32Array([1]).buffer)[0]!==1)throw new Error('Little-endian float support required');
  }
  if(code==='f32'){
    strip.floats=movieFloats(buffer,offset,4);strip.bits=new Uint32Array(strip.floats.buffer,strip.floats.byteOffset,cells);
  }else if(code==='log16'){
    const L=new Uint8Array(buffer,offset,2*cells),codes=new Uint16Array(cells);
    for(let i=0;i<cells;i++)codes[i]=(L[i]<<8)|L[cells+i];
    undoChannelResiduals(codes,pairs,channels,count,true,0xffff);
    strip.codes=codes;strip.tables=(h.steps as number[]).map(step=>codeTable(h.db_factor,h.signed,step,h.origin_db));
  }else if(code==='bin8'){
    const bins=new Uint8Array(buffer.slice(offset));undoChannelResiduals(bins,pairs,channels,count,false,levels);strip.bins8=bins;strip.levels=levels;
  }else strip.lanes=new Uint8Array(buffer,offset,cells*width);
  return strip;
}

/** Hover view of a scale kind: the tile hover companion's quantity. */
export const hoverView=(kind:ScaleKind,quantity:string)=>kind==='signed'?quantity:kind;

/** What a hover read needs of a strip. */
export type HoverSource=Pick<Strip,'url'|'v'|'times'|'count'|'channels'>;
/** A table's strip and pair for hover values, whether or not the strip has arrived. */
export function hoverSource(m:StripManifest,k:number,encoding:StripEncoding,antenna:number):{strip:HoverSource;pair:number}|undefined{
  const c=m.chunks[k],pair=m.pairs.findIndex(p=>p[0]===antenna);
  return c&&pair>=0?{strip:{url:`${c.url}&encoding=${encoding}`,v:c.v,times:m.times.slice(c.first,c.first+c.count),count:c.count,channels:m.freq_mhz.length},pair}:undefined;
}

/** Address of one pair's hover values for the rows of a strip. */
export function hoverUrl(strip:HoverSource,pair:number,view:string){
  const u=new URL(strip.url,'http://strip');
  u.searchParams.set('encoding','hover');u.searchParams.set('view',view);u.searchParams.set('pair',String(pair));
  return u.pathname+u.search;
}

export function decodeHover(buffer:ArrayBuffer,strip:HoverSource,pair:number,view:string):HoverStrip{
  const {h,offset}=header(buffer);
  if(h.version!==2||h.v!==strip.v||h.encoding!=='hover'||h.pair!==pair||h.view!==view||h.code!=='f32'||h.layout!=='time,channel'
    ||!same(h.shape,[strip.count,strip.channels])||!same(h.times,strip.times)
    ||buffer.byteLength-offset!==strip.count*strip.channels*4)throw new Error('Hover values do not match this snapshot');
  return {times:h.times,channels:strip.channels,values:movieFloats(buffer,offset,4)};
}

/** Hover value of one cell, or null where the tile's companion has no number. */
export function hoverValue(e:HoverStrip,row:number,channel:number):number|null{
  const v=e.values[row*e.channels+channel];return Number.isFinite(v)?v:null;
}

/** Port of science_array.time_raster for one nominal integration per sample.
 * Column -> window sample index, or -1 for no data (gaps, restarts). */
export function timeRaster(stamps:number[],step:number):{columns:Int32Array;start:number;end:number}{
  const n=stamps.length;
  if(!n||stamps.some((t,i)=>!Number.isFinite(t)||i>0&&t<=stamps[i-1]))throw new Error('Visibility timestamps must be finite and increasing');
  const start=stamps[0]-step/2,end=stamps[n-1]+step/2;
  let aligned=true;
  for(const t of stamps){const r=(t-stamps[0])/step;if(Math.abs(r-roundHalfEven(r))>=1e-6){aligned=false;break;}}
  const nominal=roundHalfEven((stamps[n-1]-stamps[0])/step)+1;
  const width=Math.min(8192,aligned?nominal:Math.ceil((end-start)/step*8));
  const columns=new Int32Array(width),half=step/2+1e-6;
  for(let c=0;c<width;c++){
    const centre=start+(c+.5)*(end-start)/width;
    let lo=0,hi=n;while(lo<hi){const mid=(lo+hi)>>>1;if(stamps[mid]<centre)lo=mid+1;else hi=mid;}
    const right=Math.min(lo,n-1),left=Math.max(right-1,0);
    const dl=Math.abs(centre-stamps[left]),dr=Math.abs(stamps[right]-centre);
    const coversLeft=dl<=half,coversRight=dr<=half;
    columns[c]=!coversLeft&&!coversRight?-1:coversLeft&&(!coversRight||dl<=dr)?left:right;
  }
  return {columns,start,end};
}
function roundHalfEven(x:number){const f=Math.floor(x),d=x-f;return d>.5?f+1:d<.5?f:f%2===0?f:f+1;}

/** np.percentile(values, q), method 'linear', from the k-th smallest value. */
export function numpyPercentile(n:number,q:number,kth:(k:number)=>number){
  const virtual=(n-1)*(q/100);
  if(virtual>=n-1)return kth(n-1);
  const previous=Math.floor(virtual),t=virtual-previous,a=kth(previous),b=kth(previous+1),diff=b-a;
  return t>=.5?b-diff*(1-t):a+diff*t;
}

/** Rows [start, end) of one strip pair that lie in the displayed window. */
export type Segment={strip:Strip;pair:number;start:number;end:number};
/** Values a percentile is taken over: positive finite (amplitude, dB power),
 * all finite (linear power), or finite magnitudes (real, imaginary). */
export type Select='positive'|'finite'|'magnitude';
const word=new Uint32Array(1),wordFloat=new Float32Array(word.buffer);
const floatOfBits=(bits:number)=>{word[0]=bits;return wordFloat[0];};
// Finite float32 words as unsigned keys in value order: negatives reversed below positives.
const signedKey=(b:number)=>b<0x80000000?b+0x80000000:0xffffffff-b;
const signedBits=(key:number)=>key>=0x80000000?key-0x80000000:0xffffffff-key;

/** Sort keys of the selected cells; keys order as the float32 values do. */
export function selectedKeys(segments:Segment[],select:Select):Uint32Array{
  let total=0;for(const s of segments)total+=(s.end-s.start)*s.strip.channels;
  const out=new Uint32Array(total);let n=0;
  for(const {strip,pair,start,end} of segments){
    const T=strip.count,C=strip.channels,bits=strip.bits,codes=strip.codes,table=strip.tables?.[pair].bits;
    const word=bits?(i:number)=>bits[i]:(i:number)=>table![codes![i]];
    for(let ch=0;ch<C;ch++){
      const base=(pair*C+ch)*T;
      if(select==='magnitude')for(let t=start;t<end;t++){const key=word(base+t)&0x7fffffff;if(key<0x7f800000)out[n++]=key;}
      else if(select==='positive')for(let t=start;t<end;t++){const b=word(base+t);if(b>0&&b<0x7f800000)out[n++]=b;}
      else for(let t=start;t<end;t++){const b=word(base+t);if((b&0x7fffffff)<0x7f800000)out[n++]=signedKey(b);}
    }
  }
  return out.subarray(0,n);
}

/** Exact k-th smallest keys of up to 32 bits: a 65,536-bin histogram of the
 * high bits, then a histogram of the low bits within the bins that hold the ranks. */
export function kthKeys(keys:Uint32Array,bits:number,ranks:number[]):Map<number,number>{
  const shift=Math.max(0,bits-16),mask=(1<<shift)-1,coarse=new Uint32Array(65536),n=keys.length;
  for(let i=0;i<n;i++)coarse[keys[i]>>>shift]++;
  const out=new Map<number,number>(),wanted=new Map<number,{rank:number;offset:number}[]>();
  const sorted=[...new Set(ranks.filter(r=>r>=0&&r<n))].sort((a,b)=>a-b);
  let bin=0,below=0;
  for(const rank of sorted){
    while(below+coarse[bin]<=rank){below+=coarse[bin];bin++;}
    const list=wanted.get(bin)??[];list.push({rank,offset:rank-below});wanted.set(bin,list);
  }
  if(!wanted.size)return out;
  const slot=new Int32Array(65536).fill(-1),fine:Uint32Array[]=[];
  for(const b of wanted.keys()){slot[b]=fine.length;fine.push(new Uint32Array(mask+1));}
  for(let i=0;i<n;i++){const s=slot[keys[i]>>>shift];if(s>=0)fine[s][keys[i]&mask]++;}
  for(const [b,list] of wanted){
    const f=fine[slot[b]];let low=0,seen=0;
    for(const {rank,offset} of list){while(seen+f[low]<=offset){seen+=f[low];low++;}out.set(rank,b*2**shift+low);}
  }
  return out;
}

/** The server tile's colour limits over the displayed window (2/98 percentiles,
 * log amplitude, symmetric signed, fixed phase), from the exact code order. */
export function windowLimits(kind:ScaleKind,segments:Segment[]):[number,number]{
  if(kind==='phase')return [-Math.PI,Math.PI];
  const select:Select=kind==='signed'?'magnitude':kind==='linear'?'finite':'positive';
  // dB order is power order, so the k-th dB value is the dB of the k-th power.
  const value=(key:number)=>kind==='linear'?floatOfBits(signedBits(key)):kind==='db'?10*Math.log10(floatOfBits(key)):floatOfBits(key);
  const all=selectedKeys(segments,select),n=all.length;
  // Both neighbours of each percentile, so one fine pass serves all of them.
  const qs=kind==='signed'?[98]:[2,98];
  const ranks=qs.flatMap(q=>{const v=(n-1)*(q/100),p=Math.floor(v);return v>=n-1?[n-1]:[p,p+1];});
  const keys=kthKeys(all,kind==='linear'?32:31,ranks);
  const kth=(k:number)=>value(keys.get(k)!);
  if(kind==='signed'){const limit=Math.max(n?numpyPercentile(n,98,kth):1,1e-12);return [-limit,limit];}
  if(kind==='amp'){
    if(!n)return [1,10];
    const lo=numpyPercentile(n,2,kth),hi=numpyPercentile(n,98,kth);return [lo,Math.max(hi,lo*1.01)];
  }
  if(!n)return [0,1];
  const lo=numpyPercentile(n,2,kth),hi=numpyPercentile(n,98,kth);
  return [lo,Math.max(hi,lo+Math.max(Math.abs(lo)*.01,1e-12))];
}

/** Cells with a finite visibility over the displayed window, from the strip
 * headers: the same count for every view, as the snapshot's valid fraction. */
export function windowValid(segments:Segment[]):number{
  let n=0;
  for(const {strip,pair,start,end} of segments){const F=strip.finite,base=pair*strip.count;for(let t=start;t<end;t++)n+=F[base+t];}
  return n;
}

/** RGBA words of the palette, then the missing colour, then the loading colour. */
export function colourWords(palette:number[][],missing:number[]):Uint32Array{
  const rgba=new Uint8ClampedArray((palette.length+2)*4);
  [...palette,missing,LOADING_RGB].forEach((rgb,i)=>{rgba.set(rgb,4*i);rgba[4*i+3]=255;});
  return new Uint32Array(rgba.buffer);
}

/** Column sources of one antenna: strip and pair per manifest chunk, or none
 * while loading. `rows`: the strip row drawn for each integration of the chunk
 * (a sketch); without it they are the strip's own. */
export type Source={strip:Strip;pair:number;rows?:Int32Array}|undefined;
/** Columns map to manifest rows (first + window sample); spans[2k], spans[2k+1]
 * bound the columns of chunk k. Manifests of other antenna sets with the same
 * saved times share the signature, so their pixels line up. */
export type Raster={columns:Int32Array;first:number;chunkOf:Int32Array;spans:Int32Array;start:number;end:number;signature:string};

export function manifestRaster(m:StripManifest):Raster{
  const window=m.times.slice(m.first),{columns,start,end}=timeRaster(window,m.integration_s);
  const chunkOf=new Int32Array(m.times.length),spans=new Int32Array(2*m.chunks.length);
  m.chunks.forEach((c,k)=>{chunkOf.fill(k,c.first,c.first+c.count);spans[2*k]=columns.length;});
  columns.forEach((sample,c)=>{if(sample<0)return;const k=chunkOf[m.first+sample];
    spans[2*k]=Math.min(spans[2*k],c);spans[2*k+1]=Math.max(spans[2*k+1],c+1);});
  return {columns,first:m.first,chunkOf,spans,start,end,signature:`${m.times.length}/${m.first}/${window[0]}/${window[window.length-1]}/${columns.length}`};
}

/** The raster drawn `width` device pixels wide: column c shows full-raster
 * column floor((c + 0.5) * R / width), the column that nearest-neighbour
 * scaling of the full raster (or of the tile) to that width shows. A width of
 * at least R returns the full raster. */
export function sampledRaster(r:Raster,width:number):Raster{
  const R=r.columns.length,W=Math.max(1,Math.floor(width));
  if(!(W<R))return r;
  const columns=new Int32Array(W),spans=new Int32Array(r.spans.length);
  for(let k=0;k<spans.length;k+=2)spans[k]=W;
  for(let c=0;c<W;c++){
    const sample=columns[c]=r.columns[Math.floor((c+.5)*R/W)];
    if(sample<0)continue;
    const k=r.chunkOf[r.first+sample];spans[2*k]=Math.min(spans[2*k],c);spans[2*k+1]=Math.max(spans[2*k+1],c+1);
  }
  return {...r,columns,spans,signature:`${r.signature}@${W}`};
}

/** Palette bins of all codes of one code table for one scale (kind, limits,
 * levels), for the latest LUT_LIMIT scales: 128 kB each, 32 MiB in all. A
 * waterfall paints one chunk at a time, so each paint reuses its panel's bins.
 * Kept at 32 MiB: with more live scales than this (All pairs of 23 or more
 * antennas, not phase, which fits as strips only at 6 h or less) every paint
 * misses, about 1 ms per miss against 0.1 ms per hit (3,072 channels). */
export const LUT_LIMIT=256;
const luts=new Map<string,Uint16Array>(),tableIds=new Map<CodeTable,number>();
export const lutCount=()=>luts.size;

/** Colour bin (of `n`) a one byte phase code is drawn as; `n` for no data. */
export const phaseBin=(code:number,levels:number,n:number)=>code===levels?n:Math.floor((2*code+1)*n/(2*levels));

/** Colour bin (of `n`) of a value exactly as science_array.colour_indices; `n` for no data. */
export function valueBin(kind:ScaleKind,[lo,hi]:[number,number],n:number){
  const llo=Math.log10(lo),lhi=Math.log10(hi),span=kind==='amp'?lhi-llo:hi-lo;
  return (v:number)=>{
    if(!Number.isFinite(v))return n;
    let x:number;
    // Float64 arithmetic on the float32 value, in the tile's order of operations.
    if(kind==='amp')x=(Math.log10(v>lo?v:lo)-llo)/span;  // log10(max(a, lo))
    else if(kind==='db'){if(!(v>0))return n;x=(10*Math.log10(v)-lo)/span;}
    else x=(v-lo)/span;
    // fmax(x, 0) maps NaN to 0, then fmin(x, 1); truncate; top value in the top bin.
    x=x>0?x:0;x=x<1?x:1;const b=(x*n)|0;return b<n?b:n-1;
  };
}
/** The bin of every code of a code table, computed once per table and scale. */
export function codeBins(t:CodeTable,kind:ScaleKind,limits:[number,number],n:number):Uint16Array{
  let id=tableIds.get(t);if(id===undefined){id=tableIds.size;tableIds.set(t,id);}
  const key=`${id}|${kind}|${limits[0]}|${limits[1]}|${n}`;let b=luts.get(key);
  if(b){luts.delete(key);luts.set(key,b);return b;}
  const bin=valueBin(kind,limits,n);
  b=new Uint16Array(65536);for(let c=0;c<65536;c++)b[c]=bin(t.values[c]);
  luts.set(key,b);while(luts.size>LUT_LIMIT)luts.delete(luts.keys().next().value!);
  return b;
}
/** The bin of every one byte phase code. */
export const phaseBins=(levels:number,n:number)=>Uint16Array.from({length:levels+1},(_,code)=>phaseBin(code,levels,n));

/** Colour bins exactly as science_array.colour_indices, for columns [c0, c1).
 * Returns palette indices (n = missing, n+1 = loading), channel-major rows. */
export function colourBins(r:Raster,m:StripManifest,sources:Source[],kind:ScaleKind,[lo,hi]:[number,number],n:number,c0:number,c1:number):Uint16Array{
  const C=m.freq_mhz.length,w=c1-c0,out=new Uint16Array(w*C),bin=valueBin(kind,[lo,hi],n);
  let phases:Uint16Array|undefined,levels=0;
  for(let c=c0;c<c1;c++){
    const j=c-c0,sample=r.columns[c];
    if(sample<0){for(let ch=0;ch<C;ch++)out[ch*w+j]=n;continue;}
    const row=r.first+sample,k=r.chunkOf[row],src=sources[k];
    if(!src){for(let ch=0;ch<C;ch++)out[ch*w+j]=n+1;continue;}
    const at=row-m.chunks[k].first,s=src.strip,T=s.count,N=s.cells,base=src.pair*C*T+(src.rows?src.rows[at]:at);
    if(kind==='phase'){
      if(s.bins8){
        const B=s.bins8;
        if(!phases||levels!==s.levels){levels=s.levels!;phases=phaseBins(levels,n);}
        for(let ch=0;ch<C;ch++)out[ch*w+j]=phases[B[base+ch*T]];
        continue;
      }
      const L=s.lanes!;
      for(let ch=0;ch<C;ch++){const i=base+ch*T,code=(L[i]<<8)|L[N+i];out[ch*w+j]=code===PHASE_MISSING?n:code;}
      continue;
    }
    if(s.codes){
      const codes=s.codes,lut=codeBins(s.tables![src.pair],kind,[lo,hi],n);
      for(let ch=0;ch<C;ch++)out[ch*w+j]=lut[codes[base+ch*T]];
      continue;
    }
    const F=s.floats!;
    for(let ch=0;ch<C;ch++)out[ch*w+j]=bin(F[base+ch*T]);
  }
  return out;
}

/** RGBA words for colour bins, into `out` (an ImageData buffer viewed as words). */
export function binPixels(bins:Uint16Array,colours:Uint32Array,out=new Uint32Array(bins.length)):Uint32Array{
  for(let i=0;i<bins.length;i++)out[i]=colours[bins[i]];return out;
}

/** Key shared by strips of one chunk position whatever their antenna set.
 * Memoised (FIFO, at most POSITION_MEMO_BYTES of strings): coverage and plans ask
 * for every chunk on each render, and URL parsing dominated a split load. All
 * pairs asks for about 1,200 strip URLs of 1 kB (URL and key) per window. */
export const POSITION_MEMO_BYTES=8<<20;
const positionMemo=new Map<string,string>();
let positionBytes=0;
export function positionKey(url:string){
  const known=positionMemo.get(url);if(known!==undefined)return known;
  const q=new URL(url,'http://strip/').searchParams;q.delete('inputs');q.delete('v');q.delete('pair');
  const key=[...q.entries()].sort(([a],[b])=>a<b?-1:a>b?1:0).map(([k,v])=>`${k}=${v}`).join('&');
  positionMemo.set(url,key);positionBytes+=2*(url.length+key.length);
  while(positionBytes>POSITION_MEMO_BYTES){
    const [u,k]=positionMemo.entries().next().value!;positionMemo.delete(u);positionBytes-=2*(u.length+k.length);
  }
  return key;
}
/** Bytes of strings held by the positionKey memo (tests). */
export const positionMemoBytes=()=>positionBytes;

/** Decoded strips in a byte-bounded LRU keyed by URL, indexed by chunk position. */
export class StripCache {
  entries=new Map<string,Strip>();bytes=0;private positions=new Map<string,Set<string>>();
  constructor(public limit:number){}
  /** A new byte limit; least recently used strips outside `keep` go until it holds. */
  resize(limit:number,keep:Set<string>){
    this.limit=limit;
    for(const key of [...this.entries.keys()]){if(this.bytes<=this.limit)break;if(!keep.has(key))this.remove(key);}
  }
  get(url:string){const s=this.entries.get(url);if(s){this.entries.delete(url);this.entries.set(url,s);}return s;}
  peek(url:string){return this.entries.get(url);}
  has(url:string){return this.entries.has(url);}
  /** Every cached strip of one position. */
  covering(position:string){return [...this.positions.get(position)??[]].map(u=>this.entries.get(u)!).filter(Boolean);}
  put(url:string,strip:Strip,keep:Set<string>){
    this.remove(url);this.entries.set(url,strip);this.bytes+=strip.bytes;
    const p=positionKey(url);if(!this.positions.has(p))this.positions.set(p,new Set());this.positions.get(p)!.add(url);
    for(const key of [...this.entries.keys()]){if(this.bytes<=this.limit)break;if(!keep.has(key)&&key!==url)this.remove(key);}
  }
  private remove(url:string){
    const old=this.entries.get(url);if(!old)return;
    this.entries.delete(url);this.bytes-=old.bytes;
    const p=positionKey(url),set=this.positions.get(p);set?.delete(url);if(set&&!set.size)this.positions.delete(p);
  }
}

/** Whether a cached strip of another antenna set holds this chunk's data: the
 * same source, row count and stamps. */
function sameSource(s:Strip,m:StripManifest,c:StripChunk){
  if(!c.source||s.source!==c.source||s.count!==c.count||s.times.length!==c.count)return false;
  for(let i=0;i<c.count;i++)if(s.times[i]!==m.times[c.first+i])return false;
  return true;
}

/** Which cached strip gives each selected antenna at each window chunk, and what is missing.
 * The chunk's own strip first; strips of other antenna sets at the same position
 * serve their antennas only when built from the same source and stamps. */
export function coverage(m:StripManifest,encoding:StripEncoding,selected:number[],cache:StripCache){
  const sources=new Map<number,Source[]>(selected.map(a=>[a,new Array(m.chunks.length).fill(undefined)]));
  const missing:number[][]=[];
  m.chunks.forEach((c,k)=>{
    const url=`${c.url}&encoding=${encoding}`,own=cache.peek(url);
    const strips=own?[own]:cache.covering(positionKey(url)).filter(s=>sameSource(s,m,c));
    const absent:number[]=[];
    for(const a of selected){
      const s=strips.find(s=>s.targets.includes(a));
      if(s)sources.get(a)![k]={strip:s,pair:s.targets.indexOf(a)};else absent.push(a);
    }
    missing.push(absent);
  });
  return {sources,missing};
}

type Sketch={table:StripManifest;chunkOf:Int32Array;rows:Int32Array[]};
const sketches=new WeakMap<StripManifest,Sketch>();
/** A table's sketch strips as a table of their own, with the sketch strip of
 * each full strip (`chunkOf`) and the sketch row nearest in time to each of its
 * integrations (`rows`). Undefined for a table without one. */
export function sketchOf(m:StripManifest):Sketch|undefined{
  if(!m.sketch?.chunks.length)return undefined;
  let s=sketches.get(m);
  if(!s){
    const {times,chunks}=m.sketch,chunkOf=new Int32Array(m.chunks.length),rows:Int32Array[]=[];
    let p=0;
    m.chunks.forEach((c,k)=>{
      // Both lists are in time order, and a full strip lies in one bucket.
      while(p+1<chunks.length&&times[chunks[p+1].first]<=m.times[c.first])p++;
      const own=chunks[p];chunkOf[k]=p;
      rows.push(Int32Array.from({length:c.count},(_,j)=>{
        const t=m.times[c.first+j];let best=0;
        for(let i=1;i<own.count;i++)if(Math.abs(times[own.first+i]-t)<Math.abs(times[own.first+best]-t))best=i;
        return best;
      }));
    });
    s={table:{...m,id:`${m.id}|sketch`,times,chunks,first:0,sketch:undefined,sampled:true},chunkOf,rows};sketches.set(m,s);
  }
  return s;
}

/** Window segments of one antenna, from its column sources. */
export function segmentsOf(m:StripManifest,sources:Source[]):Segment[]{
  const out:Segment[]=[];
  m.chunks.forEach((c,k)=>{const s=sources[k];if(!s)return;
    const start=Math.max(0,m.first-c.first);if(start<c.count)out.push({strip:s.strip,pair:s.pair,start,end:c.count});});
  return out;
}

/** Prefetch pacing: start only after `idleMs` without foreground work, and
 * only while the prefetch wire bytes of the last minute are under `bytesPerMinute`. */
export type PrefetchPacing={idleMs:number;bytesPerMinute:number;now?:()=>number;schedule?:(run:()=>void,ms:number)=>void};
/** Foreground requests of whichever page is shown: `busy` while any runs,
 * `last` the time (pacing clock) the latest one started or finished. */
export type Activity={busy:()=>boolean;last:()=>number};
/** Waits before a failed strip is tried again (ms); the last one repeats. */
export const STRIP_RETRY_MS=[5_000,15_000,30_000,60_000];

/** Joined downloads: one request for several strips. `size` is how many strips
 * the request that starts with `url` may hold, `same` whether two strips can
 * share one (0 and false until joining works in this browser). `load` hands
 * each strip to `arrived` as it comes and settles when the request ends; the
 * strips it did not bring are asked for one by one. */
export type StripGroups={size:(url:string)=>number;same:(a:string,b:string)=>boolean;
  load:(urls:string[],signal:AbortSignal,background:boolean,origin:string,arrived:(url:string,strip:Strip)=>void)=>Promise<void>};

/** Where strips download (the page's other loopback name, extra tunnels): '' is
 * the page's own origin. `of` picks a URL's origin, `live` lists the extra ones
 * (a joined request takes the one with the most free connections); `limit` is an extra origin's foreground concurrency and
 * `total` the foreground concurrency over all origins; `fault` records a failed
 * download on an extra origin and returns true when the strip should be tried
 * on the page's origin at once; `ok` records a success there. */
export type StripOrigins={of:(url:string)=>string;live?:()=>string[];limit:(origin:string)=>number;total:number;fault:(origin:string,error:Error)=>boolean;ok:(origin:string)=>void};

/** Concurrency-limited strip downloads: foreground first, then at most one
 * background prefetch. A hidden tab starts no download; requests already
 * running complete. Prefetch starts only after the page (and, with `activity`,
 * whichever page is shown) has had no foreground work for the pacing idle time,
 * the last minute's prefetch bytes are under the pacing cap and the strip fits
 * the cache without eviction. Prefetch reads outside strips (`track`) share the
 * one background connection. A running prefetch is never aborted for a pause.
 * A failed strip is tried again after the STRIP_RETRY_MS backoff, unless
 * `retryable` says it needs a new table. With `origins`, each origin has its own
 * foreground limit (`concurrency` for the page's origin) in the same priority
 * order, under one total; the background connection, pacing and byte cap stay
 * global. A strip whose extra origin fails goes back to the page's origin at
 * once when `origins.fault` says so. With `groups`, neighbours in the order that
 * can share a request do; concurrency then counts requests, not strips. `flow`
 * lowers the total to what the link carries (LinkFlow). */
type StripRequest={controller:AbortController;background:boolean;origin:string;urls:Set<string>;at:number;wire:number};
export class StripLoader {
  /** Every strip on its way and the request that brings it. */
  private pending=new Map<string,StripRequest>();
  private foreground:string[]=[];private background:string[]=[];private quietFrom=Infinity;
  /** Failures: attempts so far and the earliest retry (ms clock; Infinity: none). */
  private failed=new Map<string,{error:Error;attempts:number;at:number}>();
  /** Strips sent back to the page's origin after a fault elsewhere; at most the wanted strips. */
  private home=new Set<string>();
  /** Strips a joined request did not bring: asked for by themselves. */
  private alone=new Set<string>();
  private busy=false;private stopped=false;private lastForeground=-Infinity;private reads=0;private cap=Infinity;
  private spent:{at:number;bytes:number}[]=[];private wake:number|null=null;
  constructor(private cache:StripCache,private load:(url:string,signal:AbortSignal,background:boolean,origin:string)=>Promise<Strip>,private changed:(url:string)=>void,
    private options:{concurrency:number;quiet?:number;prefetch:boolean;paused:()=>boolean;unseen?:()=>boolean;elsewhere?:()=>boolean;estimate:(url:string)=>number;keep:()=>Set<string>;
      flow?:LinkFlow;pacing?:PrefetchPacing;retryable?:(error:Error)=>boolean;activity?:Activity;origins?:StripOrigins;groups?:StripGroups}){}
  private now(){return this.options.pacing?.now?.()??Date.now();}
  private originOf(url:string){return this.home.has(url)?'':this.options.origins?.of(url)??'';}
  private limit(origin:string){return origin?this.options.origins?.limit(origin)??0:this.options.concurrency;}
  /** Ordered foreground and background wants. Requests no longer wanted are
   * cancelled, or with `abort` false left to complete into the cache. From
   * `quietFrom` on the foreground is for views not open yet: it starts only while
   * the page reads nothing else, and at most `quiet` requests run then, so
   * little is queued ahead of the reply to the next click. On another page
   * (`elsewhere`) they run one at a time and wait for every read of that page. */
  plan(foreground:string[],background:string[],abort=true,quietFrom=Infinity){
    this.foreground=foreground;this.background=background;this.quietFrom=quietFrom;
    const wanted=new Set([...foreground,...background]);
    if(abort)for(const p of this.requests)if(![...p.urls].some(u=>wanted.has(u)))p.controller.abort();
    for(const url of this.failed.keys())if(!wanted.has(url))this.failed.delete(url);
    for(const set of [this.home,this.alone])for(const url of set)if(!wanted.has(url))set.delete(url);
    for(const url of foreground){const p=this.pending.get(url);if(p)p.background=false;}
    this.pump();
  }
  /** Abort the requests running on `origin` (a retired extra port); they start
   * again where `origins.of` now sends them. */
  leave(origin:string){
    if(!origin)return;
    for(const p of this.requests)if(p.origin===origin){p.controller.abort();for(const url of p.urls)this.pending.delete(url);}
    this.pump();this.changed('');
  }
  private get requests(){return [...new Set(this.pending.values())];}
  /** Running requests per origin. */
  activeOn(origin:string){return this.requests.filter(p=>p.origin===origin).length;}
  /** Most foreground strips at once over all origins (All pairs: MATRIX_CONCURRENCY);
   * running ones over a lowered cap complete. */
  setCap(cap:number){if(cap!==this.cap){this.cap=cap;this.pump();}}
  /** External foreground work (page snapshot or manifest reads) also pauses prefetch. */
  setBusy(busy:boolean){if(busy!==this.busy){if(this.busy)this.lastForeground=this.now();this.busy=busy;this.pump();}}
  /** Last error among failed `urls`. */
  failure(urls:string[]){return urls.map(u=>this.failed.get(u)?.error).find(Boolean);}
  isPending(url:string){return this.pending.has(url);}
  /** Try every failed strip again now. */
  retry(){this.failed.clear();this.pump();}
  /** Forget the failures `which` selects: their strips are asked for again when next wanted. */
  forget(which:(error:Error)=>boolean){for(const [url,f] of this.failed)if(which(f.error))this.failed.delete(url);this.pump();}
  /** Make the failures that `which` selects due now; the backoff keeps its count. */
  retryFailures(which:(error:Error)=>boolean=()=>true){
    const now=this.now();
    for(const f of this.failed.values())if(which(f.error)&&(this.options.retryable?.(f.error)??true))f.at=now;
    this.pump();
  }
  stop(){this.stopped=true;for(const p of this.pending.values())p.controller.abort();this.pending.clear();}
  get active(){return this.requests.length;}
  /** Background strips and tracked prefetch reads running now. */
  get backgroundActive(){return this.requests.filter(p=>p.background).length+this.reads;}
  private get foregroundActive(){return this.requests.filter(p=>!p.background).length;}
  /** Prefetch wire bytes over the last minute. */
  get recentPrefetchBytes(){const since=this.now()-60_000;this.spent=this.spent.filter(e=>e.at>since);return this.spent.reduce((a,e)=>a+e.bytes,0);}
  /** Prefetch bytes read outside strips (tables, snapshot) count against the cap. */
  spend(bytes:number){this.spent.push({at:this.now(),bytes});}
  /** A prefetch read outside strips: it holds the background connection until it settles. */
  track<T>(read:Promise<T>):Promise<T>{
    this.reads++;
    return read.finally(()=>{this.reads--;if(!this.stopped){this.changed('');this.pump();}});
  }
  private start(urls:string[],background:boolean,origin:string,quiet=background){
    const controller=new AbortController(),request:StripRequest={controller,background,origin,urls:new Set(urls),at:this.now(),wire:0},{groups,flow}=this.options;
    flow?.asked(request.at);
    for(const url of urls)this.pending.set(url,request);
    const release=(url:string)=>{request.urls.delete(url);if(this.pending.get(url)===request)this.pending.delete(url);};
    const arrived=(url:string,strip:Strip)=>{
      const wire=strip.wire??strip.bytes;
      flow?.arrived(this.now(),wire,request.at,!request.wire);request.wire+=wire;
      if(controller.signal.aborted||!request.urls.has(url))return;
      if(origin)this.options.origins?.ok(origin);
      if(request.background)this.spend(wire);
      this.failed.delete(url);this.home.delete(url);this.alone.delete(url);this.cache.put(url,strip,this.options.keep());
      // No longer on its way: a new plan must not cut the reply that brought it.
      release(url);this.changed(url);
    };
    const joined=groups&&this.joinable(urls[0]);
    const read=joined?groups.load(urls,controller.signal,quiet,origin,arrived)
      :this.load(urls[0],controller.signal,quiet,origin).then(strip=>arrived(urls[0],strip));
    void read.then(()=>{if(request.urls.size)throw new Error('Waterfall strips missing from a joined reply');}).catch(e=>{
      const missing=[...request.urls];
      if(controller.signal.aborted||!missing.length)return;
      // A transport failure on an extra origin: the page's origin next, at once.
      if(origin&&this.options.origins?.fault(origin,e as Error)){for(const u of missing){this.home.add(u);if(joined)this.alone.add(u);}return;}
      if(joined){for(const u of missing)this.alone.add(u);return;}
      const url=urls[0],error=e as Error,attempts=(this.failed.get(url)?.attempts??0)+1;
      const at=this.options.retryable?.(error)??true?this.now()+STRIP_RETRY_MS[Math.min(attempts,STRIP_RETRY_MS.length)-1]:Infinity;
      this.failed.set(url,{error,attempts,at});
    }).finally(()=>{
        for(const url of [...request.urls])release(url);
        flow?.ended(request.wire,this.requests.length);
        if(!request.background)this.lastForeground=this.now();
        if(!this.stopped){this.changed(urls[0]);this.pump();}
      });
  }
  private joinable(url:string){return !!this.options.groups?.size(url)&&!this.alone.has(url);}
  /** The strips to ask for with `list[from]`: the next open ones that can share its request. */
  private group(list:string[],from:number,now:number,to=list.length){
    const first=list[from],out=[first],groups=this.options.groups;
    if(!groups||!this.joinable(first))return out;
    const size=groups.size(first);
    for(let i=from+1;i<Math.min(to,list.length)&&out.length<size;i++){
      const url=list[i];if(!this.open(url,now))continue;
      if(!this.joinable(url)||!groups.same(first,url))break;
      out.push(url);
    }
    return out;
  }
  /** Pump and notify again at `at` (ms clock), once. */
  private later(at:number){
    if(this.wake!==null&&this.wake<=at)return;
    this.wake=at;
    const schedule=this.options.pacing?.schedule??((run:()=>void,ms:number)=>{setTimeout(run,ms);});
    schedule(()=>{if(this.wake===at&&!this.stopped){this.wake=null;this.pump();this.changed('');}},Math.max(0,at-this.now()));
  }
  private open(url:string,now:number){
    const f=this.failed.get(url);
    return !this.cache.has(url)&&!this.pending.has(url)&&!(f&&f.at>now);
  }
  /** Earliest time a new prefetch may start (ms clock); Infinity while
   * foreground work, a hidden tab or a running prefetch holds it. */
  private prefetchAt(now:number){
    const foregroundWork=this.busy||this.foregroundActive>0||this.foreground.some(u=>this.open(u,now))||!!this.options.activity?.busy();
    if(foregroundWork)this.lastForeground=now;
    if(foregroundWork||this.options.paused()||!this.options.prefetch||this.backgroundActive>=1)return Infinity;
    const pacing=this.options.pacing;
    if(!pacing)return now;
    const last=Math.max(this.lastForeground,this.options.activity?.last()??-Infinity);
    // Nobody can click in a tab that is not seen.
    if(now-last<pacing.idleMs&&!this.options.unseen?.())return last+pacing.idleMs;
    if(this.recentPrefetchBytes>=pacing.bytesPerMinute)return this.spent[0].at+60_000;
    return now;
  }
  /** Whether other prefetch work (a table read) may start now under the same
   * rules; if it must wait, the loader notifies when the wait ends. */
  prefetchReady(){
    if(this.stopped)return false;
    const now=this.now(),at=this.prefetchAt(now);
    if(at>now&&at<Infinity)this.later(at);
    return at<=now;
  }
  pump(){
    if(this.stopped)return;
    const now=this.now();
    if(!this.options.paused()){
      // Each origin takes the first open strips assigned to it, in priority order, up to the total.
      const {origins,concurrency,flow}=this.options,active=new Map<string,number>(),most=Math.min(origins?.total??concurrency,this.cap,flow?.limit()??Infinity);
      const room=(origin:string)=>this.limit(origin)-(active.get(origin)??0);
      let total=0;const elsewhere=!!this.options.elsewhere?.(),quietly=elsewhere?1:this.options.quiet??most;
      for(const p of this.requests)if(!p.background){active.set(p.origin,(active.get(p.origin)??0)+1);total++;}
      for(let i=0;i<this.foreground.length&&total<most;i++){
        const url=this.foreground[i];
        if(!this.open(url,now))continue;
        const quiet=i>=this.quietFrom;
        if(quiet&&(this.busy||total>=quietly||elsewhere&&this.options.activity?.busy()))break;
        const origin=this.joinable(url)?['',...origins?.live?.()??[]].reduce((a,b)=>room(b)>room(a)?b:a):this.originOf(url);
        if(room(origin)<=0)continue;
        active.set(origin,(active.get(origin)??0)+1);total++;this.start(this.group(this.foreground,i,now,quiet?undefined:this.quietFrom),false,origin,quiet);
      }
    }
    // Next retry of a failure still wanted.
    const wanted=new Set([...this.foreground,...this.background]);
    let retry=Infinity;
    for(const [url,f] of this.failed)if(f.at>now&&f.at<retry&&wanted.has(url))retry=f.at;
    if(retry<Infinity)this.later(retry);
    // Paused: no new prefetch starts; one already running completes.
    const at=this.prefetchAt(now);
    if(at>now){if(at<Infinity)this.later(at);return;}
    const next=this.background.findIndex(u=>this.open(u,now));
    if(next<0)return;
    const urls=this.group(this.background,next,now);
    while(urls.length&&this.cache.bytes+urls.reduce((n,u)=>n+this.options.estimate(u),0)>this.cache.limit)urls.pop();
    if(urls.length)this.start(urls,true,this.joinable(urls[0])?'':this.originOf(urls[0]));
  }
}

/** Strip tables by URL: at most `limit` held and `limit` failures remembered.
 * A failed read is tried again once `errorMs` has passed (on the next `want`),
 * and `changed` runs then so users ask again. A failure `kept` accepts (a
 * refused request) stays until it is cleared or forgotten. Reads are abortable. */
export class StripTables {
  private held=new Map<string,StripManifest>();private errors=new Map<string,{error:Error;until:number}>();
  private reads=new Map<string,AbortController>();
  constructor(private read:(url:string,signal:AbortSignal)=>Promise<StripManifest>,private changed:()=>void,
    private options:{limit:number;errorMs:number;now?:()=>number;schedule?:(run:()=>void,ms:number)=>void;kept?:(e:Error)=>boolean}){}
  private kept(e:Error){return !!this.options.kept?.(e);}
  private now(){return this.options.now?.()??Date.now();}
  get(url:string){return this.held.get(url);}
  error(url:string){const e=this.errors.get(url);return e&&e.until>this.now()?e.error:undefined;}
  reading(url:string){return this.reads.has(url);}
  get size(){return {held:this.held.size,errors:this.errors.size,reads:this.reads.size};}
  want(url:string){
    if(this.held.has(url)||this.reads.has(url)||this.error(url))return;
    const controller=new AbortController();this.reads.set(url,controller);this.errors.delete(url);this.changed();
    this.read(url,controller.signal).then(m=>{
      if(controller.signal.aborted)return;
      this.held.set(url,m);
      while(this.held.size>this.options.limit)this.held.delete(this.held.keys().next().value!);
    }).catch(e=>{
      if(controller.signal.aborted)return;
      const kept=this.kept(e as Error);
      this.errors.set(url,{error:e as Error,until:kept?Infinity:this.now()+this.options.errorMs});
      while(this.errors.size>this.options.limit)this.errors.delete(this.errors.keys().next().value!);
      if(kept)return;
      const schedule=this.options.schedule??((run:()=>void,ms:number)=>{setTimeout(run,ms);});
      schedule(()=>{if(!controller.signal.aborted)this.changed();},this.options.errorMs);
    }).finally(()=>{if(this.reads.get(url)===controller)this.reads.delete(url);if(!controller.signal.aborted)this.changed();});
  }
  /** Drop one table (and its failure) so the next `want` reads it again. */
  forget(url:string){this.held.delete(url);this.errors.delete(url);}
  /** Let failed reads run again at the next `want`; `passing` keeps the kept ones. */
  clearErrors(passing=false){for(const [url,e] of this.errors)if(!passing||!this.kept(e.error))this.errors.delete(url);}
  /** Let only the kept failures run again (another view). */
  forgetKept(){for(const [url,e] of this.errors)if(this.kept(e.error))this.errors.delete(url);}
  /** Cancel every running read. */
  abort(){for(const c of this.reads.values())c.abort();this.reads.clear();}
}
