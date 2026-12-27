type Json=Record<string,any>;
export type SourceHistory=Json;

export const HISTORY_SOURCE='B0329';
export const sourceHistoryUrl=(search:string)=>`/api/sources?q=${encodeURIComponent(search)}`;
/** The attempts of each date, in the server's order (newest first). */
export function historyDays(data:Json|null,filter:string){
  const days=new Map<string,Json[]>();
  for(const row of (data?.sources??[]).flatMap((s:Json)=>s.attempts??[]) as Json[]){
    if(filter!=='all'&&row.status!=='detection')continue;
    const date=row.date.slice(0,10);
    days.set(date,[...(days.get(date)??[]),row]);
  }
  return days;
}
/** The plot a date shows. */
export const headlinePlot=(rows:Json[]):Json|undefined=>rows.find(r=>r.headline_artifact)?.headline_artifact;
