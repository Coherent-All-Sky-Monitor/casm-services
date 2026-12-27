import {foregroundActivity,quietFetch} from '../lib/foregroundActivity';
import {withDeadline} from '../lib/monitorApi';
import {readCache} from '../lib/readCache';
import {userInput} from '../lib/userInput';
import {TAB_READ_IDLE_MS,TAB_READ_INPUT_MS} from '../lib/tabReads';
import {stripsLoading} from './vis/useStripWaterfalls';

export const AHEAD_DEADLINE_MS=60_000;
/** The open page has all it asked for and someone uses it: time to read what a click would show. */
export const atRest=()=>!document.hidden&&navigator.onLine!==false&&!stripsLoading()&&!foregroundActivity.busy()
  &&Date.now()-foregroundActivity.last()>=TAB_READ_IDLE_MS&&Date.now()-userInput.last()<TAB_READ_INPUT_MS;
/** A reply for the read cache, where the page that needs it finds it. A failure is
 * not remembered; a copy younger than `held` ms is not read again. */
export const replyAhead=<T,>(url:string,held:number)=>readCache.read<T>(url,parent=>withDeadline<T>(async signal=>{
  const response=await quietFetch(url,{signal});
  if(!response.ok)throw new Error(`HTTP ${response.status}`);
  return response.json();
},AHEAD_DEADLINE_MS,'Read ahead timed out.',parent),held,false);
