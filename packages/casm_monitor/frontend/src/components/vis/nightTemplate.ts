import type {Quantity} from './ArrayPlots';
import {NIGHT_TEMPLATE} from './stripSettings';

/** Template statistics the server offers (night_mean.ESTIMATORS); mean is the default. */
export const NIGHT_ESTIMATORS=['mean','median'] as const;
export type NightEstimator=typeof NIGHT_ESTIMATORS[number];
export const DEFAULT_NIGHT_ESTIMATOR:NightEstimator='mean';
/** A requested window, Unix start and end; null: the automatic (table) window. */
export type NightWindow=[number,number]|null;
/** Requested windows (server night_mean.MIN_WINDOW_S, MAX_WINDOW_S). */
export const NIGHT_WINDOW_MIN_S=3600,NIGHT_WINDOW_MAX_S=3*3600;

/** The window a strip table or pair batch subtracted (server night_mean.choose):
 * Unix start and end, integrations found and needed, the statistic, the rule
 * (`table`: the night-window table; `explicit`: requested), elevation ranges
 * (deg) of the Sun, Cyg A and Cas A, with Tau A, Vir A and the Galactic centre
 * for information, and the view's inputs no shard of the window holds
 * (`unrecorded`: their baselines have no template). */
export type NightTemplate={start:number;end:number;integrations:number;expected:number;minimum:number;estimator:NightEstimator;
  rule:'table'|'explicit';minutes:number;target_minutes:number|null;short_night:boolean;dark_minutes:number|null;score_jy:number|null;
  sun_limit_deg:number;altitude_range_deg:Record<string,[number,number]>;warnings:string[];inputs:number[];unrecorded?:number[]};
/** Server text (night_mean.UNAVAILABLE) that starts every night template refusal (404). */
export const UNAVAILABLE='Night template unavailable';
/** Server text (night_mean.EXPIRED) of a requested window older than the retained data. */
export const EXPIRED='the requested window starts before the oldest retained data';
/** Whether an error says the requested window is no longer retained. */
export const expiredWindow=(message:string|undefined|null)=>!!message&&message.includes(EXPIRED);

/** The operator's choices, as a page or tab keeps them. */
export type NightChoice={night:boolean;estimator:NightEstimator;window:NightWindow};
export const NIGHT_DEFAULTS:NightChoice={night:false,estimator:DEFAULT_NIGHT_ESTIMATOR,window:null};

/** Why the control does not apply to these controls; '' when it does. The
 * Spectrum view and the server-tile page waterfalls have no subtracted variant. */
export function nightBlocked(mode:string,view:string,stripPage:boolean){
  if(mode!=='cross')return 'Cross-correlations only';
  if(view==='spectrum')return 'Dynamic spectrum and All pairs only';
  if(view==='dynamic'&&!stripPage)return 'Needs strip waterfalls';
  return '';
}
/** Whether the view asks for subtracted values: the switch, the operator's choice and a view that has them. */
export const nightOn=(night:boolean,mode:string,view:string,stripPage:boolean)=>NIGHT_TEMPLATE&&night&&!nightBlocked(mode,view,stripPage);

export const validEstimator=(e:unknown):e is NightEstimator=>(NIGHT_ESTIMATORS as readonly unknown[]).includes(e);
export const validWindow=(w:unknown):w is [number,number]=>Array.isArray(w)&&w.length===2&&w.every(Number.isFinite)
  &&w[1]-w[0]>=NIGHT_WINDOW_MIN_S&&w[1]-w[0]<=NIGHT_WINDOW_MAX_S;
/** A restored choice (tab state): an unknown statistic or an invalid window gives the default. */
export function restoreNight(c:unknown):NightChoice{
  const x=(c??{}) as Partial<NightChoice>;
  return {night:x.night===true,estimator:validEstimator(x.estimator)?x.estimator:DEFAULT_NIGHT_ESTIMATOR,window:validWindow(x.window)?[x.window[0],x.window[1]]:null};
}
/** `night` URL value: 'auto' or 'start,end'. */
export const nightParam=(window:NightWindow)=>window?`${window[0]},${window[1]}`:'auto';

/** Query of a subtracted request. The window is chosen for every antenna of the
 * view (`antennas`), so its tables (groups, subsets, All pairs columns) name one window. */
export function nightQuery(antennas:number[],estimator:NightEstimator=DEFAULT_NIGHT_ESTIMATOR,window:NightWindow=null):Record<string,string>{
  return {night:nightParam(window),night_estimator:estimator,night_inputs:[...new Set(antennas)].sort((a,b)=>a-b).join(',')};
}
/** Identity part of a subtracted view: a mean and a median view, or two windows, never share strips. */
export const nightIdentity=(estimator:NightEstimator=DEFAULT_NIGHT_ESTIMATOR,window:NightWindow=null)=>['night',estimator,nightParam(window)];

const NAMES:Record<Quantity,(e:string)=>string>={amp:e=>`|V - night ${e}|`,real:e=>`Real(V - night ${e})`,imag:e=>`Imag(V - night ${e})`,
  phase:e=>`Phase(V - night ${e})`};
export const nightQuantityLabel=(q:Quantity,e:NightEstimator=DEFAULT_NIGHT_ESTIMATOR)=>NAMES[q](e);
export const nightAxisLabel=(q:Quantity,e:NightEstimator=DEFAULT_NIGHT_ESTIMATOR)=>`${NAMES[q](e)} (${q==='phase'?'rad':'counts'})`;
/** Results heading part, e.g. 'night median subtracted'. */
export const nightHeading=(e:NightEstimator=DEFAULT_NIGHT_ESTIMATOR)=>`night ${e} subtracted`;

const clockIn=(zone:string,withDate:boolean)=>new Intl.DateTimeFormat('en-US',{timeZone:zone,hour:'2-digit',minute:'2-digit',hourCycle:'h23',
  ...(withDate?{month:'short',day:'numeric'}:{})});
const parts=(t:number,zone:string,withDate:boolean)=>{
  const p=Object.fromEntries(clockIn(zone,withDate).formatToParts(new Date(t*1000)).map(x=>[x.type,x.value]));
  return {time:`${p.hour}:${p.minute}`,date:withDate?`${p.month} ${p.day}`:''};
};
/** 'Dec 7 01:10 to 03:10 PT (09:10 to 11:10 UTC)'. */
export function windowText(start:number,end:number){
  const a=parts(start,'America/Los_Angeles',true),b=parts(end,'America/Los_Angeles',false);
  return `${a.date} ${a.time} to ${b.time} PT (${parts(start,'UTC',false).time} to ${parts(end,'UTC',false).time} UTC)`;
}
const span=(r:[number,number]|undefined)=>!r?'unknown':`${Math.round(r[0])} to ${Math.round(r[1])} deg`;
const degrees=(r:[number,number]|undefined)=>r&&r[1]<0?'below horizon':span(r);

/** The operator line: statistic, window in PT (and UTC), integrations found and
 * needed, a shortened night's length, the Sun condition and the Cyg A and Cas A
 * elevations; a requested window adds its warnings. */
export function nightLine(t:NightTemplate){
  const alt=t.altitude_range_deg??{};
  const head=`Night ${t.estimator} subtracted: ${t.rule==='explicit'?'set window ':''}${windowText(t.start,t.end)}, `
    +`${t.integrations} integrations (${t.minimum} needed)`;
  const length=t.short_night?`, ${t.minutes} min window (dark time ${t.dark_minutes} min, under ${t.target_minutes} min)`:'';
  // Table windows: the table's Sun column is its search year's, up to 0.13 deg off in another year.
  const sun=t.rule==='explicit'?`Sun ${span(alt.sun)}`:`Sun below about ${t.sun_limit_deg} deg`;
  const warn=t.warnings?.length?`; warning: ${t.warnings.join('; ')}`:'';
  const absent=t.unrecorded?.length?`; packet input${t.unrecorded.length>1?'s':''} ${t.unrecorded.join(', ')} not recorded in the window, baselines blank`:'';
  return `${head}${length}, ${sun}, Cyg A ${degrees(alt['cyg-a'])}, Cas A ${degrees(alt['cas-a'])}${absent}${warn}`;
}
/** For information (title text): Tau A, Vir A and the Galactic centre over the window. */
export function nightInfo(t:NightTemplate){
  const alt=t.altitude_range_deg??{};
  return `Not scored: Tau A ${degrees(alt['tau-a'])}, Vir A ${degrees(alt['vir-a'])}, Galactic centre ${degrees(alt['galactic-centre'])}`;
}
/** Whether two tables name the same template (window and statistic). */
export const sameNight=(a:NightTemplate|undefined|null,b:NightTemplate|undefined|null)=>!!a&&!!b&&a.start===b.start&&a.end===b.end
  &&a.estimator===b.estimator;

/** Unix seconds of a PT wall-clock date ('YYYY-MM-DD') and time ('HH:MM'); NaN if invalid. */
export function ptToUnix(date:string,time:string){
  const d=/^(\d{4})-(\d{2})-(\d{2})$/.exec(date),t=/^(\d{2}):(\d{2})$/.exec(time);
  if(!d||!t)return NaN;
  const wall=Date.UTC(+d[1],+d[2]-1,+d[3],+t[1],+t[2])/1000;
  const offset=(u:number)=>{const p=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',hourCycle:'h23',
    year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}).formatToParts(new Date(u*1000)).map(x=>[x.type,x.value]));
    return Date.UTC(+p.year,+p.month-1,+p.day,+p.hour,+p.minute)/1000-u;};
  let u=wall-offset(wall);
  u=wall-offset(u);  // across a daylight-saving change
  return u;
}
/** PT date and time fields of a Unix time, for the window form. */
export function ptFields(t:number){
  const p=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',hourCycle:'h23',year:'numeric',month:'2-digit',
    day:'2-digit',hour:'2-digit',minute:'2-digit'}).formatToParts(new Date(t*1000)).map(x=>[x.type,x.value]));
  return {date:`${p.year}-${p.month}-${p.day}`,time:`${p.hour}:${p.minute}`};
}
/** The calendar date after 'YYYY-MM-DD'. */
export const nextDate=(date:string)=>{const d=new Date(`${date}T00:00:00Z`);d.setUTCDate(d.getUTCDate()+1);return d.toISOString().slice(0,10);};
/** A requested window from the form: start date and times in PT (an end at or
 * before the start is that time on the next calendar date, so a night across a
 * daylight-saving change keeps its true length). The server checks retention
 * and coverage; this checks the form. */
export function windowFromForm(date:string,start:string,end:string,newest?:number):{window:[number,number]}|{error:string}{
  const a=ptToUnix(date,start);
  let b=ptToUnix(date,end);
  if(!Number.isFinite(a)||!Number.isFinite(b))return {error:'Enter a date and the start and end times in PT.'};
  if(b<=a)b=ptToUnix(nextDate(date),end);
  if(b-a<NIGHT_WINDOW_MIN_S||b-a>NIGHT_WINDOW_MAX_S)return {error:'A night window is 60 minutes to 3 hours long.'};
  if(newest!==undefined&&b>newest)return {error:`The window must end by the newest data (${windowText(newest,newest).split(' to ')[0]} PT).`};
  return {window:[a,b]};
}
