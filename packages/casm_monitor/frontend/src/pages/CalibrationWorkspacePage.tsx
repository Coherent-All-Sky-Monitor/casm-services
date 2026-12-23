import { useCallback, useEffect, useState } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { api, Evidence, Json, Notice, ProductImage, stamp, useResource } from "../components/Workspace";
import CalibrationTimeField from "../components/CalibrationTimeField";
import CalibrationSkyPlanner from "../components/CalibrationSkyPlanner";
import CalibrationCoverage, {useCalibrationCoverage, useDiagnosticCoverage} from "../components/CalibrationCoverage";
import CalibrationSolutions from "../components/CalibrationSolutions";
import CalibrationTransit from "../components/CalibrationTransit";
import CalibrationDeployment, {CurrentCalibration} from '../components/CalibrationDeployment';
import { calibrationProgress } from "../components/calibrationProgress";
import { LOCAL, wallTime } from "../components/timeZones";
import { playbackStamp, type PlaybackTimeZone } from "../components/snapPlaybackModel";
import "../calibration.css";
import { SOURCE_LABELS } from "../lib/sourceLabels";

const ROOT = "/api/calibration";
const STEPS = ["Prepare", "Solve & inspect", "Validate on sky", "Generate beams", "Export & deploy"];
const SOURCES = ["sun", "cyg-a", "cas-a"].map(id => [id, SOURCE_LABELS[id]]);
const human = (value: unknown) => typeof value === "number" ? value.toFixed(2) : value == null ? "?" : String(value);

function Source({value, onChange}: {value: string; onChange: (value: string) => void}) {
  return <select value={value} onChange={event => onChange(event.target.value)}>{SOURCES.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select>;
}

function figureTitle(item: Json) {
  const name = item.name.replace(/\.png$/i, "").replace(/[_-]+/g, " ");
  return name.charAt(0).toUpperCase() + name.slice(1);
}

function Gallery({items, title, all=false}: {items: Json[]; title: string; all?:boolean}) {
  const [filter, setFilter] = useState("");
  const [limit, setLimit] = useState(4);
  const images = items.filter(item => item.kind === "image" && item.name.toLowerCase().includes(filter.toLowerCase()));
  images.sort((first, second) => Number(second.name.startsWith("transit-")) - Number(first.name.startsWith("transit-")) || (second.created ?? 0) - (first.created ?? 0));
  return <section className="cal-gallery">
    <div className="cal-section-heading"><h3>{title}</h3><span>{images.length} plots · click to zoom</span></div>
    {images.length > 4 && <div className="cal-gallery-tools"><input aria-label="Filter plots" value={filter} onChange={event => {setFilter(event.target.value); setLimit(4);}} placeholder="Find a plot…"/></div>}
    {images.length ? <div className={`cal-plot-grid ${images.length === 1 || all ? "single" : ""}`}>{images.slice(0, all ? images.length : limit).map(item => <figure key={item.id}>
      <ProductImage url={item.url} label={figureTitle(item)}/>
      <figcaption><span>{figureTitle(item)}</span><a href={item.url} download>PNG ↗</a></figcaption>
    </figure>)}</div> : <div className="cal-empty">No saved plots yet.</div>}
    {!all && images.length > limit && <button className="cal-gallery-more" onClick={() => setLimit(current => current + 4)}>Show more plots</button>}
    <details><summary>Notebooks & data</summary><div className="cal-downloads">{items.filter(item => item.kind !== "image").map(item => <a key={item.id} href={item.url} download>{item.name}</a>)}</div></details>
  </section>;
}

function BeamSky({tag, date}: {tag: string; date: string}) {
  const [day, setDay] = useState(date || wallTime(new Date().toISOString(), LOCAL).slice(0, 10));
  const {data, error} = useResource(day ? `${ROOT}/builds/${tag}/sky?date=${day}` : "");
  return <section className="cal-card cal-sky">
    <div className="cal-section-heading"><h3>Beams & source tracks</h3><span>{data?.beam_count ?? 512} pointings</span></div>
    <div className="cal-sky-controls"><label>Track date · OVRO local<input type="date" value={day} onChange={event => setDay(event.target.value)}/></label><span>{data?.product_label ?? "Saved beam positions"} · ellipse view</span></div>
    {error ? <Notice>{error}</Notice> : data?.date === day && data?.url ? <ProductImage url={data.url} label="Beam ellipses and source tracks at OVRO"/> : <p className="cal-caption">Loading sky view…</p>}
    <p className="cal-caption">Ellipses are a visual guide, not a coverage or transit-timing prediction. Beam generation and checks use the exact response.</p>
  </section>;
}

export default function CalibrationWorkspacePage() {
  const {tag: routeTag} = useParams();
  const navigate=useNavigate();
  const [date, setDate] = useState("");
  const [formRevision, setFormRevision] = useState(0);
  const [overview, setOverview] = useState<Json | null>(null);
  const [form, setForm] = useState<Json | null>(null);
  const [tag, setTag] = useState(() => routeTag ?? "");
  const [detail, setDetail] = useState<Json | null>(null);
  const [solutions,setSolutions]=useState<Json|null>(null);
  const [compareSubtraction,setCompareSubtraction]=useState(true);
  const [step, setStep] = useState(tag ? 1 : 0);
  const goToStep = (next: number) => {
    setStep(next);
    requestAnimationFrame(() => {
      const tab = document.querySelector<HTMLButtonElement>('.cal-steps [aria-current="step"]');
      tab?.focus({preventScroll: true});
      tab?.scrollIntoView({block: 'start', inline: 'nearest',
        behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
    });
  };
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [staticOn, setStaticOn] = useState(true);
  const [timeZone, setTimeZone] = useState<PlaybackTimeZone>(LOCAL);
  const [timeErrors, setTimeErrors] = useState<Record<string, boolean>>({});
  const markTimeError = useCallback((id: string, invalid: boolean) => {
    setTimeErrors(current => current[id] === invalid ? current : {...current, [id]: invalid});
    if (invalid) setReviewed(false);
  }, []);
  const [transit, setTransit] = useState<Json>({source: "cyg-a", date: "", fmin: 390.625, fmax: 484.375, off_minutes: 90, minimum_snr: 5, compare_reference: true});
  const [historyDays, setHistoryDays] = useState(3);
  const [historyDate, setHistoryDate] = useState('');
  const [historyRef, setHistoryRef] = useState(0);
  const [historySampling, setHistorySampling] = useState('single');
  const [altitude, setAltitude] = useState(20);
  const [plainGrid, setPlainGrid] = useState(false);
  const [logId, setLogId] = useState<number | null>(null);
  const [log, setLog] = useState("");
  const {data: stations} = useResource("/api/science/catalog");
  const {data: deployment} = useResource(ROOT + "/deployment/status", 15000);
  const [deployDetail, setDeployDetail] = useState<Json>({});

  const refreshOverview = () => api(ROOT + (date ? `?date=${date}` : "")).then(setOverview);
  useEffect(() => {let active = true; api(ROOT + (date ? `?date=${date}` : "")).then(result => {
    if (!active) return;
    setOverview(result);
    const defaults = result.defaults;
    setForm({...defaults, tag: `sun_${defaults.date.replace(/-/g, "")}_${new Date().toISOString().slice(11,19).replace(/:/g, "")}`, hardware_epoch_note: ""});
    setTimeErrors({});
    setStaticOn(Boolean(defaults.static_window));
    if (!tag) setTransit(current => ({...current, date: defaults.date}));
    setReviewed(false);
  }).catch(reason => setError(reason.message)); return () => {active = false;};}, [date, formRevision]);
  useEffect(() => {
    setDetail(null); setSolutions(null); setDeployDetail({}); setHistoryRef(0);
    if (!tag) return;
    let active = true;
    const load = () => Promise.all([api(`${ROOT}/builds/${tag}`),api(`${ROOT}/builds/${tag}/subtraction`)]).then(([result,versions]) => {if (active) {setDetail(result);setSolutions(versions);}}).catch(reason => {if (active) setError(reason.message);});
    load(); const timer = window.setInterval(load, 4000);
    return () => {active = false; clearInterval(timer);};
  }, [tag]);
  useEffect(()=>{
    if(detail?.request?.params?.tag!==tag)return;
    const previous=[...(detail.actions??[])].reverse().find((a:Json)=>a.action==='history');
    setHistoryDate(previous?.selection?.date??detail.request.params.source_window[0].slice(0,10));
    setTransit(current => ({...current, date: detail.request.params.source_window[0].slice(0,10)}));
  },[tag,detail?.request?.params?.tag]);
  useEffect(() => {if (!tag || !detail?.summary) return; let active = true;
    const load = () => api(`${ROOT}/deployment/builds/${tag}`).then(result => {if (active) setDeployDetail(result);}).catch(() => {});
    load(); const timer = window.setInterval(load, 6000); return () => {active = false; clearInterval(timer);};
  }, [tag, Boolean(detail?.summary)]);
  useEffect(() => {if (logId == null) return; let active = true;
    const load = () => api(`${ROOT}/jobs/${logId}/log`).then(result => {if (active) setLog(result.text);}).catch(reason => setError(reason.message));
    load(); const timer = window.setInterval(load, 3000); return () => {active = false; clearInterval(timer);};
  }, [logId]);

  const perform = async (url: string, body: Json, success: string, headers?: Record<string,string>, followResult=true) => {
    setBusy(true); setError(""); setMessage("");
    try {
      const result = await api(url, body, headers);
      setMessage(success);
      if (followResult && result.tag && result.tag !== tag) {setTag(result.tag);navigate(`/cal/${result.tag}`,{replace:true});}
      if (result.job_id) setLogId(result.job_id);
      await refreshOverview();
      if (tag) setDetail(await api(`${ROOT}/builds/${tag}`));
      return result;
    } catch (reason) {setError((reason as Error).message); return null;}
    finally {setBusy(false);}
  };
  const compareReady=Boolean(solutions?.versions.regular?.ready&&solutions?.versions.static?.ready);
  const runAction = (action: string, values: Json = {}) => perform(`${ROOT}/builds/${tag}/actions`, {action, ...values,...(action==='transit'?{compare_subtraction:compareReady&&compareSubtraction}:{})}, "Queued. You can leave this page; the worker keeps the job and its outputs.");
  const patch = (key: string, value: unknown) => {setForm(current => ({...current, [key]: value})); setReviewed(false);};
  const chooseCandidate = (value: string) => {setTag(value); setDetail(null); setDeployDetail({}); setReviewed(false); setStep(value ? 1 : 0); if (!value) {setForm(null); setDate(""); setFormRevision(v => v + 1);}};
  const candidate = detail?.request?.params;
  const hasCal = Boolean(detail?.summary?.paths?.cal_h5);
  const hasWeights = Boolean(detail?.summary?.has_weights);
  const artifacts: Json[] = detail?.artifacts ?? [];
  const jobs: Json[] = detail?.jobs ?? [];
  const pending = jobs.some(job => ["running", "queued"].includes(job.state));
  const preparing = Boolean(date && form?.date !== date);
  const disabled = busy || pending || preparing;
  const invalidTimes = Object.entries(timeErrors).some(([id, invalid]) => invalid && (staticOn || !id.startsWith("static")));
  const coverage = useCalibrationCoverage(form?.source_window, staticOn ? form?.static_window ?? ['', ''] : null,
    Boolean(step === 0 && form && !preparing && !invalidTimes));
  const transitCoverage = useDiagnosticCoverage({action: 'transit', ...transit}, tag, Boolean(step === 2 && tag && hasCal));
  const historySelection = {action: 'history', date: historyDate, days: historyDays, ref_ant: historyRef || candidate?.ref_ant, sampling: historySampling};
  const historyCoverage = useDiagnosticCoverage(historySelection, tag, Boolean(step === 1 && tag && hasCal && historyDate));
  const latestHistory = [...(detail?.actions ?? [])].reverse().find((item: Json) => item.action === 'history');
  const sunPeak = overview?.defaults?.alt_max_utc ? Date.parse(overview.defaults.alt_max_utc) / 1000 : NaN;
  const transitResults: Json[] = (detail?.actions ?? []).filter((item: Json) => item.action === "transit");
  const latestTransit = transitResults[transitResults.length - 1];
  const progress = calibrationProgress(detail, deployDetail, reviewed);
  const label = (antenna: number) => {const station = stations?.inputs?.find((item: Json) => item.antenna === antenna)?.station; return station ? `${station} · ${antenna}` : `Ant ${antenna}`;};
  const stageItems = (actions: string[]) => {
    const latestIds = actions.map(action => [...(detail?.actions ?? [])].reverse().find((entry: Json) => entry.action === action)?.action_id).filter(Boolean);
    return artifacts.filter(item => latestIds.some(id => item.relative.includes(id))).map(item=>{
      const history=actions.includes('history')&&item.relative.match(/^actions\/([0-9a-f]{32})\/history-(\d+)-(\d+)\.png$/);
      return history?{...item,url:`${ROOT}/builds/${tag}/history/${history[1]}/${history[2]}/${history[3]}.png`}:item;
    });
  };

  return <div className="cal-workspace">
    <header className="cal-hero"><div><h2>Calibration</h2><p>Solar solve · sky validation · 512 beams</p></div><span className="cal-safety"><span/> {deployment?.allow_upload?'Deployment enabled · review required':'Live upload locked'}</span></header>
    {overview?.array_note&&<Notice>{overview.array_note}</Notice>}
    <div className="cal-context"><label>Saved candidate<select value={tag} onChange={event => chooseCandidate(event.target.value)}><option value="">New calibration</option>{(overview?.builds ?? []).map((item: Json) => <option key={item.tag} value={item.tag}>{item.tag}{item.imported ? " · recorded reference" : item.has_weights ? " · 512 beams" : item.has_cal ? " · solved" : " · pending"}</option>)}</select></label><button onClick={() => chooseCandidate("")}>New calibration</button><button disabled={busy} onClick={() => perform(ROOT + "/import-reference", {date: overview?.defaults?.date}, "Recorded reference loaded for offline diagnostics; not a new solve.").then(result => {if (result) setStep(1);})}>Inspect deployed calibration</button><span className="cal-context-note">{candidate ? `${candidate.antennas.length} antennas · reference ${candidate.ref_ant}` : "Start from deployed antennas"}</span></div>
    <nav className="cal-steps" aria-label="Calibration workflow">{STEPS.map((name, index) => <button key={name} className={`${progress[index].state}${step === index ? " selected" : ""}`} data-state={progress[index].state} onClick={() => goToStep(index)} aria-current={step === index ? "step" : undefined}><span>{String(index + 1).padStart(2, "0")}</span>{name}<small>{progress[index].label}</small></button>)}</nav>
    {step===2&&tag&&<label className="cal-check cal-subtraction-validation"><input type="checkbox" checked={compareReady&&compareSubtraction} disabled={!compareReady} onChange={e=>setCompareSubtraction(e.target.checked)}/>Compare both subtraction solutions in transit checks{!compareReady&&<small> · prepare both solutions first</small>}</label>}
    {(error || message) && <div className={error ? "cal-feedback error" : "cal-feedback"} role="status">{error || message}<button onClick={() => {setError(""); setMessage("");}} aria-label="Dismiss message">×</button></div>}
    {step === 0 && <CurrentCalibration value={overview?.defaults?.current_calibration??null}/>}
    {step === 0 && <div className="cal-columns"><section className="cal-card"><div className="cal-section-heading"><h3>Prepare a solar solve</h3><span>Phase-only · per-channel SVD</span></div>{form ? <>
      <div className="cal-fields"><label>Solar date<input type="date" value={date || overview?.defaults?.date || ""} onChange={event => {setReviewed(false); setDate(event.target.value);}}/></label><label>Calibrator<select value="sun" disabled><option value="sun">Sun</option><option disabled>Cyg A · solve not enabled</option><option disabled>Cas A · solve not enabled</option></select></label></div>
      {form.defaults_basis && <p className="cal-caption" aria-label="Calibration starting point">Starting point: {form.defaults_basis.label}{form.defaults_basis.date_uploaded ? ` · uploaded ${form.defaults_basis.date_uploaded.slice(0, 10)}` : ""}.</p>}
      <label>Revision tag<input value={form.tag} onChange={event => patch("tag", event.target.value)} maxLength={64}/></label>
      <section className="cal-sun-peak" aria-label="Sun altitude maximum"><div>Sun altitude maximum <strong>{human(overview?.defaults?.alt_max_deg)}°</strong></div><div className="cal-sun-clocks">{[LOCAL, "UTC"].map(zone => <div key={zone}><span>{zone === LOCAL ? "OVRO local" : "UTC"}</span><time dateTime={overview?.defaults?.alt_max_utc}>{Number.isFinite(sunPeak) ? playbackStamp(sunPeak, zone as PlaybackTimeZone) : "N/A"}</time></div>)}</div></section>
      <div className="cal-time-zone"><span>Window times</span><div role="group" aria-label="Solve time zone">{[LOCAL, "UTC"].map(zone => <button key={zone} type="button" aria-pressed={timeZone === zone} onClick={() => {if (invalidTimes) setReviewed(false); setTimeZone(zone as PlaybackTimeZone);}}>{zone === LOCAL ? "OVRO local · PDT/PST" : "UTC"}</button>)}</div></div>
      <div className="cal-fields">{[0, 1].map(index => <CalibrationTimeField key={index} id={`solve-${index}`} label={`Solve ${index ? "end" : "start"}`} zone={timeZone} value={form.source_window[index]} onError={markTimeError} onChange={value => {const window = [...form.source_window]; window[index] = value; patch("source_window", window);}}/>)}</div>
      <label className="cal-check"><input type="checkbox" checked={staticOn} onChange={event => {setStaticOn(event.target.checked); setReviewed(false);}}/>Subtract a matched night-time static template</label>
      {staticOn ? <><p className="cal-caption">Use this night window for subtraction and noise diagnostics.</p><div className="cal-fields">{[0, 1].map(index => <CalibrationTimeField key={index} id={`static-${index}`} label={`Static ${index ? "end" : "start"}`} zone={timeZone} value={form.static_window?.[index] ?? ""} onError={markTimeError} onChange={value => {const window = [...(form.static_window ?? ["", ""])]; window[index] = value; patch("static_window", window);}}/>)}</div></> : <p className="cal-caption">No night window will be read. Night-dependent diagnostics will be unavailable.</p>}
      {preparing && <p className="cal-caption" role="status">Loading windows for the selected date…</p>}
      <CalibrationCoverage value={coverage}/>
      {!preparing && <CalibrationSkyPlanner date={form.date} zone={timeZone} solve={form.source_window} staticWindow={staticOn ? form.static_window : null} nightEnabled={staticOn} onSelect={window => {setTimeErrors(current => ({...current, 'static-0': false, 'static-1': false})); patch('static_window', window);}}/>}
      <label>Hardware / static note<textarea rows={2} placeholder="Any wiring, EQ or timing changes? Is the night-time window suitable?" value={form.hardware_epoch_note} onChange={event => patch("hardware_epoch_note", event.target.value)}/></label>
      <label className="cal-check"><input type="checkbox" checked={reviewed} onChange={event => setReviewed(event.target.checked)}/>I reviewed the windows, static compatibility, and antenna selection.</label>
      <button className="cal-primary" disabled={disabled || invalidTimes || !coverage.data?.available || !reviewed || !form.antennas.includes(form.ref_ant)} onClick={() => perform(ROOT + "/builds", {...form, static_window: staticOn ? form.static_window : null, night_window: staticOn ? form.static_window : null, use_night_window: staticOn, reviewed}, "Calibration queued. No beam weights or live deployment are requested.").then(result => {if (result) setStep(1);})}>{busy ? "Saving…" : "Calibrate with the Sun →"}</button>
      <p className="cal-caption">Up to 4 hours per window. Data availability is checked here and again before the solve.</p>
    </> : <p>Loading source windows and layout…</p>}</section>
    <aside><section className="cal-card"><div className="cal-section-heading"><h3>Antenna membership</h3><span>{form?.antennas?.length ?? 0} selected</span></div><p className="cal-caption">{overview?.defaults?.antennas_source === "deployed" ? `Default: ${overview.defaults.antennas.length} deployed antennas.` : "Deployed weights unavailable; using layout defaults."} Edits affect only this solve.</p><div className="cal-antennas">{(overview?.defaults?.wired_antennas ?? []).map((antenna: number) => <label key={antenna} className={form?.antennas.includes(antenna) ? "included" : ""}><input type="checkbox" checked={form?.antennas.includes(antenna) ?? false} onChange={() => patch("antennas", form?.antennas.includes(antenna) ? form.antennas.filter((value: number) => value !== antenna) : [...(form?.antennas ?? []), antenna])}/>{label(antenna)}</label>)}</div><label>Reference antenna<select value={form?.ref_ant ?? ""} onChange={event => patch("ref_ant", Number(event.target.value))}>{(form?.antennas ?? []).map((antenna: number) => <option key={antenna} value={antenna}>{label(antenna)}</option>)}</select></label></section><section className="cal-card cal-guide"><h3>Saved with each solve</h3><ol><li>Antenna selection and recipe</li><li>Sun fringe stopping → phase-only SVD</li><li>Calibration, autos, singular values and phase diagnostics</li><li>Executed notebook and report</li></ol><p>Inspect the SVD-corrected residuals. Rank-1 is not a sensitivity score.</p></section></aside></div>}
    {step > 0 && !tag && <div className="cal-empty"><h3>Choose a calibration to continue</h3><p>Create a revision, or inspect the recorded calibration without running a new solve.</p><button onClick={() => setStep(0)}>Prepare a calibration</button></div>}
    {step === 1 && tag && detail && <><CalibrationSolutions key={tag} tag={tag} detail={detail} disabled={disabled}
      onUse={next=>{chooseCandidate(next);navigate(`/cal/${next}`,{replace:true});setMessage('Solution selected for validation and beam generation.');}}
      onPrepare={staticChoice=>perform(`${ROOT}/builds/${tag}/subtraction`,{static:staticChoice,reviewed:true},'Comparison solve queued. Your selected solution stays unchanged.',undefined,false)}
      onAction={(id,action,values)=>perform(`${ROOT}/builds/${id}/actions`,{action,...values},'Diagnostics queued for the viewed solution.',undefined,false)}
      onTrial={(id,antennas,ref)=>perform(`${ROOT}/builds/${id}/trial`, {tag: `trial_${Date.now()}`, antennas, ref_ant: ref, reviewed: true}, "Antenna trial queued. The parent candidate is unchanged.")}/>
      <section id="cal-history" className="cal-card"><div className="cal-section-heading"><h3>Cross-day phase validation</h3><span>{candidate.static_window?'With static subtraction':'Without static subtraction'} · selected solution</span></div><div className="cal-fields"><label>Latest day · UTC<input type="date" value={historyDate} onChange={event=>setHistoryDate(event.target.value)}/></label><label>Days<select value={historyDays} onChange={event=>setHistoryDays(Number(event.target.value))}>{[1,2,3].map(day=><option key={day}>{day}</option>)}</select></label><label>Baseline reference<select value={historyRef || candidate.ref_ant} onChange={event=>setHistoryRef(Number(event.target.value))}>{candidate.antennas.map((a:number)=><option key={a} value={a}>{label(a)}</option>)}</select></label></div><label>Samples<select value={historySampling} onChange={event=>setHistorySampling(event.target.value)}><option value="single">One integration near solar transit</option><option value="mean">Average over the solve duration</option></select></label><p className="cal-caption">Latest day and the preceding days (−1, −2 for three days). Raw visibility, Sun fringe-stopped, selected calibration and deployed calibration use the same samples. Colours identify dates. No night template is applied to comparison data.</p><CalibrationCoverage value={historyCoverage} diagnostic/><button disabled={disabled||!hasCal||!historyCoverage.data?.can_run} onClick={()=>runAction("history",historySelection)}>Compare days</button>{latestHistory?.result?.evidence?.filter((row:Json)=>row.available===false).map((row:Json)=><Notice key={row.date}>{row.date}: no comparison data. {row.issues?.[0]?.reason}. This day was skipped.</Notice>)}<Gallery title="Cross-day comparisons" items={stageItems(["history"])} all/></section>
      <details><summary>Original solve notebook & supporting figures</summary><Gallery title="Saved solve artifacts" items={stageItems(["solve"]).filter(item=>item.kind!=="image" || !/rank1_vs_freq|svd_vs_freq|phase_stage|gain_delay|fringe_diag|autocorr/.test(item.name))}/></details></>}
    {step === 2 && tag && <>
      {latestTransit && <CalibrationTransit key={`${tag}-${latestTransit.action_id}`} tag={tag} action={latestTransit}/>}
      <details open={!latestTransit}><summary>Transit settings</summary><section className="cal-card">
        <div className="cal-section-heading"><h3>A source crossing a stationary beam</h3><span>5 hours · cross-correlations only</span></div>
        <p className="cal-caption">Hold the beam at transit. Compare against the deployed calibration on matched antennas and channels.</p>
        <div className="cal-fields"><label>Validation source<Source value={transit.source} onChange={value => setTransit(current => ({...current, source: value}))}/></label><label>Transit date · UTC<input type="date" value={transit.date} onChange={event => setTransit(current => ({...current, date: event.target.value}))}/></label></div>
        {transit.source === "sun" ? <Notice>Sun is a same-source self-check. Its outer windows may still contain solar response.</Notice> : <p className="cal-caption">Background samples must have the Sun below 0°, with at least two integrations on each side of transit.</p>}
        <details className="cal-advanced"><summary>Band, background & channel timing</summary><div className="cal-fields">{[["fmin", "Band start · MHz"], ["fmax", "Band end · MHz"], ["off_minutes", "Background beyond ± minutes"], ["minimum_snr", "Minimum channel peak / background std"]].map(([key, text]) => <label key={key}>{text}<input type="number" value={transit[key]} onChange={event => setTransit(current => ({...current, [key]: Number(event.target.value)}))}/></label>)}</div><label className="cal-check"><input type="checkbox" checked={transit.compare_reference} onChange={event => setTransit(current => ({...current, compare_reference: event.target.checked}))}/>Compare current deployed weights on common antennas and channels</label></details>
        <label className="cal-check"><input type="checkbox" checked={Boolean(transit.compare_amplitudes)} disabled={!detail?.actions?.some((a:Json)=>a.action==="inspect" || a.result?.inspection)} onChange={event=>setTransit(current=>({...current,compare_amplitudes:event.target.checked}))}/>Compare available amplitude schemes on the same transit</label>
        <CalibrationCoverage value={transitCoverage} diagnostic/>
        <button className="cal-primary" disabled={disabled || !hasCal || !transitCoverage.data?.can_run} onClick={() => runAction("transit", transit)}>Run stationary transit check →</button>
      </section></details>
      {latestTransit && <details><summary>Original saved files</summary><p className="cal-caption">Original files retain their original background and scale. Plots above are recalculated from the saved arrays.</p><Gallery title="Data files" items={stageItems(["transit"]).filter(item=>item.kind!=="image")}/><Evidence value={latestTransit.result}/></details>}
    </>}
    {step === 3 && tag && <><BeamSky key={tag} tag={tag} date={wallTime(candidate?.source_window?.[0] ?? "", LOCAL).slice(0, 10) || overview?.defaults?.date || ""}/><section className="cal-card"><div className="cal-section-heading"><h3>Generate 512 beams</h3><span>Saved calibration → CB + IB</span></div><p className="cal-caption">Reuse this calibration and antenna selection. Generate the coherent beams and matching incoherent mask together.</p><div className="cal-fields"><label>Minimum elevation · degrees<input type="number" min={10} max={60} value={altitude} onChange={event => setAltitude(Number(event.target.value))}/></label><label>Grid objective<input value="Exact rate coverage · full azimuth" readOnly/></label></div><label className="cal-check"><input type="checkbox" checked={plainGrid} onChange={event => setPlainGrid(event.target.checked)}/>Build a uniform grid in Alt/Az</label><button className="cal-primary" disabled={disabled || !hasCal || hasWeights || !plainGrid || detail?.request?.imported} onClick={() => runAction("grid", {alt_min: altitude, replace_custom_cells: plainGrid})}>Generate 512 beams + matching IB →</button>{detail?.request?.imported && <p className="cal-caption">Recorded calibrations are diagnostic references. Create a new reviewed solve revision to generate uploadable products.</p>}</section><details><summary>Exact-response checks & product files</summary><Gallery title="Product checks" items={stageItems(["grid"])}/></details></>}
    {step === 4 && tag && detail && <CalibrationDeployment key={tag} tag={tag} detail={detail} deployment={deployment??{}} deployDetail={deployDetail} roots={overview?.export_roots??[]} disabled={disabled} perform={perform}/>}
    {tag && <section className="cal-card cal-jobs"><div className="cal-section-heading"><h3>Jobs & files</h3><span>Saved between visits</span></div>{jobs.length ? jobs.map(job => <div className="cal-job" key={job.id}><span className={`cal-job-state ${job.state}`}>{job.state}</span><strong>{job.params.action ?? job.kind}</strong><span>{stamp(job.created)}</span><button onClick={() => setLogId(job.id)}>View log #{job.id}</button>{["queued", "running"].includes(job.state) && <button onClick={() => perform(`${ROOT}/jobs/${job.id}/cancel`, {}, "Cancellation requested; the worker terminates the process group.")}>Cancel</button>}</div>) : <p className="cal-caption">No new job submitted for this reference.</p>}{logId != null && <details open className="cal-log"><summary>Worker log #{logId}<button onClick={() => setLogId(null)}>Close</button></summary><pre>{log}</pre></details>}<Evidence value={{request: detail?.request, summary: detail?.summary, isolated_store: overview?.isolation}}/></section>}
    {tag && candidate && step > 0 && <nav className="cal-step-navigation" aria-label="Calibration step navigation">
      <button type="button" onClick={() => goToStep(step - 1)}>← Back to {STEPS[step - 1]}</button>
      <div><strong>Step {step + 1} · {STEPS[step]}</strong><span>{hasCal ? `${candidate.static_window ? 'With' : 'Without'} static subtraction · ${candidate.antennas.length} antennas` : 'Waiting for the calibration to finish'}</span></div>
      {step < STEPS.length - 1 && <button type="button" className="cal-primary" disabled={!hasCal} onClick={() => goToStep(step + 1)}>Proceed to {STEPS[step + 1]} →</button>}
    </nav>}
  </div>;
}
