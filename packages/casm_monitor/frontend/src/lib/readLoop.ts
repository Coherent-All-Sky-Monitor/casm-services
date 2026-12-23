import {RequestError,retryableRead} from './monitorApi';

/** One read at a time, with bounded retry rate. Stop on unmount; pause retries
 * while offline/hidden. In-flight shared reads belong to their request deadline.
 */
export function startReadLoop(load:()=>Promise<unknown>,
  {interval=0,delay=0,retryable=retryableRead,background=false}: {interval?:number;delay?:number;retryable?:(error:unknown)=>boolean;background?:boolean}={}) {
  let stopped=false,running=false,needed=true,failures=0,timer:ReturnType<typeof setTimeout>|undefined;
  let nextAt=Date.now()+delay;
  const available=()=>(background||!document.hidden) && navigator.onLine!==false;
  const schedule=(ms:number)=>{
    clearTimeout(timer);nextAt=Date.now()+ms;
    if(!stopped&&available())timer=setTimeout(run,ms);
  };
  const run=async()=>{
    if(stopped||running||!available())return;
    running=true;needed=false;
    try {
      await load();failures=0;
      if(interval)schedule(interval);
    }catch(error){
      if(retryable(error)){
        needed=true;failures++;
        schedule(Math.max(Math.min(60000,5000*2**Math.min(failures-1,4)),error instanceof RequestError?error.retryAfter:0));
      }else if(interval)schedule(interval);
    }finally{running=false;}
  };
  const wake=()=>{
    if(stopped||running||!available()||(!needed&&!interval))return;
    // A visibility/online event cannot defeat failure backoff or Retry-After.
    schedule(failures?Math.max(0,nextAt-Date.now()):0);
  };
  document.addEventListener('visibilitychange',wake);window.addEventListener('online',wake);
  schedule(delay);
  return()=>{stopped=true;clearTimeout(timer);document.removeEventListener('visibilitychange',wake);window.removeEventListener('online',wake);};
}
