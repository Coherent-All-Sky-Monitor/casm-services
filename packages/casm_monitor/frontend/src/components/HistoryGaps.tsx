import {useMemo} from 'react';
import {duration} from '../lib/dataAvailability';
import {playbackStamp,PlaybackTimeZone} from './snapPlaybackModel';

export function HistoryGaps({times,start,end,cadence,zone}:{times:number[];start:number;end:number;cadence:number;zone:PlaybackTimeZone}){
  const gaps=useMemo(()=>{
    const stamps=[start,...times.filter(t=>t>=start&&t<=end),end];
    return stamps.slice(1).flatMap((t,i)=>t-stamps[i]>1.5*cadence?[[stamps[i],t]]:[]);
  },[times,start,end,cadence]);
  if(!gaps.length)return null;
  return <details className="history-data-gaps"><summary>No saved data between reads · {gaps.length} {gaps.length===1?'gap':'gaps'} · longest {duration(Math.max(...gaps.map(([a,b])=>b-a)))}</summary>
    {gaps.map(([a,b])=><p key={a}>{playbackStamp(a,zone)} → {playbackStamp(b,zone)} · {duration(b-a)}</p>)}
  </details>;
}
