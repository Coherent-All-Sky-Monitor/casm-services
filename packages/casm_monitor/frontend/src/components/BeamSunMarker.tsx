import {useEffect,useState} from 'react';
import type {BeamSun} from './BeamSkyStatus';
import {beamZone} from './BeamLightCurves';

export type SolarPassage={start:number;end:number;peak:number;peak_response:number;local_date:string;basis:string};
export type SunBeam={beam:string;alt_deg?:number;az_deg?:number;solar_passages?:SolarPassage[];solar_model_day?:string};

/** Small annotation only: ticking the clock never fetches or redraws rasters. */
export function BeamSunMarker({beam,sun,serverTime,zone,start,end}:{beam:SunBeam;sun?:BeamSun|null;serverTime:number;zone:string;start:number;end:number}){
  const [now,setNow]=useState(serverTime);
  useEffect(()=>{
    const origin=performance.now();setNow(serverTime);
    const timer=window.setInterval(()=>setNow(serverTime+(performance.now()-origin)/1000),10000);
    return()=>window.clearInterval(timer);
  },[serverTime]);
  const day=new Intl.DateTimeFormat('en-CA',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(now*1000));
  const today=(beam.solar_passages??[]).filter(p=>p.local_date===day&&p.basis==='array_factor_half_power');
  const visible=today.filter(p=>p.start<end&&p.end>start);
  const active=today.find(p=>p.start<=now&&now<=p.end);
  const next=today.find(p=>p.start>now);
  const stale=!sun||now-sun.checked>180||sun.checked>now+60;
  let distance:string='Sun position unavailable';
  if(!stale&&Number.isFinite(beam.alt_deg)&&Number.isFinite(beam.az_deg)){
    const rad=Math.PI/180,a=sun!.alt_deg*rad,b=beam.alt_deg!*rad,d=(sun!.az_deg-beam.az_deg!)*rad;
    const separation=Math.acos(Math.max(-1,Math.min(1,Math.sin(a)*Math.sin(b)+Math.cos(a)*Math.cos(b)*Math.cos(d))))/rad;
    distance=sun!.alt_deg<0?'Sun below horizon':`Sun now: ${separation.toFixed(1)}° from beam centre`;
  }else if(stale&&sun)distance='Sun position stale';
  const format=(t:number)=>new Intl.DateTimeFormat('en-GB',{timeZone:zone,month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(Math.round(t/60)*60000));
  const target=active??next??today[today.length-1];
  const status=active?'In modelled window now':next?'Transit ahead':target?'Transit passed':beam.solar_model_day===day?'No half-power transit today':'Prediction unavailable today';
  const coverage=visible.length?'':target?(target.start>=end?' · awaiting data':target.end<=start?' · before shown data':''):'';
  const x=(t:number)=>65+(t-start)/(end-start)*590;
  const nowX=Math.min(655,Math.max(65,x(now))),outside=now<start?'before':now>end?'after':null;
  return <div className="beam-sun-marker" aria-label={`Sun passage for CB ${beam.beam}`} data-now={now} data-range={`${start},${end}`}>
    <div className="beam-sun-caption"><strong>{distance}</strong><span>{status}{target&&` · ${format(target.start)} – ${format(target.end)} ${beamZone(zone,target.start,target.end)} · peak ${format(target.peak)}`}{coverage}</span></div>
    <svg viewBox="0 0 760 45" role="img" aria-label="Today's modelled solar transit on waterfall time axis">
      <rect width="760" height="45" fill="white"/>
      {visible.length>0&&<text x={Math.max(150,Math.min(570,x((Math.max(start,visible[0].start)+Math.min(end,visible[visible.length-1].end))/2)))} y="11" textAnchor="middle" fontSize="12" fill="#8b5c08">Sun expected passage time</text>}
      <path d="M 65 33 H 655" stroke="#c6ccd1"/>
      {visible.map(p=><rect key={p.start} data-solar-window x={x(Math.max(start,p.start))} y="27" width={x(Math.min(end,p.end))-x(Math.max(start,p.start))} height="12" rx="2" fill="#e4ad3b">
        <title>{`Modelled transit: ${format(p.start)} – ${format(p.end)} ${beamZone(zone,p.start,p.end)}. Peak ${format(p.peak)}, response ${p.peak_response.toFixed(3)}. Timing can differ on sky.`}</title>
      </rect>)}
      {visible.filter(p=>p.peak>=start&&p.peak<=end).map(p=><path key={p.peak} data-solar-peak d={`M ${x(p.peak)} 26 v 14`} stroke="#7b4e00" strokeWidth="2"><title>{`Model peak: ${format(p.peak)} ${beamZone(zone,p.peak)}`}</title></path>)}
      <g data-solar-now data-outside={outside??''} transform={`translate(${nowX} 0)`} fill="#263e53">
        <title>{`Now: ${format(now)} ${beamZone(zone,now)}${outside?` · ${outside} shown data`:''}`}</title>
        <text x="0" y="24" fontSize="11" textAnchor={nowX>580?'end':nowX<140?'start':'middle'}>{outside==='before'?'← Now':outside==='after'?'Now →':'Now'}</text>
        {!outside&&<path d="M -4 25 L 4 25 L 0 31 Z"/>}
      </g>
    </svg>
  </div>;
}
