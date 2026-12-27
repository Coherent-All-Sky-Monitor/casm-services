import {useEffect,useRef} from 'react';
import {useLocation} from 'react-router-dom';
import {foregroundActivity,quietFetch} from '../lib/foregroundActivity';
import {withDeadline} from '../lib/monitorApi';
import {readCache} from '../lib/readCache';
import {prefetchAllowed} from '../lib/snapLiveSpectra';
import {plotTabs,TAB_READ_EVERY_MS,TAB_READ_IDLE_MS,TAB_READ_INPUT_MS,TabReads} from '../lib/tabReads';
import {userInput} from '../lib/userInput';
import {prefetchSnapshot,stripsLoading} from './vis/useStripWaterfalls';
import {openingSnapshotUrl} from './vis/visSelection';

// A copy the tab itself read lately is not read again.
const CHECK_MS=1000,DEADLINE_MS=60_000,HELD_MS=TAB_READ_EVERY_MS/2;
/** Into the read cache the tab opens from. */
const reply=<T,>(url:string)=>readCache.read<T>(url,parent=>withDeadline<T>(async signal=>{
  const response=await quietFetch(url,{signal});
  if(!response.ok)throw new Error(`HTTP ${response.status}`);
  return response.json();
},DEADLINE_MS,'Read ahead timed out.',parent),HELD_MS,false);
/** Into the browser's own cache. An image element asks for the format a page's image gets. */
const picture=(url:string)=>new Promise<void>(resolve=>{
  const image=new Image(),timer=window.setTimeout(resolve,DEADLINE_MS);
  image.fetchPriority='low';
  image.onload=image.onerror=()=>{window.clearTimeout(timer);resolve();};
  image.src=url;
});
const atRest=()=>!document.hidden&&navigator.onLine!==false&&!stripsLoading()&&!foregroundActivity.busy()
  &&Date.now()-foregroundActivity.last()>=TAB_READ_IDLE_MS&&Date.now()-userInput.last()<TAB_READ_INPUT_MS;

/** Downloads what the Visibilities, Candidates and Source history tabs show
 * first, so a click on them draws at once. */
export function useTabPrefetch(){
  const {pathname}=useLocation(),path=useRef(pathname);
  path.current=pathname;
  useEffect(()=>{
    const reads=new TabReads([{path:'/vis',read:()=>prefetchSnapshot(openingSnapshotUrl(),HELD_MS,false)},...plotTabs(reply,picture)],atRest);
    const timer=window.setInterval(()=>{
      const connection=(navigator as Navigator&{connection?:{saveData?:boolean;effectiveType?:string}}).connection;
      if(prefetchAllowed(path.current,connection))reads.step(path.current);
    },CHECK_MS);
    return()=>window.clearInterval(timer);
  },[]);
}
