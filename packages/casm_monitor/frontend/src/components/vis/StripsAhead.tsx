import {useStripWaterfalls,type StripCandidate} from './useStripWaterfalls';

/** A view that is not open yet: the candidate it would draw, the inputs of one
 * of its boards, and whether only their sketch is read. */
export type AheadView={key:string;candidate:StripCandidate;inputs:number[];sketchOnly:boolean};

/** Draws nothing. The waterfalls of a view a click away download already (STRIP_AHEAD). */
export function StripsAhead({candidate,inputs,sketchOnly,paused}:AheadView&{paused:boolean}){
  useStripWaterfalls(candidate,inputs,false,undefined,paused,{aside:true,priority:2,sketchOnly});
  return null;
}
