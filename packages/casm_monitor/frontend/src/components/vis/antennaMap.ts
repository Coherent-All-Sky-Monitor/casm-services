/** The array map: where each antenna is drawn, what a click on it shows, and
 * which antennas are away from the usual signal level. */
import type {PolChoice} from './provisionalInputs';
import {byStation,location,rowName} from './stations';

type Input={packet_idx:number;station?:string|null;position_enu_m?:readonly number[]|null;provisional?:boolean;pol?:string|null;slot?:string|null;adc?:number|null};

/** One antenna; `x` and `y` place its mark, in metres east and south of the
 * north-west corner of the core. `east` and `north` are its own position. */
export type MapAntenna<T>={name:string;row:number;col:number;east:number;north:number;x:number;y:number;/** One input per polarization. */inputs:T[]};
/** `far`: metres between this row and its neighbour `from` towards the core, when that distance is not drawn to scale. */
export type MapRow={name:string;y:number;slots:string[];ids:number[];far:{metres:number;side:'south'|'north';from:string}|null};
export type AntennaMap<T>={antennas:MapAntenna<T>[];rows:MapRow[];columns:{name:string;x:number}[];/** Extent of the marks' centres (m). */width:number;height:number};

const mean=(v:readonly number[])=>v.reduce((a,b)=>a+b,0)/v.length;
/** Drawn distance (m) to a row that stands far from the others. */
const FAR_STEP=.53;
/** A mark goes on the line of its row and column unless its antenna is further from it (m). */
const LINE_TOLERANCE=.05;

/** The core to scale, north up. A gap of more than three row spacings is cut
 * short, and the row beyond it names its distance. Null without positions. */
export function antennaMap<T extends Input>(inputs:readonly T[]):AntennaMap<T>|null{
  const antennas:MapAntenna<T>[]=[];
  for(const a of [...inputs].sort(byStation)){
    const p=a.position_enu_m;if(!p)continue;
    const {row,col}=location(a),last=antennas[antennas.length-1];
    if(last&&last.row===row&&last.col===col)last.inputs.push(a);
    else antennas.push({name:`${rowName(row)}E${col}`,row,col,east:p[0],north:p[1],x:0,y:0,inputs:[a]});
  }
  if(!antennas.length)return null;
  const members=new Map<number,MapAntenna<T>[]>();
  for(const a of antennas)members.set(a.row,[...(members.get(a.row)??[]),a]);
  const lines=[...members].map(([row,list])=>({name:rowName(row),list,north:mean(list.map(a=>a.north))})).sort((a,b)=>b.north-a.north);
  const steps=lines.slice(1).map((r,i)=>lines[i].north-r.north),between=steps.filter(d=>d>.05),limit=3*(between.length?Math.min(...between):0);
  const blocks:(typeof lines)[]=[];
  lines.forEach((r,i)=>{if(!i||steps[i-1]>limit)blocks.push([]);blocks[blocks.length-1].push(r);});
  const size=(b:typeof lines)=>b.reduce((n,r)=>n+r.list.length,0),core=blocks.reduce((a,b)=>size(b)>size(a)?b:a),first=lines.indexOf(core[0]);
  const marks=core.flatMap(r=>r.list),columns=[...new Set(marks.map(a=>a.col))].sort((a,b)=>a-b).map(col=>({col,east:mean(marks.filter(a=>a.col===col).map(a=>a.east))}));
  const west=Math.min(...antennas.map(a=>a.east),columns[0].east);
  let y=0;
  const rows=lines.map((r,i):MapRow=>{
    const step=i?steps[i-1]:0;y+=step>limit?FAR_STEP:step;
    // The row at the far side of a cut names it: south of the core the lower one, north of it the upper one.
    const cut=i>first?i-1:i,other=lines[i>first?i-1:i+1],far=i!==first&&other&&steps[cut]>limit;
    for(const a of r.list){
      const line=core.includes(r)?columns.find(c=>c.col===a.col)!.east:a.east;
      a.x=(Math.abs(line-a.east)>LINE_TOLERANCE?a.east:line)-west;
      a.y=y+(Math.abs(r.north-a.north)>LINE_TOLERANCE?r.north-a.north:0);
    }
    const members=r.list.flatMap(a=>a.inputs);
    return {name:r.name,y,slots:[...new Set(members.map(i=>i.slot??'?'))].sort(),ids:members.map(i=>i.packet_idx),
      far:far?{metres:steps[cut],side:i>first?'south':'north',from:other.name}:null};
  });
  return {antennas,rows,columns:columns.map(c=>({name:`E${c.col}`,x:c.east-west})),width:Math.max(...antennas.map(a=>a.x)),height:y};
}

/** Levels of `/api/science/array/levels`: dB from the median antenna input, null without power. */
export type SignalLevels={t:number;limit_db:number;levels:Record<string,number|null>};
export type SignalState='ok'|'check'|'unknown';
const levelOf=(a:Input,s:SignalLevels|null|undefined)=>s?.levels[String(a.packet_idx)];
export function signalState(inputs:readonly Input[],s:SignalLevels|null|undefined):SignalState{
  const levels=inputs.map(a=>levelOf(a,s));
  if(!s||levels.some(v=>v===undefined))return 'unknown';
  return levels.some(v=>v===null||Math.abs(v!)>s.limit_db)?'check':'ok';
}
export const levelText=(v:number|null|undefined)=>v===undefined?'–':v===null?'None':`${v<0?'−':'+'}${Math.abs(v).toFixed(1)} dB`;
/** One line per antenna to check, such as `C00E1 pol 2, 8 dB above the median`. */
export function signalChecks<T extends Input>(antennas:readonly MapAntenna<T>[],s:SignalLevels|null|undefined){
  return !s?[]:antennas.filter(a=>signalState(a.inputs,s)==='check').map(a=>({name:a.name,text:a.inputs.filter(i=>signalState([i],s)==='check').map(i=>{
    const v=levelOf(i,s);
    return `${a.name}${polNumber(i)?` pol ${polNumber(i)}`:''}, ${v===null?'no signal':`${Math.abs(v!).toFixed(0)} dB ${v!>0?'above':'below'} the median`}`;}).join('; ')}));
}
/** `P2` is pol 2. */
export const polNumber=(a:Input)=>/^P(\d)$/.exec(a.pol??'')?.[1]??'';

/** `1.19 m east, 1.00 m south`; a direction under half a centimetre is left out. */
export const place=(east:number,north:number)=>[[east,'east','west'] as const,[north,'north','south'] as const].filter(([v])=>Math.abs(v)>=.005)
  .map(([v,plus,minus])=>`${Math.abs(v).toFixed(2)} m ${v<0?minus:plus}`).join(', ');

/** Up to two antennas picked for comparison; the first one stays. */
export const togglePair=(picked:readonly string[],name:string)=>picked.includes(name)?picked.filter(n=>n!==name):[...picked.slice(0,1),name];

/** The controls a click on the map changes. `selected` null: every input. */
export type MapView={mode:string;view:string;selected:number[]|null;referenceInput:number;pol:PolChoice};
const named=<T extends Input>(antennas:readonly MapAntenna<T>[],id:number)=>antennas.find(a=>a.inputs.some(i=>i.packet_idx===id));

/** The antennas singled out in this view, first the one that stays: one
 * antenna's autocorrelations, or the reference and the antenna paired with it. */
export function pickedAntennas<T extends Input>(antennas:readonly MapAntenna<T>[],{mode,view,selected,referenceInput}:MapView):string[]{
  const shown=[...new Set((selected??[]).map(id=>named(antennas,id)?.name))];
  if(view==='matrix')return selected?shown.filter((n):n is string=>!!n):[];
  const one=shown.length===1&&shown[0]?[shown[0]]:[];
  if(mode!=='cross')return one;
  const reference=named(antennas,referenceInput)?.name;
  return !reference?one:one.length&&one[0]!==reference?[reference,one[0]]:[reference];
}

/** What a click on antenna `name` shows. Autocorrelations: that antenna; with
 * one shown already, the pair of the two. Cross-correlations: its pair with the
 * reference. All pairs: adds it to the antennas shown, or leaves it out. A click
 * on a singled-out antenna takes it away again. */
export function clickAntenna<T extends Input>(antennas:readonly MapAntenna<T>[],view:MapView,name:string):Partial<MapView>{
  const inputsOf=(n:string)=>antennas.find(a=>a.name===n)!.inputs,ids=(n:string)=>inputsOf(n).map(i=>i.packet_idx);
  const picked=pickedAntennas(antennas,view);
  if(view.view==='matrix'){
    const next=picked.includes(name)?picked.filter(n=>n!==name):[...picked,name];
    return {selected:next.length?next.flatMap(ids):null};
  }
  const single=(n:string):Partial<MapView>=>({mode:'auto',selected:ids(n),pol:'both',...(view.mode==='cross'?{view:'spectrum'}:{})});
  const [first,second]=picked;
  if(name===first)return second?single(second):view.mode==='cross'?single(first):{selected:null,pol:'both'};
  if(name===second)return single(first);
  if(!first)return single(name);
  const pair=pairOf(inputsOf(first),inputsOf(name),view.pol);
  // Cross-correlations open as Dynamic spectrum.
  return !pair?single(name):view.mode==='cross'?pair:{...pair,view:'dynamic'};
}

/** The baseline of two antennas in one polarization: `pol` when both have it, else the first they share. */
export function pairOf(first:readonly Input[],second:readonly Input[],pol:PolChoice):Partial<MapView>|null{
  const shared=first.filter(a=>second.some(b=>b.pol===a.pol)),a=shared.find(a=>a.pol===pol)??shared[0];
  if(!a)return null;
  const b=second.find(b=>b.pol===a.pol)!;
  return {mode:'cross',referenceInput:a.packet_idx,selected:[b.packet_idx],pol:a.pol==='P1'||a.pol==='P2'?a.pol:'both'};
}
