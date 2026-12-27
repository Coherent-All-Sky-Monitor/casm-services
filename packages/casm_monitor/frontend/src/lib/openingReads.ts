/** Replies the page's first script asked for before the application had loaded
 * (frontend/firstDownload.ts, pages/opening.json), by address. */
declare global {interface Window {casmOpening?:Record<string,Promise<Response>>}}

/** After this long an unused reply is dropped: a page opened later reads its own. */
export const OPENING_KEPT_MS=10000;
export function installOpeningReads(clear:(run:()=>void)=>void=run=>{setTimeout(run,OPENING_KEPT_MS);}){
  clear(()=>{delete window.casmOpening;});
}
/** The early reply for a read of `url`, once; undefined if there is none. */
export function takeOpeningRead(url:string,init?:RequestInit):Promise<Response>|undefined{
  const early=typeof window==='undefined'?undefined:window.casmOpening,reply=early?.[url];
  if(!early||!reply||(init?.method&&init.method!=='GET')||Object.keys(init?.headers??{}).length)return undefined;
  delete early[url];
  // A lost early request is no error of the page: ask again.
  return reply.catch(()=>fetch(url,init));
}
