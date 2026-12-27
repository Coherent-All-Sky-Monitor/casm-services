/** Visibilities on a provisional layout: inputs named by element and pol, slot
 * and ADC (`station` holds the full label), no antenna numbers, no positions.
 * Above PAGE_LIMIT inputs Dynamic spectrum and History draw every board as its
 * own block (boardBlocks), All pairs one board at a time (pageOf). */
type Input={packet_idx:number;antenna?:number|null;station?:string|null;snap?:number|null;slot?:string|null;adc?:number|null;plank?:string|null;provisional?:boolean;pol?:string|null};

export type PolChoice='both'|'P1'|'P2';

/** P1 and P2 if the layout's pol column names both; else none. */
export const polsOf=(inputs:readonly Input[]):PolChoice[]=>{
  const named=new Set(inputs.map(a=>a.pol));
  return named.has('P1')&&named.has('P2')?['P1','P2']:[];
};

/** `ids` of one polarization, by the layout's pol column; all of them for 'both'. */
export function polFilter(ids:readonly number[],inputs:readonly Input[],pol:PolChoice):number[]{
  if(pol==='both')return [...ids];
  const of=new Map(inputs.map(a=>[a.packet_idx,a.pol]));
  return ids.filter(p=>of.get(p)===pol);
}

/** Inputs per playback manifest and strip chunk (server limit). */
export const PAGE_LIMIT=32;

/** "ant 19"; empty for a provisional input, whose id is not an antenna number. */
export const antennaTag=(a:Input)=>a.provisional?'':`ant ${a.antenna}`;

export const isProvisional=(inputs:readonly Input[])=>inputs.some(a=>a.provisional);

/** Board key of an input: its chassis slot. */
export const boardOf=(a:Input)=>a.slot??'?';

/** Group name in SNAP order. */
export function snapGroupName(a:Input){
  return a.provisional?`Slot ${a.slot??'?'}${a.plank?` · ${a.plank}`:''}`:`SNAP ${a.snap ?? '?'} · SLOT ${a.slot ?? '?'}`;
}

/** Slots in order, each with its inputs by ADC. */
export function boards(inputs:readonly Input[]):[string,Input[]][]{
  const out=new Map<string,Input[]>();
  for(const a of [...inputs].sort((a,b)=>boardOf(a).localeCompare(boardOf(b))||(a.adc??0)-(b.adc??0)||a.packet_idx-b.packet_idx))
    out.set(boardOf(a),[...(out.get(boardOf(a))??[]),a]);
  return [...out];
}

/** The inputs a size-limited view draws: all of `chosen` up to `limit`, else
 * the chosen inputs of one board (`board`, or the first chosen board). */
export function pageOf(chosen:readonly number[],inputs:readonly Input[],board:string|null,limit=PAGE_LIMIT){
  if(chosen.length<=limit)return {paged:false,board:null as string|null,boards:[] as string[],shown:[...chosen]};
  const picked=inputs.filter(a=>chosen.includes(a.packet_idx));
  const names=boards(picked).map(([name])=>name);
  const at=board!==null&&names.includes(board)?board:names[0]??null;
  const shown=picked.filter(a=>boardOf(a)===at).sort((a,b)=>a.packet_idx-b.packet_idx).map(a=>a.packet_idx).slice(0,limit);
  return {paged:true,board:at,boards:names,shown};
}

/** Text above the board buttons: `blocks` for the all-boards page (jump links), else the All pairs board selector. */
export const pageLine=(blocks:boolean,limit=PAGE_LIMIT)=>blocks
  ?`More than ${limit} inputs are selected. Every board is drawn at native resolution and loads as it scrolls into view; the buttons jump to a board.`
  :`More than ${limit} inputs are selected. All pairs shows one board at a time, at native resolution.`;

/** One block of the all-boards page: the chosen inputs of one board (at most
 * `limit`, by ADC), its heading and its anchor id. */
export type BoardBlock={key:string;board:string;label:string;id:string;inputs:number[]};

/** The chosen inputs by board in SNAP order, each board split into blocks of at
 * most `limit` (one manifest or strip table each). */
export function boardBlocks(chosen:readonly number[],inputs:readonly Input[],limit=PAGE_LIMIT):BoardBlock[]{
  const picked=inputs.filter(a=>chosen.includes(a.packet_idx)),out:BoardBlock[]=[];
  for(const [board,members] of boards(picked))for(let i=0;i<members.length;i+=limit){
    const part=members.slice(i,i+limit),n=i/limit,key=n?`${board}.${n+1}`:board;
    out.push({key,board,label:snapGroupName(part[0])+(members.length>limit?` · ${n+1} of ${Math.ceil(members.length/limit)}`:''),
      id:`board-${key.replace(/[^A-Za-z0-9.-]/g,'_')}`,inputs:part.map(a=>a.packet_idx)});
  }
  return out;
}

/** Where a block stands against the viewport: within about one screen
 * (`near`), on screen (`visible`), and whether it was ever near (`seen`). */
export type BlockSight={near:boolean;visible:boolean;seen:boolean};
/** What a block may load: nothing before it first comes near; near, its reads
 * run (visible blocks first, priority 0); out of range again it is parked: its
 * drawn view stays, it reads nothing and holds no connection. `ahead`: its turn
 * to load before it comes near (nextBlock); `sketch`: out of range it reads
 * its sketch only (`sketchOnly`); `begun` stays true from either on. */
export function blockLoad(s:BlockSight,ahead=false,begun=ahead,sketch=false){
  const on=s.seen||s.near||begun||sketch,reads=s.near||ahead;
  return {on,parked:on&&!reads&&!sketch,sketchOnly:on&&!reads&&sketch,priority:s.visible?0:s.near?1:2};
}

/** The board to load in the background, one at a time from the top: none until
 * the strips of every board in range have arrived. A failed board is passed over. */
export function nextBlock(reports:readonly ({held:boolean;error:string;near:boolean}|undefined)[]){
  if(reports.some(r=>!r||r.near&&!r.held&&!r.error))return -1;
  return reports.findIndex(r=>!r!.held&&!r!.error);
}

/** Whether boards out of range may read their sketches: every board in range has
 * its picture (or an error). */
export function sketchBlocks(reports:readonly ({pictured:boolean;error:string;near:boolean}|undefined)[]){
  const near=reports.filter(r=>r?.near);
  return near.length>0&&near.every(r=>r!.pictured||!!r!.error);
}

/** History blocks buffered at once: near blocks in priority order (visible
 * first, then page order) while their movies fit `budget` bytes together; the
 * first near block always, so one oversized board streams as before. A block
 * whose size is unknown (no manifest yet) waits. */
export function admitBlocks(blocks:readonly {key:string;priority:number;bytes:number|null}[],budget:number){
  const out=new Set<string>();let used=0;
  for(const b of [...blocks].filter(b=>b.priority<2&&b.bytes!==null).sort((a,b)=>a.priority-b.priority)){
    if(out.size&&used+b.bytes!>budget)continue;
    out.add(b.key);used+=b.bytes!;
  }
  return out;
}

type Rebuilt={provisional?:{date?:string|null;note?:string|null;order_note?:string|null}|null;selection_note?:string;positions_note?:string;
  not_correlated?:{label?:string|null;packet_idx:number;note:string}[];rewired?:{ts:number;note?:string|null}|null;
  reindexed?:{ts:number;note?:string|null}|null;frequency_note?:string|null};

/** "<note> · map dated 2026-12-19." without a doubled stop; empty without a configured note. */
export const mapLine=(p:{note?:string|null;date?:string|null})=>
  p.note?`${p.note.replace(/\.$/,'')}${p.date?` · map dated ${p.date}`:''}.`:'';

/** Operator lines of a provisional-layout reply, in display order; none
 * otherwise. Unset notes add no line. */
export function rebuiltLines(r:Rebuilt|null|undefined):string[]{
  if(!r?.provisional)return [];
  const p=r.provisional,lines:string[]=[];
  if(p.note)lines.push(mapLine(p));
  if(p.order_note)lines.push(p.order_note);
  if(r.selection_note)lines.push(r.selection_note);
  if(r.positions_note)lines.push(r.positions_note);
  if(r.not_correlated?.length)lines.push(`${r.not_correlated.map(d=>d.label??`input ${d.packet_idx}`).join(', ')}: ${r.not_correlated[0].note}.`);
  // The origin note of monitor data, else of the rebuild: one line, never both.
  const origin=(r.reindexed??r.rewired)?.note;
  if(origin)lines.push(origin);
  if(r.frequency_note)lines.push(r.frequency_note);
  return lines;
}
