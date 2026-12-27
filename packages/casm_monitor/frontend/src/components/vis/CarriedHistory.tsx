import {useEffect,useState} from 'react';
import {carried,type HistoryRequest} from './carriedHistory';
import {STRIP_AWAY_MS} from './stripSettings';
import {useHistoryStrips} from './useHistoryStrips';

function Board({request:r}:{request:HistoryRequest}){
  const {idle,error}=useHistoryStrips({url:r.url,view:r.view,at:r.at,log:false,speed:r.speed,priority:2,aside:r.reads,attempt:0}),done=idle||!!error;
  useEffect(()=>{if(done)carried.done(r);},[done]);
  return null;
}
/** Draws nothing. Mounted for the life of the tab: the History window that was
 * left goes on loading, after everything the shown page reads, until all of it is
 * here or STRIP_AWAY_MS have passed. */
export function CarriedHistory(){
  const [list,setList]=useState(carried.list);
  useEffect(()=>{const f=()=>setList(carried.list);f();return carried.subscribe(f);},[]);
  const left=list.length>0;
  useEffect(()=>{if(!left)return;const timer=setTimeout(()=>carried.set([]),STRIP_AWAY_MS);return()=>clearTimeout(timer);},[left]);
  return <>{list.map(r=><Board key={`${r.url}|${JSON.stringify(r.view)}`} request={r}/>)}</>;
}
