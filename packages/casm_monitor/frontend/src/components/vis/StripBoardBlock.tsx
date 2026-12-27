import {useCallback,useEffect,useRef,type CSSProperties,type ReactNode} from 'react';
import type {Antenna} from './ArrayPlots';
import {blockLoad,type BoardBlock} from './provisionalInputs';
import {panelsOnScreen} from './stripWaterfallModel';
import {BOARD_CACHE_BYTES,BOARD_NEAR_SCREENS} from './stripSettings';
import {useBlockSight} from './useBlockSight';
import {useStripWaterfalls,type StripCandidate,type StripView} from './useStripWaterfalls';

/** What a block tells the page: its drawn view, progress and errors. `held`:
 * every strip arrived; `complete`: drawn with its final colours too. */
export type BlockReport<V>={shown:V|null;status:string;error:string;busy:boolean;held:boolean;complete:boolean;on:boolean;parked:boolean;near:boolean;retry:()=>void;extra:number};
const WAITING='Loads when scrolled into view';

/** One board of the all-boards Dynamic spectrum: its own strip table and
 * strips, read once it comes within BOARD_NEAR_SCREENS of the screen or when it
 * is its turn to load in the background, `ahead` (blockLoad). `draw` gets this board's drawn view, else the page candidate. */
export function StripBoardBlock<T extends StripCandidate>({block,inputs,candidate,reading,paused,ahead,draw,onReport}:{block:BoardBlock;inputs:Antenna[];
  candidate:T|null;reading:boolean;paused:boolean;ahead:boolean;draw:(a:Antenna,view:(T&{strips?:StripView})|null)=>ReactNode;
  onReport:(key:string,report:BlockReport<T&{strips:StripView}>|null)=>void}){
  const ref=useRef<HTMLElement>(null);
  const begun=useRef(false);begun.current||=ahead;
  const sight=useBlockSight(ref,BOARD_NEAR_SCREENS),load=blockLoad(sight,ahead,begun.current);
  const onScreen=useCallback(()=>panelsOnScreen(ref.current),[]);
  const strips=useStripWaterfalls(load.on?candidate:null,block.inputs,reading,onScreen,paused,{parked:load.parked,priority:load.priority,cacheBytes:BOARD_CACHE_BYTES});
  const shown=strips.shown,held=!!shown&&shown.strips.rev.complete,complete=held&&[...shown.strips.panels.values()].every(p=>p.final);
  useEffect(()=>{onReport(block.key,{shown,status:strips.status,error:strips.error,busy:strips.busy,held,complete,on:load.on,parked:load.parked,near:sight.near,retry:strips.retry,extra:strips.extra});});
  useEffect(()=>()=>onReport(block.key,null),[block.key]);
  const members=block.inputs.map(p=>inputs.find(a=>a.packet_idx===p)).filter((a):a is Antenna=>!!a);
  const status=strips.error?'Not loaded':!load.on||load.parked&&!shown?WAITING:strips.status||(strips.busy?'Loading waterfalls…':'');
  return <section ref={ref} id={block.id} className="station-group snap-group board-block" aria-label={`${block.label} plots`} aria-busy={strips.busy}
    data-board={block.key} data-complete={complete} style={{'--station-columns':Math.min(3,members.length),'--station-columns-medium':Math.min(2,members.length)} as CSSProperties}>
    <header className="station-group-heading"><h4>{block.label}</h4><span className="snap-order-note">ADC order →</span>{status&&<span className="board-block-status">{status}</span>}</header>
    <div className="station-panels">{members.map(a=>draw(a,shown??candidate))}</div>
  </section>;
}
