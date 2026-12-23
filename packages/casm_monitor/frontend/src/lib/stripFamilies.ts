/** Which strip URL family each waterfall view last downloaded, kept in
 * localStorage. A view loads either all-antenna strips (`first` null) or, split
 * for panels on screen first, the strips of its first antenna group and of the
 * rest: different URLs, so the browser's HTTP cache holds only the family that
 * was downloaded. The page and the early download follow a recent record, so a
 * reload or another tab reuses the cached strips instead of choosing again.
 * At most `limit` records, oldest dropped. Without usable storage (missing,
 * blocked, full) records live in this tab's memory only. */

import {validEstimator,validWindow} from '../components/vis/nightTemplate';

/** The controls of a strip view: enough to rebuild its snapshot and table URLs.
 * `night`: the view subtracted the night template, with its statistic and any
 * requested window (all three absent otherwise); `delayModel`: the delay model
 * it removed (absent otherwise). */
export type FamilyView={mode:string;reference:string;referenceInput:number;hours:string;band:number[];quantity:string;powerScale:string;inputs:number[];
  night?:true;nightEstimator?:'mean'|'median';nightWindow?:[number,number];delayModel?:'linear'|'phasor'};
/** `identity` is the waterfall target's identity; `at` the time of the record (ms clock). */
export type FamilyRecord={identity:string;first:number[]|null;at:number;view:FamilyView};
export type FamilyStorage=Pick<Storage,'getItem'|'setItem'>;

const numbers=(x:unknown)=>Array.isArray(x)&&x.every(v=>typeof v==='number'&&Number.isFinite(v));
function valid(r:any):r is FamilyRecord{
  const v=r?.view;
  return typeof r?.identity==='string'&&(r.first===null||numbers(r.first))&&typeof r.at==='number'&&Number.isFinite(r.at)
    &&!!v&&typeof v.mode==='string'&&typeof v.reference==='string'&&typeof v.referenceInput==='number'&&typeof v.hours==='string'
    &&numbers(v.band)&&v.band.length===2&&typeof v.quantity==='string'&&typeof v.powerScale==='string'&&numbers(v.inputs)
    &&(v.night===undefined&&v.nightEstimator===undefined&&v.nightWindow===undefined
      ||v.night===true&&validEstimator(v.nightEstimator)&&(v.nightWindow===undefined||validWindow(v.nightWindow)))
    &&(v.delayModel===undefined||v.delayModel==='linear'||v.delayModel==='phasor');
}

export class StripFamilies {
  private memory:FamilyRecord[]=[];private raw:string|null=null;
  constructor(private o:{storage:()=>FamilyStorage|null;key:string;limit:number;now?:()=>number}){}
  private now(){return this.o.now?.()??Date.now();}
  private storage(){try{return this.o.storage();}catch{return null;}}
  /** Records, oldest first; storage when readable, else this tab's copy. */
  private load(){
    const s=this.storage();
    if(!s)return this.memory;
    try{
      const raw=s.getItem(this.o.key);
      if(raw!==this.raw){
        this.raw=raw;
        const parsed=raw===null?[]:JSON.parse(raw);
        this.memory=Array.isArray(parsed)?parsed.filter(valid).slice(-this.o.limit):[];
      }
    }catch{/* unreadable or corrupt: keep this tab's copy */}
    return this.memory;
  }
  private save(records:FamilyRecord[]){
    this.memory=records;
    const s=this.storage();if(!s)return;
    try{const raw=JSON.stringify(records);s.setItem(this.o.key,raw);this.raw=raw;}catch{/* full or blocked: memory only */}
  }
  /** The record of `identity` younger than `maxAgeMs`. */
  get(identity:string,maxAgeMs:number){
    const now=this.now();
    return this.load().find(r=>r.identity===identity&&now-r.at<maxAgeMs&&r.at<=now);
  }
  /** Record the family `identity` downloads now. */
  put(identity:string,first:number[]|null,view:FamilyView){
    const records=this.load().filter(r=>r.identity!==identity);
    records.push({identity,first:first?[...first]:null,at:this.now(),view:{...view,band:[...view.band],inputs:[...view.inputs]}});
    this.save(records.slice(-this.o.limit));
  }
  /** At most `count` records younger than `maxAgeMs`, newest first. */
  recent(maxAgeMs:number,count:number){
    const now=this.now();
    return this.load().filter(r=>now-r.at<maxAgeMs&&r.at<=now).sort((a,b)=>b.at-a.at).slice(0,count);
  }
}
