/** Saved movie data survive replay and closing the dialog, within a byte limit. */
export class PlaybackCache<T> {
  entries=new Map<string,{value:T;bytes:number}>();bytes=0;
  /** Keys each loader sharing this cache wants now (several History boards). */
  private holds=new Map<object,Set<string>>();
  constructor(public readonly limit:number){}
  get(key:string){return this.entries.get(key)?.value;}
  /** The keys `owner` wants; no put evicts a key some owner holds. An empty set releases them. */
  hold(owner:object,keys:Set<string>){if(keys.size)this.holds.set(owner,keys);else this.holds.delete(owner);}
  private held(key:string){for(const keys of this.holds.values())if(keys.has(key))return true;return false;}
  put(key:string,value:T,bytes:number,keep:Set<string>){
    const old=this.entries.get(key);if(old)this.bytes-=old.bytes;
    this.entries.delete(key);this.entries.set(key,{value,bytes});this.bytes+=bytes;
    for(const [k,item] of this.entries){
      if(this.bytes<=this.limit)break;
      if(!keep.has(k)&&!this.held(k)){this.entries.delete(k);this.bytes-=item.bytes;}
    }
  }
}

/** Request slots shared by several loaders (the History boards): at most
 * `size` at once. A free slot goes to the waiting request with the lowest
 * priority value when the slot frees (a board on screen first), then the oldest. */
export class SlotPool {
  private active=0;private order=0;
  private queue:{priority:()=>number;order:number;grant:()=>void}[]=[];
  constructor(public readonly size:number){}
  get running(){return this.active;}
  get waiting(){return this.queue.length;}
  /** Resolves with a release function once a slot is free; an abort while waiting rejects. */
  acquire(priority:()=>number,signal?:AbortSignal):Promise<()=>void>{
    return new Promise((resolve,reject)=>{
      const cancel=()=>{const i=this.queue.indexOf(entry);if(i>=0)this.queue.splice(i,1);reject(signal?.reason??new DOMException('Cancelled','AbortError'));};
      const entry={priority,order:this.order++,grant:()=>{
        signal?.removeEventListener('abort',cancel);this.active++;
        let done=false;resolve(()=>{if(done)return;done=true;this.active--;this.next();});
      }};
      if(signal?.aborted){reject(signal.reason??new DOMException('Cancelled','AbortError'));return;}
      signal?.addEventListener('abort',cancel,{once:true});
      this.queue.push(entry);this.next();
    });
  }
  private next(){
    while(this.active<this.size&&this.queue.length){
      let best=0,rank=this.queue[0].priority();
      for(let i=1;i<this.queue.length;i++){const r=this.queue[i].priority();if(r<rank){best=i;rank=r;}}
      this.queue.splice(best,1)[0].grant();
    }
  }
}

/** HTTP status 0 means no response: network failure or a stalled transfer. */
export class PlaybackRequestError extends Error {
  constructor(message:string,public status=0){super(message);this.name='PlaybackRequestError';}
  /** The same request may succeed later: transport, overload or restart. */
  get retryable(){return this.status===0||this.status===408||this.status===429||this.status>=500;}
  /** The saved sequence changed or the server forgot it: fetch a new description. */
  get renewable(){return this.status===409||this.status===410;}
  /** The server refuses the request as asked (422): asking again gets the same answer. */
  get refused(){return this.status===422;}
}

/** Server reason text, or a generic label when the body is not JSON. */
export function responseError(status:number,bytes:ArrayBuffer,fallback:string){
  let detail='';
  try{const body=JSON.parse(new TextDecoder().decode(bytes));detail=typeof body.detail==='string'?body.detail:'';}catch{}
  return new PlaybackRequestError(detail||`${fallback} (${status})`,status);
}

/** Longest wait for response headers. It includes queueing for one of the
 * browser's six connections per host (other tabs share them) and server work
 * before the first byte, such as a cold chunk read under load. */
export const HEADER_WAIT_MS=180000;

/** Read a whole response. After the headers, abort only when no bytes arrive
 * for `stallMs`: a slow link that keeps delivering never times out, a silent
 * one does. Before them, allow `headerMs`. The race also releases callers when
 * a transport ignores abort. */
/** `wire` is the reply's Content-Length (compressed size), else the body size.
 * With `sink`, the body of a successful reply goes there part by part as it
 * arrives, and `bytes` is empty. */
export function readWithStall(url:string,signal:AbortSignal|undefined,stallMs:number,fetcher:typeof fetch=fetch,headerMs=HEADER_WAIT_MS,sink?:(part:Uint8Array)=>void):Promise<{status:number;ok:boolean;bytes:ArrayBuffer;wire:number}>{
  return new Promise((resolve,reject)=>{
    const controller=new AbortController();
    let settled=false,timer:ReturnType<typeof setTimeout>|undefined;
    const finish=(error:unknown,value?:{status:number;ok:boolean;bytes:ArrayBuffer;wire:number})=>{
      if(settled)return;settled=true;clearTimeout(timer);signal?.removeEventListener('abort',cancel);
      if(error){controller.abort();reject(error);}else resolve(value!);
    };
    const arm=()=>{clearTimeout(timer);timer=setTimeout(()=>finish(new PlaybackRequestError(`No data received for ${Math.round(stallMs/1000)} seconds`)),stallMs);};
    const cancel=()=>finish(signal?.reason??new DOMException('Cancelled','AbortError'));
    if(signal?.aborted){cancel();return;}
    signal?.addEventListener('abort',cancel,{once:true});
    timer=setTimeout(()=>finish(new PlaybackRequestError(`No reply within ${Math.round(headerMs/1000)} seconds`)),headerMs);
    (async()=>{
      const response=await fetcher(url,{signal:controller.signal});arm();
      const parts:Uint8Array[]=[];let size=0;
      const take=(part:Uint8Array)=>{size+=part.byteLength;if(sink&&response.ok)sink(part);else parts.push(part);};
      if(response.body){
        const reader=response.body.getReader();
        for(;;){const {done,value}=await reader.read();if(settled)return;if(done)break;take(value);arm();}
      }else take(new Uint8Array(await response.arrayBuffer()));
      const out=new Uint8Array(parts.reduce((n,p)=>n+p.byteLength,0));let offset=0;for(const p of parts){out.set(p,offset);offset+=p.byteLength;}
      finish(null,{status:response.status,ok:response.ok,bytes:out.buffer,wire:Number(response.headers?.get('content-length'))||size});
    })().catch(e=>finish(e instanceof TypeError?new PlaybackRequestError('Connection to the monitor was interrupted'):e));
  });
}

export type RetryPolicy={delays:number[];retryable:(error:unknown)=>boolean};
export const transportRetryable=(error:unknown)=>error instanceof PlaybackRequestError&&error.retryable;

/** Delay before attempt `attempt + 1`, or null once the bounded list is used. */
export function retryDelay(delays:number[],attempt:number){return attempt>=0&&attempt<delays.length?delays[attempt]:null;}

export function pause(ms:number,signal?:AbortSignal){
  return new Promise<void>((resolve,reject)=>{
    if(signal?.aborted){reject(signal.reason??new DOMException('Cancelled','AbortError'));return;}
    const timer=setTimeout(()=>{signal?.removeEventListener('abort',stop);resolve();},ms);
    const stop=()=>{clearTimeout(timer);reject(signal?.reason??new DOMException('Cancelled','AbortError'));};
    signal?.addEventListener('abort',stop,{once:true});
  });
}

/** Repeat `run` after transport failures only; explained failures stop at once. */
export async function withRetries<T>(run:()=>Promise<T>,delays:number[],signal?:AbortSignal,wait=pause):Promise<T>{
  for(let attempt=0;;attempt++){
    try{return await run();}
    catch(e){
      const delay=transportRetryable(e)?retryDelay(delays,attempt):null;
      if(delay===null||signal?.aborted)throw e;
      await wait(delay,signal);
    }
  }
}

/** JSON reply with stall detection; server reason text on failure. A reply
 * that began streaming before an error carries {detail, status} in its body. */
export async function readJson<T>(url:string,signal:AbortSignal|undefined,stallMs:number,label:string,fetcher:typeof fetch=fetch):Promise<T>{
  const r=await readWithStall(url,signal,stallMs,fetcher);
  if(!r.ok)throw responseError(r.status,r.bytes,label);
  let body:any;
  try{body=JSON.parse(new TextDecoder().decode(r.bytes));}catch{throw new PlaybackRequestError(`${label}: invalid reply`,r.status);}
  if(body&&typeof body.status==='number'&&typeof body.detail==='string'&&body.id===undefined)throw new PlaybackRequestError(body.detail,body.status);
  return body as T;
}

/** One queue owns the concurrency limit even while seeks change the plan. */
export class PlaybackLoader<T> {
  private pending=new Map<string,AbortController>();
  private wanted:string[]=[];private keep=new Set<string>();private failed=new Map<string,Error>();
  private attempts=new Map<string,number>();private waiting=new Map<string,ReturnType<typeof setTimeout>>();
  private enabled=true;
  constructor(private cache:PlaybackCache<T>,private load:(key:string,signal:AbortSignal)=>Promise<{value:T;bytes:number}>,private changed:()=>void,private concurrency=2,private policy?:RetryPolicy){}
  plan(keys:string[],enabled=true){
    this.wanted=keys;this.keep=new Set(keys);this.enabled=enabled;this.cache.hold(this,enabled?this.keep:new Set());
    for(const [key,c] of this.pending)if(!enabled||!this.keep.has(key))c.abort();
    this.pump();
  }
  /** First final failure among wanted keys; scheduled retries are not failures yet. */
  failure(){return this.wanted.map(k=>this.failed.get(k)).find(Boolean);}
  error(){return this.failure()?.message??'';}
  retry(){this.failed.clear();this.attempts.clear();this.pump();this.changed();}
  stop(){this.enabled=false;this.cache.hold(this,new Set());for(const c of this.pending.values())c.abort();for(const t of this.waiting.values())clearTimeout(t);this.waiting.clear();}
  private pump(){
    if(!this.enabled)return;
    for(const key of this.wanted){
      if(this.pending.size>=this.concurrency)break;
      if(this.cache.get(key)||this.pending.has(key)||this.failed.has(key)||this.waiting.has(key))continue;
      const controller=new AbortController();this.pending.set(key,controller);
      void this.load(key,controller.signal).then(({value,bytes})=>{
        if(!controller.signal.aborted){this.cache.put(key,value,bytes,this.keep);this.attempts.delete(key);}
      }).catch(e=>{
        if(controller.signal.aborted)return;
        const attempt=this.attempts.get(key)??0,delay=this.policy?.retryable(e)?this.policy.delays[attempt]:undefined;
        if(delay===undefined){this.failed.set(key,e as Error);return;}
        this.attempts.set(key,attempt+1);
        this.waiting.set(key,setTimeout(()=>{this.waiting.delete(key);this.pump();},delay));
      }).finally(()=>{this.pending.delete(key);this.changed();this.pump();});
    }
  }
}
