/** SNAP input and board names for the SNAPs page.
 * A provisional map gives inputs a `label` (slot, element and pol or named input, ADC)
 * and a `wiring` status instead of an antenna number; a read taken before
 * the rebuild carries `before_rewire` and board/ADC labels only. */
type Item = {[key:string]:any};

export function inputTitle(input:Item):string {
  return input.label??input.station??`ADC ${input.adc}`;
}

export function inputSubtitle(input:Item, board:Item):string {
  if(board.before_rewire)return 'Before the rebuild · another antenna';
  if(input.wiring)return `${input.wiring} · F-engine ${board.feng_id}`;
  const what=input.antenna?`Ant ${input.antenna}`:input.functional?'Wired input':'No wired antenna';
  return `${what} · SNAP ${board.feng_id} ${board.slot?`SLOT ${board.slot} `:''}ADC ${input.adc}`;
}

/** Read boards whose inputs are not correlated: `tx_off` (common telescope-time
 * frame, PPS timed) and `spectra_only` (outside that frame, not timed). */
const READ_ONLY:Record<string,string>={tx_off:'TX off',spectra_only:'Spectra only'};
export const readOnly=(board:Item|null|undefined)=>!!board&&board.state in READ_ONLY;
export const readOnlyLabel=(board:Item)=>READ_ONLY[board.state]??'';
export const spectraOnly=(board:Item|null|undefined)=>board?.state==='spectra_only';

const STATES:Record<string,string>={...READ_ONLY,standby:'Standby, not polled',not_up:'Not up',not_polled:'Not polled'};

/** Group heading: slot and plank on a provisional map, else SNAP and slot. */
export function boardHeading(board:Item):{title:string;detail:string} {
  if(board.before_rewire)return {title:board.ip,detail:'Before the rebuild · board and ADC only'};
  if(board.role==='outrigger')return {title:`SNAP ${board.feng_id}`,detail:board.label??'Outrigger'};
  if('plank' in board||'state' in board){
    const where=[board.slot?`Slot ${board.slot}`:null,board.plank].filter(Boolean).join(' · ');
    return {title:where||`SNAP ${board.feng_id}`,detail:`F-engine ${board.feng_id}${readOnly(board)?` · ${readOnlyLabel(board)}`:''}`};
  }
  return {title:`SNAP ${board.feng_id}`,detail:board.label??(board.slot?`SLOT ${board.slot}`:'')};
}

/** One line per listed board that no read contacts. */
export function notReadLine(board:Item):string {
  const name=board.role==='outrigger'?`Outrigger · ${board.ip}`:`Slot ${board.slot??'?'} · ${board.ip}`;
  const state=board.role==='outrigger'&&board.note?board.note:STATES[board.state]??'Not read';
  const note=board.role!=='outrigger'&&board.note?` · ${board.note}`:'';
  return `${name} · ${state}${note}`;
}

/** Map note and date for the provisional-map line (the note's own full stop
 * dropped); empty without a configured note. */
export function provisionalLine(provisional:Item):string {
  if(!provisional.note)return '';
  return `${String(provisional.note).replace(/\.$/,'')}${provisional.date?` · map dated ${provisional.date}`:''}`;
}

/** Whether a health card counts in the streaming or PPS total: the reply's
 * `graded`; a reply without it counts read `up` core boards only. */
export function graded(board:Item,kind:'streaming'|'pps'):boolean {
  if(board.graded)return board.graded[kind]===true;
  return board.role!=='outrigger'&&board.polled!==false&&(board.state??'up')==='up';
}

/** "6 core SNAPs, slots A to F" (or "4 core SNAPs 0 1 2 3"): the core boards
 * in the streaming or PPS total, from the health reply. */
export function readBoards(health:Item|null|undefined,kind:'streaming'|'pps'='streaming'):string {
  const core=(health?.boards??[]).filter((b:Item)=>graded(b,kind));
  if(!core.length)return 'Core SNAPs';
  const head=`${core.length} core SNAP${core.length===1?'':'s'}`;
  if(!core.every((b:Item)=>typeof b.slot==='string'&&b.slot.length===1))return `${head} ${core.map((b:Item)=>b.feng_id).join(' ')}`;
  const slots:string[]=core.map((b:Item)=>b.slot as string).sort();
  const run=slots.length>2&&slots.every((x,i)=>i===0||x.charCodeAt(0)===slots[i-1].charCodeAt(0)+1);
  return `${head}, slot${slots.length===1?'':'s'} ${run?`${slots[0]} to ${slots[slots.length-1]}`:slots.join(' ')}`;
}
