import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Evidence, Notice, TimeZone, LOCAL } from "../components/Workspace";
import {useCachedResource, useTabState} from '../components/CachedResource';
import { Antenna, axisLabel, BaselineLabel, DynamicSpectrum, LayoutMap, QUANTITIES, Quantity, Snapshot, Spectrum, wiringLabel } from "../components/vis/ArrayPlots";
import "../array-vis.css";
import "../array-vis-compact.css";
import { FigureZoom } from "../components/FigureZoom";
import { PairMatrix, PairTile } from "../components/vis/PairMatrix";
import {PairMap,PairMapAhead,type MapTable,type PairCell,type PairKind} from '../components/vis/PairMap';
import {PairPlot} from '../components/vis/PairPlot';
import type {PairQuantity} from '../lib/pairMap';
import { SnapPanels, StationPanels } from "../components/vis/StationPanels";
import { HistoryAhead, VisibilityPlayback, type MovieOptions } from "../components/vis/VisibilityPlayback";
import {PowerScale,powerLabel} from '../components/powerScale';
import {PowerScaleControl} from '../components/PowerScaleControl';
import {useDelayedBusy,usePreparedView} from '../components/RefreshState';
import {InlinePlot} from '../components/PlotRange';
import {NEXT_QUANTITY,useStripWaterfalls,type StripView} from '../components/vis/useStripWaterfalls';
import {noSamples,panelsOnScreen,repin} from '../components/vis/stripWaterfallModel';
import {arraySnapshotUrl,otherSpectrumUrls,readErrorShown,snapshotFreshness,spectrumQuantity,stripInputsOf,stripWaterfalls,viewSnapshot,VIS_DEFAULTS as D,visStateKey,type VisSelection} from '../components/vis/visSelection';
import {readCache} from '../lib/readCache';
import {panelSpectrum} from '../lib/spectrumCodes';
import {spectrumPrefetchUrl,useSpectrumPrefetch} from '../components/vis/useSpectrumPrefetch';
import {LIGHT_SNAPSHOT,PAUSE_HIDDEN_STRIPS,SPECTRUM_PREFETCH,SPECTRUM_PREFETCH_MS,SPECTRUM_PREFETCH_START,STRIP_AHEAD} from '../components/vis/stripSettings';
import {expiredWindow,nightBlocked,nightLine,nightOn,nightParam,restoreNight,windowText,type NightChoice,type NightEstimator,type NightTemplate,type NightWindow} from '../components/vis/nightTemplate';
import {NightLine} from '../components/vis/NightControls';
import {DelayControl,ProcessingBar} from '../components/vis/ProcessingBar';
import {DELAY_AMP_LINE,baselineFlag,baselineOf,delayBlocked,delayChosen,delayLine,delayNote,delayOf,pairNote as fitNote,sameDelay,validDelay,type DelayChoice,type DelayFit,type DelayModel} from '../components/vis/delayModel';
import {crossAxisLabel,crossLabel,nightNote,optionsSummary,processingOf,resultsHeading,titleProcessing,zoomTitle,type Processing,referenceAutoFooter,referenceAutoLabel,altitudeLine} from '../components/vis/processingTitles';
import {skyShown,useSkyEvents} from '../components/vis/skyEvents';
import {barReasons} from '../components/vis/processingBar';
import {isPlaced,location,noPositions,stationRows} from '../components/vis/stations';
import {antennaTag,boardBlocks,boards,nextBlock,PAGE_LIMIT,sketchBlocks,pageLine,pageOf,polFilter,polsOf,rebuiltLines,type PolChoice} from '../components/vis/provisionalInputs';
import {ArrayMap,type MapInput} from '../components/vis/ArrayMap';
import {antennaMap,clickAntenna,pairOf,pickedAntennas,type MapView} from '../components/vis/antennaMap';
import {StripBoardBlock,type BlockReport} from '../components/vis/StripBoardBlock';
import {StripsAhead,type AheadView} from '../components/vis/StripsAhead';

/** `night`: cross waterfalls with the night template subtracted, with its statistic and requested window;
 * `delayModel`: with that delay model removed after fringe-stopping. */
type ArrayView={data:Snapshot;quantity:Quantity;view:string;powerScale:PowerScale;statistic:'latest'|'mean';log:boolean;zone:string;hours:string;band:number[];
  night:boolean;nightEstimator?:NightEstimator;nightWindow?:NightWindow;delayModel?:DelayModel;strips?:StripView};
// Strip waterfalls arrive through useStripWaterfalls; the snapshot then carries no images.
const arrayImages=({data,view,quantity,powerScale}:ArrayView)=>view==='dynamic'&&!stripWaterfalls?data.panels.flatMap(p=>{
  const tile=data.mode==='auto'&&quantity==='amp'?p.power_images?.[powerScale]:p.images[quantity];
  return tile?[tile.src,tile.scale]:[];
}):[];

const useSelection=<T,>(key:keyof VisSelection, initial:T)=>useTabState(visStateKey(key),initial);
export default function ArrayVisibilityPage() {
  const [mode,setMode]=useSelection('mode',D.mode),[quantity,setQuantity]=useSelection<Quantity>('quantity',D.quantity),[view,setView]=useSelection('view',D.view);
  const [reference,setReference]=useSelection('reference',D.reference),[referenceInput,setReferenceInput]=useSelection('referenceInput',D.referenceInput),[hours,setHours]=useSelection('hours',D.hours);
  const [arrangement,setArrangement]=useSelection('arrangement',D.arrangement);
  const [powerScale,setPowerScale]=useSelection<PowerScale>('powerScale',D.powerScale);
  const [playback,setPlayback]=useState(false),[askHistory,setAskHistory]=useState(false),[askPairs,setAskPairs]=useState(false),[settled,setSettled]=useState(false);
  const [zone,setZone]=useSelection('zone',D.zone),[statistic,setStatistic]=useSelection<"latest"|"mean">('statistic',D.statistic),[log,setLog]=useSelection('log',D.log);
  const [fmin,setFmin]=useSelection('fmin',D.fmin),[fmax,setFmax]=useSelection('fmax',D.fmax),[band,setBand]=useSelection('band',D.band);
  const [validationError,setError]=useState("");
  const [selected,setSelected]=useSelection<number[]|null>('selected',D.selected),[focus,setFocus]=useState<number|null>(null);
  const [pol,setPol]=useTabState<PolChoice>('vis.pol','both');
  const [storedNight,setNightChoice]=useSelection<NightChoice>('night',D.night);
  const [elevation,setElevation]=useSelection('elevation',D.elevation);
  const [elevationSources,setElevationSources]=useSelection('elevationSources',D.elevationSources);
  const [storedDelay,setDelayChoice]=useSelection<DelayChoice>('delayModel',D.delayModel);
  const delayChoice:DelayChoice=validDelay(storedDelay)?storedDelay:'off';
  // Tab state from an older page can hold an unknown statistic or an invalid window.
  const nightChoice=useMemo(()=>restoreNight(storedNight),[JSON.stringify(storedNight)]);
  // A set window that left retention (server 404) falls back to the automatic one, said once.
  const [nightNotice,setNightNotice]=useState('');
  const chooseNight=(c:NightChoice)=>{setNightNotice('');setNightChoice(c);};
  // The subtraction applies to cross Dynamic spectrum and All pairs only; elsewhere the control says why.
  const nightReason=nightBlocked(mode,view,stripWaterfalls),subtract=nightOn(nightChoice.night,mode,view,stripWaterfalls);
  const nightEstimator=subtract?nightChoice.estimator:undefined,nightWindow=subtract?nightChoice.window:undefined;
  // The delay model follows fringe-stopping, in the same views; |V| is unchanged by it and asks for none.
  const delayReason=delayBlocked(mode,view,stripWaterfalls,reference),delayModel=delayOf(delayChoice,mode,view,stripWaterfalls,reference,quantity);
  const [matrixNight,setMatrixNight]=useState<NightTemplate|null>(null),[matrixDelay,setMatrixDelay]=useState<DelayFit|null>(null);
  // The drawn All pairs matrix's processing (a held matrix shows the previous one) and error.
  const [matrixProc,setMatrixProc]=useState<Processing|null>(null),[matrixError,setMatrixError]=useState('');
  const [pairFocus,setPairFocus]=useState<{a:Antenna;b:Antenna;p:PairTile;data:Snapshot;quantity:Quantity;processing:Processing;template:NightTemplate|null;fit:DelayFit|null}|null>(null);
  // The whole-array map's table, and the cell opened from it.
  const [mapTable,setMapTable]=useState<MapTable|null>(null),[mapReady,setMapReady]=useState(false),[cell,setCell]=useState<{cell:PairCell;kind:PairKind}|null>(null);
  const snapshotUrl=arraySnapshotUrl({mode,quantity,view,reference,referenceInput,hours,band,powerScale,statistic});
  // A read the page no longer needs (quick view switches) is cancelled.
  const {data:own,error:readError,busy:reading,refresh}=useCachedResource<Snapshot>(snapshotUrl,playback?0:60000,{maxAge:60000,abortable:true});
  const spectrumUrl=arraySnapshotUrl({mode,quantity,view:'spectrum',reference,referenceInput,hours,band,powerScale,statistic});
  const loaded=viewSnapshot(own,!own&&spectrumUrl!==snapshotUrl?readCache.peek<Snapshot>(spectrumUrl):undefined,Date.now(),60000);
  // A snapshot of another reference (still loading the new one) asks for no delay model.
  const candidate=useMemo(()=>loaded?{data:loaded,quantity,view,powerScale,statistic,log,zone,hours,band,night:subtract,
    ...(subtract?{nightEstimator,nightWindow}:{}),...(delayModel&&loaded.reference===reference?{delayModel}:{})}:null,
    [loaded,quantity,view,powerScale,statistic,log,zone,hours,band,subtract,nightEstimator,nightWindow?.join(','),delayModel,reference]);
  const {shown:prepared,preparing,error:imageError}=usePreparedView(candidate,arrayImages);
  const preparedData=prepared?.data;
  // Above the strip limit, All pairs with a delay model shows one board.
  const [board,setBoard]=useState<string|null>(null);
  // Dynamic spectrum above the limit draws every board as its own block, each
  // reading its strips once it comes near the screen (StripBoardBlock).
  const preparedInputs=preparedData?.inputs??[];
  const blocks=useMemo(()=>{
    const ids=polFilter(stripInputsOf(selected,preparedData),preparedInputs,polsOf(preparedInputs).length?pol:'both');
    return stripWaterfalls&&prepared?.view==='dynamic'&&ids.length>PAGE_LIMIT?boardBlocks(ids,preparedInputs):null;
  },[selected,preparedData,prepared?.view,pol]);
  const stripInputs=useMemo(()=>blocks?[]:pageOf(stripInputsOf(selected,preparedData),preparedInputs,board).shown,[blocks,selected,preparedData,board]);
  // A click on Cross-correlations opens their Dynamic spectrum: its light snapshot, read ahead.
  const crossUrl=arraySnapshotUrl({mode:'cross',quantity,view:'dynamic',reference,referenceInput,hours,band,powerScale,statistic});
  const crossAhead=STRIP_AHEAD&&stripWaterfalls&&LIGHT_SNAPSHOT&&!playback&&mode==='auto'&&prepared?.data.mode==='auto';
  useSpectrumPrefetch(crossAhead?[crossUrl]:[],SPECTRUM_PREFETCH_MS,false);
  const [firstAhead,setFirstAhead]=useState('');
  // The waterfalls a click away: while the page shows autocorrelations every board
  // of the crosses as sketches, on its spectra its own Dynamic spectrum too. The
  // first board comes first; the others wait for its picture (firstAhead).
  const aheadViews=useMemo(()=>{
    if(!STRIP_AHEAD||!stripWaterfalls||playback||!prepared||prepared.data.mode!==mode)return [];
    const ids=polFilter(stripInputsOf(selected,preparedData),preparedInputs,polsOf(preparedInputs).length?pol:'both');
    const sets=ids.length>PAGE_LIMIT?boardBlocks(ids,preparedInputs).map(b=>b.inputs):ids.length?[ids]:[];
    const viewsOf=(data:AheadView['candidate']['data'],boards:number[][])=>{
      const night=nightOn(nightChoice.night,data.mode,'dynamic',stripWaterfalls),model=delayOf(delayChoice,data.mode,'dynamic',stripWaterfalls,reference,quantity);
      const candidate={...prepared,view:'dynamic',night,...(night?{nightEstimator:nightChoice.estimator,nightWindow:nightChoice.window}:{}),...(model?{delayModel:model}:{}),data};
      return boards.map((inputs,k):AheadView=>({id:`${data.mode}/${inputs.join()}`,candidate,inputs,sketchOnly:k>0}));
    };
    const views=[...crossAhead?viewsOf({mode:'cross',reference,reference_input:referenceInput,t1:prepared.data.t1},sets):[],
      ...prepared.view==='spectrum'?viewsOf(prepared.data,mode==='cross'?sets:sets.slice(0,1)):[]];
    return views[0]?.id===firstAhead?views:views.slice(0,1);
  },[prepared,crossAhead,firstAhead,selected,pol,playback,mode,nightChoice,delayChoice,reference,referenceInput,quantity]);
  // Panels in or near the viewport load first.
  const results=useRef<HTMLElement>(null);
  const onScreen=useCallback(()=>panelsOnScreen(results.current),[]);
  // While another view's snapshot loads or History is open, the drawn waterfalls stay but their strip reads stop.
  const hiddenStrips=playback||PAUSE_HIDDEN_STRIPS&&view!=='dynamic';
  const pageStrips=useStripWaterfalls(stripWaterfalls&&!blocks?prepared:null,stripInputs,reading,onScreen,hiddenStrips);
  // Board blocks report their views; the page re-renders when one changes.
  const reports=useRef(new Map<string,BlockReport<NonNullable<typeof pageStrips.shown>>>()),[,setReported]=useState(0);
  const onReport=useCallback((key:string,r:BlockReport<NonNullable<typeof pageStrips.shown>>|null)=>{
    const old=reports.current.get(key);
    if(r)reports.current.set(key,r);else reports.current.delete(key);
    if(!old!==!r||old&&r&&(old.shown!==r.shown||old.status!==r.status||old.error!==r.error||old.busy!==r.busy||old.pictured!==r.pictured||old.held!==r.held||old.complete!==r.complete||old.parked!==r.parked||old.near!==r.near))setReported(n=>n+1);
  },[]);
  const blockReports=blocks?blocks.map(b=>reports.current.get(b.key)):[];
  const loadingBlock=blocks?.findIndex((_,j)=>blockReports[j]?.status)??-1;
  const nextBoard=STRIP_AHEAD&&!hiddenStrips&&!reading?nextBlock(blockReports):-1,sketchBoards=STRIP_AHEAD&&!hiddenStrips&&sketchBlocks(blockReports);
  const strips=!blocks?pageStrips:{shown:blockReports.find(r=>r?.shown)?.shown??null,error:blockReports.find(r=>r?.error)?.error??'',busy:blockReports.some(r=>r?.busy&&r.near),
    status:loadingBlock<0?'':`${blockReports[loadingBlock]!.status} (${blocks[loadingBlock].label}) · ${blockReports.filter(r=>r?.complete).length} of ${blocks.length} boards drawn`,
    retry:()=>{pageStrips.retry();blockReports.forEach(r=>r?.retry());},extra:pageStrips.extra};
  const shown:ArrayView|null=strips.shown??prepared;
  const data=shown?.data??null;
  // All pairs draws the whole array in one map that reads its own data, for the
  // controls as they are; with a delay model, whose fit needs a board's own table, one board.
  const wholeArray=stripWaterfalls&&view==='matrix'&&!delayModel;
  const display:Omit<ArrayView,'data'>=(wholeArray?null:shown)??{quantity,view,powerScale,statistic,log,zone,hours,band,night:subtract,nightEstimator,nightWindow,
    ...(delayModel?{delayModel}:{})};
  // What the drawn view did; titles name it, and read as before without it.
  const processing=titleProcessing(display.view,processingOf(wholeArray?reference:data?.reference??reference,display.night,display.nightEstimator,display.delayModel),wholeArray?null:matrixProc);
  // The window the drawn view subtracted and the delay model fit: its strip table's, or the All pairs matrix's.
  const template=!processing.night?null:wholeArray?mapTable?.night??null:display.view==='matrix'?matrixNight:shown?.strips?.rev.m.night??null;
  const fit=!processing.delay?null:display.view==='matrix'?matrixDelay:shown?.strips?.rev.m.delay??null;
  // An expanded inspection must not follow the background's rolling refresh;
  // it follows the live view only until its focused strip panel is complete and final.
  const pin=useRef<{key:string;view:ArrayView|null}|null>(null);
  // On the all-boards page the zoom follows the focused panel's board.
  const focusBlock=blocks&&focus!==null?blocks.findIndex(b=>b.inputs.includes(focus)):-1;
  const live:ArrayView|null=focusBlock<0?shown:blockReports[focusBlock]?.shown??prepared;
  pin.current=repin(pin.current,`${focus}|${live?.powerScale}`,live,v=>{
    const s=v?.strips,p=focus===null?undefined:s?.panels.get(focus);
    return !!v&&(!s||!p||s.rev.complete&&p.final);
  });
  const pinned=pin.current.view;
  const mapNight=subtract?{night:nightParam(nightWindow??null),nightEstimator}:{};
  const busy=reading||preparing||strips.busy,updating=useDelayedBusy(busy);
  // All pairs reports its own loading for the prefetch gate.
  const [matrixBusy,setMatrixBusy]=useState(false);
  // The all-boards page prefetches under the idle rules: boards further down still load.
  const frame=SPECTRUM_PREFETCH_START==='frame'&&view==='dynamic'&&!blocks;
  const nextSpectrum=spectrumPrefetchUrl({enabled:SPECTRUM_PREFETCH&&LIGHT_SNAPSHOT&&stripWaterfalls,view,statistic,playback,url:spectrumUrl,
    busy:frame?!strips.shown||reading||preparing:busy,matrixBusy:wholeArray?!mapReady:matrixBusy});
  // In Spectrum the snapshot holds one quantity: the others follow while the page is idle.
  useSpectrumPrefetch(nextSpectrum?[nextSpectrum]:SPECTRUM_PREFETCH&&view==='spectrum'&&!playback&&!busy
    ?otherSpectrumUrls({mode,quantity,view,reference,referenceInput,hours,band,powerScale,statistic}):[],SPECTRUM_PREFETCH_MS,!frame);
  const error=validationError||readErrorShown(readError,own)||imageError||strips.error;
  // Elevation strip on time axes only; one request per page (whole UTC days), none with the toggle off.
  const skyReason=barReasons(mode,view,stripWaterfalls).sky,skyOn=elevation&&elevationSources.length>0&&!skyReason&&!barReasons(mode,display.view,stripWaterfalls).sky;
  const sky=useSkyEvents(skyOn&&!!data,data?.t0,data?.t1,data?.t1);
  const skyEvents=skyShown(skyOn,sky);
  // Runs on a new error only: a window just set must not meet the previous window's error.
  useEffect(()=>{
    const w=nightChoice.window;
    if(!subtract||!w||!(expiredWindow(strips.error)||expiredWindow(matrixError)))return;
    setNightChoice({...nightChoice,window:null});
    setNightNotice(`The set night window ${windowText(w[0],w[1])} is older than the retained data; back to the automatic window.`);
  },[strips.error,matrixError]);
  // Fringe-stopping needs antenna positions, which a provisional layout can lack.
  const unplacedLayout=!!data&&noPositions(data.inputs);
  useEffect(()=>{if(unplacedLayout&&reference!=='raw')setReference('raw');},[unplacedLayout,reference]);
  useEffect(()=>{const close=(e:KeyboardEvent)=>{if(e.key==='Escape')setFocus(null);};window.addEventListener('keydown',close);return()=>window.removeEventListener('keydown',close);},[]);
  const inputs=data?.inputs??[];
  // Polarization filter by the layout's pol column; only when it names P1 and P2.
  const pols=polsOf(inputs),polShown:PolChoice=pols.length?pol:'both';
  const chosen=polFilter((selected??data?.default_inputs??[]).filter(p=>inputs.some(a=>a.packet_idx===p)),inputs,polShown);
  const mapInputs=useMemo(()=>inputs.filter(a=>chosen.includes(a.packet_idx)),[data?.inputs,chosen.join()]);
  const membershipKnown=data?.membership?.status==='complete';
  // Provisional layout: no antenna numbers and no beamforming set.
  const provisional=!!data?.provisional,rebuilt=rebuiltLines(data);
  const presetLabel=provisional&&!membershipKnown?`All wired · ${data?.default_inputs.length}`:`Beamforming · ${membershipKnown?data?.default_inputs.length:'unknown'}`;
  const page=pageOf(chosen,inputs,board),boardPage=!!blocks&&display.view==='dynamic';
  const limited=page.paged&&(display.view==='matrix'&&!wholeArray||display.view==='dynamic'&&!boardPage),drawn=limited?page.shown:chosen;
  // Jump without smooth scrolling: boards passed on the way do not start loading.
  const jump=(id:string)=>document.getElementById(id)?.scrollIntoView({block:'start'});
  // Without positions, and with one block per board, only SNAP order applies.
  const shownArrangement=unplacedLayout||boardPage?'snap':arrangement;
  // What History opens with. Its first picture is read ahead for the boards it
  // opens on: once this page has drawn everything on screen, or with the pointer on its button.
  const history:MovieOptions|null=data?{mode:wholeArray?'cross':data.mode,view:display.view,quantity:display.quantity,reference:wholeArray?reference:data.reference,referenceInput:data.reference_input,arrangement:shownArrangement,windowHours:Number(display.hours),statistic:display.statistic,log:display.log,powerScale:display.powerScale,zone:display.zone as 'UTC'|'America/Los_Angeles',band:display.band,selected:chosen,end:wholeArray?mapTable?.end??data.t1:data.t1}:null;
  const historySets=display.view==='matrix'?[]:chosen.length>PAGE_LIMIT?boardBlocks(chosen,inputs).slice(0,2).map(b=>b.inputs):history?.selected.length?[history.selected]:[];
  const still=!!data&&!busy&&blockReports.every(r=>!r?.near||r.complete||!!r.error);
  useEffect(()=>{if(STRIP_AHEAD&&still)setSettled(true);},[still]);
  // The first picture of All pairs downloads before its button is pressed, and then that of the likely next quantity.
  const mapAhead=!STRIP_AHEAD||!stripWaterfalls||playback?null:wholeArray?mapReady?NEXT_QUANTITY[quantity] as PairQuantity:null
    :askPairs||settled&&still&&(mode==='cross'||firstAhead)?quantity as PairQuantity:null;
  const grid=stationRows(inputs.filter(a=>chosen.includes(a.packet_idx)));
  const toggle=(p:number)=>setSelected(chosen.includes(p)?chosen.filter(i=>i!==p):[...chosen,p]);
  // The map to scale needs positions; a layout with antenna numbers keeps its station grid.
  const antennas=useMemo(()=>data?.provisional?antennaMap(data.inputs)?.antennas??null:null,[data?.inputs,data?.provisional]);
  const mapView:MapView={mode,view,selected,referenceInput,pol:polShown},picked=antennas?pickedAntennas(antennas,mapView):[];
  const change=(v:Partial<MapView>)=>{
    if(v.mode!==undefined)setMode(v.mode);if(v.view!==undefined)setView(v.view);if(v.selected!==undefined)setSelected(v.selected);
    if(v.referenceInput!==undefined)setReferenceInput(v.referenceInput);if(v.pol!==undefined)setPol(v.pol);
    setFocus(null);setPairFocus(null);setCell(null);
  };
  // A pair has one polarization at a time; Both adds the other one against the same reference.
  const choosePol=(v:PolChoice)=>{
    const [first,second]=mode==='cross'&&view!=='matrix'&&picked.length===2?picked.map(n=>antennas!.find(a=>a.name===n)!.inputs):[];
    change({pol:v,...(!second?{}:v==='both'?{selected:second.map(a=>a.packet_idx)}:pairOf(first,second,v)??{})});
  };
  const focused=inputs.find(a=>a.packet_idx===focus);
  const panelFor=(a:Antenna)=>data?.panels.find(p=>p.input===a.packet_idx);
  const focusNote=focused&&pinned?.delayModel&&pinned.data.mode==='cross'?fitNote(pinned.strips?.rev.m.delay,focused.packet_idx,pinned.data.reference_input):'';
  const targetReference=inputs.find(a=>a.packet_idx===(data?.reference_input??referenceInput));
  const pairAuto=!!pairFocus&&pairFocus.p.pair[0]===pairFocus.p.pair[1];
  // The zoomed baseline's delay fit (ns, r²): the fit held at the click, else the matrix's for the same window.
  const [pa,pb]=pairFocus?.p.pair??[0,0];
  const pairNote=pairFocus&&!pairAuto&&pairFocus.processing.delay
    ?fitNote(baselineOf(pairFocus.fit,pa,pb)||!sameDelay(matrixDelay,pairFocus.fit)?pairFocus.fit:matrixDelay,pa,pb):'';
  const dated=(t:number)=>new Intl.DateTimeFormat('en-US',{timeZone:display.zone,month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(t*1000));
  const plainLabel=QUANTITIES.find(q=>q[0]===display.quantity)![1];
  const label=data?.mode==='auto'?(display.quantity==='amp'?'Power':plainLabel):crossLabel(plainLabel,display.quantity,processing);
  const heading=resultsHeading({view:display.view,mode:data?.mode??mode,station:targetReference?.station??'reference',label:data?.mode==='auto'&&display.quantity==='amp'?'Power':plainLabel,
    q:display.quantity,p:processing,dates:data?`${dated(data.t0)}–${dated(data.t1)} ${display.zone===LOCAL?'OVRO local':'UTC'}`:''});
  // The polarizations of one station stand under each other.
  const gridRowOf=(a:Antenna)=>1+Math.max(0,...grid.rows.flatMap(r=>r.cells.map(cell=>cell.findIndex(i=>i.packet_idx===a.packet_idx))));
  const draw=(selectedAntenna:Antenna,expanded=false,base:ArrayView|null=shown)=>{
    const source=expanded?pinned:base,data=source?.data;
    const a=data?.inputs.find(a=>a.packet_idx===selectedAntenna.packet_idx);
    const p=data?.panels.find(p=>p.input===selectedAntenna.packet_idx);if(!a||!p||!data||!source)return null;
    const plotReference=data.mode==='auto'?a:data.inputs.find(i=>i.packet_idx===data.reference_input);
    const {quantity,view,powerScale,statistic,log,zone}=source;
    const autoPower=data.mode==='auto'&&quantity==='amp',processed=data.mode==='cross'&&!p.is_auto;
    const own:Processing={reference:data.reference,night:source.night,estimator:source.nightEstimator,...(source.delayModel?{delay:source.delayModel}:{})};
    const tile=autoPower?p.power_images?.[powerScale]:p.images[quantity],strip=source.strips?.panels.get(a.packet_idx);
    // This baseline's delay fit: a footer mark and the hover line.
    const baseline=processed&&source.delayModel?baselineOf(source.strips?.rev.m.delay,a.packet_idx,data.reference_input):undefined;
    const flag=baselineFlag(baseline),note=baseline?fitNote(source.strips?.rev.m.delay,a.packet_idx,data.reference_input):'';
    // Strip waterfalls not listed yet: the axes around the loading shade.
    const plot=view==='dynamic'?(tile||strip||stripWaterfalls&&!readError?<DynamicSpectrum tile={tile} strip={strip} data={data} zone={zone} quantity={quantity} valueLabel={autoPower?powerLabel(powerScale):processed?crossAxisLabel(axisLabel(quantity),quantity,own):undefined} fine={expanded} sky={skyEvents} skySources={elevationSources} skyExpanded={expanded} note={note}/>:<p>{readError?'Dynamic spectrum unavailable · refresh to retry.':'Loading dynamic spectrum…'}</p>):<Spectrum values={panelSpectrum(data,p,spectrumQuantity(data.mode,quantity),statistic)} freq={data.freq_mhz} quantity={quantity} log={log&&quantity==='amp'&&!autoPower} powerScale={autoPower?powerScale:undefined}/>;
    return <article className={`antenna-plot ${a.beamforming?'in-beamforming':''} ${expanded?'expanded':''}`} key={a.packet_idx} data-packet={a.packet_idx} style={expanded||shownArrangement!=='physical'||!isPlaced(a)?undefined:{gridColumn:location(a).col+1,gridRow:gridRowOf(a)}}>
      <header><button className="plot-title" onClick={()=>setFocus(a.packet_idx)}>{a.station}{antennaTag(a)&&<small>{antennaTag(a)}</small>}<BaselineLabel antenna={a} reference={plotReference}/><small className="wiring-label">{wiringLabel(a)}</small></button><span title={plotReference?wiringLabel(plotReference):undefined}>{p.is_auto?'auto':`× ${plotReference?.station??'ref'}`}</span></header>
      {expanded?plot:<InlinePlot key={`${data.mode}/${data.reference}/${data.reference_input}/${quantity}/${view}/${statistic}/${log}/${powerScale}/${zone}/${source.hours}/${source.band.join(',')}/${source.night}/${source.nightEstimator}/${source.nightWindow}/${source.delayModel}`} onExpand={()=>setFocus(a.packet_idx)}>{plot}</InlinePlot>}
      <footer><span className="plot-resolution">{((data.channel_width_mhz??Math.abs(data.freq_mhz[1]-data.freq_mhz[0]))*1000).toFixed(2)} kHz · {statistic==='mean'&&view==='spectrum'?`${data.samples} × `:''}{data.integration_s.toFixed(2)} s</span><span>{noSamples(view==='dynamic'&&stripWaterfalls,strip?.valid,p.valid_fraction)?'No samples':p.is_auto&&data.mode==='cross'?referenceAutoFooter(own):`${label}${view==='spectrum'&&statistic==='mean'?' · mean':''}`}{flag&&<span className="delay-flag" title={note}> · {flag}</span>}</span>{!expanded&&<button aria-label={`Expand ${a.station}`} onClick={()=>setFocus(a.packet_idx)}>↗</button>}</footer>
    </article>;
  };
  // A held copy (a prefetch up to 15 min old) is marked as updating while its fresh read runs, not as stale.
  const fresh=data?snapshotFreshness(data.t1,own?readCache.peek(snapshotUrl)?.at:undefined,reading,Date.now(),60000):null;
  const age=fresh?.age??0;
  // Processing bar directly above the plots, its operator lines in the same order under it.
  const bar=<ProcessingBar night={{choice:nightChoice,onChange:chooseNight,reason:nightReason,template:subtract?template:null,newest:data?.t1}}
    fringe={{value:reference,onChange:setReference,reason:unplacedLayout?data?.positions_note:undefined,extra:<DelayControl choice={delayChoice} onChange={setDelayChoice} reason={delayReason}/>}}
    sky={{on:elevation,onChange:setElevation,reason:skyReason,sources:elevationSources,onSourcesChange:setElevationSources}}
    notes={<>{subtract&&template&&<NightLine template={template}/>}
      {data?.reference_altitude&&<p className="array-reference-line" role="note">{altitudeLine(data.reference_altitude,display.zone)}</p>}
      {fit?<p className="array-delay-line" role="note">{delayLine(fit)}</p>
        :delayChosen(delayChoice,mode,view,stripWaterfalls,reference)&&quantity==='amp'&&<p className="array-delay-line" role="note">{DELAY_AMP_LINE}</p>}
      {skyOn&&data&&sky.error&&<p className="sky-notice" role="note">Source elevation unavailable ({sky.error}); the plots are unchanged.</p>}</>}/>;
  return <div className="workspace-page array-page"><div className="page-heading array-page-heading"><div><p className="eyebrow">ARRAY SNAPSHOT</p><h2>Visibilities</h2><p className="muted">{chosen.length} {provisional?'input':'antenna'}{chosen.length===1?'':'s'} selected · Rolling visibilities · {shownArrangement==='snap'&&view!=='matrix'?'SNAP / ADC order':'station order'}.</p></div></div>
    <div className="vis-history-mode"><button aria-pressed={!playback} onClick={()=>setPlayback(false)}>Live</button><button aria-pressed={playback} disabled={!data||!chosen.length} onPointerEnter={()=>setAskHistory(true)} onPointerLeave={()=>setAskHistory(false)} onFocus={()=>setAskHistory(true)} onBlur={()=>setAskHistory(false)} onClick={()=>setPlayback(true)}>History</button><p>Live · rolling snapshot</p></div>
    {error&&<Notice>{error}</Notice>}
    {nightNotice&&<Notice>{nightNotice}</Notice>}
    {data?.window_note&&<Notice>{data.window_note}</Notice>}
    {rebuilt.length>0&&<div className="array-rebuilt-notes" role="note">{rebuilt.map(line=><p key={line}>{line}</p>)}</div>}
    <div className="array-overview-controls">{antennas||!data?<section className="array-layout-panel to-scale" aria-label="Array layout">{antennas&&<ArrayMap inputs={inputs as MapInput[]} picked={picked}
      shown={selected===null&&polShown==='both'?null:chosen} onPick={name=>change(clickAntenna(antennas,mapView,name))} onShow={ids=>change({selected:ids,pol:'both'})}
      hint={view==='matrix'?'Click antennas to choose the pairs to show.':picked.length?`${mode==='cross'?'This is the reference. ':''}Click another antenna to see the pair.`:'Click an antenna to see its spectrum, and a second one to see the pair.'}/>}</section>
      :<section className="array-layout-panel"><div className="section-heading"><h3>Array layout</h3><span>{chosen.length} / {inputs.length||'…'}</span></div><LayoutMap inputs={inputs} selected={chosen} reference={referenceInput} mode={view==='matrix'?'all':mode} onToggle={toggle}/><div className="array-preset-buttons"><button className={selected===null?'active':''} aria-pressed={selected===null} onClick={()=>setSelected(null)}>{presetLabel}</button>{provisional?boards(inputs).map(([slot,members])=><button key={slot} onClick={()=>{setSelected(members.map(a=>a.packet_idx));setBoard(slot);}}>Board {slot}</button>):<button onClick={()=>setSelected(inputs.map(a=>a.packet_idx))}>All wired</button>}<button onClick={()=>setSelected([])}>Clear</button></div>{data&&!membershipKnown&&!provisional&&<Notice>Beamforming membership is unavailable or does not match this layout. Select wired antennas manually.</Notice>}</section>}
    <section className="array-control-panel"><div className="array-control-line"><label>Correlation</label><div className="choice-row">{[['auto','Autocorrelations'],['cross','Cross-correlations']].map(([v,l])=><button key={v} className={mode===v?'active':''} onClick={()=>{setMode(v);setView(v==='cross'?'dynamic':'spectrum');setFocus(null);setPairFocus(null);}}>{l}</button>)}{mode==='cross'&&view!=='matrix'&&<label className="array-reference">Reference<select aria-label="Reference antenna" value={referenceInput} onChange={e=>setReferenceInput(Number(e.target.value))}>{inputs.map(a=><option value={a.packet_idx} key={a.packet_idx}>{a.station}{antennaTag(a)?` · ${antennaTag(a)}`:''}</option>)}</select></label>}</div></div>
      {pols.length>0&&<div className="array-control-line"><label>Polarization</label><div className="choice-row" role="group" aria-label="Polarization">{(['both',...pols] as PolChoice[]).map(v=><button key={v} className={polShown===v?'active':''} aria-pressed={polShown===v} onClick={()=>choosePol(v)}>{v==='both'?'Both':`${v} only`}</button>)}</div></div>}
      <div className="array-control-line"><label>Quantity</label><div className="choice-row array-quantity">{QUANTITIES.map(([v,l])=><button key={v} className={quantity===v?'active':''} aria-pressed={quantity===v} onClick={()=>{setQuantity(v);setFocus(null);setPairFocus(null);}}>{mode==='auto'&&v==='amp'?'Power':l}</button>)}</div></div>
      {mode==='auto'&&quantity==='amp'&&<div className="array-control-line"><label>Power scale</label><PowerScaleControl value={powerScale} onChange={setPowerScale}/></div>}
      <div className="array-control-line"><label>View</label><div className="choice-row">{[['spectrum','Spectrum'],['dynamic','Dynamic spectrum'],['matrix','All pairs']].map(([v,l])=><button key={v} className={view===v?'active':''} {...v==='matrix'?{onPointerEnter:()=>setAskPairs(true),onFocus:()=>setAskPairs(true)}:{}} onClick={()=>{setView(v);if(v==='matrix')setMode('cross');setFocus(null);setPairFocus(null);}}>{l}</button>)}</div></div>
      <details className="array-options"><summary>{optionsSummary(hours,{reference,night:subtract,estimator:nightEstimator,...(delayModel?{delay:delayModel}:{})})}</summary><div className="field-row array-secondary"><label>Rolling window<select value={hours} onChange={e=>setHours(e.target.value)}><option value="0.5">30 minutes</option><option value="2">2 hours</option><option value="6">6 hours</option><option value="24">24 hours</option></select></label>{view==='spectrum'&&<label>Spectrum at<select value={statistic} onChange={e=>setStatistic(e.target.value as 'latest'|'mean')}><option value="latest">Latest integration</option><option value="mean">Window mean</option></select></label>}{view==='spectrum'&&quantity==='amp'&&mode!=='auto'&&<label>Vertical scale<select value={log?'log':'linear'} onChange={e=>setLog(e.target.value==='log')}><option value="log">Logarithmic</option><option value="linear">Linear</option></select></label>}<TimeZone value={zone} onChange={setZone}/></div></details>
      <div className="array-status" role="status"><span className={`live-dot ${fresh?.stale?'stale':''}`}/><span>{data?`${fresh?.updating?`Copy read ${fresh.copyMinutes.toFixed(0)} min ago, updating · `:fresh?.stale?`No new data for ${age.toFixed(0)} min · `:''}Latest ${dated(data.t1)} · ${age.toFixed(0)} min ago · ${data.samples} integrations`:'Loading the array snapshot…'}</span><span className="refresh-status">{(view==='dynamic'?strips.status:'')||(updating&&data?'Updating…':'')}</span>{strips.extra>0&&<span className="extra-connections" title="Waterfall strips also download through extra SSH tunnels (scripts/casm-monitor-tunnels)">{strips.extra} extra connection{strips.extra===1?'':'s'}</span>}<button disabled={busy} onClick={()=>{setError('');strips.retry();refresh();}}>Refresh</button></div>
      <details className="array-options"><summary>Plot notes</summary><p className="array-caption">{processing.night?nightNote(processing):''}{processing.delay?delayNote(processing.delay):''}{view==='spectrum'?(statistic==='latest'?'One recorded integration. Each panel has its own labelled scale.':'Window mean: mean |V|; Real/Imag from the complex mean; phase = angle of the complex mean.') :view==='dynamic'?'Time → · frequency ↑. Every integration retained. Colour ranges per panel; percentile display limits (phase: −π to π).':unplacedLayout?'Each cell is a pair of inputs, ordered by board and ADC.':`Each cell is a baseline. ${pols.length?'Inputs are ordered north to south, west to east, then pol 1 and pol 2.':'Antennas are ordered north to south, then west to east.'}`} {quantity==='phase'?'Zero-amplitude phase is undefined and left blank.':quantity==='amp'?(mode==='auto'?'Power is Re(Vᵢᵢ). Non-positive power is blank in dB. Averaging precedes conversion. No channel normalization.':'No channel normalization.'):''}</p></details>
      <details className="array-options"><summary>Frequency range & evidence</summary><form className="field-row" onSubmit={e=>{e.preventDefault();const lo=Number(fmin),hi=Number(fmax);if(lo>0&&hi>lo&&hi<1000)setBand([lo,hi]);else setError('Choose increasing frequency bounds in MHz.');}}><label>Min MHz<input type="number" value={fmin} step="any" onChange={e=>setFmin(e.target.value)}/></label><label>Max MHz<input type="number" value={fmax} step="any" onChange={e=>setFmax(e.target.value)}/></label><button>Apply band</button></form><p>Beamforming follows the inspected nonzero coherent-beam weights in the latest recorded deployment, matched to this layout. It is current membership, not historical membership or an antenna-health check. Toggle any wired station; manual selections survive refresh. Spectra and dynamic spectra retain all native channels, with no additional time averaging unless Window mean is selected.</p>{data&&<Evidence value={data.provenance}/>}</details>
    </section></div>
    {data&&<p className="array-resolution" role="note">Frequency: {((data.channel_width_mhz??Math.abs(data.freq_mhz[1]-data.freq_mhz[0]))*1000).toFixed(2)} kHz · {data.freq_mhz.length} native channels · Time: {data.integration_s.toFixed(2)} s per integration{display.view==='spectrum'&&display.statistic==='mean'?` · mean of ${data.samples} integrations over ${display.hours} h`:""}</p>}
    {!data&&<div className="array-results">{bar}</div>}
    {data&&<section ref={results} className="array-results" aria-busy={busy}>
      <div className="array-results-heading">
        <h3>{heading.subject} {heading.label&&<span>· {heading.label}</span>}</h3>
        {heading.detail&&<span>{heading.detail}</span>}
      </div>
      {display.view!=='matrix'&&chosen.length>0&&unplacedLayout&&<div className="array-arrangement"><p className="array-arrangement-provisional">Boards by chassis slot, then ADC. Station grid needs antenna positions.</p></div>}
      {display.view!=='matrix'&&chosen.length>0&&!unplacedLayout&&!boardPage&&<div className="array-arrangement">
        <div className="choice-row" aria-label="Plot arrangement">
          <button className={arrangement==='compact'?'active':''} aria-pressed={arrangement==='compact'} onClick={()=>setArrangement('compact')}>Compact panels</button>
          <button className={arrangement==='snap'?'active':''} aria-pressed={arrangement==='snap'} onClick={()=>setArrangement('snap')}>SNAP order</button>
          <button className={arrangement==='physical'?'active':''} aria-pressed={arrangement==='physical'} onClick={()=>setArrangement('physical')}>Station grid</button>
        </div>
        <p>{arrangement==='snap'?'Compact panels grouped by SNAP / slot, then ascending ADC.':`${arrangement==='compact'?'Rows packed north → south; panels west → east.':'Aligned station columns, north up and east right.'} Position keys: × no wired antenna · ${pols.length?'●○ P1 shown, P2 hidden':'off hidden · ● shown'}.`}</p>
      </div>}
      {bar}
      {limited&&<div className="array-board-page" role="group" aria-label="Board shown"><p>{pageLine(false)}</p><div className="choice-row">{page.boards.map(b=><button key={b} className={b===page.board?'active':''} aria-pressed={b===page.board} onClick={()=>setBoard(b)}>Board {b}</button>)}</div></div>}
      {boardPage&&<nav className="array-board-page" aria-label="Jump to board"><p>{pageLine(true)}</p><div className="choice-row">{blocks!.map(b=><button key={b.key} onClick={()=>jump(b.id)}>Board {b.key}</button>)}</div></nav>}
      {chosen.length===0?<Notice>Select antennas on the layout map, or restore the Beamforming selection.</Notice>
        :wholeArray?<PairMap inputs={mapInputs} quantity={quantity as PairQuantity} reference={reference} hours={Number(hours)} band={band} zone={zone} {...mapNight}
          onOpen={c=>setCell({cell:c,kind:c.kind})} onTable={setMapTable} onReady={setMapReady} onError={setMatrixError}/>
        :display.view==='matrix'?<PairMatrix data={data} selected={drawn} quantity={display.quantity} zone={display.zone} hours={display.hours} band={display.band}
          night={display.night} nightEstimator={display.nightEstimator} nightWindow={display.nightWindow} delayModel={display.delayModel}
          onSelect={(a,b,p,source,q,proc)=>setPairFocus({a,b,p,data:source,quantity:q,processing:proc,template:proc.night?matrixNight:null,fit:proc.delay?matrixDelay:null})}
          onBusy={setMatrixBusy} onNight={setMatrixNight} onDelay={setMatrixDelay} onProcessing={setMatrixProc} onError={setMatrixError}/>
        :boardPage?<div className="compact-station-grid compact-snap-grid board-blocks">{blocks!.map((b,j)=><StripBoardBlock key={b.key} block={b} ahead={j===nextBoard} sketch={sketchBoards} inputs={inputs} candidate={prepared}
          reading={reading} paused={hiddenStrips} draw={(a,v)=>draw(a,false,v)} onReport={onReport}/>)}</div>
        :<>
          {shownArrangement==='compact'?<StationPanels inputs={inputs} selected={drawn} draw={draw}/>
            :shownArrangement==='snap'?<SnapPanels inputs={inputs} selected={drawn} draw={draw}/>
            :<div className="antenna-grid-scroll"><div className="antenna-plot-grid">
              <div className="antenna-grid-header"><span>North ↑</span>{[1,2,3,4,5,6].map(c=><span key={c}>E{c}</span>)}</div>
              {grid.rows.map(({name,cells})=><div className="antenna-plot-row" key={name}>
                <span className="antenna-row-label">{name}</span>
                {cells.flat().map(a=>draw(a))}
              </div>)}
              {grid.unplaced.length>0&&<div className="antenna-plot-row unplaced"><span className="antenna-row-label">No antenna</span>{grid.unplaced.map(a=>draw(a))}</div>}
            </div></div>}
        </>}
    </section>}
    {mapAhead&&data&&<PairMapAhead key={mapAhead} inputs={mapInputs} width={results.current?.clientWidth??1200} quantity={mapAhead} reference={unplacedLayout?'raw':reference} hours={Number(hours)} band={band} {...wholeArray?mapNight:nightOn(nightChoice.night,'cross','matrix',stripWaterfalls)?{night:nightParam(nightChoice.window),nightEstimator:nightChoice.estimator}:{}}/>}
    {aheadViews.map(v=><StripsAhead {...v} key={v.id} paused={view==='spectrum'&&!own} onPicture={setFirstAhead}/>)}
    {playback&&history&&<VisibilityPlayback inputs={inputs} initial={history} onClose={()=>setPlayback(false)}/>}
    {!playback&&history&&(settled||askHistory)&&<HistoryAhead options={history} sets={historySets} inputs={mapInputs} width={results.current?.clientWidth??1200} asked={askHistory}/>}
    {focus!==null&&focused&&data&&<FigureZoom title={zoomTitle(focused.station,data.mode==='cross'&&panelFor(focused)?.is_auto?referenceAutoLabel(plainLabel,processing):label,display.view)} onClose={()=>setFocus(null)}
      controls={data.mode==='auto'&&display.quantity==='amp'?<PowerScaleControl value={display.powerScale} onChange={setPowerScale}/>:undefined}
      actions={<><p>Pinned snapshot. Cross panels use V(target, reference).</p>
        {pinned?.night&&pinned.strips?.rev.m.night&&<p className="array-night-line">{nightLine(pinned.strips.rev.m.night)}</p>}
        {pinned?.delayModel&&pinned.strips?.rev.m.delay&&<p className="array-delay-line">{delayLine(pinned.strips.rev.m.delay)}</p>}
        {focusNote&&<p className="array-delay-baseline">{focusNote}</p>}</>}>
      {draw(focused,true)}
    </FigureZoom>}
    {cell&&data&&<FigureZoom title={zoomTitle(cell.cell.a===cell.cell.b?`${cell.cell.a.station} autocorrelation`:`${cell.cell.a.station} × ${cell.cell.b.station}`,cell.cell.a===cell.cell.b?plainLabel:crossLabel(plainLabel,display.quantity,processing),cell.kind==='2d'?'dynamic':'spectrum')} onClose={()=>setCell(null)}
      controls={<div className="pair-plot-choice" role="group" aria-label="Plot of this pair">{([['2d','2D waterfall'],['1d','1D spectrum']] as const).map(([v,l])=><button key={v} aria-pressed={cell.kind===v} onClick={()=>setCell({...cell,kind:v})}>{l}</button>)}</div>}
      actions={<p>V(row, column) · pinned snapshot.</p>}>
      <PairPlot cell={cell.cell} kind={cell.kind} data={data} candidate={{data:{...data,mode:'cross',reference},quantity,view:'dynamic',powerScale,hours,band,night:subtract,nightEstimator,nightWindow}} hours={Number(display.hours)} log={display.log} zone={display.zone} sky={skyEvents} skySources={elevationSources}/>
    </FigureZoom>}
    {pairFocus&&<FigureZoom title={zoomTitle(`${pairFocus.a.station} × ${pairFocus.b.station}`,pairAuto?QUANTITIES.find(q=>q[0]===pairFocus.quantity)![1]
      :crossLabel(QUANTITIES.find(q=>q[0]===pairFocus.quantity)![1],pairFocus.quantity,pairFocus.processing),'dynamic')} onClose={()=>setPairFocus(null)}
      actions={<p>V(row, column) · pinned snapshot.</p>}>
      <p className="pair-wiring">{pairFocus.a.station}{antennaTag(pairFocus.a)&&` · ${antennaTag(pairFocus.a)}`} <BaselineLabel antenna={pairFocus.a} reference={pairFocus.b}/> · {wiringLabel(pairFocus.a)}<br/>{pairFocus.b.station}{antennaTag(pairFocus.b)&&` · ${antennaTag(pairFocus.b)}`} · {wiringLabel(pairFocus.b)}</p>
      {pairFocus.template&&<p className="array-night-line">{nightLine(pairFocus.template)}</p>}
      {pairFocus.fit&&<p className="array-delay-line">{delayLine(pairFocus.fit)}</p>}
      {pairNote&&<p className="array-delay-baseline">{pairNote}</p>}
      <DynamicSpectrum tile={pairFocus.p.tile} strip={pairFocus.p.strip} data={pairFocus.data} zone={zone} quantity={pairFocus.quantity}
        valueLabel={pairAuto?undefined:crossAxisLabel(axisLabel(pairFocus.quantity),pairFocus.quantity,pairFocus.processing)} fine={!!pairFocus.p.strip} sky={skyEvents} skySources={elevationSources} skyExpanded note={pairNote}/>
    </FigureZoom>}
  </div>;
}
