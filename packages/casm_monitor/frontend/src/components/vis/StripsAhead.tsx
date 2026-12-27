import {useStripWaterfalls,type StripCandidate} from './useStripWaterfalls';

/** Draws nothing. While the page shows spectra, the strips of the waterfalls
 * that Dynamic spectrum would open with download already (STRIP_AHEAD). */
export function StripsAhead({candidate,inputs,paused}:{candidate:StripCandidate;inputs:number[];paused:boolean}){
  useStripWaterfalls(candidate,inputs,false,undefined,paused,{aside:true,priority:2});
  return null;
}
