import {positionKey,stripEncoding,type StripEncoding,type StripManifest} from '../../lib/visibilityStrips';
import {newestChunks,type Revision} from './stripWaterfallModel';
import {MATRIX_STRIP_BYTES} from './stripSettings';
import type {NightEstimator,NightWindow} from './nightTemplate';
import type {DelayModel} from './delayModel';

/** All pairs from cross strips. With antennas in matrix order, column j of the
 * upper triangle is the cross strip table with reference order[j] and rows
 * order[0..j]: V(row, column), the column's own autocorrelation last (the
 * reference autocorrelation of a cross view). Tables of the page's cross view
 * with the same reference hold the same `source`, so their strips serve the column. */
export type MatrixColumn={reference:number;rows:number[]};
export const matrixColumns=(order:number[]):MatrixColumn[]=>order.map((reference,j)=>({reference,rows:order.slice(0,j+1)}));

/** Decoded bytes per strip cell: format 2 and 3 codes 2 B (phase 1 B), format 1 float32 4 B (phase 2 B). */
export const cellBytes=(encoding:StripEncoding,format=3)=>(encoding==='phase'?1:2)*(format>=2?1:2);

/** Decoded strip bytes of a matrix of `n` antennas: n(n+1)/2 pairs x channels x rows x bytes per cell. */
export const matrixBytes=(n:number,channels:number,rows:number,bytes:number)=>n*(n+1)/2*channels*rows*bytes;

/** Whether the matrix fits `limit` bytes; if not, the most antennas that do. */
export function matrixFit(n:number,channels:number,rows:number,bytes:number,limit:number){
  const need=matrixBytes(n,channels,rows,bytes);
  let antennas=n;while(antennas>1&&matrixBytes(antennas,channels,rows,bytes)>limit)antennas--;
  return {fits:need<=limit,need,antennas};
}

/** A table's first strip can start up to one strip (8 integrations) before the window. */
export const STRIP_ROWS=8;
/** The Rolling window control's choices (h). */
export const WINDOW_HOURS=[0.5,2,6,24];
/** Strip rows of All pairs for a snapshot of `samples` integrations: the same
 * count whether or not a table is read, so the page and the hook agree. */
export const matrixRows=(samples:number)=>samples+STRIP_ROWS;

/** Choices the controls offer that bring the matrix within `limit`: fewer
 * antennas, the longest offered shorter window (rows taken as proportional to
 * the window), and Phase (1 B per cell) when the quantity is not phase. */
export function matrixChoices(n:number,channels:number,samples:number,hours:number,encoding:StripEncoding,limit:number,format=3){
  const bytes=cellBytes(encoding,format),out:string[]=[];
  const fit=matrixFit(n,channels,matrixRows(samples),bytes,limit);
  if(fit.antennas>=2)out.push(`${fit.antennas} antennas or fewer`);
  const window=WINDOW_HOURS.filter(h=>h<hours).reverse().find(h=>matrixBytes(n,channels,matrixRows(Math.ceil(samples*h/hours)),bytes)<=limit);
  if(window!==undefined)out.push(`a ${hoursLabel(window)} window`);
  if(encoding!=='phase'&&matrixBytes(n,channels,matrixRows(samples),cellBytes('phase',format))<=limit)out.push('Phase');
  return out;
}
const hoursLabel=(h:number)=>h<1?`${Math.round(h*60)} min`:`${h} h`;
const anyOf=(items:string[])=>items.length<2?items.join(''):`${items.slice(0,-1).join(', ')}, or ${items[items.length-1]}`;

/** What All pairs needs of the page's snapshot and controls. */
export type MatrixCandidate={data:{reference:string;t1:number;freq_mhz:number[];samples:number};quantity:string;hours:string;band:number[];
  night?:boolean;nightEstimator?:NightEstimator;nightWindow?:NightWindow;delayModel?:DelayModel};

/** Whether All pairs of `n` antennas for this snapshot fits `limit` bytes as
 * strips of `format` (2 until a table says otherwise), and if not, what would.
 * PairMatrix asks this before choosing strips, so no table is read to decide. */
export function matrixFitOf(c:MatrixCandidate,n:number,format=3,limit=MATRIX_STRIP_BYTES){
  const encoding=stripEncoding('cross',c.quantity),hours=Number(c.hours),channels=c.data.freq_mhz.length;
  const fit=matrixFit(n,channels,matrixRows(c.data.samples),cellBytes(encoding,format),limit);
  return {...fit,hours,choices:fit.fits?[]:matrixChoices(n,channels,c.data.samples,hours,encoding,limit,format)};
}

/** PairMatrix's line above a matrix drawn from server tiles because its strips
 * would not fit; '' when nothing the controls offer would fit. */
export function matrixTileNote(n:number,hours:number,choices:string[]){
  return `${n} antennas over ${hoursLabel(hours)} is drawn from full pictures, which is slow on a tunnel.`
    +(choices.length?` ${anyOf(choices)} loads strip by strip.`:'');
}

/** Plain message for a strip matrix over the limit once a table shows a wider strip format. */
export function matrixLimitMessage(n:number,hours:number,need:number,limit:number,choices:string[]){
  const mb=(b:number)=>Math.round(b/1e6).toLocaleString('en-US');
  return `All pairs of ${n} antennas over ${hoursLabel(hours)} needs ${mb(need)} MB of waterfall data in this tab, over the ${mb(limit)} MB limit.`
    +(choices.length?` ${anyOf(choices)} fits.`:'');
}

/** Whether All pairs shows the column tables of `target` in place of `shown`.
 * Per column, `mks` holds the read table's revision key (undefined while
 * unread) and `failed` whether its read failed. A first load shows each column
 * as its table arrives. Another matrix (antennas, quantity, window length)
 * keeps the drawn one until every table is read or failed, then fills in;
 * fully held, it waits for its limits (`ready`). More tables of the drawn
 * window show at once; a new window of the same matrix (a refresh) waits until
 * `ready`: complete with final limits. */
export function matrixCommit(shown:{identity:string;mks:(string|undefined)[]}|null,
  target:{identity:string;mks:(string|undefined)[];failed:boolean[];complete:boolean},ready:boolean,held=false){
  if(!target.mks.some(Boolean))return false;
  if(!shown||ready)return true;
  if(held)return false;  // a night statistic switch: the drawn matrix stays until the new one is final
  if(shown.identity!==target.identity)return !target.complete&&target.mks.every((mk,j)=>!!mk||target.failed[j]);
  return target.mks.every((mk,j)=>!shown.mks[j]||shown.mks[j]===mk);
}

/** Loading order of columns: the visible ones first, each group in matrix order. */
export function columnOrder(n:number,visible:Set<number>){
  const all=[...Array(n).keys()];
  return [...all.filter(j=>visible.has(j)),...all.filter(j=>!visible.has(j))];
}

/** Strip downloads of the matrix: each chunk of a column that misses any of its
 * rows. A chunk missing every row loads as that column's own strip; a chunk
 * missing some rows (antennas added to a held matrix) loads as the column's
 * subset strip (`subsets[j]`, the table of the missing rows), once that table is
 * read. First the chunks of the newest `span` seconds (provisional limits) of
 * every column, newest first, columns in `order` within one position (positions
 * counted from the window end, so columns line up). Then the older chunks: with
 * fill 'columns' one column at a time in `order`, newest first, so columns turn
 * final (exact limits, clickable) one by one; with 'newest' newest first over
 * every column. A column whose table is not read yet is skipped. */
export function matrixPlan(revs:(Revision|undefined)[],order:number[],span:number,fill:'columns'|'newest'='columns',subsets:(StripManifest|undefined)[]=[]){
  const urls:string[]=[],contexts=new Map<string,{m:StripManifest;k:number;encoding:StripEncoding}>();
  const at=revs.map((r,j)=>{
    const s=subsets[j];if(!r||!s)return undefined;
    const out=new Map<string,number>();s.chunks.forEach((c,k)=>out.set(positionKey(`${c.url}&encoding=${r.encoding}`),k));return out;
  });
  const add=(j:number,k:number)=>{
    const r=revs[j]!;if(k<0||!r.missing[k].length)return;
    let m=r.m,i=k;
    if(r.missing[k].length<r.inputs.length){
      const found=at[j]?.get(positionKey(`${r.m.chunks[k].url}&encoding=${r.encoding}`));
      if(found===undefined)return;
      m=subsets[j]!;i=found;
    }
    const url=`${m.chunks[i].url}&encoding=${r.encoding}`;
    if(contexts.has(url))return;
    urls.push(url);contexts.set(url,{m,k:i,encoding:r.encoding});
  };
  const newest=revs.map(r=>r?new Set(newestChunks(r.m,span)):new Set<number>());
  const depth=Math.max(0,...revs.map(r=>r?r.m.chunks.length:0));
  for(let back=0;back<depth;back++)for(const j of order){
    const r=revs[j];if(!r)continue;
    const k=r.m.chunks.length-1-back;
    if(fill==='newest'||newest[j].has(k))add(j,k);
  }
  if(fill==='columns')for(const j of order){
    const r=revs[j];if(!r)continue;
    for(let k=r.m.chunks.length-1;k>=0;k--)add(j,k);
  }
  return {urls,contexts};
}

/** Columns of the rendered matrix with a cell in view: column j holds cells
 * (i, j) for i <= j, so it is visible when its header is within the scroll
 * area horizontally and some row i <= j is within it vertically. */
export function visibleColumns(root:HTMLElement|null,
  view=typeof window==='undefined'?{width:0,height:0}:{width:window.innerWidth,height:window.innerHeight}){
  const out=new Set<number>();
  if(!root)return out;
  const box=root.getBoundingClientRect();
  const left=Math.max(0,box.left),right=Math.min(view.width,box.right),top=Math.max(0,box.top),bottom=Math.min(view.height,box.bottom);
  const heads=[...root.querySelectorAll<HTMLElement>('thead th')].slice(1),rows=[...root.querySelectorAll<HTMLElement>('tbody tr')];
  let firstRow=-1;
  rows.forEach((tr,i)=>{const r=tr.getBoundingClientRect();if(firstRow<0&&r.bottom>top&&r.top<bottom)firstRow=i;});
  if(firstRow<0)return out;
  heads.forEach((th,j)=>{const r=th.getBoundingClientRect();if(j>=firstRow&&r.right>left&&r.left<right)out.add(j);});
  return out;
}
