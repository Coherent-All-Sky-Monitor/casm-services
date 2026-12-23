import {useEffect,useMemo,useState} from 'react';
import {PlaybackCache,PlaybackLoader,RetryPolicy} from '../lib/playbackBuffer';

/** `generation` changes when the caller renews its sequence description;
 * earlier final failures are then retried once against the new plan. */
export function usePlaybackBuffer<T>(cache:PlaybackCache<T>,keys:string[],load:(key:string,signal:AbortSignal)=>Promise<{value:T;bytes:number}>,concurrency=2,policy?:RetryPolicy,generation=0){
  const [revision,render]=useState(0);
  const loader=useMemo(()=>new PlaybackLoader(cache,load,()=>render(n=>n+1),concurrency,policy),[cache,load,concurrency,policy]);
  const signature=JSON.stringify(keys);
  useEffect(()=>{loader.plan(keys);},[loader,signature]);
  useEffect(()=>{if(generation)loader.retry();},[loader,generation]);
  useEffect(()=>()=>loader.stop(),[loader]);
  return {revision,error:loader.error(),failure:loader.failure(),retry:()=>loader.retry()};
}
