import { useState } from "react";
import { FigureZoom } from "../components/FigureZoom";
import { useCachedResource } from "../components/CachedResource";
import { Json, Notice } from "../components/Workspace";
import { SourceTransitHistory } from "../components/SourceTransitHistory";
import { headlinePlot, historyDays, HISTORY_SOURCE, sourceHistoryUrl } from "../lib/sourceHistory";
import { foldText } from "../lib/foldText";
import "../source-history.css";

type Source = {name:string; label?:string; aliases:string[]; about:string};
const GROUPS:{title:string; how:string; sources:Source[]}[] = [
  {title:'Folded pulsars',
    how:'Each figure is a fold: the beam data added up at the known pulse period. A real pulsar gives narrow peaks that stay at the same phase through the whole observation (left panel) and at all frequencies (right panel).',
    sources:[
      {name:HISTORY_SOURCE, label:'B0329+54', aliases:['b0329','b0329+54','b032954'], about:'B0329+54 is one of the brightest pulsars in the northern sky. Period 0.715 s, DM 26.8 pc/cm³.'},
      {name:'B1133', label:'B1133+16', aliases:['b1133','b1133+16','b113316'], about:'B1133+16 is a nearby pulsar with a double-peaked pulse. Period 1.188 s, DM 4.8 pc/cm³.'},
      {name:'Crab', label:'Crab pulsar', aliases:['crab','crabpulsar','b0531','b0531+21','b053121'], about:'The Crab pulsar (B0531+21) has a main pulse and a second pulse 0.4 turns later. Period 33.9 ms, DM 56.7 pc/cm³.'}]},
  {title:'Sources in the visibilities',
    how:'One beam is computed from the recorded antenna correlations and stays fixed where the source crosses the meridian. A source that the array sees makes the power rise and fall around the Transit line. Thin horizontal lines and sudden jumps are interference. No background is taken off, so the power away from the source need not be zero.',
    sources:[
      {name:'Sun', aliases:['sun'], about:'The Sun is by far the brightest radio source in the sky.'},
      {name:'Cyg A', aliases:['cyga','cygnusa'], about:'Cygnus A is a radio galaxy, one of the two brightest radio sources in the night sky.'},
      {name:'Cas A', aliases:['casa','cassiopeiaa'], about:'Cassiopeia A is a supernova remnant, one of the two brightest radio sources in the night sky.'},
      {name:'Tau A', aliases:['taua','taurusa'], about:'Taurus A is the Crab Nebula, the supernova remnant around the Crab pulsar.'}]},
];
const SOURCES = GROUPS.flatMap(g => g.sources);

const LABELS:Record<string,string> = {detection:'Detection', contested:'Contested', non_detection:'Non-detection', recorded_attempt:'No clear result'};
const RANK = Object.keys(LABELS);

function HistoryDate({source, date, rows}: {source:string; date:string; rows:Json[]}) {
  const [image, setImage] = useState<Json|null>(null);
  const headline = headlinePlot(rows);
  const fold = foldText((rows.find(r => r.headline_artifact) ?? rows.find(r => r.fold))?.fold);
  const plots = [...new Map(rows.flatMap(r => r.artifacts ?? []).map(a => [a.url, a])).values()] as Json[];
  const state = RANK.find(status => rows.some(r => r.status === status)) ?? rows[0].status;
  const plot = (im:Json) => <button type="button" className="history-image" aria-label={`Enlarge ${im.name}`} onClick={() => setImage(im)}>
    <img loading="lazy" className="history-plot" src={im.url} alt={`${source} · ${date} · ${im.name}`}/>
  </button>;
  return <article className="history-entry">
    <header><h3>{date}</h3><span className={`history-status ${state}`}>{LABELS[state] ?? state}</span></header>
    {fold && <p className="history-fold">{fold}</p>}
    {headline ? plot(headline) : <p className="empty-plot">Plot unavailable</p>}
    <details className="history-notes"><summary>Working notes and all plots ({plots.length})</summary>
      {rows.map(row => <section key={row.id}>
        {row.contains_retraction && <Notice>Includes a withdrawn claim; see notes below.</Notice>}
        <p>{row.outcome}</p><p className="muted">{row.config}</p><p className="muted">{row.directory}</p>
      </section>)}
      <p className="muted">Saved plots may include controls and unsuccessful folds.</p>
      {plots.map(im => <figure key={im.url}>{plot(im)}<figcaption><a href={im.url} target="_blank" rel="noreferrer">{im.name}</a></figcaption></figure>)}
    </details>
    {image && <FigureZoom title={`${source} · ${date}`} onClose={() => setImage(null)}
      actions={<a href={image.url} target="_blank" rel="noreferrer">Open original PNG ↗</a>}>
      <img src={image.url} alt={image.name} draggable={false}/>
    </FigureZoom>}
  </article>;
}

function HistoryResults({search, filter, setFilter, active}: {search:string; filter:string; setFilter:(v:string)=>void;active:boolean}) {
  // Refresh only the small date catalogue. Finished figures are immutable for
  // their calibration/layout revision and do not get re-rendered by this poll.
  const {data, error} = useCachedResource<Json>(sourceHistoryUrl(search),active?300000:0,{maxAge:30000});
  if (data?.kind === 'visibility_beam') return <>{error&&<Notice>Showing saved transits; the date list could not refresh. {error}</Notice>}<SourceTransitHistory data={data}/></>;
  const source:Json|undefined = data?.sources?.[0];
  const recorded = historyDays(data,'all').size, days = historyDays(data,filter), unread:string[] = source?.unreadable_rows ?? [];
  return <>
    {error && <Notice>{error}</Notice>}
    {!data && !error && <Notice>Loading history…</Notice>}
    {!!unread.length && <Notice>Ledger entries that could not be read: {unread.join(', ')}.</Notice>}
    {!!recorded && <div className="history-result-heading"><p className="muted history-caption">{days.size} {filter === 'all' ? 'observation' : 'detection'} {days.size === 1 ? 'date' : 'dates'} (UTC), newest first</p>
      <label>Show<select aria-label="Show" value={filter} onChange={e => setFilter(e.target.value)}>
        <option value="detections">Detections</option><option value="all">All observations</option>
      </select></label></div>}
    <div className="history-grid">{[...days].map(([date, rows]) => <HistoryDate key={`${filter}:${date}`} source={source!.name} date={date} rows={rows}/>)}</div>
    {data && !days.size && <Notice>{recorded ? 'No recorded detections.' : 'No saved history for this source.'}</Notice>}
  </>;
}

export default function SourceHistoryPage() {
  const [query,setQuery] = useState(HISTORY_SOURCE), [search,setSearch] = useState(HISTORY_SOURCE), [filter,setFilter] = useState('detections');
  const [visited,setVisited] = useState([HISTORY_SOURCE]);
  const choose = (name:string) => {
    const alias=name.toLowerCase().replace(/[-_\s]/g,'');
    const canonical=SOURCES.find(s=>s.aliases.includes(alias))?.name??name;
    setQuery(canonical);setSearch(canonical);setVisited(old=>[...old.filter(name=>name!==canonical),canonical].slice(-8));
  };
  const selected = search.toLowerCase().replace(/[-_\s]/g,'');
  const group = GROUPS.find(g=>g.sources.some(s=>s.aliases.includes(selected)));
  return <div className="workspace-page source-history-page">
    <div className="page-heading"><h2>Source history</h2></div>
    <div className="source-groups" role="group" aria-label="Choose source">
      {GROUPS.map(({title,sources})=><section key={title}><h3>{title}</h3><div className="source-selector">
        {sources.map(({name,label,aliases})=><button key={name} type="button" aria-pressed={aliases.includes(selected)}
          onClick={()=>choose(name)}>{label??name}</button>)}
      </div></section>)}
    </div>
    <form className="field-row control-surface" onSubmit={e => {e.preventDefault(); choose(query.trim());}}>
      <label>Source<input type="search" value={query} onChange={e => setQuery(e.target.value)} placeholder="Source name or alias"/></label>
      <button className="primary">Search</button>
    </form>
    {group && <p className="source-about">{SOURCES.find(s=>s.aliases.includes(selected))!.about} {group.how}</p>}
    {visited.map(name=><section key={name} hidden={name!==search}>
      <HistoryResults search={name} active={name===search} filter={filter} setFilter={setFilter}/>
    </section>)}
  </div>;
}
