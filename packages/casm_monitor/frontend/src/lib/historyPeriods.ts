/** Offer periods covered by saved data, without assuming configured retention
 * means those data actually exist. Interior gaps remain visible in the player.
 */
export type HistoryPeriod={days:number;label:string};
export type HistoryCoverage={start:number;end:number;retained_start?:number;integration_s?:number};
const PERIODS=[1,2,3,4,7];
const DAY=86400;

export function visibilityPeriods(coverage:HistoryCoverage|null,end:number):HistoryPeriod[]{
  if(!coverage)return [];
  const first=Math.max(coverage.start,coverage.retained_start??coverage.start),last=Math.min(end,coverage.end);
  if(!Number.isFinite(first+last)||last<first)return [];
  const seconds=last-first+Math.max(0,coverage.integration_s??0);
  const result=PERIODS.filter(days=>days*DAY<=seconds).map(days=>({days,label:days===7?'Last week':`${days*24} hours`}));
  // Request the enclosing supported interval, but label its partial coverage.
  const partial=PERIODS.find(days=>days*DAY>seconds);
  const full=(result[result.length-1]?.days??0)*DAY;
  if(partial&&(!result.length||last-first-full>Math.max(0,coverage.integration_s??0)))result.push({days:partial,label:'Available data'});
  return result;
}

type SavedDay={day:string;first:number;last:number};
export function snapPeriods(saved:SavedDay[],day:string,now:number):HistoryPeriod[]{
  const end=Math.min(Date.parse(day+'T00:00:00Z')/1000+DAY-.000001,now);
  const rows=saved.filter(r=>r.first<=end);
  if(!rows.length||!Number.isFinite(end))return [];
  const first=Math.min(...rows.map(r=>r.first)),last=Math.max(...rows.map(r=>Math.min(r.last,end)));
  const result:HistoryPeriod[]=saved.some(r=>r.day===day&&r.first<=end)?[{days:1,label:'Day'}]:[];
  for(const days of PERIODS.slice(1))if(first<=end-days*DAY&&last>=end-days*DAY){
    result.push({days,label:days===7?'Last week':`Last ${days*24} hours`});
  }
  return result;
}

export function selectedPeriod(periods:HistoryPeriod[],saved:number):number {
  return periods.some(p=>p.days===saved)?saved:periods[0]?.days??1;
}
