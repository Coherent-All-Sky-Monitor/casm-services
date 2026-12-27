/** Extra origins for strip downloads, only for a page opened at 127.0.0.1 or
 * localhost. Two kinds, both in `ports`:
 * - the page's own port under the other loopback name (`names`). A browser opens
 *   at most six connections per host name, and each reply waits a round trip and
 *   is limited on its own, so a second name fills the same SSH tunnel better.
 *   Users set up nothing.
 * - extra SSH tunnels on other local ports. One SSH connection caps its own
 *   throughput, so separate connections add bandwidth.
 * An origin is used only after its identity reply equals the one from the
 * page's own origin: a refused port, a foreign service, a timeout or another
 * server leaves it unused, without an error shown. No reply in time says little
 * on a busy tunnel, where a probe waits behind the downloads: an origin in use
 * then stays in use, and one not in use is asked again soon. Strips are spread over the
 * page's origin and the live ones by rendezvous hashing of their path and
 * query, so a strip keeps its origin (and its HTTP cache entry) while the set
 * of live origins is unchanged. */

import {PlaybackRequestError,transportRetryable} from './playbackBuffer';

export const IDENTITY_PATH='/api/instance';

export type TunnelPage={protocol:string;hostname:string;port:string};
export type TunnelOptions={
  page:TunnelPage;ports:number[];
  /** Loopback names to try on the page's own port; the page's own name is skipped. */
  names?:string[];
  /** Probe reads: quiet, never page foreground work. */
  fetch:(url:string,init:RequestInit)=>Promise<Response>;
  /** Probe reply deadline (ms), and the first wait after a probe without a reply. */
  timeoutMs:number;silentMs:number;
  /** Re-probe of a live port, and the first wait after a probe that failed (ms). */
  intervalMs:number;
  /** The wait after failed probes doubles up to this (ms): each probe of a closed port is one browser console error. */
  maxIntervalMs:number;
  /** Online, a shown tab or a focused window make every port due, at most once
   * per this (ms), once some port has been live in this tab; before that, events
   * do not probe and the ports keep the timer's backoff. */
  eventMs:number;
  now?:()=>number;schedule?:(run:()=>void,ms:number)=>()=>void;
};
type Port={port:number;label:string;origin:string;live:boolean;misses:number;faults:number;due:number;probing:boolean;again:boolean};
/** One identity read: the server's id; 'silent': no reply in time; null: refused, foreign or not JSON. */
type Identity={id:string}|'silent'|null;

export const loopbackPage=(p:{hostname:string})=>p.hostname==='127.0.0.1'||p.hostname==='localhost';

/** 32-bit string hash: FNV-1a, then the murmur3 finaliser. */
export function hash32(text:string){
  let h=0x811c9dc5;
  for(let i=0;i<text.length;i++){h^=text.charCodeAt(i);h=Math.imul(h,0x01000193);}
  h^=h>>>16;h=Math.imul(h,0x85ebca6b);h^=h>>>13;h=Math.imul(h,0xc2b2ae35);h^=h>>>16;
  return h>>>0;
}

/** Rendezvous (highest random weight) choice of a label for `key`: a key keeps
 * its label whichever other labels come or go. */
export function rendezvous(key:string,labels:string[]){
  let best=labels[0],top=-1;
  for(const label of labels){const w=hash32(`${label}|${key}`);if(w>top){top=w;best=label;}}
  return best;
}

export class StripTunnels {
  readonly ports:Port[];
  private running=false;private lastEvent=-Infinity;private everLive=false;private own:Promise<Identity>|null=null;
  private cancel:(()=>void)|null=null;private listeners=new Set<(retired:string[])=>void>();
  constructor(private o:TunnelOptions){
    const {protocol,hostname,port}=o.page;
    const entry=(label:string,host:string,p:number):Port=>({port:p,label,origin:`${protocol}//${host}:${p}`,live:false,misses:0,faults:0,due:-Infinity,probing:false,again:false});
    this.ports=[...(port?o.names??[]:[]).filter(n=>n!==hostname).map(n=>entry(n,n,Number(port))),
      ...o.ports.filter(p=>String(p)!==port).map(p=>entry(String(p),hostname,p))];
  }
  private now(){return this.o.now?.()??Date.now();}
  private schedule(run:()=>void,ms:number){
    if(this.o.schedule)return this.o.schedule(run,ms);
    const t=setTimeout(run,ms);return ()=>clearTimeout(t);
  }
  get active(){return this.running;}
  /** Live extra origins: the other name first, then the tunnels in port order. */
  live(){return this.ports.filter(p=>p.live).map(p=>p.origin);}
  /** Whether `origin` is the page's own port under another name. */
  named(origin:string){return this.ports.some(p=>p.origin===origin&&String(p.port)===this.o.page.port);}
  /** Origin for one strip (path and query): '' is the page's own. Only while running. */
  originFor(key:string){
    if(!this.running)return '';
    const live=this.ports.filter(p=>p.live);
    if(!live.length)return '';
    const label=rendezvous(key,['page',...live.map(p=>p.label)]);
    return live.find(p=>p.label===label)?.origin??'';
  }
  /** `listener(retired)` after every change of the live set; `retired` lists origins no longer live. */
  subscribe(listener:(retired:string[])=>void){this.listeners.add(listener);return ()=>{this.listeners.delete(listener);};}
  /** Probe the ports that are due, then keep probing on their schedules. */
  start(){if(!this.running){this.running=true;this.run();}}
  /** Stop probing and send every strip to the page's origin. The next start
   * probes every port that was live; strips use the page's other name meanwhile,
   * a tunnel only after its probe. */
  stop(){
    this.running=false;this.cancel?.();this.cancel=null;
    for(const p of this.ports)if(p.live){p.live=this.named(p.origin);p.faults=0;p.due=-Infinity;}
  }
  /** Online, a shown tab or a focused window: every port is due now (probed now
   * while running), once some port has been live in this tab. */
  trigger(){
    const now=this.now();
    if(!this.everLive||now-this.lastEvent<this.o.eventMs)return;
    this.lastEvent=now;
    for(const p of this.ports)p.due=now;
    this.run();
  }
  /** A strip download on `origin` failed in transport. The first fault makes the
   * port suspect and probes it now; a second before a success (a strip or a
   * probe) retires it. False for an origin that is not an extra port. */
  fault(origin:string){
    const p=this.ports.find(x=>x.origin===origin);
    if(!p)return false;
    if(++p.faults>=2)this.change([p]);
    else{p.due=this.now();this.run();}
    return true;
  }
  /** A strip arrived from `origin`: as good as a probe. */
  ok(origin:string){const p=this.ports.find(x=>x.origin===origin);if(p){p.faults=0;if(p.live)p.due=this.now()+this.o.intervalMs;}}
  /** A strip failed on extra port `origin`: whether to try it on the page's
   * origin now. A readable HTTP error status came from the server through a
   * working port: retryable ones (408, 429, 5xx) go to the page's origin and
   * the port is not blamed. A transport failure (status 0: refused, cut,
   * stalled, or a reply the browser hides because it lacks the CORS header,
   * as the server's reply to an unhandled exception does) is a port fault. */
  failed(origin:string,error:unknown){
    if(error instanceof PlaybackRequestError&&error.status>0)return error.retryable;
    return transportRetryable(error)&&this.fault(origin);
  }
  /** Mark `retired` not live, probe them on the failure schedule, tell listeners. */
  private change(retired:Port[],added=false){
    const gone=retired.filter(p=>p.live),now=this.now();
    for(const p of retired){
      if(p.live){p.live=false;p.misses=Math.max(p.misses,1);p.due=now+this.o.intervalMs;}
      p.faults=0;
    }
    if(gone.length||added){const origins=gone.map(p=>p.origin);this.listeners.forEach(f=>f(origins));}
    this.arm();
  }
  private run(){
    if(!this.running)return;
    const now=this.now();
    for(const p of this.ports)if(p.due<=now){
      if(p.probing)p.again=true;
      else void this.probe(p);
    }
    this.arm();
  }
  /** Wake at the earliest due probe. */
  private arm(){
    this.cancel?.();this.cancel=null;
    if(!this.running)return;
    const next=Math.min(...this.ports.filter(p=>!p.probing).map(p=>p.due));
    if(Number.isFinite(next))this.cancel=this.schedule(()=>{this.cancel=null;this.run();},Math.max(0,next-this.now()));
  }
  private async identity(url:string):Promise<Identity>{
    let late=false;
    const controller=new AbortController(),cancel=this.schedule(()=>{late=true;controller.abort();},this.o.timeoutMs);
    try{
      const r=await this.o.fetch(url,{signal:controller.signal,cache:'no-store',credentials:'omit'});
      if(!r.ok)return null;
      const body=await r.json();
      return typeof body?.instance==='string'&&body.instance?{id:body.instance}:null;
    }catch{return late?'silent':null;}
    finally{cancel();}
  }
  /** Ask one port. The page's own id is read only when some port answered, once
   * for the ports that answer together: no request otherwise. */
  private async probe(p:Port){
    // Not due while it runs: only an event or a fault after this moment asks again.
    p.probing=true;p.again=false;p.due=Infinity;
    const theirs=await this.identity(p.origin+IDENTITY_PATH);
    let own:Identity=null;
    if(theirs&&theirs!=='silent')own=await (this.own??=this.identity(IDENTITY_PATH).finally(()=>{this.own=null;}));
    p.probing=false;
    const now=this.now(),silent=theirs==='silent'||own==='silent',wasLive=p.live;
    if(theirs&&own&&!silent&&(theirs as {id:string}).id===(own as {id:string}).id){
      p.live=true;this.everLive=true;p.faults=0;p.misses=0;p.due=now+this.o.intervalMs;
      if(!wasLive)this.change([],true);
    }else if(silent&&wasLive)p.due=now+this.o.intervalMs;
    else{
      p.misses++;const due=now+Math.min(this.o.maxIntervalMs,(silent?this.o.silentMs:this.o.intervalMs)*2**(p.misses-1));
      if(wasLive)this.change([p]);
      p.due=due;
    }
    if(p.again){p.again=false;p.due=now;this.run();}else this.arm();
  }
}
