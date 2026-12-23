import {useEffect,useMemo,useState} from 'react';
import {useSearchParams} from 'react-router-dom';
import {useCachedResource,useTabState} from '../components/CachedResource';
import {FigureZoom} from '../components/FigureZoom';
import {Notice} from '../components/Workspace';
import {localStamp,outcome} from '../components/OverviewPlots';
import {PlotCard,ParameterSummary,MeasurementDistribution,SnrComparison,WidthHeatmap,MissReasons} from '../components/InjectionPlots';
import {Diagnostics,Field,fmt,matches,percent,Selection,Trial,unresolvedCount} from '../components/injectionDiagnostics';
import '../injections.css';

export default function InjectionsPage(){
  const [params]=useSearchParams();
  const [zone,setZone]=useTabState('injections.zone','America/Los_Angeles');
  const [hours,setHours]=useState(24);
  const period=hours===24?'Last 24 hours':hours===48?'Last 48 hours':hours===168?'Last week':'Last month (30 days)';
  const [measured,setMeasured]=useState(false);
  const [selection,setSelection]=useState<Selection|null>(null),[filter,setFilter]=useTabState('injections.filter','misses');
  const [page,setPage]=useState(0),[shot,setShot]=useState<Trial|null>(null);
  const query=new URLSearchParams({hours:String(hours),time_tz:zone}).toString();
  const {data,error,updating,refresh}=useCachedResource<Diagnostics>('/api/observation/injections/diagnostics?'+query,60000,{maxAge:60000});
  useEffect(()=>{setSelection(null);setPage(0);},[query]);
  useEffect(()=>{if(data&&params.has('trial'))setShot(data.trials.find(t=>t.file_id===params.get('trial'))??null);},[data,params]);
  const choose=(s:Selection)=>{setSelection(s);setFilter('all');setPage(0);document.getElementById('injection-trials')?.scrollIntoView({behavior:'smooth',block:'start'});};
  const rows=useMemo(()=>(data?.trials??[]).filter(t=>matches(t,selection)&&(filter==='all'||filter==='misses'&&['missed_t1','missed_t2'].includes(t.outcome??'')||filter==='unresolved'&&!['recovered','missed_t1','missed_t2','fire_failed'].includes(t.outcome??'')||t.outcome===filter)),[data,selection,filter]);
  useEffect(()=>{setPage(p=>Math.min(p,Math.max(0,Math.ceil(rows.length/30)-1)));},[rows.length]);
  const c=data?.counts,window=data?.window;
  const displayed=rows.slice(page*30,(page+1)*30);
  return <div className="workspace-page injections-page">
    <div className="page-heading"><div><h2>Injections <small>{period}</small></h2></div>
      <div className="inj-updated"><span>{updating?'Updating…':'Auto-update · every minute'}</span>{data&&<small>Updated {localStamp(data.as_of_utc,zone)} · {zone==='UTC'?'UTC':'PT'}</small>}</div></div>
    <section className="inj-controls" aria-label="Injection display controls">
      <div className="inj-presets" role="tablist" aria-label="Injection interval">{[[24,'24 h'],[48,'48 h'],[168,'Week'],[720,'Month']].map(([n,label])=><button key={n} role="tab" aria-selected={hours===n} aria-pressed={hours===n} onClick={()=>setHours(Number(n))}>{label}</button>)}</div>
      <div className="inj-clock-options">{[['America/Los_Angeles','OVRO local'],['UTC','UTC']].map(([z,l])=><button key={z} aria-pressed={zone===z} onClick={()=>setZone(z)}>{l}</button>)}</div>
      {window&&<small>{localStamp(window.start_utc,zone)} – {localStamp(window.end_utc,zone)}</small>}
      <button className="inj-refresh" onClick={refresh}>Refresh</button>
    </section>
    {error&&<Notice>{error}{data?' Showing the last successful read.':''}</Notice>}
    {data&&data.status!=='ok'&&<Notice>{data.reason}</Notice>}
    {!data&&!error&&<div className="inj-empty" role="status">Loading the injection ledger…</div>}
    {c&&data&&<>
      <div className="inj-stat-grid">
        <article><span>Recovery</span><strong>{percent(c.fraction)}</strong><small>{c.recovered} / {c.completed_fired} completed, fired trials</small></article>
        <article><span>Missed</span><strong className="inj-miss-number">{c.missed_t1+c.missed_t2}</strong><small>{c.missed_t1} T1 · {c.missed_t2} T2</small></article>
        <article><span>Not fired</span><strong>{c.fire_failed}</strong><small>Excluded from recovery</small></article>
        <article><span>Unresolved</span><strong>{unresolvedCount(c)}</strong><small>{c.unconfirmed??0} unconfirmed · {c.pending} pending · {c.unknown} unknown outcome</small></article>
      </div>
      <div className="inj-section-heading"><div><h2>Coverage & recovery</h2><p>Counts above · recovery below · labels show recovered / total</p></div>
        <div className="inj-legend"><span><i/>Recovered</span><span><i className="inj-legend-missed"/>Missed</span></div></div>
      <div className="inj-summary-grid">
        {([['inject_snr','Injected S/N'],['dm','Dispersion measure'],['injected_fwhm_ms','Injected width']] as [Field,string][]).map(([field,title])=>
          <PlotCard key={field+zone+hours} title={title} caption={field==='inject_snr'?'S/N ≥ 10. Blank intervals have no completed trials.':field==='injected_fwhm_ms'?'Gaussian FWHM · logarithmic width axis.':'DM in pc cm⁻³. Each completed trial counts once.'}>
            <ParameterSummary data={data} field={field} onSelect={choose}/></PlotCard>)}
      </div>
      <div className="inj-section-heading"><div><h2>Pulse measurements</h2><p>Compare the injected signal with its search recovery and width model</p></div></div>
      <div className="inj-two-grid inj-measurements-grid">
        <PlotCard key={'snr'+zone+hours} title="Injected vs recovered S/N" caption="Recovered pulses only. Dashed line: equal S/N."><SnrComparison data={data} onTrial={setShot}/></PlotCard>
        <PlotCard key={'width'+zone+hours+measured} title={measured?'Recovered vs injected width':'Expected vs injected width'} actions={<select aria-label="Width comparison mode" value={measured?'measured':'expected'} onChange={e=>setMeasured(e.target.value==='measured')}><option value="expected">Expected (model)</option><option value="measured">Recovered</option></select>}
          caption={`2.5 × 2.5 ms bins · dashed: equal width. ${measured?'Recovered trials only.':'DM mismatch + HELLA kernel reference.'}${!measured&&data.width_model?.omitted?` ${data.width_model.omitted} trials have no prediction (older configuration, missing values or model limit).`:''}`}>
          <WidthHeatmap key={String(measured)} data={data} measured={measured}/>
        </PlotCard>
        <PlotCard key={'ratio'+zone+hours} title="S/N ratio" caption="Recovered pulses only. Dashed lines: equal S/N (grey), sample median (blue)."><MeasurementDistribution data={data} metric="snr_ratio" onSelect={choose}/></PlotCard>
        <PlotCard key={'dmerror'+zone+hours} title="DM error" caption="Reported recovered DM minus injected DM. Dashed lines: zero (grey), sample median (blue)."><MeasurementDistribution data={data} metric="dm_error" onSelect={choose}/></PlotCard>
      </div>
      <div className="inj-section-heading"><div><h2>Missed injections</h2><p>Saved reasons · inspect a bar to see its trials</p></div></div>
      <div className="inj-two-grid">
        <PlotCard key={'t1reasons'+zone+hours} title="T1 misses" caption="Saved checks, not proven causes. Cap warnings are nearby on the same stream; pulse overflow is a model. Each miss counts once."><MissReasons data={data} stage="t1" onSelect={choose}/></PlotCard>
        <PlotCard key={'t2reasons'+zone+hours} title="T2 misses" caption="Reasons saved by injection reconciliation. Each miss counts once."><MissReasons data={data} stage="t2" onSelect={choose}/></PlotCard>
      </div>
      <section className="inj-trials" id="injection-trials">
        <div className="inj-section-heading"><div><h2>{selection?'Selected trials':'Inspect individual trials'}</h2><p>{selection?.label??'Missed injections are shown first.'} · {rows.length} records</p></div>
          <div className="inj-table-controls">{selection&&<button onClick={()=>{setSelection(null);setPage(0);}}>Clear selection ×</button>}<label>Show<select aria-label="Injection outcome filter" value={filter} onChange={e=>{setFilter(e.target.value);setPage(0);}}><option value="misses">Missed</option><option value="all">All outcomes</option><option value="recovered">Recovered</option><option value="missed_t1">T1 misses</option><option value="missed_t2">T2 misses</option><option value="fire_failed">Not fired</option><option value="unresolved">Unresolved</option></select></label></div></div>
        <div className="inj-table-scroll"><table><thead><tr><th>Time ({zone==='UTC'?'UTC':'PT'})</th><th>Outcome</th><th>DM</th><th>Width<br/><small>FWHM · ms</small></th><th>Injected<br/>S/N</th><th>Recovered<br/>S/N</th><th>Beam</th><th/></tr></thead>
          <tbody>{displayed.map(t=><tr key={t.id}><td>{localStamp(t.inject_utc,zone)}</td><td><span className={`inj-outcome ${t.outcome??'pending'}`}>{outcome(t.outcome)[1]}</span></td><td>{fmt(t.dm)}</td><td>{fmt(t.injected_fwhm_ms,2)}</td><td>{fmt(t.inject_snr,2)}</td><td>{fmt(t.rec_snr,2)}</td><td>{t.beam}</td><td><button onClick={()=>setShot(t)} aria-label={`Inspect injection ${t.file_id}`}>Inspect ↗</button></td></tr>)}</tbody></table></div>
        {!rows.length&&<p className="inj-empty">No trials match this selection.</p>}
        {rows.length>30&&<div className="inj-pagination"><button disabled={page===0} onClick={()=>setPage(n=>n-1)}>← Previous</button><span>{page*30+1}–{Math.min(rows.length,(page+1)*30)} / {rows.length}</span><button disabled={(page+1)*30>=rows.length} onClick={()=>setPage(n=>n+1)}>Next →</button></div>}
      </section>
      <details className="inj-notes"><summary>Counts and width model</summary><p>Recovery means a matching search cluster, not a successful recording to disk. Recovered and T1/T2 misses form the denominator. Not-fired, pending and unknown outcomes are excluded. All plots use the selected rolling interval. Month means 30 days. Recovery bars start at injected S/N 10; lower-S/N trials remain in the totals and table.</p><p>Injected width is Gaussian FWHM (2.35482 × sigma). Reported width is HELLA kernel FWHM, not a boxcar duration. Recovery bars show observed percentages and recovered/total counts.</p><p>{data.width_model?.description}</p><p>{data.width_model?.limitations}</p></details>
    </>}
    {shot&&<FigureZoom title={`Injection · ${localStamp(shot.inject_utc,zone)} · beam ${shot.beam}`} onClose={()=>setShot(null)}><div className="inj-shot"><h3>{outcome(shot.outcome)[1]}</h3><p>{shot.inject_utc} · {localStamp(shot.inject_utc,zone)} {zone==='UTC'?'UTC':'PT'}</p><dl><dt>DM (pc cm⁻³)</dt><dd>{fmt(shot.dm,2)}</dd><dt>Injected width (FWHM, ms)</dt><dd>{fmt(shot.injected_fwhm_ms,3)}</dd><dt>Expected kernel FWHM (ms)</dt><dd>{fmt(shot.expected_width_ms,3)}</dd><dt>Recovered kernel FWHM (ms)</dt><dd>{fmt(shot.recovered_width_ms,3)}</dd><dt>Reference DM / mismatch</dt><dd>{fmt(shot.reference_dm,3)} / {fmt(shot.dm_mismatch,3)}</dd><dt>Injected S/N</dt><dd>{fmt(shot.inject_snr,3)}</dd><dt>Predicted search S/N</dt><dd>{fmt(shot.target_snr,3)}</dd><dt>Recovered S/N</dt><dd>{fmt(shot.rec_snr,3)}</dd><dt>Matching T1 trials</dt><dd>{shot.n_t1_trials??'Unknown'}</dd></dl><p>{shot.fail_reason??(shot.outcome==='recovered'?'Matching search cluster recorded.':'No explanation recorded.')}</p>
      {shot.miss_reason&&<section><h4>{shot.miss_reason.label}</h4><p>{shot.miss_reason.detail}</p>
        {shot.miss_reason.evidence?.cap&&<><p>Cap log check: {shot.miss_reason.evidence.cap.count} nearby warnings. Coverage: {shot.miss_reason.evidence.cap.status.replace(/_/g,' ')}. This is not an exact gulp match.</p>{shot.miss_reason.evidence.cap.matches.map((m,i)=><blockquote key={i}>{m.line}</blockquote>)}</>}
        {shot.miss_reason.evidence?.payload_window?.status==='model'&&<p>One-gulp reference: lowest-channel pulse centre at {fmt(shot.miss_reason.evidence.payload_window.low_channel_centre_s,3)} s; payload duration {fmt(shot.miss_reason.evidence.payload_window.duration_s,3)} s. Not a measurement of this payload.</p>}
        {shot.miss_reason.checked_utc&&<small>Evidence saved {localStamp(shot.miss_reason.checked_utc,zone)}</small>}</section>}
      <small>{shot.file_id}</small></div></FigureZoom>}
  </div>;
}
