/** Download rate of the page's own link, from the resource timing of replies it
 * already reads: body bytes over the time from the first to the last body byte.
 * The rate is the median of the last `keep` array snapshots of at least
 * `minBytes` read from the network while no strip download was running (strips
 * share the link and slow the snapshot). Until such a snapshot is seen, the
 * first strip read from the page's origin (at least `stripMinBytes`) gives it.
 * A revalidated or cached reply transfers less than its body and is skipped;
 * strips from extra tunnels carry no timing (other origins). */
export type TimingEntry={name:string;encodedBodySize:number;transferSize:number;responseStart:number;responseEnd:number};
export type LinkRateOptions={snapshot:(url:string)=>boolean;minBytes:number;strip:(url:string)=>boolean;stripMinBytes:number;keep:number};

export class LinkRate {
  private samples:number[]=[];private first:number|null=null;private busy:()=>boolean=()=>false;
  constructor(private o:LinkRateOptions){}
  /** Strip downloads running now: snapshot samples taken meanwhile are skipped. */
  setBusy(busy:()=>boolean){this.busy=busy;}
  record(e:TimingEntry){
    const ms=e.responseEnd-e.responseStart;
    if(!(ms>0)||e.transferSize<e.encodedBodySize)return;
    const rate=e.encodedBodySize/ms*1000;
    if(this.o.snapshot(e.name)){
      if(e.encodedBodySize<this.o.minBytes||this.busy())return;
      this.samples.push(rate);if(this.samples.length>this.o.keep)this.samples.shift();
    }else if(this.first===null&&this.o.strip(e.name)&&e.encodedBodySize>=this.o.stripMinBytes)this.first=rate;
  }
  /** Bytes per second; null before any sample. */
  rate(){
    if(!this.samples.length)return this.first;
    const s=[...this.samples].sort((a,b)=>a-b),k=s.length>>1;
    return s.length%2?s[k]:(s[k-1]+s[k])/2;
  }
}

/** The array snapshot (0.6 MB autos, 1.5 MB crosses), read before every view;
 * the first non-hover strip when no snapshot sample exists. */
export const linkRate=new LinkRate({snapshot:url=>/\/api\/science\/array\?/.test(url),minBytes:256*1024,
  strip:url=>/\/api\/science\/array\/strip(-group)?\?/.test(url)&&!/[?&]encoding=hover/.test(url),stripMinBytes:64*1024,keep:5});

/** Record the snapshot and strip replies of this tab; once. */
let installed=false;
export function installLinkRate(){
  if(installed||typeof PerformanceObserver==='undefined')return;
  installed=true;
  try{new PerformanceObserver(list=>{for(const e of list.getEntries())linkRate.record(e as PerformanceResourceTiming);}).observe({type:'resource',buffered:true});}
  catch{/* no resource timing: the link counts as slow */}
}
