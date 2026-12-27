import { Fragment, useState } from "react";
import { FigureZoom } from "../components/FigureZoom";
import { useCachedResource } from "../components/CachedResource";
import { Json, Notice } from "../components/Workspace";
import { SourceTransitHistory } from "../components/SourceTransitHistory";
import { headlinePlot, historyDays, HISTORY_SOURCE, leadRow, sourceHistoryUrl, splitDays } from "../lib/sourceHistory";
import { foldText, foldTime } from "../lib/foldText";
import "../source-history.css";

type Source = {name:string; label?:string; about:string};
const GROUPS:{title:string; how:string; sources:Source[]}[] = [
  {title:'Folded pulsars',
    how:'Each figure is a fold: the beam data added up at the known pulse period. A real pulsar gives narrow peaks that stay at the same phase through the whole observation (left panel) and at all frequencies (right panel).',
    sources:[
      {name:HISTORY_SOURCE, label:'B0329+54', about:'B0329+54 is one of the brightest pulsars in the northern sky. Period 0.715 s, DM 26.8 pc/cm³.'},
      {name:'B1133', label:'B1133+16', about:'B1133+16 is a nearby pulsar with a double-peaked pulse. Period 1.188 s, DM 4.8 pc/cm³.'},
      {name:'Crab', label:'Crab pulsar', about:'The Crab pulsar (B0531+21) has a main pulse and a second pulse 0.4 turns later. Period 33.9 ms, DM 56.7 pc/cm³.'}]},
  {title:'Sources in the visibilities',
    how:'One beam is computed from the recorded antenna correlations and stays fixed where the source crosses the meridian. A source that the array sees makes the power rise and fall around the Transit line. Each day has its own line: when they lie on each other, the array did not change. The power is the median over the channels, so narrow interference does not show, and no background is taken off, so it need not be zero away from the source. The picture under the curve shows one day at every channel; its button or its line in the chart chooses the day.',
    sources:[
      {name:'Sun', about:'The Sun is by far the brightest radio source in the sky.'},
      {name:'Cyg A', about:'Cygnus A is a radio galaxy, one of the two brightest radio sources in the night sky.'},
      {name:'Cas A', about:'Cassiopeia A is a supernova remnant, one of the two brightest radio sources in the night sky. In December 2026 pol 2 shows it cross; pol 1 shows it from 405 to 428 MHz only, so in its picture and not in its curve.'},
      {name:'Tau A', about:'Taurus A is the Crab Nebula, the supernova remnant around the Crab pulsar.'}]},
];

const LABELS:Record<string,string> = {detection:'Detection', contested:'Contested', non_detection:'Non-detection', recorded_attempt:'No clear result'};
const RANK = Object.keys(LABELS);

/** The ledger text of a date, and where all its saved figures are. */
function Notes({rows}: {rows:Json[]}) {
  return <>{rows.map(row => <section key={row.id}>
    {row.contains_retraction && <Notice>Includes a withdrawn claim; see the text below.</Notice>}
    <p>{row.outcome}</p><p className="muted">{row.config}</p>
    <p className="muted">{row.artifacts?.length ? `${row.artifacts.length}${row.artifact_scan_partial ? ' or more' : ''} saved figures` : 'No saved figures'} in {row.directory}</p>
  </section>)}</>;
}

function FoldZoom({source, date, rows, onClose}: {source:string; date:string; rows:Json[]; onClose:()=>void}) {
  const image = headlinePlot(rows)!;
  return <FigureZoom title={`${source} · ${date}`} onClose={onClose}
    actions={<a href={image.url} target="_blank" rel="noreferrer">Open original PNG ↗</a>}>
    <img src={image.url} alt={image.name} draggable={false}/>
  </FigureZoom>;
}

/** One date of the array as it is now, with its fold. */
function FoldCard({source, date, rows}: {source:string; date:string; rows:Json[]}) {
  const [open, setOpen] = useState(false);
  const image = headlinePlot(rows)!, fold = foldText(leadRow(rows)?.fold);
  return <article className="history-entry">
    <header><h3>{date}</h3><span className="history-status detection">{LABELS.detection}</span></header>
    {fold && <p className="history-fold">{fold}</p>}
    <button type="button" className="history-image" aria-label={`Enlarge ${image.name}`} onClick={() => setOpen(true)}>
      <img loading="lazy" className="history-plot" src={image.url} alt={`${source} · ${date} · ${image.name}`}/>
    </button>
    <details className="history-notes"><summary>Working notes</summary><Notes rows={rows}/></details>
    {open && <FoldZoom source={source} date={date} rows={rows} onClose={() => setOpen(false)}/>}
  </article>;
}

/** Dates before the last rebuild of the array, and dates without a detection: a line each. */
function FoldTable({source, days, since}: {source:string; days:[string,Json[]][]; since?:string|null}) {
  const [figure, setFigure] = useState(''), [notes, setNotes] = useState('');
  const shown = days.find(([date]) => date === figure);
  return <section className="history-earlier">
    <h3>{days.every(([date]) => since && date < since) ? `Before the array was rebuilt (${since})` : 'Other observations'}</h3>
    <div className="history-table"><table>
      <thead><tr><th>Date (UTC)</th><th>Result</th><th>S/N</th><th>Length</th><th>Beam</th><th>Antennas</th><th>Figure</th><th>Notes</th></tr></thead>
      <tbody>{days.map(([date, rows]) => {
        const state = RANK.find(status => rows.some(r => r.status === status)) ?? rows[0].status, fold = leadRow(rows)?.fold;
        return <Fragment key={date}><tr>
          <th scope="row">{date}</th><td><span className={`history-status ${state}`}>{LABELS[state] ?? state}</span></td>
          <td>{fold?.snr}</td><td>{foldTime(fold?.minutes)}</td><td>{fold?.beam}</td><td>{fold?.antennas}</td>
          <td>{headlinePlot(rows) && <button type="button" aria-label={`Open the fold of ${date}`} onClick={() => setFigure(date)}>Open</button>}</td>
          <td><button type="button" aria-expanded={notes === date} aria-label={`Notes of ${date}`} onClick={() => setNotes(notes === date ? '' : date)}>{notes === date ? 'Hide' : 'Show'}</button></td>
        </tr>{notes === date && <tr className="history-notes"><td colSpan={8}><Notes rows={rows}/></td></tr>}</Fragment>;
      })}</tbody>
    </table></div>
    {shown && <FoldZoom source={source} date={shown[0]} rows={shown[1]} onClose={() => setFigure('')}/>}
  </section>;
}

function HistoryResults({search, filter, setFilter, active}: {search:string; filter:string; setFilter:(v:string)=>void;active:boolean}) {
  // Refresh only the small date catalogue. Finished figures are immutable for
  // their calibration/layout revision and do not get re-rendered by this poll.
  const {data, error} = useCachedResource<Json>(sourceHistoryUrl(search),active?300000:0,{maxAge:30000});
  if (data?.kind === 'visibility_beam') return <>{error&&<Notice>Showing saved transits; the date list could not refresh. {error}</Notice>}<SourceTransitHistory data={data}/></>;
  const source:Json|undefined = data?.sources?.[0];
  const recorded = historyDays(data,'all').size, shown = historyDays(data,filter).size, {figures, lines} = splitDays(data,filter), unread:string[] = source?.unreadable_rows ?? [];
  return <>
    {error && <Notice>{error}</Notice>}
    {!data && !error && <Notice>Loading history…</Notice>}
    {!!unread.length && <Notice>Ledger entries that could not be read: {unread.join(', ')}.</Notice>}
    {!!recorded && <div className="history-result-heading"><p className="muted history-caption">{shown} {filter === 'all' ? 'observation' : 'detection'} {shown === 1 ? 'date' : 'dates'} (UTC), newest first</p>
      <label>Show<select aria-label="Show" value={filter} onChange={e => setFilter(e.target.value)}>
        <option value="detections">Detections</option><option value="all">All observations</option>
      </select></label></div>}
    <div className="history-grid">{figures.map(([date, rows]) => <FoldCard key={date} source={source!.name} date={date} rows={rows}/>)}</div>
    {!!lines.length && <FoldTable source={source!.name} days={lines} since={data!.array_since}/>}
    {data && !shown && <Notice>{recorded ? 'No recorded detections.' : 'No saved history for this source.'}</Notice>}
  </>;
}

export default function SourceHistoryPage() {
  const [selected,setSelected] = useState(HISTORY_SOURCE), [filter,setFilter] = useState('detections');
  const [visited,setVisited] = useState([HISTORY_SOURCE]);
  const choose = (name:string) => {
    setSelected(name);setVisited(old=>[...old.filter(other=>other!==name),name].slice(-8));
  };
  const group = GROUPS.find(g=>g.sources.some(s=>s.name===selected))!;
  return <div className="workspace-page source-history-page">
    <div className="page-heading"><h2>Source history</h2></div>
    <div className="source-groups" role="group" aria-label="Choose source">
      {GROUPS.map(({title,sources})=><section key={title}><h3>{title}</h3><div className="source-selector">
        {sources.map(({name,label})=><button key={name} type="button" aria-pressed={name===selected}
          onClick={()=>choose(name)}>{label??name}</button>)}
      </div></section>)}
    </div>
    <p className="source-about">{group.sources.find(s=>s.name===selected)!.about} {group.how}</p>
    {visited.map(name=><section key={name} hidden={name!==selected}>
      <HistoryResults search={name} active={name===selected} filter={filter} setFilter={setFilter}/>
    </section>)}
  </div>;
}
