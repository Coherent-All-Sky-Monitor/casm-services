export type Field='dm'|'injected_fwhm_ms'|'inject_snr';
export type Counts={recovered:number;missed_t1:number;missed_t2:number;fire_failed:number;unconfirmed?:number;pending:number;unknown:number;completed_fired:number;fraction:number|null;low:number|null;high:number|null};
export const OUTCOMES = [
  ["recovered","Recovered","#267044"], ["missed_t1","T1 miss","#b42e38"],
  ["missed_t2","T2 miss","#8e2536"], ["fire_failed","Fire failed","#906013"],
  ["pending","Pending","#76539c"], ["unknown","Unknown","#667085"],
  ["unconfirmed","Unconfirmed","#667085"],
] as const;
export function outcome(value:string|null|undefined) {return OUTCOMES.find(([key])=>key===(value||"pending"))??OUTCOMES[5];}
export function unresolvedCount(c:Pick<Counts,'pending'|'unknown'|'unconfirmed'>) {return c.pending+c.unknown+(c.unconfirmed??0);}
export type Bin=Counts&{lo:number;hi:number};
export type MissReason={code:string;label:string;detail:string;checked_utc:string|null;evidence?:{cap?:{status:string;count:number;matches:{utc:string;line:string}[]};payload_window?:{status:string;overflow:boolean|null;duration_s?:number;low_channel_centre_s?:number}}|null};
export type ReasonGroup={total:number;recorded:number;categories:{code:string;label:string;detail:string;count:number}[]};
export type Trial={id:number;file_id:string;inject_utc:string;date:string;beam:number;dm:number|null;injected_fwhm_ms:number|null;inject_snr:number|null;target_snr:number|null;rec_snr:number|null;rec_dm?:number|null;outcome:string|null;fail_reason:string|null;n_t1_trials:number|null;eligible:boolean;expected_width_ms:number|null;recovered_width_ms:number|null;expected_ibox:number|null;reference_dm:number|null;dm_mismatch:number|null;miss_reason?:MissReason|null};
export type Diagnostics={status:string;counts_complete:boolean;reason?:string;as_of_utc:string;window:{start_date:string;end_date:string;start_utc:string;end_utc:string;days:number;hours?:number;time_tz:string;today:string};width_model?:{name:string;description:string;limitations:string;omitted:number;kernel_fwhm_ms:number[]};counts:Counts|null;daily:(Counts&{date:string;ongoing:boolean})[];curves:Record<Field,{field:Field;edges:number[];omitted:number;bins:Bin[]}>;map:{dm_edges:number[];snr_edges:number[];omitted:number;cells:Counts[][]}|null;trials:Trial[];miss_reasons?:Record<'t1'|'t2',ReasonGroup>};
export type Measurement='snr_ratio'|'dm_error';
export type Selection={label:string;date?:string;field?:Field;measurement?:Measurement;lo?:number;hi?:number;last?:boolean;dm?:[number,number,boolean];snr?:[number,number,boolean];reason?:{stage:'t1'|'t2';code:string}};
export const FIELD_LABELS:Record<Field,string>={dm:'DM (pc cm⁻³)',injected_fwhm_ms:'Injected width · FWHM (ms)',inject_snr:'Injected S/N'};
export const fmt=(v:number|null|undefined,d=1)=>v==null||!Number.isFinite(v)?'N/A':Number(v.toFixed(d)).toString();
export const percent=(v:number|null|undefined)=>v==null||!Number.isFinite(v)?'N/A':`${fmt(v*100)}%`;
export function inBin(v:number|null,lo:number,hi:number,last=false){return v!==null&&v>=lo&&(v<hi||(last&&v===hi));}
export function matches(t:Trial,s:Selection|null){
  if(!s)return true;
  if((s.field||s.dm||s.snr)&&!t.eligible)return false;
  if(s.date&&t.date!==s.date)return false;
  if(s.reason&&(t.outcome!=='missed_'+s.reason.stage||t.miss_reason?.code!==s.reason.code))return false;
  if(s.field&&!inBin(t[s.field],s.lo!,s.hi!,s.last))return false;
  if(s.measurement&&!inBin(measurementValue(t,s.measurement),s.lo!,s.hi!,s.last))return false;
  if(s.dm&&!inBin(t.dm,...s.dm))return false;
  if(s.snr&&!inBin(t.inject_snr,...s.snr))return false;
  return true;
}
export function dateInZone(zone:string){
  const parts=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
  return ['year','month','day'].map(k=>parts.find(p=>p.type===k)!.value).join('-');
}
export function shiftDate(date:string,days:number){const d=new Date(date+'T12:00:00Z');d.setUTCDate(d.getUTCDate()+days);return d.toISOString().slice(0,10);}
export function shortDate(date:string){return new Intl.DateTimeFormat('en-GB',{timeZone:'UTC',day:'2-digit',month:'short'}).format(new Date(date+'T12:00:00Z'));}
export function countTitle(c:Counts){return c.completed_fired?`${c.recovered} / ${c.completed_fired} recovered · ${percent(c.fraction)}`:'No completed, fired injections';}
/** Bars show the observed fraction only; empty bins are not measured zeroes. */
export function recoveryBars(bins:Bin[],label='S/N'){
  return bins.flatMap((b,index)=>b.fraction===null||!b.completed_fired?[]:[{
    x:(b.lo+b.hi)/2,y:b.fraction*100,bar:[b.lo,b.hi] as [number,number],
    text:`${b.recovered}/${b.completed_fired}`,label:`${label} ${fmt(b.lo)}–${fmt(b.hi)}\n${countTitle(b)}`,index,
  }]);
}

/** Reported recovered DM, not the separate expected-width model's DM mismatch. */
export function measurementValue(t:Trial,metric:Measurement):number|null{
  if(t.outcome!=='recovered')return null;
  const a=metric==='snr_ratio'?t.rec_snr:t.rec_dm,b=metric==='snr_ratio'?t.inject_snr:t.dm;
  if(a==null||b==null||!Number.isFinite(a)||!Number.isFinite(b)||(metric==='snr_ratio'&&b<=0))return null;
  const value=metric==='snr_ratio'?a/b:a-b;
  return Number.isFinite(value)?value:null;
}

/** Bounded, equal-width bins include all finite measurements and the equality reference. */
export function measurementHistogram(trials:Trial[],metric:Measurement){
  const recovered=trials.filter(t=>t.outcome==='recovered');
  const values=recovered.map(t=>measurementValue(t,metric)).filter((v):v is number=>v!==null).sort((a,b)=>a-b);
  const reference=metric==='snr_ratio'?1:0;
  const min=Math.min(reference,...values),max=Math.max(reference,...values);
  const span=Math.max(max-min,metric==='snr_ratio'?.5:1),power=10**Math.floor(Math.log10(span/12));
  const step=([1,2,2.5,5,10].find(n=>n*power>=span/12)??10)*power;
  const lo=Math.floor((max===min?min-span/2:min)/step)*step;
  const hi=Math.ceil((max===min?max+span/2:max)/step)*step;
  const n=Math.max(1,Math.round((hi-lo)/step));
  const edges=Array.from({length:n+1},(_,i)=>Number((lo+i*step).toPrecision(12)));
  const bins=edges.slice(0,-1).map((lo,i)=>({lo,hi:edges[i+1],count:0}));
  for(const v of values){const index=bins.findIndex((b,i)=>inBin(v,b.lo,b.hi,i===bins.length-1));if(index>=0)bins[index].count++;}
  const mid=Math.floor(values.length/2),median=values.length?(values[mid]+values[Math.floor((values.length-1)/2)])/2:null;
  return {bins,edges,median,reference,count:values.length,omitted:recovered.length-values.length};
}
