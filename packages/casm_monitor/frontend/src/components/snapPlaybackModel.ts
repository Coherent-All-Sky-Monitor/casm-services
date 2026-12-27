/** Playback advances saved reads, never synthesizes missing hours. */
export type PlaybackTimeZone = 'UTC' | 'America/Los_Angeles';
export function playbackStamp(ts:number, zone:PlaybackTimeZone):string {
  const parts=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23',timeZoneName:'short'}).formatToParts(new Date(ts*1000));
  const part=(type:string)=>parts.find(p=>p.type===type)?.value??'';
  return `${part('year')}-${part('month')}-${part('day')}  ${part('hour')}:${part('minute')}:${part('second')} ${part('timeZoneName')}`;
}
export function playbackNext(index:number,count:number,loop:boolean):number|null {
  return count<2?null:index+1<count?index+1:loop?0:null;
}
export function playbackGap(previous:number,current:number,interval:number):string|null {
  const minutes=Math.round((current-previous)/60);
  return current-previous>interval*1.5?`Gap between reads: ${minutes>=60?`${(minutes/60).toFixed(1)} h`:`${minutes} min`}`:null;
}
export function playbackColumns(count:number,width:number,height:number):number {
  let columns=1,best=Infinity;
  for(let cols=1;cols<=Math.min(count,Math.max(1,Math.floor(width/225)));cols++){
    const rows=Math.ceil(count/cols),w=(width-(cols-1)*8)/cols,h=(height-(rows-1)*8)/rows;
    const score=Math.abs(Math.log(w/Math.max(155,h)/1.7))+(rows*cols-count)/count+Math.max(0,155-h)/60;
    if(score<best){best=score;columns=cols;}
  }
  return columns;
}
