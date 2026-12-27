import type {StripCache,StripEncoding,StripLoader,StripManifest,StripTables} from '../../lib/visibilityStrips';
import {plan,revision,type StripTarget} from './stripWaterfallModel';

/** One strip table to download and what the page would draw from it. */
export type EarlyView={table:string;target:StripTarget};
/** One recorded strip view: its array snapshot, then the tables its data gives
 * (one, or the two antenna groups of a split load), in order. */
export type EarlyItem={snapshot:string;views:(data:any)=>EarlyView[]};
export type EarlyDeps={
  /** The off switch (STRIP_EARLY_PREFETCH): false never reads anything. */
  enabled:boolean;
  /** True while a Visibilities page is mounted: the page owns the loader and its contexts. */
  paused:()=>boolean;
  /** The shared loader, or the part of it the early download may use. */
  loader:Pick<StripLoader,'plan'|'prefetchReady'|'track'>;cache:StripCache;tables:StripTables;
  /** Mark a table read as prefetch work: quiet, tracked, its bytes counted. */
  prefetchTable:(url:string)=>void;
  /** The views to download, most recent first; empty when none was opened lately. */
  items:()=>EarlyItem[];
  /** The held snapshot and when it was read (ms clock). */
  held:(url:string)=>{data:unknown;at:number}|undefined;
  /** Read the snapshot quietly into the page's read cache, its bytes counted. */
  readSnapshot:(url:string)=>Promise<unknown>;
  setContexts:(contexts:Map<string,{m:StripManifest;k:number;encoding:StripEncoding}>)=>void;
  /** Time of the latest user input in this tab (ms clock). */
  lastInput:()=>number;
  /** Snapshot age that makes a refresh due; a refresh needs input within `inputMs`. */
  refreshMs:number;inputMs:number;retryMs:number;now?:()=>number;schedule?:(run:()=>void,ms:number)=>void;
};

/** While no Visibilities page is mounted: the snapshot, tables and strips of
 * the strip views this browser opened lately (`items`), as background work of
 * the shared loader. Every read waits for `loader.prefetchReady()`: idle time
 * without foreground work on any page, the per-minute byte cap, a visible tab
 * and the one background connection. A view's tables are read once the
 * previous view is held. After that first pass, a snapshot older than
 * `refreshMs` is read again (then new strips) only if the tab had input within
 * `inputMs`; an untouched tab stops refreshing until its next input. `stop`
 * drops the queue; reads already running complete into the caches. */
export class EarlyStripPrefetch {
  private reading=false;private stopped=false;private failedAt=-Infinity;private wake:number|null=null;
  constructor(private d:EarlyDeps){}
  private now(){return this.d.now?.()??Date.now();}
  private later(at:number){
    if(this.wake!==null&&this.wake<=at)return;
    this.wake=at;
    const schedule=this.d.schedule??((run:()=>void,ms:number)=>{setTimeout(run,ms);});
    schedule(()=>{if(this.wake===at){this.wake=null;this.update();}},Math.max(0,at-this.now()));
  }
  /** Take the next step; call on every change of the caches, loader, pages or input. */
  update(){
    if(this.stopped||!this.d.enabled||this.d.paused())return;
    const now=this.now(),touched=now-this.d.lastInput()<this.d.inputMs;
    const urls:string[]=[],contexts=new Map<string,{m:StripManifest;k:number;encoding:StripEncoding}>();
    for(const item of this.d.items()){
      const held=this.d.held(item.snapshot),stale=!!held&&now-held.at>=this.d.refreshMs;
      if(!held||stale&&touched){
        if(this.reading){/* one snapshot read at a time */}
        else if(now-this.failedAt<this.d.retryMs)this.later(this.failedAt+this.d.retryMs);
        else if(this.d.loader.prefetchReady()){
          this.reading=true;
          void this.d.loader.track(this.d.readSnapshot(item.snapshot)).catch(()=>{this.failedAt=this.now();})
            .finally(()=>{this.reading=false;this.update();});
        }
      }else if(!stale&&touched)this.later(held.at+this.d.refreshMs);
      if(!held)break;
      let work=false;
      for(const v of item.views(held.data)){
        const m=this.d.tables.get(v.table);
        if(!m){
          if(!this.d.tables.reading(v.table)&&!this.d.tables.error(v.table)&&this.d.loader.prefetchReady()){
            this.d.prefetchTable(v.table);this.d.tables.want(v.table);
          }
          work=true;break;
        }
        const p=plan(revision(v.target,m,this.d.cache));
        urls.push(...p.urls);p.contexts.forEach((c,u)=>contexts.set(u,c));
        if(p.urls.length){work=true;break;}
      }
      if(work)break;
    }
    this.d.setContexts(contexts);
    this.d.loader.plan([],urls);
  }
  /** Drop the queue; running reads complete into the caches (the page may want them). */
  stop(){this.stopped=true;this.d.loader.plan([],[],false);}
}
