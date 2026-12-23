import {useEffect, useState} from 'react';
import {startReadLoop} from '../lib/readLoop';
import {RequestError} from '../lib/monitorApi';

/** Fast background reads stay visually silent. Never delays the data itself. */
export function useDelayedBusy(busy:boolean, delay=500) {
  const [visible,setVisible]=useState(false);
  useEffect(()=>{
    if(!busy){setVisible(false);return;}
    const timer=window.setTimeout(()=>setVisible(true),delay);
    return()=>window.clearTimeout(timer);
  },[busy,delay]);
  return busy&&visible;
}

// Retain a bounded set of decoded plots across tab switches. This lets a saved
// view appear on the first render, before a fast metadata refresh replaces it.
// Only successful images enter this cache; it stores no health verdicts.
const preparedImages=new Map<string,{image:HTMLImageElement;bytes:number}>();
const preparedByteLimit=256*1024*1024,preparedEntryLimit=64;
let preparedBytes=0;
function imageReady(src:string) {
  const item=preparedImages.get(src);
  if(!item||!item.image.complete||!item.image.naturalWidth)return false;
  preparedImages.delete(src);preparedImages.set(src,item);
  return true;
}
function rememberImage(src:string,image:HTMLImageElement) {
  const bytes=image.naturalWidth*image.naturalHeight*4;
  if(!bytes||bytes>preparedByteLimit)return;
  preparedBytes-=preparedImages.get(src)?.bytes??0;
  preparedImages.delete(src);preparedImages.set(src,{image,bytes});preparedBytes+=bytes;
  while(preparedImages.size>preparedEntryLimit||preparedBytes>preparedByteLimit){
    const key=preparedImages.keys().next().value!;
    preparedBytes-=preparedImages.get(key)!.bytes;preparedImages.delete(key);
  }
}
const imagesReady=(urls:string[])=>urls.filter(Boolean).every(imageReady);

/** Decode replacements off-screen; callers commit pixels and metadata together. */
export async function prepareImages(urls:string[], signal?:AbortSignal) {
  await Promise.all([...new Set(urls.filter(Boolean))].map(src=>new Promise<void>((resolve,reject)=>{
    if(signal?.aborted){reject(new DOMException('Cancelled','AbortError'));return;}
    if(imageReady(src)){resolve();return;}
    const image=new Image();
    let settled=false;
    const finish=(error?:Error)=>{
      if(settled)return;settled=true;
      window.clearTimeout(timer);signal?.removeEventListener('abort',abort);
      image.onload=null;image.onerror=null;
      if(error){image.src='';reject(error);}else {rememberImage(src,image);resolve();}
    };
    const abort=()=>finish(new DOMException('Cancelled','AbortError'));
    const timer=window.setTimeout(()=>finish(new RequestError('Plot image timed out. Any previous snapshot is retained.',true)),60000);
    signal?.addEventListener('abort',abort,{once:true});
    image.onerror=()=>finish(new RequestError('Plot image could not be loaded. Any previous snapshot is retained.',true));
    image.src=src;
    if(image.decode)image.decode().then(()=>finish(),()=>finish(new RequestError('Plot image could not be decoded. Any previous snapshot is retained.',true)));
    else if(image.complete&&image.naturalWidth)finish();
    else image.onload=()=>finish();
  })));
}

const noImages=()=>[] as string[];
/** Keep the last complete view, including its labels, while a replacement loads.
 * The candidate and image selector must have stable identity between renders.
 */
export function usePreparedView<T>(candidate:T|null, images:(value:T)=>string[]=noImages) {
  const [shown,setShown]=useState<T|null>(()=>candidate&&imagesReady(images(candidate))?candidate:null);
  const [failure,setFailure]=useState<{candidate:T;message:string}|null>(null);
  useEffect(()=>{
    if(!candidate)return;
    const controller=new AbortController();
    const urls=images(candidate);
    const commit=()=>{if(!controller.signal.aborted){setShown(candidate);setFailure(null);}};
    const stop=startReadLoop(async()=>{
      try{await prepareImages(urls,controller.signal);commit();}
      catch(error){if(!controller.signal.aborted)setFailure({candidate,message:(error as Error).message});throw error;}
    });
    return()=>{stop();controller.abort();};
  },[candidate,images]);
  const error=failure?.candidate===candidate?failure.message:'';
  return {shown,error,preparing:!!candidate&&candidate!==shown&&!error};
}
