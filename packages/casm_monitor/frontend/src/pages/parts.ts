import type {ComponentType} from 'react';

type PageModule={default:ComponentType};
/** Every page is its own download, so a first visit fetches only the page it opens.
 * routes.json maps addresses to these names. */
const LOADERS={
  OperationsPage:()=>import('./OperationsPage'),
  ReadinessPage:()=>import('./ReadinessPage'),
  SnapWorkspacePage:()=>import('./SnapWorkspacePage'),
  SnapSpectraPage:()=>import('./SnapSpectraPage'),
  ArrayVisibilityPage:()=>import('./ArrayVisibilityPage'),
  T1Page:()=>import('./T1Page'),
  InjectionsPage:()=>import('./InjectionsPage'),
  BeamsPage:()=>import('./BeamsPage'),
  ReviewPage:()=>import('./ReviewPage'),
  SourceHistoryPage:()=>import('./SourceHistoryPage'),
  CalibrationWorkspacePage:()=>import('./CalibrationWorkspacePage'),
  CalibrationComparisonPage:()=>import('./CalibrationComparisonPage'),
  TransitPage:()=>import('./TransitPage'),
  CandsPage:()=>import('./CandsPage'),
  CandEventPage:()=>import('./CandEventPage'),
  EventsPage:()=>import('./EventsPage'),
} satisfies Record<string,()=>Promise<PageModule>>;
export type PageName=keyof typeof LOADERS;
export const PAGE_NAMES=Object.keys(LOADERS) as PageName[];

const loaded=new Map<PageName,ComponentType>();
export const loadedPage=(name:PageName)=>loaded.get(name);
export async function loadPage(name:PageName){
  const page=(await LOADERS[name]()).default;
  loaded.set(name,page);
  return page;
}

/** Download the pages not opened yet, one after another. Switching tabs is then
 * immediate, and works after the server moved on to a release without these files. */
export async function loadOtherPages(load:(name:PageName)=>Promise<unknown>=loadPage){
  for(const name of PAGE_NAMES)if(!loaded.has(name))await load(name).catch(()=>undefined);
}

const RELOADED='casm.page-reloaded',RELOAD_GAP_MS=60000;
/** A page file is missing after a release or while the tunnel is down. Wait until
 * the server answers, then reload to get the current files; at most once a minute. */
export async function reloadWhenServed({answers=()=>fetch('/',{cache:'no-store'}).then(r=>r.ok),wait=(ms:number)=>new Promise<void>(r=>setTimeout(r,ms)),
  now=Date.now,storage=sessionStorage as Pick<Storage,'getItem'|'setItem'>,reload=()=>location.reload()}={}){
  if(now()-Number(storage.getItem(RELOADED)??0)<RELOAD_GAP_MS)return false;
  while(!await answers().catch(()=>false))await wait(3000);
  storage.setItem(RELOADED,String(now()));
  reload();
  return true;
}
