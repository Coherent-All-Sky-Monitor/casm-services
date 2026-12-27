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
/** The row whose fold stands for a date: a detection, with a figure if there is one. */
export const leadRow=(rows:Json[]):Json|undefined=>{
  const found=rows.filter(r=>r.status==='detection');
  return found.find(r=>r.headline_artifact)??found.find(r=>r.fold)??found[0];
};
/** The figure of a date. A date without a detection has none: its fold shows only noise. */
export const headlinePlot=(rows:Json[]):Json|undefined=>leadRow(rows)?.headline_artifact??undefined;
/** Dates with a figure of the array as it is now, and all others, which the page shows as lines of a table. */
export function splitDays(data:Json|null,filter:string){
  const figures:[string,Json[]][]=[],lines:[string,Json[]][]=[];
  for(const day of historyDays(data,filter))
    (day[0]>=(data?.array_since??'')&&headlinePlot(day[1])?figures:lines).push(day);
  return {figures,lines};
}
