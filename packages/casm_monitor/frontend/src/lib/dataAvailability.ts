export function duration(seconds:number){
  const n=Math.max(0,Math.floor(seconds));
  if(n<60)return `${n} s`;
  if(n<3600)return `${Math.floor(n/60)} min ${n%60} s`;
  const hours=Math.floor(n/3600),minutes=Math.floor(n%3600/60);
  return `${hours} h ${minutes} min`;
}
export function nextRead(status:Record<string,any>|null,now:number){
  if(!status)return 'Next scheduled read: checking…';
  if(status.latest_job?.state==='running')return 'Reading spectra now…';
  if(status.latest_job?.state==='queued')return 'Next read is queued · waiting for the reader';
  const due=Date.parse(status.next_read_utc??'')/1000;
  if(!Number.isFinite(due))return 'Next scheduled read time is unknown';
  return due>now?`Next scheduled attempt in ${duration(due-now)}`:`Scheduled read overdue by ${duration(now-due)}`;
}
export function spectrumAvailability(board:Record<string,any>,now:number,interval:number){
  if(board.historical)return board.ts==null?'No saved spectrum in this read':null;
  if(board.ts==null)return 'No saved spectrum · duration unknown';
  const age=Math.max(0,now-board.ts);
  if(board.error||age>1.5*interval)return `No new spectrum for ${duration(age)} · showing the last saved read`;
  if(board.latest_attempt>board.ts+1&&!board.acquisition_status?.state?.includes('ok'))return `Latest attempt failed · last spectrum ${duration(age)} ago`;
  return null;
}
