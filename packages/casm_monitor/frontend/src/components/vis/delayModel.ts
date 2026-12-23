import {SOURCE_LABELS} from '../../lib/sourceLabels';
import {nightBlocked,windowText} from './nightTemplate';

/** Delay models the server fits after fringe-stopping (delay_model.MODELS). */
export const DELAY_MODELS=['linear','phasor'] as const;
export type DelayModel=typeof DELAY_MODELS[number];
/** The control's value: a model, or 'off' (no request parameter). */
export type DelayChoice='off'|DelayModel;
export const DELAY_CHOICES:[DelayChoice,string][]=[['off','Off'],['linear','Linear'],['phasor','Per-channel phasor']];
export const validDelay=(x:unknown):x is DelayChoice=>x==='off'||(DELAY_MODELS as readonly unknown[]).includes(x);

/** Why the control does not apply ('' when it does): the night template's views, after fringe-stopping only. */
export function delayBlocked(mode:string,view:string,stripPage:boolean,reference:string){
  return nightBlocked(mode,view,stripPage)||(reference==='raw'?'Choose a fringe-stop source first':'');
}
/** The model a view asks for. None when off or blocked, and none for |V|: a
 * unit-modulus factor leaves it unchanged, so |V| reuses the strips without it. */
export function delayOf(choice:unknown,mode:string,view:string,stripPage:boolean,reference:string,quantity:string):DelayModel|undefined{
  return validDelay(choice)&&choice!=='off'&&quantity!=='amp'&&!delayBlocked(mode,view,stripPage,reference)?choice:undefined;
}
/** Whether a model is chosen and applies to the view, whatever the quantity. */
export const delayChosen=(choice:unknown,mode:string,view:string,stripPage:boolean,reference:string)=>
  validDelay(choice)&&choice!=='off'&&!delayBlocked(mode,view,stripPage,reference);

/** One stored pair's fit (server delay_model.baselines): channels fitted, no
 * fit at all (`missing`: its cells are blank) and, for the linear model, the
 * delay (ns), r_squared, peak ratio and casm_vis_analysis linear_fit's
 * low-quality flag, plus `at_edge` for a delay at the search limit. */
export type DelayBaseline={pair:[number,number];channels:number;missing:boolean;delay_ns?:number|null;r_squared?:number|null;
  peak_to_secondary_ratio?:number|null;low_quality?:boolean;at_edge?:boolean};
/** The fit window a strip table or pair batch used (server delay_model.choose):
 * transit and window (Unix s), integrations found and needed, the Sun
 * elevation range (deg) over the window, the inputs no shard of it holds, each
 * baseline's fit and, for the linear model, the search range (ns) and the band
 * left out of the fit (MHz). */
export type DelayFit={model:DelayModel;source:string;transit:number;start:number;end:number;minutes:number;integrations:number;minimum:number;
  sun_elevation_deg:[number,number];unrecorded?:number[];baselines?:DelayBaseline[];search_ns?:number;excluded_mhz?:[number,number]};

/** Request parameters of a view with a delay model; `inputs`: every antenna of
 * the view, so every table and batch names the same unrecorded ones. */
export const delayQuery=(m:DelayModel,inputs?:number[]):Record<string,string>=>({delay_model:m,
  ...(inputs?.length?{delay_inputs:[...new Set(inputs)].sort((a,b)=>a-b).join(',')}:{})});
export const delayIdentity=(m:DelayModel)=>['delay',m];
/** Title part: 'linear delay model subtracted' or 'per-channel phasor subtracted'. */
export const delayText=(m:DelayModel)=>m==='linear'?'linear delay model subtracted':'per-channel phasor subtracted';

/** The stored pair of two inputs in a fit's baselines. */
export function baselineOf(d:DelayFit|null|undefined,a:number,b:number){
  const [i,j]=a<b?[a,b]:[b,a];
  return a===b?undefined:d?.baselines?.find(x=>x.pair[0]===i&&x.pair[1]===j);
}
/** A panel's mark: '' for a good fit. */
export function baselineFlag(b:DelayBaseline|undefined){
  return !b?'':b.missing?'no delay fit':b.at_edge?'delay at search limit':b.low_quality?'delay fit low quality':'';
}
/** Hover and zoom text of one baseline: the linear delay and r_squared;
 * `reversed` for the conjugate of the stored pair (the delay changes sign). */
export function baselineNote(b:DelayBaseline|undefined,reversed=false){
  if(!b)return '';
  if(b.missing)return 'No delay fit: too few usable samples in the fit window';
  if(b.delay_ns==null)return '';
  const flag=baselineFlag(b);
  return `Delay fit ${(reversed?-b.delay_ns:b.delay_ns).toFixed(1)} ns, r² ${b.r_squared==null?'n/a':b.r_squared.toFixed(2)}${flag?` · ${flag}`:''}`;
}
/** Hover and zoom text of V(a, b). */
export const pairNote=(d:DelayFit|null|undefined,a:number,b:number)=>baselineNote(baselineOf(d,a,b),a>b);
/** Identity of a drawn fit for the page: window, pairs fitted and unrecorded inputs (another antenna set changes it). */
export const delayReportKey=(d:DelayFit|null|undefined)=>!d?'':JSON.stringify([d.model,d.start,d.end,d.integrations,
  (d.baselines??[]).map(b=>b.pair),d.unrecorded??[]]);
/** One fit with the baselines of several tables or batches (one fit window). */
export function mergedFit(list:(DelayFit|null|undefined)[]):DelayFit|null{
  const first=list.find((d):d is DelayFit=>!!d);
  if(!first)return null;
  const seen=new Map<string,DelayBaseline>();
  for(const d of list)for(const b of d?.baselines??[])seen.set(b.pair.join(':'),b);
  return {...first,baselines:[...seen.values()].sort((a,b)=>a.pair[0]-b.pair[0]||a.pair[1]-b.pair[1])};
}
const plural=(n:number,word:string)=>`${n} ${word}${n===1?'':'s'}`;
/** The operator line: model, window in PT (and UTC) around the transit, integrations, the Sun elevation range,
 * then the band the linear fit leaves out and how many baselines have a doubtful or no fit. */
export function delayLine(d:DelayFit){
  const name=SOURCE_LABELS[d.source]??d.source;
  const [low,high]=d.sun_elevation_deg;
  const day=d.source!=='sun'&&high>0?`; daytime ${name} transit, the Sun dominates this fit`:'';
  const absent=d.unrecorded?.length?`; packet input${d.unrecorded.length>1?'s':''} ${d.unrecorded.join(', ')} not recorded in the window, baselines blank`:'';
  const band=d.excluded_mhz?`, ${d.excluded_mhz[0]} to ${d.excluded_mhz[1]} MHz left out of the fit`:'';
  const all=d.baselines??[],n=all.length;
  const poor=all.filter(b=>!b.missing&&b.low_quality).length,edge=all.filter(b=>!b.missing&&b.at_edge).length,none=all.filter(b=>b.missing).length;
  const counts=(poor?`; ${poor} of ${plural(n,'baseline')}: low-quality fit`:'')
    +(edge?`; ${edge} of ${plural(n,'baseline')}: delay at the ±${d.search_ns??1000} ns search limit`:'')
    +(none?`; ${none} of ${plural(n,'baseline')}: no fit, blank`:'');
  return `Delay model subtracted: ${d.model==='linear'?'linear':'per-channel phasor'} fit over ${windowText(d.start,d.end)} around ${name} transit, `
    +`${d.integrations} integrations, Sun elevation ${low.toFixed(1)} to ${high.toFixed(1)} deg${band}${day}${absent}${counts}. |V| is unaffected.`;
}
/** The line while |V| is shown with a model chosen. */
export const DELAY_AMP_LINE='Delay model: |V| is unaffected. Phase, Real and Imag show it subtracted.';
/** Plot notes on the delay model. */
export function delayNote(m:DelayModel){
  const rule=m==='linear'?'a linear phase in frequency (delay and offset) found by a coherent search over delay within ±1000 ns, 420 to 430 MHz left out of the search and every channel corrected'
    :"each channel's phase; a channel with no samples in the window is blank";
  return `Delay model: per stored cross pair, after fringe-stopping, ${rule}, fitted on the complex mean over the window named above and removed before display conjugation. `;
}
/** Whether two tables name the same fit (model and window). */
export const sameDelay=(a:DelayFit|undefined|null,b:DelayFit|undefined|null)=>!!a&&!!b&&a.model===b.model&&a.start===b.start&&a.end===b.end;
