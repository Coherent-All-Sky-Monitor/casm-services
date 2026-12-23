import { Json, stamp } from './Workspace';
import '../snap-health.css';

export const snapHealthLabel=(state:string)=>state==='ok'?'OK':state==='warning'?'Review offset':state==='attention'?'Needs attention':'Unknown';
export const snapReadCadence=(seconds?:number)=>seconds&&Number.isFinite(seconds)?seconds<3600?`${seconds/60} min`:`${seconds/3600} h`:'…';

function StatusBox({title,status}:{title:string;status:Json}) {
  return <div className={`snap-health-box ${status.state}`}>
    <span>{title}</span><strong>{status.label??snapHealthLabel(status.state)}</strong>
    <p>{status.detail}</p><small>{stamp(status.ts)}</small>
  </div>;
}

export function SnapHealth({data,error,expired=false}:{data:Json|null;error:string;expired?:boolean}) {
  const cadence=snapReadCadence(data?.configured_interval_s);
  return <section className="snap-health-section" aria-label="SNAP live status">
    {error&&<p role="status">Status refresh failed. Current state is unknown.</p>}
    {!error&&expired&&<p role="status">Status refresh is overdue. Current state is unknown.</p>}
    {!data&&!error&&!expired&&<p>Reading saved status…</p>}
    <div className="snap-health-strip">{(data?.boards??[]).map((b:Json)=>{
      const pps=b.timing_status??b.pps_status;
      const statuses=[['Streaming',b.streaming],[b.role==='outrigger'?'PPS period':'PPS timing',pps]];
      return <div className="snap-health-chip" key={b.ip}>
        <div><strong>{b.label?`${b.label} · `:''}{b.slot&&b.role!=='outrigger'?`Slot ${b.slot} · `:''}SNAP {b.feng_id}</strong><span>{b.ip}</span></div>
        {b.role==='outrigger'&&<small>Spectra only · streaming not required</small>}
        <div className="snap-health-badges">{statuses.map(([label,raw])=>{
          const s:Json=error?{state:'unknown',detail:'Status refresh failed'}:raw as Json;
          return <span key={label as string} className={`snap-health-badge ${s.state}`} title={`${s.detail??''} · ${stamp(s.ts)}`}>
            {label as string} · <b>{s.label??snapHealthLabel(s.state)}</b>{label==='PPS timing'&&s.delta_ticks!=null&&<small> · {s.delta_ticks_before!=null&&s.delta_ticks_before!==s.delta_ticks?`${s.delta_ticks_before} → `:''}{s.delta_ticks} ticks</small>}
          </span>;
        })}</div>
        <small className="snap-health-time">{b.state==='spectra_only'?<>Read · {stamp(b.latest_attempt)}</>:b.state==='tx_off'?<>Read · {stamp(b.latest_attempt)}<br/>PPS · {stamp(b.pps_status.ts)}</>:<>{['disabled','stopped'].includes(b.streaming?.reason)?'TX check':'Data'} · {stamp(b.streaming.ts)}<br/>PPS · {stamp(b.pps_status.ts)}</>}</small>
      </div>;
    })}</div>
    <details className="snap-health-details"><summary>Board status details</summary>
    <div className="snap-health-grid">{(data?.boards??[]).map((b:Json)=><article className="snap-health-board" key={b.ip}>
      <h4>{b.label?`${b.label} · `:''}SNAP {b.feng_id} {b.slot&&<span>SLOT {b.slot}</span>}</h4>
      <p className="snap-board-ip">{b.ip}</p>
      <StatusBox title="Streaming" status={error?{state:'unknown',detail:'Status refresh failed'}:b.streaming}/>
      <StatusBox title={`Last TX check · every ${cadence}`} status={error?{state:'unknown',detail:'Status refresh failed'}:b.transmit_status??{state:'unknown',detail:'No saved TX check'}}/>
      <StatusBox title={b.role==='outrigger'?'PPS period':'PPS timing'} status={error?{state:'unknown',detail:'Status refresh failed'}:b.timing_status??b.pps_status}/>
      <p className="snap-control-note">Control: {b.control_status==='ok'?'last read succeeded':b.control_status==='unavailable'?'read unavailable':b.control_status==='partial'?'partial read':'not verified'} · {stamp(b.latest_attempt)}</p>
    </article>)}</div>
    <p className="snap-health-caption">PPS offsets from −2 to +2 ticks relative to SNAP 0 are green. Both readings must be within that range. Larger offsets or stopped PPS are red; unreadable checks are Unknown. Core PPS timing expires after 90 min. Spectra, PPS and TX checks run every {cadence}. Core streaming requires changing autos in all six subbands across three recent integrations (≤ 15 min). Repeated values show No new data. Sending alone does not prove receiver acceptance. Boards with TX off in the board map are graded on PPS timing only; spectra-only boards are not graded. The outrigger has a separate PPS reference and no cached correlator coverage; TX off is reported, otherwise reception remains unverified.</p>
    </details>
  </section>;
}
