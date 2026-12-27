/** Live SNAP spectra: requested at once, re-read when a read job finishes.
 * The acquisition status no longer gates the first request; it only decides
 * when the shown spectra are older than the newest finished read job.
 */
export const LIVE_SPECTRA_URL='/api/snap-workspace/spectra?codes=true';

// A read job finishes seconds after its last board read; 120 s is ample and
// shorter than the 300 s minimum between manual reads.
export const JOB_MARGIN_S=120;

type Frame={at?:number|null;selected_ids?:unknown}|null|undefined;
export type LiveStep={seen:number|null|undefined;refresh:boolean};

/** One decision per status or spectra update; ``seen`` is the job finish time
 * (server unix s) already reflected in the shown spectra, undefined at mount.
 */
export function liveRefresh(seen:number|null|undefined, finished:number|null|undefined, frame:Frame):LiveStep {
  // Only the live reply (no selected IDs) and a loaded status can decide.
  if(!frame||frame.selected_ids!=null||finished===undefined)return {seen,refresh:false};
  const job=typeof finished==='number'&&Number.isFinite(finished)?finished:null;
  if(seen===undefined){
    // First decision: a cached or in-flight frame may predate the newest job.
    const newest=typeof frame.at==='number'?frame.at:null;
    return {seen:job,refresh:job!==null&&(newest===null||job>newest+JOB_MARGIN_S)};
  }
  // A queued job (no finish time yet) has no new spectra to show.
  return {seen:job,refresh:job!==null&&job!==seen};
}

/** Paths that already hold several long reads, or that load these spectra themselves. */
const BUSY_PATHS=['/vis','/snaps'];
/** Idle prefetch of the live spectra: skipped on busy pages, Save-Data and slow links. */
export function prefetchAllowed(path:string, connection?:{saveData?:boolean;effectiveType?:string}|null) {
  if(BUSY_PATHS.some(p=>path===p||path.startsWith(p+'/')))return false;
  if(connection?.saveData)return false;
  return !['slow-2g','2g','3g'].includes(connection?.effectiveType??'');
}
