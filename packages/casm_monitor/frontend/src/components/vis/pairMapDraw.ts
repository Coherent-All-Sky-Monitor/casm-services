/** Pixels of the All pairs map: where cells stand, how samples become colours or a line. */
import {magnitudeOf,LOG_UNIT_DB,MISSING,NEGATIVE,PHASE_BINS,type Lookup,type PairQuantity,type Sheet,type SpectrumSource} from '../../lib/pairMap';

/** The part of the matrix on screen, in CSS pixels: a cell is `cw` x `ch`, and
 * the matrix is moved left and up by `x`, `y`. */
export type MapFrame={n:number;width:number;height:number;cw:number;ch:number;x:number;y:number};
export type MapPlace={zoom:number;x:number;y:number};
/** At zoom 1 the whole triangle fills the plot. The middle of the view stays on
 * or above the diagonal, so a zoomed view always shows pairs. */
export function frameOf(n:number,width:number,height:number,place:MapPlace):MapFrame{
  const cw=width/n*place.zoom,ch=height/n*place.zoom;
  const inX=(v:number)=>Math.max(0,Math.min(cw*n-width,v)),inY=(v:number)=>Math.max(0,Math.min(ch*n-height,v));
  let x=inX(place.x),y=inY(place.y);
  const col=(x+width/2)/cw,row=(y+height/2)/ch;
  if(row>col){const middle=(row+col)/2;x=inX(middle*cw-width/2);y=inY(middle*ch-height/2);}
  return {n,width,height,cw,ch,x,y};
}
/** Largest zoom: one native channel per device pixel of a cell's height. */
export const zoomLimit=(n:number,height:number,ratio:number,channels:number)=>Math.max(1,channels/ratio/(height/n));
/** Zoom by `factor` with the point (px, py) of the plot held in place. */
export function zoomAt(f:MapFrame,place:MapPlace,factor:number,px:number,py:number,most:number):MapPlace{
  const zoom=Math.max(1,Math.min(most,place.zoom*factor)),k=zoom/place.zoom;
  const next=frameOf(f.n,f.width,f.height,{zoom,x:(f.x+px)*k-px,y:(f.y+py)*k-py});
  return {zoom,x:next.x,y:next.y};
}
/** The cell under a point of the plot, or null below the diagonal. */
export function cellAt(f:MapFrame,px:number,py:number){
  const col=Math.floor((px+f.x)/f.cw),row=Math.floor((py+f.y)/f.ch);
  return row>=0&&col<f.n&&row<=col&&px>=0&&py>=0&&px<f.width&&py<f.height?{row,col}:null;
}
/** Device pixels between cells. */
export const gapOf=(cell:number,ratio:number)=>cell>=60?Math.round(4*ratio):cell>=8?Math.max(1,Math.round(ratio)):cell*ratio>=4?1:0;
export type CellBox={row:number;col:number;left:number;top:number;width:number;height:number};
/** Cells of the upper triangle on screen, in device pixels of the plot; from the middle of the view outwards. */
export function cellsOn(f:MapFrame,ratio:number):CellBox[]{
  const out:CellBox[]=[],gx=gapOf(Math.min(f.cw,f.ch),ratio);
  const edge=(k:number,size:number,at:number)=>Math.round((k*size-at)*ratio);
  const r1=Math.min(f.n-1,Math.floor((f.y+f.height)/f.ch)),c1=Math.min(f.n-1,Math.floor((f.x+f.width)/f.cw));
  for(let row=Math.floor(f.y/f.ch);row<=r1;row++){
    const top=edge(row,f.ch,f.y),height=edge(row+1,f.ch,f.y)-top-gx;
    for(let col=Math.max(row,Math.floor(f.x/f.cw));col<=c1;col++){
      const left=edge(col,f.cw,f.x),width=edge(col+1,f.cw,f.x)-left-gx;
      if(left<f.width*ratio&&top<f.height*ratio&&left+width>0&&top+height>0)out.push({row,col,left,top,width,height});
    }
  }
  return out;
}
export function fromMiddle(cells:CellBox[],f:MapFrame,ratio:number){
  const x=f.width*ratio/2,y=f.height*ratio/2,d=(c:CellBox)=>((c.left+c.width/2-x)/c.width)**2+((c.top+c.height/2-y)/c.height)**2;
  return cells.map(c=>[d(c),c] as const).sort((a,b)=>a[0]-b[0]).map(([,c])=>c);
}

// -- scales ------------------------------------------------------------------
/** `pair`: each pair against its own median; `absolute`: counts. */
export type MapScale='pair'|'absolute';
/** Range of the drawn numbers: dB for |V|, a ratio or counts for Real and Imag, radians for phase. */
export type MapRange=[number,number];
/** dB (10 log10 |V|) of one log unit. */
const UNIT=LOG_UNIT_DB/2;
/** The number drawn for a sample: `middle`, the pair's median code, or 0 for the absolute scale. */
export function drawnValue(q:PairQuantity,code:number,middle:number,conjugate:boolean):number|null{
  if(code===MISSING)return null;
  if(q==='phase'){const a=((code-.5)/PHASE_BINS*2-1)*Math.PI;return conjugate?-a:a;}
  const m=code&0x7fff;
  if(q==='amp')return m===1?-Infinity:middle?(m-middle)*UNIT:-20+(m-2)*UNIT;
  const v=(middle?magnitudeOf(m)/magnitudeOf(middle):magnitudeOf(m))*(code&NEGATIVE?-1:1);
  return conjugate&&q==='imag'?-v:v;
}
/** Range for the pairs on screen from some of their samples: the 2nd to 98th
 * percentile (99.5th for lines, so spikes keep their height), in round steps. */
export function rangeOf(q:PairQuantity,values:number[],line:boolean):MapRange{
  if(q==='phase')return [-Math.PI,Math.PI];
  const v=values.filter(Number.isFinite).sort((a,b)=>a-b);if(!v.length)return q==='amp'?[-10,10]:[-1,1];
  const at=(p:number)=>v[Math.min(v.length-1,Math.max(0,Math.round(p*(v.length-1))))];
  if(q==='amp'){const lo=Math.floor(at(line?.005:.02)*2)/2,hi=Math.ceil(at(line?.995:.98)*2)/2;return [lo,Math.max(hi,lo+1)];}
  const most=Math.max(Math.abs(at(.02)),Math.abs(at(.98)))||1,digit=10**Math.floor(Math.log10(most)),top=Math.ceil(most/digit*2)/2*digit;return [-top,top];
}

/** Colour of every code: `words[code - middle + shift]` for log codes, `words[code]` for phase. */
export type Ramp={words:Uint32Array;negative:Uint32Array;shift:number;missing:number};
const CODES=0x4000;
/** `palette`: RGBA words. One table serves every pair, as they differ only in `middle`. */
export function rampOf(q:PairQuantity,scale:MapScale,[lo,hi]:MapRange,palette:Uint32Array,missing:number,conjugate:boolean):Ramp{
  const n=palette.length,colour=(v:number)=>palette[Math.max(0,Math.min(n-1,Math.floor((v-lo)/(hi-lo)*n)))];
  if(q==='phase'){
    const words=new Uint32Array(PHASE_BINS+1);words[0]=missing;
    for(let c=1;c<=PHASE_BINS;c++)words[c]=colour(drawnValue(q,c,0,conjugate)!);
    return {words,negative:words,shift:0,missing};
  }
  const shift=scale==='pair'?CODES:0,words=new Uint32Array(CODES+shift),negative=q==='amp'?words:new Uint32Array(CODES+shift);
  for(let k=0;k<words.length;k++){
    const d=k-shift;
    if(q==='amp'){words[k]=colour(shift?d*UNIT:-20+(d-2)*UNIT);continue;}
    const v=shift?10**(d*LOG_UNIT_DB/20):magnitudeOf(Math.max(2,d)),s=conjugate&&q==='imag'?-1:1;
    words[k]=colour(s*v);negative[k]=colour(-s*v);
  }
  return {words,negative,shift,missing};
}
/** Draw the looked-up samples of one pair at (left, top) of an image `stride` pixels wide. */
export function drawCell(out:Uint32Array,stride:number,left:number,top:number,look:Lookup,sheets:Sheet[],pair:number,ramp:Ramp,middle:number,loading:number){
  const {width,height,sheet,offset}=look,bases=sheets.map(s=>s.slots.get(pair)!*s.stride),{words,negative,shift,missing}=ramp;
  const phase=!shift&&words===negative&&words.length===PHASE_BINS+1,add=phase?0:shift-(shift?middle:0);
  for(let y=0,i=0;y<height;y++)for(let x=0,o=(top+y)*stride+left;x<width;x++,i++,o++){
    const s=sheet[i];
    if(!s){out[o]=loading;continue;}
    if(s===255){out[o]=missing;continue;}
    const code=sheets[s-1].data[bases[s-1]+offset[i]];
    out[o]=code===MISSING?missing:phase?words[code]:(code&NEGATIVE?negative:words)[(code&0x7fff)+add];
  }
}
/** Draw one spectrum in a cell: every channel, as a line through the lowest and
 * highest value of each pixel column (phase as points). (x0, y0): the cell's
 * corner of the drawn part, which is width x height of a full.w x full.h cell. */
export function drawSpectrum(out:Uint32Array,stride:number,left:number,top:number,width:number,height:number,cell:{x0:number;y0:number;w:number;h:number},
  source:SpectrumSource,sheets:Sheet[],pair:number,q:PairQuantity,middle:number,conjugate:boolean,[lo,hi]:MapRange,band:[number,number],ink:number,thick:number){
  const {channels,sheet,offset}=source,bases=sheets.map(s=>s.slots.get(pair)!*s.stride);
  // Frequency grows to the right, so channels run from the right (they are saved from the highest frequency down).
  const xOf=(c:number)=>Math.floor((1-(c+.5-band[0])/(band[1]-band[0]))*cell.w)-cell.x0,yOf=(v:number)=>Math.round((1-(v-lo)/(hi-lo))*(cell.h-1))-cell.y0;
  const put=(x:number,a:number,b:number)=>{
    const from=Math.max(0,Math.min(a,b)),to=Math.min(height-1,Math.max(a,b)+thick-1);
    for(let xx=Math.max(0,x);xx<Math.min(width,x+(q==='phase'?thick:1));xx++)for(let y=from;y<=to;y++)out[(top+y)*stride+left+xx]=ink;
  };
  let lastX=NaN,lastY=NaN;
  for(let k=channels.length-1;k>=0;k--){
    const s=sheet[k],v=drawnValue(q,sheets[s].data[bases[s]+offset[k]],middle,conjugate);
    if(v===null){lastX=NaN;continue;}
    const x=xOf(channels[k]),y=yOf(Math.max(lo-(hi-lo),Math.min(hi+(hi-lo),v)));
    if(q==='phase'||Number.isNaN(lastX))put(x,y,y);
    else if(x===lastX)put(x,lastY,y);
    else for(let xx=lastX+1,from=lastY;xx<=x;xx++){const to=Math.round(lastY+(y-lastY)*(xx-lastX)/(x-lastX));put(xx,from,to);from=to;}
    lastX=x;lastY=y;
  }
}

/** At most `most` ticks at round steps (1, 2 or 5 times a power of ten). */
export function roundTicks(lo:number,hi:number,most:number){
  if(most<1||!(hi>lo))return [];
  for(let power=10**Math.floor(Math.log10((hi-lo)/most)),k=0;;k++){
    const step=[1,2,5][k%3]*power*10**Math.floor(k/3),first=Math.ceil(lo/step-1e-9),last=Math.floor(hi/step+1e-9);
    if(last-first+1<=most)return Array.from({length:last-first+1},(_,i)=>Number(((first+i)*step).toPrecision(12)));
  }
}
