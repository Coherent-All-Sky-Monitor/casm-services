import { useEffect, useRef, useState } from 'react';
import { number } from './vis/ArrayPlots';
import { niceTicks } from './vis/PlotTicks';
import { curvePath, curvePoints, nearest, powerRange, sinceTransit, type LightCurve } from '../lib/transitCurves';

export type CurveDay = {date:string; label:string; colour:string; transit:number; integration:number; curve:LightCurve};
/** One colour per day, newest first; checked for colour-blind readers on white. */
export const DAY_COLOURS = ['#1b64be','#c8501a','#008a70'];

/** The beam power of one polarization around the transit, one line per day; a click on a line chooses its day.
 * Gaps are never joined. The time axis has the edges of the time-frequency picture below it (DynamicSpectrum). */
export function TransitCurves({days,range:[h0,h1],chosen,onChoose}:{days:CurveDay[];range:[number,number];chosen:string;onChoose:(date:string)=>void}) {
  const container = useRef<HTMLDivElement>(null);
  const [width,setWidth] = useState(600), [hover,setHover] = useState<number|null>(null);
  useEffect(()=>{
    const observer = new ResizeObserver(([entry])=>setWidth(Math.max(280,Math.round(entry.contentRect.width))));
    if (container.current) observer.observe(container.current);
    return ()=>observer.disconnect();
  },[]);
  const [lo,hi] = powerRange(days.map(d=>d.curve));
  const left = 70, right = width-14, top = 24, bottom = 254;
  const x = (hours:number)=>left+(hours-h0)/(h1-h0)*(right-left);
  const y = (v:number)=>top+(hi-v)/(hi-lo)*(bottom-top);
  const hours = niceTicks(h0,h1,right-left<420?4:8);
  const drawn = [...days].sort((a,b)=>+(a.date===chosen)-+(b.date===chosen));
  const read = hover===null?[]:days.map(d=>nearest(curvePoints(d.curve,d.transit),hover,d.integration/3600));
  return <div ref={container} className="transit-curves">
    <svg viewBox={`0 0 ${width} 300`} role="img" aria-label="Beam power against hours from the transit, one line per day"
      onMouseLeave={()=>setHover(null)} onMouseMove={e=>{
        const rect = e.currentTarget.getBoundingClientRect();
        const at = h0+((e.clientX-rect.left)/rect.width*width-left)/(right-left)*(h1-h0);
        setHover(at>=h0&&at<=h1?at:null);
      }}>
      {niceTicks(lo,hi,6).map(v=><g key={v}><line className="curve-guide" x1={left} x2={right} y1={y(v)} y2={y(v)}/><text className="curve-power-tick" x={left-7} y={y(v)+4} textAnchor="end">{number(v)}</text></g>)}
      <line className="curve-axis" x1={left} x2={right} y1={bottom} y2={bottom}/>
      {hours.map(h=><g key={h}><line className="curve-axis" x1={x(h)} x2={x(h)} y1={bottom} y2={bottom+4}/><text className="curve-time-tick" x={x(h)} y={bottom+17} textAnchor="middle">{h>0?`+${h}`:h}</text></g>)}
      <text x={(left+right)/2} y="293" textAnchor="middle">Hours from the transit</text>
      <text transform={`translate(13 ${(top+bottom)/2}) rotate(-90)`} textAnchor="middle">Power (weighted counts)</text>
      <line className="curve-transit" x1={x(0)} x2={x(0)} y1={top} y2={bottom}/><text x={x(0)} y="15" textAnchor="middle">Transit</text>
      {drawn.map(d=>{const path=curvePath(curvePoints(d.curve,d.transit),d.integration/3600,x,y);return <g key={d.date}>
        <path className={d.date===chosen?'curve-trace chosen':'curve-trace'} stroke={d.colour} d={path}/>
        <path className="curve-pick" d={path} onClick={e=>{e.stopPropagation();onChoose(d.date);}}><title>{`Show ${d.label} below`}</title></path></g>;})}
      {hover!==null&&<line className="curve-crosshair" x1={x(hover)} x2={x(hover)} y1={top} y2={bottom}/>}
      {read.map((p,i)=>p&&<circle key={days[i].date} className="curve-point" fill={days[i].colour} cx={x(p.hours)} cy={y(p.power)} r="4"/>)}
    </svg>
    <p className="curve-readout">{hover===null?'Point at the chart to read the values':<>{sinceTransit(hover)}{days.map((d,i)=>
      <span key={d.date}><i style={{background:d.colour}}/>{d.label}: {number(read[i]?.power)}</span>)}</>}</p>
  </div>;
}
