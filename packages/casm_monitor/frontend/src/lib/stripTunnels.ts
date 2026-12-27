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
 * server leaves it unused, without an error shown. Strips are spread over the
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
  /** Probe reply deadline (ms). */
  timeoutMs:number;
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
type Port={port:number;label:string;origin:string;live:boolean;misses:number;faults:number;due:number};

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
  private running=false;private probing=false;private again=false;private lastEvent=-Infinity;private everLive=false;
  private cancel:(()=>void)|null=null;private listeners=new Set<(retired:string[])=>void>();
  constructor(private o:TunnelOptions){
    const {protocol,hostname,port}=o.page;
    const entry=(label:string,host:string,p:number):Port=>({port:p,label,origin:`${protocol}//${host}:${p}`,live:false,misses:0,faults:0,due:-Infinity});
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
  /** Stop probing and send every strip to the page's origin. Live ports are
   * dropped and probed at the next start before any strip uses them. */
  stop(){
    this.running=false;this.cancel?.();this.cancel=null;
    for(const p of this.ports)if(p.live){p.live=false;p.faults=0;p.due=-Infinity;}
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
  ok(origin:string){const p=this.ports.find(x=>x.origin===origin);if(p)p.faults=0;}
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
    if(this.probing){this.again=true;return;}
    const now=this.now(),due=this.ports.filter(p=>p.due<=now);
    if(!due.length){this.arm();return;}
    this.probing=true;
    void this.round(due).finally(()=>{this.probing=false;if(this.again){this.again=false;this.run();}else this.arm();});
  }
  /** Wake at the earliest due probe. */
  private arm(){
    this.cancel?.();this.cancel=null;
    if(!this.running||this.probing)return;
    const next=Math.min(...this.ports.map(p=>p.due));
    if(Number.isFinite(next))this.cancel=this.schedule(()=>{this.cancel=null;this.run();},Math.max(0,next-this.now()));
  }
  /** One identity read: its id, or null for any failure (refused, foreign, timeout, not JSON). */
  private async identity(url:string):Promise<string|null>{
    const controller=new AbortController(),cancel=this.schedule(()=>controller.abort(),this.o.timeoutMs);
    try{
      const r=await this.o.fetch(url,{signal:controller.signal,cache:'no-store',credentials:'omit'});
      if(!r.ok)return null;
      const body=await r.json();
      return typeof body?.instance==='string'&&body.instance?body.instance:null;
    }catch{return null;}
    finally{cancel();}
  }
  private async round(due:Port[]){
    const ids=await Promise.all(due.map(p=>this.identity(p.origin+IDENTITY_PATH)));
    // The page's own id is read only when some port answered: no request otherwise.
    const own=ids.some(Boolean)?await this.identity(IDENTITY_PATH):null;
    const now=this.now(),retired:Port[]=[];
    let added=false;
    due.forEach((p,k)=>{
      if(own&&ids[k]===own){
        if(!p.live){p.live=true;added=true;this.everLive=true;}
        p.faults=0;p.misses=0;p.due=now+this.o.intervalMs;
      }else{
        if(p.live)retired.push(p);
        p.misses++;p.due=now+Math.min(this.o.maxIntervalMs,this.o.intervalMs*2**(p.misses-1));
      }
    });
    if(retired.length||added)this.change(retired,added);
  }
}
