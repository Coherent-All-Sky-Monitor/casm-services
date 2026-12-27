import {useEffect,useMemo,useState} from 'react';
import {Antenna,axisLabel,BaselineLabel,DynamicSpectrum,Spectrum,wiringLabel,type Snapshot} from './ArrayPlots';
import {spectrumSource,valueOf,pairId,type PairQuantity,type PairTable} from '../../lib/pairMap';
import {meanStep,type PairFamily} from '../../lib/pairMapStore';
import {newStore,type PairCell,type PairKind} from './PairMap';
import {useStripWaterfalls,type StripCandidate} from './useStripWaterfalls';
import {clock} from './clockFormat';
import {antennaTag} from './provisionalInputs';
import {crossAxisLabel,processingOf} from './processingTitles';
import {nightLine} from './nightTemplate';
import type {SkyEvents,SkySource} from './skyEvents';

/** The full plot of one cell of the All pairs map: every channel, and for the
 * waterfall every integration. It stays at the window it was opened with. */
export function PairPlot({cell,kind,data,candidate:page,hours,log,zone,sky,skySources}:{cell:PairCell;kind:PairKind;data:Snapshot;candidate:StripCandidate;hours:number;log:boolean;zone:string;sky?:SkyEvents|null;skySources?:readonly SkySource[]}){
  const {a,b}=cell,auto=a.packet_idx===b.packet_idx,[opened]=useState(()=>({data,page})),quantity=opened.page.quantity as PairQuantity;
  const candidate=useMemo(()=>({...opened.page,view:'dynamic',data:{...opened.data,mode:'cross',reference_input:b.packet_idx}}),[opened,b.packet_idx]);
  const {shown,status,error,retry}=useStripWaterfalls(kind==='2d'?candidate:null,[a.packet_idx],false,undefined,false,{aside:true,priority:0});
  const night=candidate.night&&!auto,template=shown?.strips.rev.m.night,processing=processingOf(candidate.data.reference,!!candidate.night,candidate.nightEstimator);
  return <>
    <p className="pair-wiring">{a.station}{antennaTag(a)&&` · ${antennaTag(a)}`}{auto?` · ${wiringLabel(a)}`:<> <BaselineLabel antenna={a} reference={b}/> · {wiringLabel(a)}<br/>{b.station}{antennaTag(b)&&` · ${antennaTag(b)}`} · {wiringLabel(b)}</>}</p>
    {night&&template&&<p className="array-night-line">{nightLine(template)}</p>}
    {error&&kind==='2d'?<p role="alert">{error} <button onClick={retry}>Try again</button></p>:null}
    {kind==='2d'?<><DynamicSpectrum strip={shown?.strips.panels.get(a.packet_idx)} data={shown?.data??candidate.data} zone={zone} quantity={quantity}
        valueLabel={auto?undefined:crossAxisLabel(axisLabel(quantity),quantity,processing)} fine sky={sky} skySources={skySources} skyExpanded/>
        <p className="pair-plot-status" role="status">{status||`Every channel and every integration of the last ${hours} h.`}</p></>
      :<PairSpectrum a={a} b={b} statistic={cell.statistic} table={cell.table} hours={hours} log={log} zone={zone}
        family={{quantity,reference:opened.data.reference,first:0,stop:cell.table.channels,mean:cell.statistic==='mean',...(candidate.night&&nightOf(cell)?{night:nightOf(cell)!,nightEstimator:candidate.nightEstimator}:{})}} band={candidate.band}/>}
  </>;
}
const nightOf=({table}:PairCell)=>{const n=(table as {night?:{start:number;end:number}}).night;return n?`${n.start},${n.end}`:undefined;};

/** One spectrum at every native channel of the band, in steps of 0.05 dB. */
function PairSpectrum({a,b,statistic,table,family,hours,band,log,zone}:{a:Antenna;b:Antenna;statistic:'latest'|'mean';table:PairTable;family:PairFamily;hours:number;band:number[];log:boolean;zone:string}){
  const [store]=useState(()=>newStore({...family,fine:true})),[,setTick]=useState(0),id=pairId(a.packet_idx,b.packet_idx);
  useEffect(()=>{
    const off=store.subscribe(()=>setTick(k=>k+1)),from=table.end-hours*3600;
    const recorded=table.segments.reduce((k,s)=>k+s.n.filter(n=>s.start+n*table.integration_s>=from-1).length,0);
    store.ask({table,from,to:table.end,ids:[id],a:0,b:meanStep(recorded||1),newest:statistic==='latest'});
    return()=>{off();store.stop();};
  },[store]);
  const sheets=store.sheetsOf(id),source=spectrumSource(sheets,statistic==='mean',table.end),conjugate=a.packet_idx>b.packet_idx;
  const drawn=useMemo(()=>{
    if(!source)return null;
    const freq:number[]=[],values:(number|null)[]=[];
    // Low to high frequency, within the band of the page.
    for(let k=source.channels.length-1;k>=0;k--){
      const f=table.freq_top_mhz-source.channels[k]*table.channel_width_mhz;if(f<band[0]-1e-6||f>band[1]+1e-6)continue;
      const s=sheets[source.sheet[k]];freq.push(f);values.push(valueOf(family.quantity,s.data[s.slots.get(id)!*s.stride+source.offset[k]],conjugate));
    }
    return {freq,values};
  },[sheets.length,source?.time]);
  if(store.error)return <p role="alert">{store.error} <button onClick={()=>store.retryNow()}>Try again</button></p>;
  if(!drawn||!source)return <p role="status">Loading the spectrum…</p>;
  return <><div className="expanded"><Spectrum values={drawn.values} freq={drawn.freq} quantity={family.quantity} log={log&&family.quantity==='amp'}/></div>
    <p className="pair-plot-status" role="status">{statistic==='mean'?`Mean of ${source.integrations} integrations, evenly spaced over ${hours} h`:`One integration, ${clock(source.time,zone,true)} ${zone==='UTC'?'UTC':'OVRO local'}`} · {drawn.freq.length} channels of {(table.channel_width_mhz*1000).toFixed(2)} kHz</p></>;
}
