export type LightCurve = {time_unix:number[]; cross_power:(number|null)[]; channels:number; freq_range_mhz:number[]};
export type CurvePoint = {hours:number; power:number|null};

/** The samples of a day against hours from its transit. */
export const curvePoints = (curve:LightCurve,transit:number):CurvePoint[] =>
  curve.time_unix.map((t,i)=>({hours:(t-transit)/3600,power:Number.isFinite(curve.cross_power[i])?curve.cross_power[i]:null}));

/** The SVG path of a day. A missing sample or a time gap splits the line. */
export function curvePath(points:CurvePoint[],step:number,x:(hours:number)=>number,y:(power:number)=>number) {
  let path = '', previous:number|null = null;
  for (const {hours,power} of points) {
    if (power===null) {previous = null; continue;}
    path += `${previous!==null&&hours-previous<=step*1.5?'L':'M'}${x(hours).toFixed(2)},${y(power).toFixed(2)} `;
    previous = hours;
  }
  return path;
}

/** The measured sample at the pointer, or null where the day has none. */
export function nearest(points:CurvePoint[],hours:number,step:number) {
  let best:{hours:number;power:number}|null = null;
  for (const p of points) if (p.power!==null&&Math.abs(p.hours-hours)<=step&&(!best||Math.abs(p.hours-hours)<Math.abs(best.hours-hours))) best = {hours:p.hours,power:p.power};
  return best;
}

/** One power axis for all days, with a margin. Negative power is a measurement and stays. */
export function powerRange(curves:LightCurve[]):[number,number] {
  const all = curves.flatMap(c=>c.cross_power).filter((v):v is number=>Number.isFinite(v));
  if (!all.length) return [0,1];
  const lo = Math.min(...all), hi = Math.max(...all), pad = hi===lo?Math.max(Math.abs(lo)*.05,1):(hi-lo)*.06;
  return [lo-pad,hi+pad];
}

/** "0:24 after the transit" */
export function sinceTransit(hours:number) {
  const minutes = Math.round(Math.abs(hours)*60);
  return minutes===0?'At the transit':`${Math.floor(minutes/60)}:${String(minutes%60).padStart(2,'0')} ${hours<0?'before':'after'} the transit`;
}

/** The edges of a time-frequency picture in hours from the transit. */
export const transitHours = (tile:{time_start?:number;time_end?:number},transit:number):[number,number]|null =>
  tile.time_start===undefined||tile.time_end===undefined?null:[(tile.time_start-transit)/3600,(tile.time_end-transit)/3600];
