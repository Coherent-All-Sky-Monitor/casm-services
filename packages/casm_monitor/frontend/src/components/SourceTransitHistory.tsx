import { useEffect, useState } from "react";
import { FigureZoom } from "./FigureZoom";
import { DAY_COLOURS, TransitCurves } from "./TransitCurves";
import { Json, LOCAL, Notice } from "./Workspace";
import { clock, DynamicAxes, DynamicSpectrum, Tile } from "./vis/ArrayPlots";
import { cachedTransit } from './transitCache';
import { transitHours, type LightCurve } from '../lib/transitCurves';
import "../array-vis.css";
import "../array-vis-compact.css";

type PolBeam = DynamicAxes & {pol:number|null; tile:Tile; calibration:string; samples:number; antenna_ids:number[]; light_curve:LightCurve};
type Beam = {name:string; date:string; transit_unix:number; partial:boolean; calibration:{id:string;name:string}; details:Json; pols:PolBeam[]};
type Day = {row:Json; label:string; colour:string; beam?:Beam};

const polLabel = (pol:number|null) => pol===null?'All antennas':`Pol ${pol}`;
const dayLabel = (t:number) => new Intl.DateTimeFormat('en-US',{timeZone:LOCAL,month:'short',day:'numeric'}).format(new Date(t*1000));
const names = (days:Day[]) => days.map(d=>d.label).join(', ');

/** Each polarization has a chart with a line per day, and under it the time-frequency picture of the chosen day. */
export function SourceTransitHistory({data}:{data:Json}) {
  const [beams,setBeams] = useState<Record<string,Beam>>({});
  const [errors,setErrors] = useState<Record<string,string>>({});
  const [chosen,setChosen] = useState<string|null>(null);
  const [zoomed,setZoomed] = useState<{pol:number|null}|null>(null);
  const [retry,setRetry] = useState(0);
  const cal = data.calibration;
  const dates:Json[] = data.transits ?? [];
  useEffect(() => {
    let active = true;
    if (!cal) return;
    setErrors({});
    setBeams(old=>Object.fromEntries(dates.filter(row=>old[row.cache_key]).map(row=>[row.cache_key,old[row.cache_key]])));
    const load = async () => {
      const pictures:string[] = [];
      for (const row of dates) {
        if (!active) break;
        if (row.ready===false) continue;
        try {
          const body = await cachedTransit(data.source,row,cal.id) as Beam;
          if (active) setBeams(old => ({...old,[row.cache_key]:body}));
          pictures.push(...body.pols.map(p=>p.tile.src));
        } catch (e) {
          if (active) setErrors(old => ({...old,[row.date]:(e as Error).message}));
        }
      }
      // The pictures of the other days, so that a change of day is instant.
      if (active) for (const src of pictures) Object.assign(new Image(),{fetchPriority:'low',src});
    };
    void load();
    return () => {active=false;};
  },[data,retry]);
  const days:Day[] = dates.map((row,i)=>({row,label:dayLabel(row.transit_unix),colour:DAY_COLOURS[i%DAY_COLOURS.length],beam:beams[row.cache_key]}));
  const ready = days.filter(d=>d.beam), later = cal?days.filter(d=>!d.beam&&d.row.ready===false):[];
  const waiting = cal?days.filter(d=>!d.beam&&d.row.ready!==false&&!errors[d.row.date]):[];
  const day = ready.find(d=>d.row.date===chosen)??ready[0];
  const pols = [...new Set(ready.flatMap(d=>d.beam!.pols.map(p=>p.pol)))];
  const beamOf = (of:Day|undefined,pol:number|null) => of?.beam!.pols.find(p=>p.pol===pol);
  const plots = (pol:number|null) => {
    const picture = beamOf(day,pol), half = data.window_hours/2;
    return <>
      <TransitCurves range={picture?transitHours(picture.tile,day.row.transit_unix)??[-half,half]:[-half,half]} chosen={day.row.date} onChoose={setChosen} days={ready.flatMap(d=>{
        const beam = beamOf(d,pol);
        return beam?[{date:d.row.date,label:d.label,colour:d.colour,transit:d.row.transit_unix,integration:beam.integration_s,curve:beam.light_curve}]:[];
      })}/>
      {picture&&<div className="transit-picture"><p><i style={{background:day.colour}}/>{day.label}, every channel</p>
        <DynamicSpectrum tile={picture.tile} data={picture} zone={LOCAL} quantity="real"
          valueLabel="Beam cross-power (weighted counts)" marker={{time:day.row.transit_unix,label:'Transit'}}/></div>}
    </>;
  };
  const choice = (pol:number|null) => <div className="transit-days" role="group" aria-label={`${polLabel(pol)}: day of the time-frequency picture`}>
    {ready.filter(d=>beamOf(d,pol)).map(d=><button key={d.row.date} type="button" aria-pressed={d===day} title={`Transit at ${clock(d.row.transit_unix,LOCAL)} OVRO local time`}
      onClick={()=>setChosen(d.row.date)}><i style={{background:d.colour}}/>{d.label}</button>)}
  </div>;
  return <section className="source-transits">
    {cal?<p className="history-cal muted">Deployed cal: <span title={cal.path}>{cal.name}</span> · used for every day</p>:<Notice>Deployed calibration unavailable.</Notice>}
    <div className="history-grid">{pols.map(pol=><article className="history-entry transit-entry" key={pol}>
      <header><h3>{polLabel(pol)}</h3>{choice(pol)}</header>
      <div className="plot-zoom-trigger" role="button" tabIndex={0} aria-label={`Enlarge ${data.name} ${polLabel(pol)}`}
        onClick={()=>setZoomed({pol})} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();setZoomed({pol});}}}>{plots(pol)}</div>
    </article>)}</div>
    {!!waiting.length&&<p className="empty-plot" role="status">Loading {names(waiting)}…</p>}
    {!!later.length&&<Notice>{names(later)}: not ready yet. The monitor computes new transits every 30 minutes.</Notice>}
    {days.filter(d=>errors[d.row.date]).map(d=><Notice key={d.row.date}>{d.label}: {errors[d.row.date]}</Notice>)}
    {!dates.length&&<Notice>{data.layout_note??'No cached native visibilities around this source’s transits.'}</Notice>}
    {!!Object.keys(errors).length&&<button onClick={()=>setRetry(v=>v+1)}>Retry</button>}
    {ready.some(d=>d.beam!.partial)&&<p className="muted history-caption">Data missing for part of the time: {names(ready.filter(d=>d.beam!.partial))}.</p>}
    {!!ready.length&&<details className="history-notes"><summary>How these plots are made</summary>
      <p>One beam, fixed where the source transits. The curve is the median over the channels at each integration; the picture shows every channel.</p>
      <p>Cross-power only; autos excluded. Negative values are retained. No background subtraction or flux calibration.</p>
      <p>This tests visibility phasing with the current calibration, not the quantized weights uploaded to hardware. Interference and other sources can affect it.</p>
      <p>Today’s calibration is applied to every day; it need not be the calibration used then.</p>
      {ready.map(d=>d.beam!.pols.map(p=><p key={`${d.row.date}-${p.pol}`}>{d.label}, {polLabel(p.pol)}: {p.antenna_ids.length} antennas · {p.light_curve.channels} channels · {p.samples} integrations · {p.calibration}</p>))}
      <pre>{JSON.stringify(day.beam!.details,null,2)}</pre>
    </details>}
    {zoomed&&day&&<FigureZoom title={`${data.name} · ${polLabel(zoomed.pol)} · ${day.label}`} onClose={()=>setZoomed(null)} controls={choice(zoomed.pol)}
      actions={<p>One beam fixed at the transit position · cross-power only</p>}>{plots(zoomed.pol)}</FigureZoom>}
  </section>;
}
