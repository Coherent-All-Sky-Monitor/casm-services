import {useEffect,useState} from 'react';
import {onStripChange,prefetchSnapshot} from './useStripWaterfalls';

/** The Spectrum view's snapshot to prefetch, or null: a view drawn from strips
 * (it reads the light snapshot), statistic latest, live, while neither the page
 * (`busy`) nor, in All pairs, the matrix (`matrixBusy`) is loading. */
export function spectrumPrefetchUrl({enabled,view,statistic,playback,busy,matrixBusy,url}:
  {enabled:boolean;view:string;statistic:string;playback:boolean;busy:boolean;matrixBusy:boolean;url:string}){
  return enabled&&view!=='spectrum'&&statistic==='latest'&&!playback&&!busy&&!(view==='matrix'&&matrixBusy)?url:null;
}

/** Read the snapshots `urls` (spectrumPrefetchUrl) one by one into the page's read cache,
 * each at most once per `maxAgeMs`, as prefetch work (prefetchSnapshot): quiet, its bytes
 * against the prefetch cap, after STRIP_PREFETCH_IDLE_MS without foreground work
 * when `paced`, else as soon as no strip download runs. A switch to Spectrum
 * then draws at once and refreshes. A failure is not shown. */
export function useSpectrumPrefetch(urls:string[],maxAgeMs:number,paced:boolean){
  const [,setTick]=useState(0),any=urls.length>0;
  // Asked again whenever strip work changes, including the end of a pacing wait.
  useEffect(()=>any?onStripChange(()=>setTick(n=>n+1)):undefined,[any]);
  useEffect(()=>{for(const url of urls)prefetchSnapshot(url,maxAgeMs,paced);});
}
