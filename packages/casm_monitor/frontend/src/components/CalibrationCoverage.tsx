import { useEffect, useLayoutEffect, useState } from 'react';
import { api } from './Workspace';
import { LOCAL } from './timeZones';
import { playbackStamp } from './snapPlaybackModel';

type Issue = {start: number; end: number; reason: string};
type Coverage = {available: boolean; can_run?: boolean; partial_allowed?: boolean; windows: {name: string; start: number; end: number; available: boolean; issues: Issue[]}[]};

function intervals(issues: Issue[]) {
  const result: Issue[] = [];
  for (const issue of issues) {
    const last = result[result.length - 1];
    if (last && last.reason === issue.reason && issue.start <= last.end + .001) last.end = Math.max(last.end, issue.end);
    else result.push({...issue});
  }
  return result;
}

export function useCalibrationCoverage(source: string[] | undefined, night: string[] | null, enabled: boolean) {
  const query = new URLSearchParams({source_start: source?.[0] ?? '', source_end: source?.[1] ?? ''});
  if (night) {query.set('night_start', night[0] ?? ''); query.set('night_end', night[1] ?? '');}
  return useCoverageRequest(enabled ? `/api/calibration/coverage?${query}` : '');
}

export function useDiagnosticCoverage(selection: Record<string, unknown>, tag: string, enabled: boolean) {
  const query = new URLSearchParams({selection: JSON.stringify(selection), tag});
  return useCoverageRequest(enabled ? `/api/calibration/diagnostic-coverage?${query}` : '');
}

function useCoverageRequest(url: string) {
  const [revision, setRevision] = useState(0);
  const [state, setState] = useState<{key: string; data?: Coverage; error?: string}>({key: ''});
  const key = `${url}:${revision}`;
  // Even returning to a previously checked selection needs a fresh result.
  useLayoutEffect(() => {setState({key});}, [key]);
  useEffect(() => {
    if (!url) return;
    let active = true;
    const timer = window.setTimeout(() => {
      api<Coverage>(url).then(data => {if (active) setState({key, data});})
        .catch(error => {if (active) setState({key, error: error.message});});
    }, 350);
    return () => {active = false; window.clearTimeout(timer);};
  }, [url, key]);
  return {data: url && state.key === key ? state.data : undefined,
    error: url && state.key === key ? state.error : undefined,
    enabled: Boolean(url), retry: () => setRevision(value => value + 1)};
}

export default function CalibrationCoverage({value, diagnostic=false}: {value: ReturnType<typeof useCalibrationCoverage>; diagnostic?: boolean}) {
  const {data, error, enabled, retry} = value;
  if (!enabled) return null;
  const failed = Boolean(error || (data && !data.available));
  return <section className={`cal-coverage ${failed ? 'unavailable' : ''}`} aria-label="Visibility data coverage" role={failed ? 'alert' : 'status'}>
    <strong>{error ? 'Cannot check visibility data' : !data ? 'Checking visibility data…' : failed ? 'Missing or unusable visibility data' : 'Visibility data found for the selected windows'}</strong>
    {error && <p>{error}</p>}
    {data?.windows.filter(row => !row.available).map(row => <div key={row.name}>
      <b>{row.name} window</b>
      {intervals(row.issues).map((issue, index) => <div className="cal-coverage-interval" key={index}>
        <span>{playbackStamp(issue.start, LOCAL)} → {playbackStamp(issue.end, LOCAL)}</span>
        <small>{playbackStamp(issue.start, 'UTC')} → {playbackStamp(issue.end, 'UTC')}</small>
        <span>{issue.reason}</span>
      </div>)}
    </div>)}
    {diagnostic && data?.windows.filter(row => row.available).map(row => <p key={row.name}>{row.name}: {playbackStamp(row.start, 'UTC')} → {playbackStamp(row.end, 'UTC')} · data found</p>)}
    {failed ? <p>{data?.partial_allowed && data.can_run ? 'Unavailable days will be skipped and listed with the saved comparison.' : diagnostic ? 'Choose another date or window before running this diagnostic.' : 'Choose another window before calibrating.'} <button type="button" onClick={retry}>Check again</button></p>
      : data && <p>{!diagnostic && 'This checks the solve and requested night windows only. '}Signal quality and hardware compatibility still need review.</p>}
  </section>;
}
