/** Bounded requests. Only callers of readLoop opt into retries; actions run once. */
import {takeOpeningRead} from './openingReads';
export class RequestError extends Error {
  constructor(message:string, public retryable=false, public retryAfter=0) {
    super(message); this.name='RequestError';
  }
}
export const retryableRead = (error:unknown) => error instanceof RequestError
  ? error.retryable : error instanceof TypeError || error instanceof SyntaxError;

/** The deadline includes the response body. Racing also releases callers when a
 * transport/body reader does not respond to abort. Late results are discarded.
 */
export function withDeadline<T>(run:(signal:AbortSignal)=>Promise<T>, timeout:number,
  message:string, parent?:AbortSignal):Promise<T> {
  return new Promise((resolve,reject)=>{
    const controller=new AbortController();
    let settled=false;
    const finish=(error:unknown, value?:T)=>{
      if(settled)return;settled=true;
      clearTimeout(timer);parent?.removeEventListener('abort',abort);
      if(error){reject(error);controller.abort();}else resolve(value as T);
    };
    const abort=()=>finish(parent?.reason??new DOMException('Cancelled','AbortError'));
    const timer=setTimeout(()=>finish(new RequestError(message,true)),timeout);
    if(parent?.aborted){abort();return;}
    parent?.addEventListener('abort',abort,{once:true});
    Promise.resolve().then(()=>{
      if(controller.signal.aborted)throw new DOMException('Cancelled','AbortError');
      return run(controller.signal);
    }).then(value=>finish(null,value),error=>finish(error));
  });
}

export function requestWithDeadline<T>(url:string, init:RequestInit|undefined,
  consume:(response:Response)=>Promise<T>, timeout=30000):Promise<T> {
  const mutation=init?.method && !['GET','HEAD'].includes(init.method.toUpperCase());
  const message=mutation
    ? 'Request timed out. Its result is unknown; check the job or current state before trying again.'
    : `Data request timed out after ${Math.round(timeout/1000)} seconds.`;
  return withDeadline(async signal=>consume(await (takeOpeningRead(url,init)??fetch(url,{...init,signal}))),timeout,message,init?.signal??undefined);
}

async function readJson<T>(url:string,body:unknown,headers:Record<string,string>,timeout:number,signal?:AbortSignal) {
  return requestWithDeadline<T>(url,{
    signal, headers:body===undefined?headers:{'Content-Type':'application/json','X-CASM-Workspace':'1',...headers},
    ...(body===undefined?{}:{method:'POST',body:JSON.stringify(body)}),
  },async response=>{
    if(!response.ok){
      const error=await response.json().catch(()=>({}));
      const retryHeader=response.headers.get('Retry-After');
      const retrySeconds=retryHeader===null?0:Number(retryHeader);
      const retryAfter=Number.isFinite(retrySeconds)?retrySeconds*1000:Date.parse(retryHeader!)-Date.now();
      throw new RequestError(typeof error.detail==='string'?error.detail:JSON.stringify(error.detail??`HTTP ${response.status}`),
        [408,429,500,502,503,504].includes(response.status),Math.min(120000,Math.max(0,retryAfter||0)));
    }
    return response.json();
  },timeout);
}

/** Separate instance also makes timeout/queue behaviour testable with short deadlines. */
export function createMonitorApi(readTimeout=30000, actionTimeout=120000) {
  const pendingGets=new Map<string,Promise<unknown>>();
  let renderQueue:Promise<unknown>=Promise.resolve();
  /** `signal` (GET only): a cancellable read, not shared with other GETs of the URL. */
  return function api<T=Record<string,any>>(url:string,body?:unknown,headers:Record<string,string>={},signal?:AbortSignal):Promise<T> {
    if(body===undefined){
      // A first native full-day waterfall is a bounded science read. Let it
      // finish once instead of timing out and retrying the same expensive work.
      const nativePlot=url.startsWith('/api/science/array')&&url.includes('resolution=full')&&!url.includes('images=none');
      const timeout=nativePlot?Math.max(readTimeout,120000):readTimeout;
      if(signal)return readJson<T>(url,body,headers,timeout,signal);
      const key=url+JSON.stringify(headers);
      const pending=pendingGets.get(key);
      if(pending)return pending as Promise<T>;
      const request=readJson<T>(url,body,headers,timeout).finally(()=>pendingGets.delete(key));
      pendingGets.set(key,request);return request;
    }
    if(url!=='/api/science/render')return readJson<T>(url,body,headers,actionTimeout);
    // Bound queue wait as well as the active render. An expired queued item is
    // skipped. The inner deadline settles the queue even if fetch ignores abort.
    const expires=Date.now()+actionTimeout;
    return withDeadline(signal=>{
      const request=renderQueue.then(()=>{
        if(signal.aborted||Date.now()>=expires)throw new RequestError('Plot request timed out; the saved plot is unchanged.',true);
        return readJson<T>(url,body,headers,actionTimeout,signal);
      });
      renderQueue=request.catch(()=>undefined);
      return request;
    },actionTimeout,'Plot request timed out; the saved plot is unchanged.');
  };
}
export const api=createMonitorApi();
