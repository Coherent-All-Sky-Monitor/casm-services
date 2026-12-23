import {useEffect,useState} from 'react';
import {beamZone} from './BeamLightCurves';

export type BeamSun={checked:number;alt_deg:number;az_deg:number};

/** A live clock updates this small strip without rerendering the plot grid. */
export function BeamSkyStatus({serverTime,sun,zone}:{serverTime:number;sun?:BeamSun|null;zone:string}){
  const [now,setNow]=useState(serverTime);
  useEffect(()=>{
    const origin=performance.now();setNow(serverTime);
    const timer=window.setInterval(()=>setNow(serverTime+(performance.now()-origin)/1000),1000);
    return()=>window.clearInterval(timer);
  },[serverTime]);
  const format=(t:number,seconds=true)=>new Intl.DateTimeFormat('en-GB',{timeZone:zone,month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',...(seconds?{second:'2-digit' as const}:{}),hour12:false}).format(new Date(t*1000));
  const stale=!sun||now-sun.checked>180;
  return <div className="beam-sky-status" aria-label="Current time and Sun position">
    <div><span>Current time</span><strong><time>{format(now)} {beamZone(zone,now)}</time></strong></div>
    <div><span>Sun at OVRO</span><strong>{sun?`Alt ${sun.alt_deg.toFixed(1)}° · Az ${sun.az_deg.toFixed(1)}°`:'Position unavailable'}</strong>
      {sun&&<small>{stale?'Stale · ':''}Updated {format(sun.checked,false)} {beamZone(zone,sun.checked)}</small>}</div>
  </div>;
}
