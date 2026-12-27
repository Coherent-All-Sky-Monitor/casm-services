import {candEventsUrl,candPlotUrl} from './api';
import {FIRST_PLOTS,firstPlot} from './plotOrder';
import type {CandEventsResponse} from './types';
import {headlinePlot,historyDays,HISTORY_SOURCE,sourceHistoryUrl,type SourceHistory} from './sourceHistory';

/** Read again after this long, so a tab opens with recent data and its newest plots. */
export const TAB_READ_EVERY_MS=5*60_000;
/** Without a request of the open page for this long, it is at rest. */
export const TAB_READ_IDLE_MS=1500;
/** Only while someone uses the monitor. */
export const TAB_READ_INPUT_MS=10*60_000;

/** The first replies and plots of one other tab. */
export type TabRead={path:string;read:()=>Promise<unknown>|undefined};
export const CANDIDATES_URL=candEventsUrl({view:'candidates',include_plots:true});
/** The plots on screen when the Candidates tab opens. */
export const candidatePlots=(data:CandEventsResponse)=>data.events.filter(e=>e.plots?.length).slice(0,FIRST_PLOTS)
  .map(e=>candPlotUrl(e.name,firstPlot(e.name,e.plots!)));
/** The plots on screen when the Source history tab opens. */
export const historyPlots=(data:SourceHistory)=>[...historyDays(data,'detections').values()].slice(0,FIRST_PLOTS)
  .flatMap(rows=>headlinePlot(rows)?.url??[]) as string[];
/** A tab whose reply names its plots: the reply, then the plots one after another. */
export const withPlots=<T,>(path:string,url:string,plots:(data:T)=>string[],reply:(url:string)=>Promise<T>,picture:(url:string)=>Promise<unknown>):TabRead=>
  ({path,read:async()=>{for(const plot of plots(await reply(url)))await picture(plot);}});
export const plotTabs=(reply:<T>(url:string)=>Promise<T>,picture:(url:string)=>Promise<unknown>):TabRead[]=>[
  withPlots<CandEventsResponse>('/cands',CANDIDATES_URL,candidatePlots,reply,picture),
  withPlots<SourceHistory>('/sources',sourceHistoryUrl(HISTORY_SOURCE),historyPlots,reply,picture)];

/** Reads what the other tabs show first, one read at a time and only while the
 * open page is at rest: a click never waits behind it for long. A failure is
 * silent and tried again at the next turn. */
export class TabReads{
  private last=new Map<string,number>();
  private running=false;
  constructor(private reads:TabRead[],private atRest:()=>boolean,private now:()=>number=Date.now){}
  /** Start the next read that is due; `path` is the open page. */
  step(path:string){
    if(this.running||!this.atRest())return false;
    const now=this.now(),next=this.reads.find(r=>r.path!==path&&now-(this.last.get(r.path)??-Infinity)>=TAB_READ_EVERY_MS);
    if(!next)return false;
    this.last.set(next.path,now);this.running=true;
    void Promise.resolve().then(()=>next.read()).catch(()=>undefined).finally(()=>{this.running=false;});
    return true;
  }
}
