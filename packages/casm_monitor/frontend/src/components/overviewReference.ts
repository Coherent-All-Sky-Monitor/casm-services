import type {Json} from './Workspace';

/** The Overview's reference baseline over a window. `start`: the window start, or
 * the newest layout change inside it. `native`: the full-resolution cache covers
 * the window, so the plot can show every channel. */
export type ReferenceBaseline={pair:[number,number];label:string;start:string;layoutId?:string;native:boolean};

/** Longest window one strip table describes (hours). */
export const STRIP_WINDOW_H=24;
const startMs=(l:Json)=>l.start!=null?l.start*1000:Date.parse(l.date+'T00:00:00Z');

/** `datedCatalog` reads the catalog of an earlier layout by its id; `catalog`
 * itself already describes the current one. */
export async function referenceBaseline(catalog:Json,t0:string,t1:string,datedCatalog:(id:string)=>Promise<Json>):Promise<ReferenceBaseline>{
  const begin=Date.parse(t0),end=Date.parse(t1),layouts:Json[]=catalog.layouts??[];
  const from=Math.max(begin,...layouts.map(startMs).filter(ms=>ms>begin&&ms<=end));
  const epoch=[...layouts].reverse().find(l=>startMs(l)<=from);
  const current=epoch?.path!=null&&epoch.path===catalog.current_layout?.path;
  const dated=epoch&&!current?await datedCatalog(epoch.id):catalog;
  const inputs:Json[]=dated.inputs??[],inspected=new Set(dated.inspection_inputs??[]),ref=dated.reference_pair;
  const has=(p:number)=>inputs.some(a=>a.packet_idx===p);
  const found=dated.baselines?.find((b:Json)=>inspected.has(b.i)&&inspected.has(b.j))
    ??(Array.isArray(ref)&&ref.length===2&&has(ref[0])&&has(ref[1])
      ?{...dated.baselines?.find((b:Json)=>ref.includes(b.i)&&ref.includes(b.j)),i:ref[0],j:ref[1]}:undefined);
  if(!found)throw new Error(epoch?.provisional?'No reference baseline: antenna positions are not assigned on this map. Autocorrelations are on Visibilities.':'No reference pair available in this layout.');
  const stations=[found.i,found.j].map(p=>inputs.find(a=>a.packet_idx===p)?.station??`input ${p}`);
  const oldest=(catalog.availability??[]).find((a:Json)=>a.stream==='vis_full')?.t0;
  return {pair:[found.i,found.j],start:from>begin?new Date(from).toISOString():t0,layoutId:epoch?.id,
    label:`${stations.join(' × ')}${found.length_m!=null?` · ${found.length_m.toFixed(2)} m ${found.orientation}`:''}`,
    native:oldest!=null&&from>=oldest*1000&&end-from<=STRIP_WINDOW_H*3600_000};
}
