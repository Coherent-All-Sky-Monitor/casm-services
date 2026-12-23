import type {Activity} from './visibilityStrips';

/** Network activity of whichever page is shown, so background downloads can
 * yield to it. A fetch() counts as running from its call until its resource
 * timing entry (the end of its body), its failure, or `bodyWaitMs` after its
 * headers when no entry comes (a cancelled or unread body). Installing the
 * monitor and every finished resource of any kind (fetch, image, script, style)
 * set `last`. Requests made
 * through `quietFetch` are background work: neither counted nor timed.
 * Chromium also gives a failed fetch (refused, aborted, cut) a timing entry,
 * a few ms after the promise rejects: that late entry is matched to the failed
 * request for up to `bodyWaitMs`, so it neither counts as foreground work nor
 * ends a retry of the same URL. */
export type ActivityMonitor=Activity&{
  fetch:typeof fetch;quietFetch:typeof fetch;
  /** One finished resource from a PerformanceObserver: absolute URL. */
  finished:(url:string)=>void;
  subscribe:(listener:()=>void)=>()=>void;
  readonly running:number;
};

const absolute=(input:RequestInfo|URL,base:string)=>{
  try{return new URL(typeof input==='string'?input:input instanceof URL?input.href:input.url,base).href;}catch{return String(input);}
};

export function createActivity(native:typeof fetch,{now=Date.now,base='http://localhost/',bodyWaitMs=60_000,
  schedule=(run:()=>void,ms:number)=>{setTimeout(run,ms);}}:{now?:()=>number;base?:string;bodyWaitMs?:number;
  schedule?:(run:()=>void,ms:number)=>void}={}):ActivityMonitor{
  // Requests by URL, oldest first: a timing entry ends the oldest of its URL.
  // `failed`: foreground requests that failed, waiting for their late entry
  // (each removed after bodyWaitMs, so at most the failures of that time).
  const open=new Map<string,number[]>(),quiet=new Map<string,number[]>(),failed=new Map<string,number[]>(),listeners=new Set<()=>void>();
  // The page load is foreground work: idle time starts at install.
  let running=0,last=now(),ids=0;
  const notify=()=>listeners.forEach(f=>f());
  const add=(map:Map<string,number[]>,url:string,id:number)=>{const list=map.get(url);if(list)list.push(id);else map.set(url,[id]);};
  /** Remove `id` (or the oldest) of `url`; whether one was there. */
  const take=(map:Map<string,number[]>,url:string,id?:number)=>{
    const list=map.get(url);if(!list)return false;
    const k=id===undefined?0:list.indexOf(id);if(k<0)return false;
    list.splice(k,1);if(!list.length)map.delete(url);return true;
  };
  const release=(url:string,id?:number)=>{if(take(open,url,id)){running--;last=now();notify();}};
  const tracked:typeof fetch=(input,init)=>{
    const url=absolute(input,base),id=++ids;add(open,url,id);running++;last=now();notify();
    return native(input,init).then(response=>{schedule(()=>release(url,id),bodyWaitMs);return response;},error=>{
      release(url,id);add(failed,url,id);schedule(()=>take(failed,url,id),bodyWaitMs);throw error;});
  };
  const quietFetch:typeof fetch=(input,init)=>{
    const url=absolute(input,base),id=++ids;add(quiet,url,id);
    // Kept after a failure too: its late entry still belongs to background work.
    const later=()=>schedule(()=>take(quiet,url,id),bodyWaitMs);
    return native(input,init).then(response=>{later();return response;},error=>{later();throw error;});
  };
  return {
    fetch:tracked,quietFetch,
    finished:url=>{
      if(take(quiet,url))return;
      if(take(failed,url)){last=now();notify();return;}
      if(open.has(url))release(url);else{last=now();notify();}
    },
    busy:()=>running>0,last:()=>last,
    subscribe:listener=>{listeners.add(listener);return()=>{listeners.delete(listener);};},
    get running(){return running;},
  };
}

/** Plain fetch and an idle page until installed (node tests, other callers). */
let monitor:ActivityMonitor|null=null;
const listeners=new Set<()=>void>();
export const foregroundActivity:Activity&{subscribe:(listener:()=>void)=>()=>void}={
  busy:()=>!!monitor?.busy(),last:()=>monitor?.last()??-Infinity,
  subscribe:listener=>{listeners.add(listener);return()=>{listeners.delete(listener);};},
};
export const quietFetch:typeof fetch=(input,init)=>monitor?monitor.quietFetch(input,init):fetch(input,init);

/** Count the page's fetch() calls and finished resources; once per tab. */
export function installForegroundActivity(){
  if(monitor||typeof window==='undefined'||typeof window.fetch!=='function')return;
  const m=createActivity(window.fetch.bind(window),{base:window.location.href});
  monitor=m;window.fetch=m.fetch;m.subscribe(()=>listeners.forEach(f=>f()));
  if(typeof PerformanceObserver!=='undefined'){
    try{new PerformanceObserver(list=>{for(const e of list.getEntries())m.finished(e.name);}).observe({type:'resource'});}catch{/* no resource timing: idle rule only */}
  }
}
