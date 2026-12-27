import {useEffect} from 'react';
import {useStripWaterfalls,type StripCandidate} from './useStripWaterfalls';

/** A view that is not open yet: the candidate it would draw, the inputs of one
 * of its boards, and whether only their sketch is read. */
export type AheadView={id:string;candidate:StripCandidate;inputs:number[];sketchOnly:boolean};

/** Draws nothing. The waterfalls of a view a click away download already
 * (STRIP_AHEAD). `onPicture`: its sketch, or all of it, is here. */
export function StripsAhead({id,candidate,inputs,sketchOnly,paused,onPicture}:AheadView&{paused:boolean;onPicture:(id:string)=>void}){
  const {shown}=useStripWaterfalls(candidate,inputs,false,undefined,paused,{aside:true,priority:2,sketchOnly}),pictured=!!shown?.strips.rev.pictured;
  useEffect(()=>{if(pictured)onPicture(id);},[pictured,id]);
  return null;
}
