import {useCachedResource} from './CachedResource';
import type {Json} from './Workspace';
import {maskSegments,type StaticMask} from '../lib/searchMask';

const fmt=(v:number|null|undefined,digits=0)=>v==null?'N/A':v.toLocaleString('en-US',{maximumFractionDigits:digits});
const range=(lo:number|null,hi:number|null)=>lo==null||hi==null?'N/A':`${fmt(lo)}–${fmt(hi)}`;

export function SearchConfiguration(){
  const result=useCachedResource('/api/t1/configuration',30000,{allowStale:false,staleAfter:120000});
  const data=result.data;
  const fresh=!result.error&&data&&Date.now()-Date.parse(data.checked_utc)<120000;
  const streams:Json[]=data?.streams??[];
  const cfg:Json|null=fresh?data.common:null;
  const count=fresh?data.verified_count:0;
  const matched=fresh&&data.all_match;
  const status=!fresh?'Checking settings':matched?'All 8 streams match':count===8?'Settings differ':`${count}/8 verified`;
  const band=data?.band,mask=cfg?.mask,st=cfg?.sumthreshold;
  const segments=maskSegments(band,mask);
  const masked=segments?.filter(s=>s.masked).sort((a,b)=>a.first-b.first)??[];
  const maskState=segments?(masked.length?'on':'off'):'unknown';
  const streamMask=(mask:StaticMask|undefined)=>{
    const parts=maskSegments(band,mask)?.filter(s=>s.masked).sort((a,b)=>a.first-b.first);
    return !parts?'Unknown':parts.length?parts.map(s=>`${s.first}–${s.last}`).join(', '):'OFF';
  };
  return <section className="search-config" aria-label="Current HELLA search configuration">
    <header className="search-config-heading"><h3>Search configuration</h3><span className={`search-config-badge ${matched?'on':'unknown'}`}>{status}</span></header>
    {!cfg&&<p className="search-config-note" role="status">{result.error?'Configuration read unavailable.':!fresh?'Waiting for the latest configuration…':count===8?'Settings differ between streams. See stream details below.':'Some streams are unverified. See stream details below.'}</p>}
    <div className="search-config-body">
      <table className="search-settings-table" aria-label="Search settings"><tbody>
        <tr><th scope="row">DM range</th><td>{range(cfg?.dm_min,cfg?.dm_max)} <span>pc cm⁻³</span></td></tr>
        <tr><th scope="row">Search S/N</th><td>{cfg?.snr==null?'N/A':`≥ ${fmt(cfg.snr,2)}`}</td></tr>
        <tr><th scope="row">Boxcar widths</th><td>{cfg?.widths?.length?range(cfg.widths[0],cfg.widths[cfg.widths.length-1]):'N/A'} <span>samples · {cfg?.widths?.length??'?'} trials</span></td></tr>
        <tr><th scope="row">Gulp</th><td>{cfg?.gulp_s==null?'N/A':`${fmt(cfg.gulp_s,2)} s`} <span>· {fmt(cfg?.gulp)} samples</span></td></tr>
      </tbody></table>
      <table className="search-settings-table" aria-label="Flagging settings"><tbody>
        <tr><th scope="row">SumThreshold RFI</th><td><span className={`search-config-badge ${st?.enabled===true?'on':st?.enabled===false?'off':'unknown'}`}>{st?.enabled===true?'ON':st?.enabled===false?'OFF':'Unknown'}</span></td></tr>
        <tr><th scope="row">Channel mask</th><td><span className={`search-config-badge ${maskState}`}>{maskState==='unknown'?'Unknown':maskState.toUpperCase()}</span></td></tr>
        <tr><th scope="row">Masked frequencies</th><td>{masked.length?masked.map(s=><div key={s.first}>{s.low.toFixed(2)}–{s.high.toFixed(2)} <span>MHz</span></div>):segments?'None':'N/A'}</td></tr>
        <tr><th scope="row">Masked channels</th><td>{masked.length?<>{masked.map(s=><div key={s.first}>{s.first}–{s.last} <span>· {fmt(s.count)} channels</span></div>)}{masked.length>1&&<span>{fmt(masked.reduce((n,s)=>n+s.count,0))} channels total</span>}</>:segments?'None':'N/A'}</td></tr>
      </tbody></table>
    </div>
    <details className="search-config-details"><summary>Details</summary>
      {cfg&&<dl>
        <div><dt>Sampling</dt><dd>{fmt(band?.tsamp_ms,6)} ms · {fmt(band?.nchan)} channels · {fmt(cfg.nbeam)} beams/stream</dd></div>
        <div><dt>Boxcar trials</dt><dd>{cfg.widths.join(', ')||'Unknown'} samples</dd></div>
      </dl>}
      {!matched&&streams.length>0&&<div className="search-config-table"><table><thead><tr><th>Stream</th><th>State</th><th>DM</th><th>S/N</th><th>SumThreshold</th><th>Mask channels</th></tr></thead><tbody>{streams.map(s=><tr key={s.stream}><th>{s.stream} · {s.node}</th><td>{fresh?s.status:'unknown'}</td><td>{fresh?range(s.settings?.dm_min,s.settings?.dm_max):'N/A'}</td><td>{fresh?fmt(s.settings?.snr,2):'N/A'}</td><td>{!fresh||!s.settings?'Unknown':s.settings.sumthreshold.enabled?'ON':'OFF'}</td><td>{!fresh||!s.settings?'Unknown':streamMask(s.settings.mask)}</td></tr>)}</tbody></table></div>}
      <dl>{data?.nodes?.map((n:Json)=><div key={n.node}><dt>{n.node} last checked</dt><dd>{n.checked_utc?.replace('T',' ').replace(/\.\d+Z$/,' UTC').replace('Z',' UTC')??'Not yet'}{n.error?` · ${n.error}`:''}</dd></div>)}</dl>
    </details>
  </section>;
}
