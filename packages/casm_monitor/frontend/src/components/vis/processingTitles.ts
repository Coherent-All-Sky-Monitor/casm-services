import type {Quantity} from './ArrayPlots';
import {SOURCE_LABELS} from '../../lib/sourceLabels';
import {DEFAULT_NIGHT_ESTIMATOR,nightAxisLabel,nightQuantityLabel,type NightEstimator} from './nightTemplate';
import {delayText,type DelayModel} from './delayModel';

/** What a view did to the stored visibilities: the fringe-stopping reference
 * ('raw' for none), the night template and the delay model. Titles name it;
 * with none they read as before the night template existed. */
export type Processing={reference:string;night?:boolean;estimator?:NightEstimator;delay?:DelayModel};

/** Fringe-stop references offered (server vis_ops.FRINGE_REFERENCES without raw). */
export const FRINGE_SOURCES=['sun','cyg-a','cas-a'] as const;
/** Labels of the Processing choices: 'Raw', 'Sun fringe-stopped', 'Cyg A fringe-stopped', ... */
export const REFERENCE_LABELS:Record<string,string>={raw:'Raw',...Object.fromEntries(FRINGE_SOURCES.map(s=>[s,`${SOURCE_LABELS[s]} fringe-stopped`]))};
export const referenceLabel=(reference:string)=>REFERENCE_LABELS[reference]??`${reference} fringe-stopped`;
export const processed=(p:Processing)=>!!p.night||p.reference!=='raw'||!!p.delay;
/** A drawn view's processing from its reference, night choice (no statistic
 * without the night template) and delay model (a key only when set). */
export const processingOf=(reference:string,night:boolean,estimator?:NightEstimator,delay?:DelayModel):Processing=>
  ({reference,night,estimator:night?estimator??DEFAULT_NIGHT_ESTIMATOR:undefined,...(delay?{delay}:{})});
/** A drawn candidate's processing: its snapshot's reference, its night choice and delay model. */
export const drawnProcessing=(c:{data:{reference:string};night?:boolean;nightEstimator?:NightEstimator;delayModel?:DelayModel})=>
  processingOf(c.data.reference,!!c.night,c.nightEstimator,c.delayModel);
/** One All pairs cell: the diagonal autos are never subtracted. */
export const cellProcessing=(p:Processing,auto:boolean):Processing=>auto?{reference:p.reference,night:false}:p;
/** What the page titles name: in All pairs the drawn matrix's processing (it
 * holds the previous matrix until the new one is final), else the drawn view's. */
export const titleProcessing=(view:string,drawn:Processing,matrix:Processing|null|undefined)=>view==='matrix'&&matrix?matrix:drawn;

/** 'Night mean subtracted · Sun fringe-stopped · linear delay model subtracted', 'Sun fringe-stopped' or 'Raw'. */
export function processingText(p:Processing){
  return [...(p.night?[`Night ${p.estimator??DEFAULT_NIGHT_ESTIMATOR} subtracted`]:[]),referenceLabel(p.reference),
    ...(p.delay?[delayText(p.delay)]:[])].join(' · ');
}
const suffix=(p:Processing)=>p.reference==='raw'?'':` · ${referenceLabel(p.reference)}${p.delay?` · ${delayText(p.delay)}`:''}`;

/** A cross panel's quantity label: `base` (the plain label, e.g. '|V|') with the night template and reference. */
export function crossLabel(base:string,q:Quantity,p:Processing){
  return `${p.night?nightQuantityLabel(q,p.estimator):base}${suffix(p)}`;
}
/** The reference autocorrelation in a cross view: never subtracted, and fringe-stopping leaves it unchanged. */
export const referenceAutoLabel=(base:string,p:Processing)=>p.night?`${base} · reference auto, not subtracted`:base;
/** Footer of the reference auto panel in a cross view: 'Reference auto', then what it does not have. */
export function referenceAutoFooter(p:Processing){
  const without=[...(p.night?['not subtracted']:[]),...(p.delay?['no delay model']:[])];
  return `Reference auto${without.length?` · ${without.join(', ')}`:''}`;
}
/** A cross panel's colour-bar label, or undefined (the plot's own) without processing. */
export function crossAxisLabel(base:string,q:Quantity,p:Processing){
  return processed(p)?`${p.night?nightAxisLabel(q,p.estimator):base}${suffix(p)}`:undefined;
}

/** Results heading: `subject` and `label` (the h3, label after a dot) and
 * `detail` (the line beside it: processing and dates). `label` is the plain
 * quantity label; the night template names itself there, the reference in `detail`. */
export function resultsHeading({view,mode,station,label,q,p,dates}:{view:string;mode:string;station:string;label:string;q:Quantity;p:Processing;dates:string}){
  if(view==='matrix')return {subject:`All baselines${processed(p)?` · ${processingText(p)}`:''}`,label:'',detail:''};
  const auto=mode==='auto';
  return {subject:auto?'Autocorrelations':`Baselines to ${station}`,label:!auto&&p.night?nightQuantityLabel(q,p.estimator):label,
    detail:`${processingText(auto?{reference:p.reference}:p)} · ${dates}`};
}

/** Elevation of a fringe-stop source over the displayed window (server
 * reference_altitude): min, max and the spans below the horizon. */
export type ReferenceAltitude={source:string;min_deg:number;max_deg:number;below:[number,number][]};
/** 'Cyg A elevation over the window: -12 to 71 deg; below the horizon Dec 6 19:10 to Dec 7 03:20 OVRO local'. */
export function altitudeLine(a:ReferenceAltitude,zone:string){
  const name=SOURCE_LABELS[a.source]??a.source;
  const clock=(t:number)=>new Intl.DateTimeFormat('en-US',{timeZone:zone,month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'})
    .format(new Date(t*1000)).replace(',','');
  const range=`${name} elevation over the window: ${Math.round(a.min_deg)} to ${Math.round(a.max_deg)} deg`;
  if(a.max_deg<0)return `${range}; below the horizon throughout`;
  if(!a.below.length)return `${range}; above the horizon throughout`;
  return `${range}; below the horizon ${a.below.map(([s,e])=>`${clock(s)} to ${clock(e)}`).join(', ')} ${zone==='UTC'?'UTC':'OVRO local'}`;
}

/** The collapsed options block's summary: its contents (window, scales, time
 * zone), then the processing set in the processing bar. */
export const optionsSummary=(hours:string,p:Processing)=>`Time & scales · ${hours} h · ${processingText(p)}`;

/** Plot notes on the night template: the statistic, and the order with the selected fringe-stop source. */
export function nightNote(p:Processing){
  const stop=p.reference==='raw'?'':` and ${SOURCE_LABELS[p.reference]??p.reference} fringe-stopping`;
  const statistic=p.estimator==='median'?'median of the real and imaginary parts':'complex mean';
  return `Night template: per channel, the stored cross pair's ${statistic} over the window named above, subtracted in complex before display conjugation${stop}; `
    +"amplitude, phase, Real and Imag come from the difference. Autocorrelations are unchanged. Channels with fewer than 80% of the window's integrations have no template and are blank. ";
}

/** Expanded panel title: '<subject> · <label> dynamic spectrum'. */
export const zoomTitle=(subject:string,label:string,view:string)=>`${subject} · ${label} ${view==='dynamic'?'dynamic spectrum':'spectrum'}`;
