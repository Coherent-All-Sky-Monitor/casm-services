import {useEffect,useRef} from 'react';
import {useLocation} from 'react-router-dom';
import {prefetchAllowed} from '../lib/snapLiveSpectra';
import {plotTabs,TAB_READ_EVERY_MS,TabReads} from '../lib/tabReads';
import {AHEAD_DEADLINE_MS,atRest,replyAhead} from './readAhead';
import {prefetchSnapshot} from './vis/useStripWaterfalls';
import {openingSnapshotUrl} from './vis/visSelection';

// A copy the tab itself read lately is not read again.
const CHECK_MS=1000,HELD_MS=TAB_READ_EVERY_MS/2;
const reply=<T,>(url:string)=>replyAhead<T>(url,HELD_MS);
/** Into the browser's own cache. An image element asks for the format a page's image gets. */
const picture=(url:string)=>new Promise<void>(resolve=>{
  const image=new Image(),timer=window.setTimeout(resolve,AHEAD_DEADLINE_MS);
  image.fetchPriority='low';
  image.onload=image.onerror=()=>{window.clearTimeout(timer);resolve();};
  image.src=url;
});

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
