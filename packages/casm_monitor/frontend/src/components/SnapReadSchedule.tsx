import {useEffect,useState} from 'react';
import {nextRead,spectrumAvailability} from '../lib/dataAvailability';
import type {Json} from './Workspace';

export function SnapReadSchedule({status,boards=[]}:{status:Json|null;boards?:Json[]}){
  const [now,setNow]=useState(Date.now()/1000);
  useEffect(()=>{const timer=setInterval(()=>setNow(Date.now()/1000),1000);return()=>clearInterval(timer);},[]);
  const missing=boards.map(b=>({b,text:spectrumAvailability(b,now,status?.configured_interval_s??900)})).filter(v=>v.text);
  return <div className="snap-read-schedule" role="status"><span>{nextRead(status,now)}</span>
    {missing.map(({b,text})=><p key={b.ip}>SNAP {b.feng_id}{b.role==='outrigger'?' · Outrigger':''}: {text}</p>)}
  </div>;
}
