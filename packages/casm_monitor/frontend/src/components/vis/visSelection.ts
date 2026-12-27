import {LOCAL} from '../timeZones';
import type {PowerScale} from '../powerScale';
import type {Quantity} from './ArrayPlots';
import {LIGHT_SNAPSHOT,PAGE_WATERFALLS} from './stripSettings';
import {NIGHT_DEFAULTS,type NightChoice} from './nightTemplate';
import type {DelayChoice} from './delayModel';
import {SKY_SOURCES} from './skyEvents';
import {peekTabState} from '../../lib/tabState';

/** Controls the Visibilities page opens with; each is remembered per tab as `vis.<name>`. */
export const VIS_DEFAULTS={mode:'auto',quantity:'amp' as Quantity,view:'spectrum',reference:'raw',referenceInput:8,hours:'24',
  arrangement:'snap',powerScale:'db' as PowerScale,zone:LOCAL as string,statistic:'latest' as 'latest'|'mean',log:true,
  fmin:'390.625',fmax:'484.375',band:[390.625,484.375],selected:null as number[]|null,night:NIGHT_DEFAULTS as NightChoice,elevation:true,
  elevationSources:[...SKY_SOURCES],delayModel:'off' as DelayChoice};
export type VisSelection=typeof VIS_DEFAULTS;
export const visStateKey=(name:keyof VisSelection)=>'vis.'+name;

export const stripWaterfalls=PAGE_WATERFALLS==='strips';
type SnapshotControls=Pick<VisSelection,'mode'|'quantity'|'view'|'reference'|'referenceInput'|'hours'|'band'|'powerScale'|'statistic'>;
/** The quantity whose spectra a view draws: autocorrelation |V| is drawn as native power. */
export const spectrumQuantity=(mode:string,quantity:Quantity):Quantity=>mode==='auto'&&quantity==='amp'?'real':quantity;
/** The page's array snapshot read for these controls: the spectra of the drawn
 * quantity and no matrix. Strip waterfalls need no images, and views drawn from
 * strips no spectra (LIGHT_SNAPSHOT). */
export function arraySnapshotUrl({mode,quantity,view,reference,referenceInput,hours,band,powerScale,statistic}:SnapshotControls){
  const images=view==='dynamic'&&!stripWaterfalls?(mode==='auto'&&quantity==='amp'?'power_'+powerScale:quantity):'none';
  const query:Record<string,string>={resolution:'full',statistic:view==='spectrum'?statistic:'latest',mode,reference,
    reference_input:String(referenceInput),hours,fmin:String(band[0]),fmax:String(band[1]),images};
  if(images==='none')Object.assign(query,{spectra:LIGHT_SNAPSHOT&&view!=='spectrum'?'none':spectrumQuantity(mode,quantity),matrix:'none'});
  return '/api/science/array?'+new URLSearchParams(query).toString();
}
/** The snapshot the Visibilities page opens with: its controls as last left. */
export function openingSnapshotUrl(){
  const last=<K extends keyof VisSelection>(name:K)=>peekTabState<VisSelection[K]>(visStateKey(name),VIS_DEFAULTS[name]);
  return arraySnapshotUrl({mode:last('mode'),quantity:last('quantity'),view:last('view'),reference:last('reference'),referenceInput:last('referenceInput'),
    hours:last('hours'),band:last('band'),powerScale:last('powerScale'),statistic:last('statistic')});
}
/** The Spectrum snapshots of the quantities not shown, for a switch without waiting. */
export function otherSpectrumUrls(c:SnapshotControls){
  const own=arraySnapshotUrl(c);
  return [...new Set((['amp','phase','real','imag'] as Quantity[]).map(quantity=>arraySnapshotUrl({...c,quantity})))].filter(u=>u!==own);
}
/** The snapshot a view draws from: its own reply, else (while a strip view's
 * light snapshot loads) the same selection's full snapshot if read within
 * `maxAge` ms, so a switch from Spectrum draws without waiting. */
export function viewSnapshot<T>(own:T|null,full:{data:T;at:number}|undefined,now:number,maxAge:number):T|null{
  return own??(full&&now-full.at<maxAge?full.data:null);
}

/** Freshness of the drawn snapshot (newest integration at `t1`, s): `age` in
 * minutes, `stale` past 15 min, unless it is a held copy read over `refreshMs`
 * ago while a fresh read runs (`updating`; read `copyMinutes` ago). A prefetched
 * copy can be 15 min old when its view opens. */
export function snapshotFreshness(t1:number,heldAt:number|undefined,reading:boolean,now:number,refreshMs:number){
  const age=Math.max(0,(now/1000-t1)/60),copy=heldAt===undefined?0:now-heldAt,updating=reading&&copy>refreshMs;
  return {age,stale:age>15&&!updating,updating,copyMinutes:copy/60_000};
}
/** The snapshot read's error, shown unless this URL's own reply is drawn (a
 * failed refresh keeps the drawn reply quiet; another view's picture does not). */
export const readErrorShown=(readError:string,own:unknown)=>own?'':readError;

/** Inputs the waterfalls draw: the manual selection, else the beamforming preset; wired inputs only. */
export function stripInputsOf(selected:number[]|null,data:{inputs:{packet_idx:number}[];default_inputs:number[]}|null|undefined){
  return (selected??data?.default_inputs??[]).filter(p=>data?.inputs.some(a=>a.packet_idx===p));
}
