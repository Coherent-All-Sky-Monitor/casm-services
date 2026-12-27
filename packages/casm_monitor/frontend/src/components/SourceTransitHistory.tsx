import { useEffect, useState } from "react";
import { FigureZoom } from "./FigureZoom";
import { DAY_COLOURS, TransitCurves } from "./TransitCurves";
import { Json, LOCAL, Notice } from "./Workspace";
import { clock, DynamicAxes, DynamicSpectrum, Tile } from "./vis/ArrayPlots";
import { cachedTransit } from './transitCache';
import type { LightCurve } from '../lib/transitCurves';
import "../array-vis.css";
import "../array-vis-compact.css";

type PolBeam = DynamicAxes & {pol:number|null; tile:Tile; calibration:string; samples:number; antenna_ids:number[]; light_curve:LightCurve};
type Beam = {name:string; date:string; transit_unix:number; partial:boolean; calibration:{id:string;name:string}; details:Json; pols:PolBeam[]};
type Day = {row:Json; label:string; colour:string; beam?:Beam};
type Focus = {pol:number|null; day?:Day};

const polLabel = (pol:number|null) => pol===null?'All antennas':`Pol ${pol}`;
const dayLabel = (t:number) => new Intl.DateTimeFormat('en-US',{timeZone:LOCAL,month:'short',day:'numeric'}).format(new Date(t*1000));

/** One chart per polarization with a line per day; a day opens its time-frequency picture. */
export function SourceTransitHistory({data}:{data:Json}) {
  const [beams,setBeams] = useState<Record<string,Beam>>({});
  const [errors,setErrors] = useState<Record<string,string>>({});
  const [focus,setFocus] = useState<Focus|null>(null);
  const [retry,setRetry] = useState(0);
  const cal = data.calibration;
  const dates:Json[] = data.transits ?? [];
  useEffect(() => {
    let active = true;
    if (!cal) return;
    setErrors({});
    setBeams(old=>Object.fromEntries(dates.filter(row=>old[row.cache_key]).map(row=>[row.cache_key,old[row.cache_key]])));
    const load = async () => {
      for (const row of dates) {
        if (!active) break;
        try {
          const body = await cachedTransit(data.source,row,cal.id) as Beam;
          if (active) setBeams(old => ({...old,[row.cache_key]:body}));
        } catch (e) {
          if (active) setErrors(old => ({...old,[row.date]:(e as Error).message}));
        }
      }
    };
    void load();
    return () => {active=false;};
  },[data,retry]);
  const days:Day[] = dates.map((row,i)=>({row,label:dayLabel(row.transit_unix),colour:DAY_COLOURS[i%DAY_COLOURS.length],beam:beams[row.cache_key]}));
  const ready = days.filter(d=>d.beam), waiting = cal?days.filter(d=>!d.beam&&!errors[d.row.date]):[];
  const pols = [...new Set(ready.flatMap(d=>d.beam!.pols.map(p=>p.pol)))];
  const beamOf = (day:Day,pol:number|null) => day.beam!.pols.find(p=>p.pol===pol);
  const curves = (pol:number|null) => <TransitCurves halfWindow={data.window_hours/2} days={ready.flatMap(day=>{
    const beam = beamOf(day,pol);
    return beam?[{date:day.row.date,label:day.label,colour:day.colour,transit:day.row.transit_unix,integration:beam.integration_s,curve:beam.light_curve}]:[];
  })}/>;
  const picture = focus?.day&&beamOf(focus.day,focus.pol);
  return <section className="source-transits">
    {cal?<p className="history-cal muted">Deployed cal: <span title={cal.path}>{cal.name}</span> · used for every day</p>:<Notice>Deployed calibration unavailable.</Notice>}
    <div className="history-grid">{pols.map(pol=><article className="history-entry transit-entry" key={pol}>
      <header><h3>{polLabel(pol)}</h3><div className="transit-days" role="group" aria-label={`${polLabel(pol)}: time-frequency picture of a day`}>
        {ready.filter(day=>beamOf(day,pol)).map(day=><button key={day.row.date} type="button" title={`Transit at ${clock(day.row.transit_unix,LOCAL)} OVRO local time. Open the time-frequency picture.`}
          onClick={()=>setFocus({pol,day})}><i style={{background:day.colour}}/>{day.label}</button>)}
      </div></header>
      <div className="plot-zoom-trigger" role="button" tabIndex={0} aria-label={`Enlarge ${data.name} ${polLabel(pol)}`}
        onClick={()=>setFocus({pol})} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();setFocus({pol});}}}>{curves(pol)}</div>
    </article>)}</div>
    {!!waiting.length&&<p className="empty-plot" role="status">Loading {waiting.map(d=>d.label).join(', ')}…</p>}
    {days.filter(d=>errors[d.row.date]).map(d=><Notice key={d.row.date}>{d.label}: {errors[d.row.date]}</Notice>)}
    {!dates.length&&<Notice>{data.layout_note??'No cached native visibilities around this source’s transits.'}</Notice>}
    {!!Object.keys(errors).length&&<button onClick={()=>setRetry(v=>v+1)}>Retry</button>}
    {ready.some(d=>d.beam!.partial)&&<p className="muted history-caption">Data missing for part of the time: {ready.filter(d=>d.beam!.partial).map(d=>d.label).join(', ')}.</p>}
    {!!ready.length&&<details className="history-notes"><summary>How these curves are made</summary>
      <p>Cross-power only; autos excluded. Negative values are retained. No background subtraction or flux calibration.</p>
      <p>Fixed pointing at transit. Tests visibility phasing with the current calibration, not the quantized weights uploaded to hardware.</p>
      <p>Today’s calibration is applied to every day; it need not be the calibration used then.</p>
      {ready.map(day=>day.beam!.pols.map(p=><p key={`${day.row.date}-${p.pol}`}>{day.label}, {polLabel(p.pol)}: {p.antenna_ids.length} antennas · {p.light_curve.channels} channels · {p.samples} integrations · {p.calibration}</p>))}
      <pre>{JSON.stringify(ready[0].beam!.details,null,2)}</pre>
    </details>}
    {focus&&<FigureZoom title={[data.name,polLabel(focus.pol),focus.day?.label].filter(Boolean).join(' · ')} onClose={()=>setFocus(null)}
      actions={<p>{focus.day?'One beam fixed at the transit position':'Median over the channels, one line per day'} · cross-power only</p>}>
      {focus.day?picture&&<div className="transit-day-picture"><DynamicSpectrum tile={picture.tile} data={picture} zone={LOCAL} quantity="real"
        valueLabel="Beam cross-power (weighted counts)" marker={{time:focus.day.row.transit_unix,label:'Transit'}}/></div>:curves(focus.pol)}</FigureZoom>}
  </section>;
}
