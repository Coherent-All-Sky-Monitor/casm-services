/** Downloads of the All pairs map: which samples the cells on screen still miss, coarse grids first. */
import {CHANNEL_OFFSET,covered,decodeBlock,gridStart,joined,missingParts,PAIR_MAP_FORMAT,pairsText,TOP_LEVEL,
  type Interval,type PairQuantity,type PairTable,type Sheet} from './pairMap';

/** What every sample of one picture shares. */
export type PairFamily={quantity:PairQuantity;reference:string;first:number;stop:number;mean:boolean;
  /** Fine steps, for a spectrum in a large cell. */fine?:boolean;night?:string;nightEstimator?:string};
/** What the map draws now. `ids` in the order they are wanted; channel step 2**a, integration step 2**b;
 * `newest`: only the last integration (one spectrum per pair); `coarse`: steps for cells of a few pixels;
 * `ahead`: a longer span to download at integration step 2**b once the rest is here. */
export type PairWant={table:PairTable;from:number;to:number;ids:number[];a:number;b:number;newest:boolean;coarse?:boolean;
  ahead?:{from:number;to:number;a:number;b:number}};
type Part={obs:string;b:number;from:number;to:number};
/** A grid of its own: a window's mean. */
const MEAN=-1;
/** What a pair has, by grid. Pairs with the same samples share one, so a plan looks once at each. */
type Cover=ReadonlyMap<string,Interval[]>;
const NOTHING:Cover=new Map();
/** The coarsest grid that holds integration n. */
const levelOf=(n:number)=>{let b=0;while(b<TOP_LEVEL&&n%2**(b+1)===0)b++;return b;};
type Job={ids:number[];parts:Part[];a:number;have:number|null;url:string;stage:number;ahead:boolean};

/** Samples per request, about a quarter of a megabyte: the first picture of 90 inputs in one. */
export const JOB_SAMPLES=500_000;
export const JOBS_AT_ONCE=3;
export const STORE_BYTES=128<<20;
/** Integrations of a window mean at most: evenly spaced ones when the window has more. */
export const MEAN_INTEGRATIONS=40;
/** The step 2**b of a window mean over `recorded` integrations. */
export function meanStep(recorded:number){let b=0;while(b<TOP_LEVEL&&recorded/2**b>MEAN_INTEGRATIONS)b++;return b;}
const RETRY_MS=[2000,5000,15000,30000];

export class PairMapStore{
  private sheets=new Map<number,Sheet[]>();
  private cover=new Map<number,Cover>();
  private all=new Set<Sheet>();private bytes=0;private next=1;private clock=0;
  private running=new Map<AbortController,Job>();private failures=0;private retry:ReturnType<typeof setTimeout>|undefined;
  private want:PairWant|null=null;private listeners=new Set<()=>void>();
  /** Goes up with every sheet that arrives. */
  version=0;error='';
  constructor(private path:string,readonly family:PairFamily,private read:(url:string,signal:AbortSignal)=>Promise<ArrayBuffer>){}
  subscribe(f:()=>void){this.listeners.add(f);return()=>{this.listeners.delete(f);};}
  private tell(){this.listeners.forEach(f=>f());}
  sheetsOf(id:number):Sheet[]{const l=this.sheets.get(id)??[];for(const s of l)s.used=this.clock;return l;}
  get busy(){return this.running.size>0;}
  /** What to download now; null stops after the running requests. */
  ask(want:PairWant|null){this.want=want;this.clock++;this.pump();}
  retryNow(){this.failures=0;this.error='';clearTimeout(this.retry);this.retry=undefined;this.pump();this.tell();}
  stop(){this.want=null;clearTimeout(this.retry);this.retry=undefined;for(const c of this.running.keys())c.abort();}
  /** Whether every wanted pair has its first picture. */
  get ready(){
    if(!this.want||[...this.running.values()].some(j=>!j.stage&&!j.ahead))return false;
    const next=this.nextOf(this.want,1);return !next||!next.url;
  }

  /** The next request, or null when everything asked for is here or on its way. */
  plan():Job|null{
    const w=this.want;if(!w||!w.ids.length)return null;
    return this.nextOf(w)??(w.ahead?this.nextOf({...w,...w.ahead,newest:false},undefined,true):null);
  }
  /** The next request of the first `most` stages. */
  private nextOf(w:PairWant,most?:number,ahead=false):Job|null{
    const stages=this.stages(w).slice(0,most);
    for(const [stage,parts] of stages.entries()){
      // Pairs that miss the same part of this stage go together.
      type Missing={ids:number[];parts:Part[];have:number|null};
      const groups=new Map<string,Missing>(),seen=new Map<Cover,Missing|null>();
      for(const id of w.ids){
        const have=this.cover.get(id)??NOTHING;let g=seen.get(have);
        if(g===undefined){
          g=null;
          for(const p of parts)for(const m of missingParts(have.get(this.unit(p)),p.from,p.to,w.a)){
            g??={ids:[],parts:[],have:m.have};
            if(m.have===g.have)g.parts.push({...p,from:m.from,to:m.to});
          }
          if(g){const key=`${g.have}|${g.parts.map(p=>`${p.obs},${p.b},${p.from},${p.to}`).join('|')}`,same=groups.get(key);if(same)g=same;else groups.set(key,g);}
          seen.set(have,g);
        }
        g?.ids.push(id);
      }
      const g=groups.values().next().value;
      if(g)return this.job(w,g.ids,g.parts,g.have,stage,ahead);
    }
    return null;
  }
  private unit(p:Part){return `${p.obs}~${p.b}${p.b===MEAN?`~${p.from}~${p.to}`:''}`;}
  /** Parts of the window by stage, coarse to fine. */
  private stages(w:PairWant):Part[][]{
    const segments=w.table.segments.map(s=>({obs:s.obs,n:s.n.filter(n=>{const t=s.start+n*w.table.integration_s;return t>=w.from-1&&t<=w.to+1;})})).filter(s=>s.n.length);
    if(!segments.length)return [];
    if(w.newest){const s=segments[segments.length-1],n=s.n[s.n.length-1];return [[{obs:s.obs,b:levelOf(n),from:n,to:n}]];}
    if(this.family.mean)return [this.meanParts(segments,w.b)];
    const total=segments.reduce((k,s)=>k+s.n.length,0);let top=TOP_LEVEL;while(top>w.b&&total/2**top<8)top--;
    // Newest observation first; a part without a saved integration of its grid is left out.
    const parts=(b:number)=>segments.map(s=>({obs:s.obs,b,from:s.n[0],to:s.n[s.n.length-1],n:s.n})).filter(p=>{const g=gridStart(p.from,b);return p.n.some(n=>n>=g.first&&(n-g.first)%g.step===0);})
      .map(({n:_,...p})=>p).reverse();
    const out=[Array.from({length:TOP_LEVEL-top+1},(_,k)=>parts(TOP_LEVEL-k)).flat()];
    for(let b=top-1;b>=w.b;b--)out.push(parts(b));
    return out;
  }
  /** The window mean's integrations: every 2**b-th. One unit per window, as a mean cannot be added to. */
  private meanParts(segments:{obs:string;n:number[]}[],b:number):Part[]{
    const step=2**b,parts=segments.map(s=>({obs:s.obs,n:s.n.filter(n=>n%step===0)})).filter(s=>s.n.length);
    return parts.map(s=>({obs:s.obs,b:MEAN,from:s.n[0],to:s.n[s.n.length-1]}));
  }
  private channels(a:number,have:number|null){
    const {first,stop}=this.family,count=(s:number)=>{const at=first+((CHANNEL_OFFSET-first)%s+s)%s;return at<stop?Math.ceil((stop-at)/s):0;};
    return count(2**a)-(have===null?0:count(2**have));
  }
  private job(w:PairWant,ids:number[],parts:Part[],have:number|null,stage:number,ahead:boolean):Job|null{
    const mean=this.family.mean,samples=(p:Part)=>{const g=gridStart(p.from,p.b);return mean?1:Math.max(0,Math.floor((p.to-g.first)/g.step)+1);};
    const channels=this.channels(w.a,have);
    // Whole parts while they fit, else a piece of the first one.
    let taken:Part[]=[],T=0;const most=Math.max(1,Math.floor(JOB_SAMPLES/channels/Math.min(ids.length,64)));
    if(mean){taken=this.stages(w)[0];T=1;}else for(const p of parts){
      const n=samples(p);
      if(!taken.length&&n>most){const g=gridStart(p.from,p.b);taken=[{...p,from:g.first+(n-most)*g.step}];T=most;break;}
      if(taken.length&&(T+n>most||taken.length>=16))break;
      taken.push(p);T+=n;
    }
    // In packet order, so their names are short ranges.
    const some=ids.slice(0,Math.max(1,Math.floor(JOB_SAMPLES/channels/Math.max(1,T)))).sort((x,y)=>x-y);
    const f=this.family,q=new URLSearchParams({quantity:f.quantity,reference:f.reference,first:String(f.first),stop:String(f.stop),step:String(2**w.a),offset:String(CHANNEL_OFFSET),
      format:String(f.fine?2:w.coarse?4:3),v:String(PAIR_MAP_FORMAT),pairs:pairsText(some)});
    if(have!==null)q.set('skip',String(2**have));
    if(f.night){q.set('night',f.night);if(f.nightEstimator)q.set('night_estimator',f.nightEstimator);}
    if(mean)q.set('statistic','mean');
    // A piece between two samples of its grid has none: it counts as here.
    const asked=taken.filter(p=>samples(p)>0);
    for(const p of asked){const g=mean?{first:p.from,step:2**w.b}:gridStart(p.from,p.b);q.append('at',`${p.obs}~${g.first}~${p.to+1}~${g.step}`);}
    return {ids:some,parts:taken,a:w.a,have,url:asked.length?`${this.path}?${q}`:'',stage,ahead};
  }
  /** Change what the job's pairs have in the units of its parts. */
  private change(job:Job,to:(have:Interval[]|undefined,p:Part)=>Interval[]){
    const units=job.parts.map(p=>this.unit(p)),done=new Map<Cover,Cover>();
    for(const id of job.ids){
      const old=this.cover.get(id)??NOTHING;let now=done.get(old);
      if(!now){const c=new Map(old);job.parts.forEach((p,k)=>c.set(units[k],to(c.get(units[k]),p)));done.set(old,now=c);}
      this.cover.set(id,now);
    }
  }
  private pump(){
    if(this.retry!==undefined)return;
    while(this.running.size<JOBS_AT_ONCE){
      const job=this.plan();if(!job)break;
      // The first picture has the link for itself.
      if(job.stage&&!this.all.size&&this.running.size)break;
      const table=this.want!.table;
      this.change(job,(have,p)=>covered(have,{from:p.from,to:p.to,a:job.a}));
      if(!job.url)continue;
      const control=new AbortController();this.running.set(control,job);
      this.read(job.url,control.signal).then(buffer=>{
        const sheet=decodeBlock(buffer,job.ids,new Map(table.segments.map(s=>[s.obs,s.start])),table.integration_s,this.next++);
        this.running.delete(control);this.failures=0;this.error='';
        this.add(sheet);this.pump();this.tell();
      },error=>{
        this.running.delete(control);
        // Asked for again: what this request would have brought is missing.
        this.change(job,(have,p)=>{
          const rest=covered(have,{from:p.from,to:p.to,a:-1}).filter(h=>h.a!==-1);
          return job.have===null?rest:covered(rest,{from:p.from,to:p.to,a:job.have});
        });
        if(control.signal.aborted)return;
        this.error=(error as Error).message;
        // One wait for all requests that fail together.
        this.retry??=setTimeout(()=>{this.retry=undefined;this.pump();},RETRY_MS[Math.min(this.failures++,RETRY_MS.length-1)]);
        this.tell();
      });
    }
  }
  private add(sheet:Sheet){
    // A new integration of a grid joins the last sheet of its pairs, so sheets stay few.
    const list=this.sheets.get(sheet.slots.keys().next().value!)??[],last=list[list.length-1];
    const merged=sheet.times.length<=4&&last&&last.times.length<256?joined(last,sheet,this.next++):null;
    if(merged){this.replace(last,merged);return;}
    for(const id of sheet.slots.keys()){const l=this.sheets.get(id);if(l)this.sheets.set(id,[...l,sheet]);else this.sheets.set(id,[sheet]);}
    this.keep(sheet);
  }
  private replace(old:Sheet,sheet:Sheet){
    for(const id of sheet.slots.keys())this.sheets.set(id,this.sheets.get(id)!.map(s=>s===old?sheet:s));
    this.all.delete(old);this.bytes-=old.data.byteLength;this.keep(sheet);
  }
  private keep(sheet:Sheet){
    sheet.used=this.clock;this.all.add(sheet);this.bytes+=sheet.data.byteLength;this.version++;
    if(this.bytes<=STORE_BYTES)return;
    // What has not been drawn since the last change of view goes. Its pairs are asked for again when they come back.
    const gone=[...this.all].filter(x=>x.used!==this.clock),pairs=new Set(gone.flatMap(x=>[...x.slots.keys()]));
    for(const x of gone){this.all.delete(x);this.bytes-=x.data.byteLength;}
    for(const id of pairs){this.cover.delete(id);this.sheets.set(id,(this.sheets.get(id)??[]).filter(x=>this.all.has(x)));}
  }
}
