import {useEffect} from 'react';
import {selectedPeriod,snapPeriods} from '../lib/historyPeriods';
import {prefetchAllowed} from '../lib/snapLiveSpectra';
import {tabSelections} from '../lib/tabState';
import type {Json} from './Workspace';
import {atRest,replyAhead} from './readAhead';
import {snapMovie} from './snapMovie';
import {readAhead} from './useSnapMovie';

const CHECK_MS=500,HELD_MS=5*60_000;
/** The saved reads of a period, without the extremes that set the axes: those
 * need every array of it and come after the first picture. */
export const playbackUrl=(day:string,span:number)=>`/api/snap-workspace/spectra-playback?day=${day}&span_days=${span}&limits=false`;
export const limitsUrl=(m:Json)=>`/api/snap-workspace/spectra-playback-limits?start=${m.start}&end=${m.end}`;

/** While the SNAPs page is at rest: the list, axes and first read of the History
 * window, so the button draws at once. `newest`: the time of the newest read. */
export function useSnapHistoryAhead(day:string,inputs:string[],newest:number|null|undefined,off:boolean){
  const keys=inputs.join();
  useEffect(()=>{
    if(off||!keys)return;
    let left=false;
    const run=async()=>{
      const days=await replyAhead<Json>('/api/snap-workspace/spectra-days',60_000);
      const periods=snapPeriods(days.days??[],day,Date.now()/1000);if(!periods.length)return;
      const saved=tabSelections.get('snap.playbackPreferences') as {span?:number}|undefined;
      const list=await replyAhead<Json>(playbackUrl(day,selectedPeriod(periods,saved?.span??1)),HELD_MS);
      if(left||!list.snapshots.length)return;
      await readAhead(snapMovie(list.snapshots,keys.split(',')).single(0));
      await replyAhead<Json>(limitsUrl(list),HELD_MS);
    };
    const timer=window.setInterval(()=>{
      const connection=(navigator as Navigator&{connection?:{saveData?:boolean;effectiveType?:string}}).connection;
      if(!prefetchAllowed('',connection)||!atRest())return;
      window.clearInterval(timer);void run().catch(()=>undefined);
    },CHECK_MS);
    return()=>{left=true;window.clearInterval(timer);};
  },[day,keys,newest,off]);
}
