import {useCallback,useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {useCachedResource,useTabState} from '../CachedResource';
import {RequestError,requestWithDeadline} from '../../lib/monitorApi';
import {PALETTES,MISSING_RGB,colourWords} from '../../lib/visibilityStrips';
import {cellLookup,medianCode,pairId,PAIR_MAP_FORMAT,spectrumSource,stepFor,TOP_LEVEL,valueOf,
  type CellAxes,type Lookup,type PairQuantity,type PairTable,type Sheet,type SpectrumSource} from '../../lib/pairMap';
import {meanStep,PairMapStore,type PairFamily,type PairWant} from '../../lib/pairMapStore';
import {cellAt,cellsOn,drawCell,drawnValue,drawSpectrum,frameOf,fromMiddle,rampOf,rangeOf,roundTicks,zoomAt,zoomLimit,
  type MapPlace,type MapRange,type MapScale} from './pairMapDraw';
import {quantityUnits,wiringLabel,type Antenna} from './ArrayPlots';
import {baselineLabel} from './baselineGeometry';
import {clock} from './clockFormat';
import {frequencyLabel,spacedTimeTicks} from './PlotTicks';
import {processingOf,processingText} from './processingTitles';
import {byStation,isPlaced} from './stations';
import {peekTabState} from '../../lib/tabState';
import {boardOf} from './provisionalInputs';
import type {NightEstimator,NightTemplate} from './nightTemplate';

type MapInput=Antenna&{element?:string|null;pol?:string|null};
export type PairKind='2d'|'1d';
export type PairStatistic='latest'|'mean';
/** A clicked cell: V(a, b), and how its cell was drawn. */
export type PairCell={a:Antenna;b:Antenna;kind:PairKind;statistic:PairStatistic;table:PairTable};
export type MapTable=PairTable&{night?:NightTemplate};
type Order='pol'|'snap';
/** Space around the plot for names, ticks and the colour bar, in CSS pixels. */
const LEFT=112,TOP=62,BOTTOM=40,RIGHT=84;
const FONT='system-ui, sans-serif',INK='#252a31',SOFT='#5b6570',RULE='#8b96a2';
const KIND_KEY='vis.pairMap.kind',STATISTIC_KEY='vis.pairMap.statistic';
const STORES=5;
const stores=new Map<string,PairMapStore>();
export const newStore=(family:PairFamily)=>new PairMapStore('/api/science/array/pair-map/block',family,(url,signal)=>requestWithDeadline(url,{signal},async r=>{
  if(!r.ok){const e=await r.json().catch(()=>({}));throw new RequestError(e.detail??`HTTP ${r.status}`,r.status>=500);}
  return r.arrayBuffer();
},60000));
/** The pictures of one choice; kept while the page is open, so going back to it draws at once. */
function storeOf(family:PairFamily,hours:number){
  const key=JSON.stringify([family,family.mean?hours:0]);let s=stores.get(key);
  if(s)stores.delete(key);
  else s=newStore(family);
  stores.set(key,s);
  while(stores.size>STORES){const old=stores.keys().next().value!;stores.get(old)!.stop();stores.delete(old);}
  return s;
}
const nameOf=(a:MapInput)=>a.element?`${a.element}${a.pol?` ${a.pol}`:''}`:a.station;
const rowOf=(a:MapInput)=>a.element?.slice(0,3)??boardOf(a);
/** Pol 1 then pol 2, each north to south and west to east; inputs without an antenna last. */
const ordered=(inputs:MapInput[],order:Order)=>[...inputs].sort(order==='snap'?(a,b)=>a.packet_idx-b.packet_idx
  :(a,b)=>Number(isPlaced(b))-Number(isPlaced(a))||(a.pol??'').localeCompare(b.pol??'')||byStation(a,b));
const groupOf=(a:MapInput,order:Order)=>order==='snap'?`Board ${boardOf(a)}`:isPlaced(a)?rowOf(a):'No antenna';
const majorOf=(a:MapInput,order:Order)=>order==='snap'?'':isPlaced(a)?a.pol??'':'none';
const TITLES:Record<PairQuantity,[string,string]>={
  amp:['|V| (dB)','|V| relative to the median of the pair (dB)'],phase:['Phase (rad)','Phase (rad)'],
  real:['Real(V) (counts)','Real(V) / median |Real(V)| of the pair'],imag:['Imag(V) (counts)','Imag(V) / median |Imag(V)| of the pair']};
const tickText=(q:PairQuantity,v:number)=>q==='phase'?(v===0?'0':Math.abs(Math.abs(v)-Math.PI)<1e-6?`${v<0?'−':''}π`:`${v<0?'−':''}π/2`)
  :Math.abs(v)>=1e4||v!==0&&Math.abs(v)<.01?v.toExponential(0).replace('-','−'):String(Number(v.toPrecision(4))).replace('-','−');
const valueTicks=(q:PairQuantity,[lo,hi]:MapRange,most:number)=>q==='phase'?(most>=5?[-Math.PI,-Math.PI/2,0,Math.PI/2,Math.PI]:most>=3?[-Math.PI,0,Math.PI]:[]):roundTicks(lo,hi,most);
/** Of powers of two: 'every', 'every 2nd', 'every 32nd', 'every 64th'. */
const nth=(k:number)=>k===1?'every':`every ${k}${k%10===2?'nd':'th'}`;

/** What every picture of the map shares. `span`: History's saved time to download, else the newest `hours`. */
export type PairSelection={quantity:PairQuantity;reference:string;hours:number;band:number[];span?:{hours:number;end:number};night?:string;nightEstimator?:string};
/** The saved integrations of a selection and the store of its pictures; `coarse`: the one drawn until `detail` is here. */
function usePictures({quantity,reference,hours,band,span,night,nightEstimator}:PairSelection,kind:PairKind,statistic:PairStatistic,detail:boolean,once=false){
  const query=new URLSearchParams({hours:String(span?.hours??hours),...(span?{end:String(span.end)}:{}),...(night?{night,...(nightEstimator?{night_estimator:nightEstimator}:{})}:{})});
  const {data:table,error:tableError,refresh}=useCachedResource<MapTable>(`/api/science/array/pair-map?${query}`,span||once?0:60000,{maxAge:60000});
  const version=table&&table.version!==PAIR_MAP_FORMAT?'This page and the server do not match; reload the page.':'';
  // Channels run from the highest frequency down.
  const [first,stop]=useMemo(()=>{
    if(!table)return [0,1];
    const at=(f:number)=>(table.freq_top_mhz-f)/table.channel_width_mhz,lo=Math.max(0,Math.ceil(at(band[1])-1e-6)),hi=Math.min(table.channels,Math.floor(at(band[0])+1e-6)+1);
    return [Math.min(lo,table.channels-2),Math.max(hi,Math.min(lo,table.channels-2)+2)];
  },[table?.freq_top_mhz,table?.channels,band.join(',')]);
  const mean=kind==='1d'&&statistic==='mean',window_=night?table?.night&&`${table.night.start},${table.night.end}`:'';
  const [store,coarse]=useMemo(()=>{
    if(!table||version||window_===undefined)return [null,null];
    const family:PairFamily={quantity,reference,first,stop,mean,...(window_?{night:window_,nightEstimator}:{})};
    return detail?[storeOf({...family,fine:true},hours),storeOf(family,hours)]:[storeOf(family,hours),null];
  },[!!table,version,quantity,reference,first,stop,mean,window_,nightEstimator,hours,detail]);
  return {table,tableError,refresh,version,first,stop,mean,store,coarse};
}
/** Steps (channels 2**a, integrations 2**b) for cells of w x h device pixels and `recorded` integrations in the window. */
const needOf=(kind:PairKind,detail:boolean,channels:number,recorded:number,w:number,h:number)=>kind==='1d'?{a:detail?0:stepFor(channels,4*w,8),b:meanStep(recorded)}
  :{a:stepFor(channels,h,8),b:stepFor(recorded,w,TOP_LEVEL)};
const mapHeight=()=>Math.round(Math.max(440,Math.min(1200,window.innerHeight-90)));
/** Cells narrower than this take the coarse steps. */
const SMALL=64;

/** What History downloads of its whole period: enough for the whole-array view at any time. */
const wholePeriod=(span:{hours:number;end:number},need:{a:number;b:number})=>({from:span.end-span.hours*3600,to:span.end,a:Math.max(need.a,6),b:Math.max(need.b,4)});

/** Draws nothing: the whole-array picture of a view a click away downloads
 * already, or with `span` History's period. `width`: of the page's plots. */
export function PairMapAhead({inputs,width,...selection}:PairSelection&{inputs:Antenna[];width:number}){
  const kind=peekTabState<PairKind>(KIND_KEY,'2d'),statistic=peekTabState<PairStatistic>(STATISTIC_KEY,'latest');
  const {table,first,stop,mean,store}=usePictures(selection,kind,statistic,false,true),n=inputs.length;
  useEffect(()=>{
    if(!store||!table||!n)return;
    const ratio=Math.min(3,window.devicePixelRatio||1),cw=(width-LEFT-RIGHT-28)/n,ch=(mapHeight()-TOP-BOTTOM)/n;
    const here=inputs.map(a=>a.packet_idx).filter(p=>table.inputs.includes(p)),recorded=table.segments.reduce((k,s)=>k+s.n.length,0)||1;
    if(selection.span&&kind==='1d')return;
    const need=needOf(kind,false,stop-first,recorded,cw*ratio,ch*ratio);
    store.ask({table,from:table.end-selection.hours*3600,to:table.end,...need,...(selection.span?wholePeriod(selection.span,need):{}),
      ids:here.flatMap(p=>here.filter(q=>q>=p).map(q=>pairId(p,q))),newest:kind==='1d'&&!mean,coarse:cw<SMALL});
    return()=>store.ask(null);
  },[store,table]);
  return null;
}

/** What the hover line and a click name. */
type Hit={row:number;col:number;x:number;y:number};

/** Every baseline of the chosen inputs in one zoomable figure: the upper
 * triangle V(row, column) with the autocorrelations on its diagonal, each cell
 * a waterfall or a spectrum. `end`: the History window's place in its span.
 * `onReady`: whether every cell on screen has a picture. */
export function PairMap({inputs,zone,end,height:height_=0,onOpen,onTable,onReady,onError,...selection}:PairSelection&{inputs:Antenna[];
  zone:string;end?:number;height?:number;onOpen:(cell:PairCell)=>void;onTable?:(table:MapTable|null)=>void;onReady?:(ready:boolean)=>void;onError?:(message:string)=>void}){
  const {quantity,reference,hours,span}=selection;
  const [kind,setKind]=useTabState<PairKind>(KIND_KEY,'2d'),[statistic,setStatistic]=useTabState<PairStatistic>(STATISTIC_KEY,'latest');
  const [order,setOrder]=useTabState<Order>('vis.pairMap.order','pol'),[scale,setScale]=useTabState<MapScale>('vis.pairMap.scale','pair');
  const rows=useMemo(()=>ordered(inputs as MapInput[],order),[inputs,order]),n=rows.length;
  const [size,setSize]=useState({width:0,height:0,ratio:1}),plot={width:Math.max(50,size.width-LEFT-RIGHT),height:Math.max(50,size.height-TOP-BOTTOM)};
  const [place,setPlace]=useState<MapPlace>({zoom:1,x:0,y:0}),frame=frameOf(Math.max(1,n),plot.width,plot.height,place);
  // Large cells draw spectra from every channel in fine steps; the coarser ones stay until those are here.
  const detail=kind==='1d'&&frame.cw>=60;
  const {table,tableError,refresh,version,first,stop,mean,store,coarse}=usePictures(selection,kind,statistic,detail);
  useEffect(()=>{onTable?.(table??null);},[table]);
  useEffect(()=>()=>onTable?.(null),[]);
  const sheetsOf=(id:number)=>{const own=store?.sheetsOf(id)??[];return own.length||!coarse?own:coarse.sheetsOf(id);};
  const [,setTick]=useState(0),redraw=useRef<()=>void>(()=>{});
  useEffect(()=>store?.subscribe(()=>{redraw.current();setTick(k=>k+1);}),[store]);
  useEffect(()=>()=>{store?.ask(null);},[store]);

  const box=useRef<HTMLDivElement>(null),canvas=useRef<HTMLCanvasElement>(null);
  useLayoutEffect(()=>{
    const measure=()=>{
      const width=Math.floor(box.current?.clientWidth??0),height=height_||mapHeight(),ratio=Math.min(3,window.devicePixelRatio||1);
      setSize(s=>s.width===width&&s.height===height&&s.ratio===ratio?s:{width,height,ratio});
    };
    measure();const o=new ResizeObserver(measure);o.observe(box.current!);window.addEventListener('resize',measure);
    return()=>{o.disconnect();window.removeEventListener('resize',measure);};
  },[height_]);
  const most=zoomLimit(Math.max(1,n),plot.height,size.ratio,stop-first);
  const to=end??table?.end??0,from=to-hours*3600;
  const axes:CellAxes={t0:from,t1:to+(table?.integration_s??0),c0:first,c1:stop,integration:table?.integration_s??1};
  const saved=useMemo(()=>table?table.segments.flatMap(s=>s.n.map(k=>s.start+k*table.integration_s)):[],[table]);

  // Cells on screen, and which samples they need.
  const cells=useMemo(()=>size.width&&n?fromMiddle(cellsOn(frame,size.ratio),frame,size.ratio):[],[size,n,frame.x,frame.y,frame.cw,frame.ch]);
  const here=useMemo(()=>new Set(table?.inputs??[]),[table]);
  const idOf=useCallback((c:{row:number;col:number})=>pairId(rows[c.row].packet_idx,rows[c.col].packet_idx),[rows]);
  const known=useCallback((c:{row:number;col:number})=>here.has(rows[c.row].packet_idx)&&here.has(rows[c.col].packet_idx),[rows,here]);
  const need=useMemo(()=>{
    const recorded=saved.filter(t=>t>=from-1&&t<=to+1).length||1;
    return needOf(kind,detail,stop-first,recorded,frame.cw*size.ratio,frame.ch*size.ratio);
  },[saved,from,to,first,stop,frame.cw,frame.ch,size.ratio,kind,detail]);
  useEffect(()=>{
    if(!store||!table)return;
    const ids=cells.filter(known).map(idOf);
    // In History, the whole period at the step of the whole-array view, so the time
    // slider finds it here; the spectra of the next integrations, about a megabyte.
    const next=Math.max(1,Math.min(64,Math.floor(2e6*2**need.a/(ids.length*(stop-first)))));
    const ahead=!span||mean?undefined:kind==='2d'?wholePeriod(span,need)
      :{from:to,to:Math.min(span.end,to+next*table.integration_s*1.01),a:need.a,b:0};
    const want:PairWant={table,from,to,ids,a:need.a,b:need.b,newest:kind==='1d'&&!mean,coarse:frame.cw<SMALL,...(ahead?{ahead}:{})};
    store.ask(want);setTick(k=>k+1);
  },[store,table,cells,need.a,need.b,from,to,kind,mean,known,idOf,span?.hours,span?.end,frame.cw<SMALL]);

  // Scale of the pairs on screen; medians and lookups are kept between frames.
  const cache=useRef<{store:PairMapStore|null;middles:Map<number,{sheets:string;code:number}>;looks:Map<string,Lookup>;sources:Map<string,SpectrumSource|null>;range:MapRange;key:string}>(
    {store:null,middles:new Map(),looks:new Map(),sources:new Map(),range:[0,1],key:''});
  const palette=useMemo(()=>colourWords(PALETTES[quantity==='phase'?'twilight_shifted':quantity==='amp'?'magma':'RdBu_r'],MISSING_RGB),[quantity]);
  const signature=(sheets:Sheet[])=>sheets.map(s=>s.id).join();
  const middleOf=(id:number,sheets:Sheet[])=>{
    if(scale==='absolute'||quantity==='phase'||!sheets.length)return 0;
    const c=cache.current.middles,held=c.get(id),of=signature(sheets);if(held?.sheets===of)return held.code;
    const code=medianCode(sheets,id);c.set(id,{sheets:of,code});return code;
  };
  const conjugate=(c:{row:number;col:number})=>rows[c.row].packet_idx>rows[c.col].packet_idx;
  const sourceOf=(sheets:Sheet[])=>{
    const key=`${signature(sheets)}|${mean}|${to}|${need.a}`,held=cache.current.sources.get(key);if(held!==undefined)return held;
    const s=spectrumSource(sheets,mean,to,2**need.a);cache.current.sources.set(key,s);
    while(cache.current.sources.size>64)cache.current.sources.delete(cache.current.sources.keys().next().value!);return s;
  };
  const measureRange=():MapRange=>{
    if(quantity==='phase'||!store)return rangeOf(quantity,[],false);
    const values:number[]=[],step=Math.max(1,Math.floor(cells.length/300));
    for(let k=0;k<cells.length;k+=step){
      const c=cells[k];if(!known(c)||c.row===c.col&&cells.length>3)continue;
      const id=idOf(c),sheets=sheetsOf(id),m=middleOf(id,sheets);
      if(kind==='1d'){
        const s=sourceOf(sheets);if(!s)continue;const every=Math.max(1,Math.floor(s.channels.length/64));
        for(let i=0;i<s.channels.length;i+=every){const sh=sheets[s.sheet[i]],v=drawnValue(quantity,sh.data[sh.slots.get(id)!*sh.stride+s.offset[i]],m,false);if(v!==null)values.push(v);}
      }else for(const sh of sheets){const base=sh.slots.get(id)!*sh.stride,every=Math.max(1,Math.floor(sh.stride/48));
        for(let i=0;i<sh.stride;i+=every){const v=drawnValue(quantity,sh.data[base+i],m,false);if(v!==null)values.push(v);}}
    }
    return values.length?rangeOf(quantity,values,kind==='1d'):cache.current.range;
  };

  const image=useRef<ImageData|null>(null);
  const paint=()=>{
    const el=canvas.current;if(!el||!size.width||!n)return;
    const {ratio}=size,W=Math.round(size.width*ratio),H=Math.round(size.height*ratio);
    if(el.width!==W||el.height!==H){el.width=W;el.height=H;}
    const g=el.getContext('2d')!,c=cache.current;
    if(c.store!==store){Object.assign(c,{store,middles:new Map(),looks:new Map(),sources:new Map(),key:''});}
    const pw=Math.round(plot.width*ratio),ph=Math.round(plot.height*ratio);
    if(image.current?.width!==pw||image.current.height!==ph)image.current=g.createImageData(pw,ph);
    const out=new Uint32Array(image.current.data.buffer);out.fill(0xffffffff);
    // The scale follows the data on screen, not every step of a zoom.
    const key=`${store?.version}|${scale}|${kind}|${mean}|${cells.length}|${cells[0]?.row}|${cells[0]?.col}|${n}`;
    if(key!==c.key){c.range=measureRange();c.key=key;}
    const missing=palette[palette.length-2],loading=palette[palette.length-1],colours=palette.subarray(0,palette.length-2);
    const ramps=kind==='2d'?[false,true].map(k=>rampOf(quantity,scale,c.range,colours,missing,k)):[],ink=new Uint32Array(new Uint8ClampedArray([31,78,132,255]).buffer)[0];
    const blank=kind==='1d'?new Uint32Array(new Uint8ClampedArray([245,247,250,255]).buffer)[0]:loading;
    for(const cell of cells){
      const x0=Math.max(0,-cell.left),y0=Math.max(0,-cell.top),x1=Math.min(cell.width,pw-cell.left),y1=Math.min(cell.height,ph-cell.top);
      if(x1<=x0||y1<=y0)continue;
      const left=cell.left+x0,top=cell.top+y0,w=x1-x0,h=y1-y0,id=idOf(cell),sheets=known(cell)?sheetsOf(id):[];
      if(kind==='1d'||!sheets.length)for(let y=0;y<h;y++)out.fill(known(cell)||!table?blank:missing,(top+y)*pw+left,(top+y)*pw+left+w);
      if(!sheets.length)continue;
      if(kind==='1d'){
        const s=sourceOf(sheets);
        if(s)drawSpectrum(out,pw,left,top,w,h,{x0,y0,w:cell.width,h:cell.height},s,sheets,id,quantity,middleOf(id,sheets),conjugate(cell),c.range,[first,stop],ink,Math.max(1,Math.round(frame.ch>=60?ratio*1.2:ratio*.6)));
        continue;
      }
      const at=`${signature(sheets)}|${cell.width},${cell.height},${x0},${x1},${y0},${y1}|${from},${to}`;let look=c.looks.get(at);
      if(!look){look=cellLookup(sheets,axes,saved,cell.width,cell.height,x0,x1,y0,y1);c.looks.set(at,look);while(c.looks.size>48)c.looks.delete(c.looks.keys().next().value!);}
      drawCell(out,pw,left,top,look,sheets,id,ramps[conjugate(cell)?1:0],middleOf(id,sheets),loading);
    }
    g.setTransform(1,0,0,1,0,0);g.fillStyle='#fff';g.fillRect(0,0,W,H);
    g.putImageData(image.current,Math.round(LEFT*ratio),Math.round(TOP*ratio));
    g.setTransform(ratio,0,0,ratio,0,0);
    labels(g,c.range);
  };
  /** Names, separators, ticks and the scale, around the cells. */
  const labels=(g:CanvasRenderingContext2D,range:MapRange)=>{
    const {cw,ch,x,y}=frame,right=LEFT+plot.width,bottom=TOP+plot.height;
    const text=(s:string,px:number,py:number,align:CanvasTextAlign,font:number,colour=INK,turn=0,weight='')=>{
      g.save();g.translate(px,py);if(turn)g.rotate(turn);g.font=`${weight} ${font}px ${FONT}`;g.fillStyle=colour;g.textAlign=align;g.textBaseline='middle';g.fillText(s,0,0);g.restore();
    };
    const line=(x0:number,y0:number,x1:number,y1:number,colour=RULE,width=1)=>{g.strokeStyle=colour;g.lineWidth=width;g.beginPath();g.moveTo(x0,y0);g.lineTo(x1,y1);g.stroke();};
    const colX=(k:number)=>LEFT+k*cw-x,rowY=(k:number)=>TOP+k*ch-y,inside=(v:number,a:number,b:number)=>Math.max(a,Math.min(b,v));
    // Names of the rows and columns on screen, or of their groups where a name does not fit.
    const r0=Math.floor(y/ch),r1=Math.min(n-1,Math.floor((y+plot.height-1)/ch)),c0=Math.floor(x/cw),c1=Math.min(n-1,Math.floor((x+plot.width-1)/cw));
    const ticks=ch>=58,nameX=ticks?6:LEFT-8;
    if(ch>=8.5)for(let r=r0;r<=r1;r++){
      const a=inside(rowY(r),TOP,bottom),b=inside(rowY(r+1),TOP,bottom);if(b-a<Math.min(8,ch*.7))continue;
      text(nameOf(rows[r]),nameX,(a+b)/2,ticks?'left':'right',Math.min(11.5,ch*.98));
    }
    if(cw>=9)for(let c=c0;c<=c1;c++){
      const a=inside(colX(c),LEFT,right),b=inside(colX(c+1),LEFT,right);if(b-a<Math.min(9,cw*.7))continue;
      if(cw>=66)text(nameOf(rows[c]),(a+b)/2,TOP-10,'center',11.5);else text(nameOf(rows[c]),(a+b)/2,TOP-6,'left',Math.min(11.5,cw*.9),INK,-Math.PI/2);
    }
    g.save();g.beginPath();g.rect(0,0,right,bottom);g.clip();
    let start=0;
    for(let k=1;k<=n;k++){
      const before=groupOf(rows[k-1],order);
      if(k<n&&groupOf(rows[k],order)===before&&majorOf(rows[k],order)===majorOf(rows[k-1],order))continue;
      // A group's rule runs from its first row's cells to its last column.
      if(k<n){
        const strong=majorOf(rows[k],order)!==majorOf(rows[k-1],order),colour=strong?'#111820':'#7d8894',w=strong?1.6:.8,gap=cw>=60?2:.5;
        const px=colX(k)-gap,py=rowY(k)-gap;
        if(px>LEFT&&px<right&&py>TOP)line(px,TOP,px,Math.min(bottom,py),colour,w);
        if(py>TOP&&py<bottom&&px<right)line(Math.max(LEFT,px),py,right,py,colour,w);
      }
      const major=majorOf(rows[k-1],order),label=`${before}${major&&major!=='none'?` ${major}`:''}`;
      if(ch<8.5){const a=inside(rowY(start),TOP,bottom),b=inside(rowY(k),TOP,bottom);if(b-a>=9)text(label,LEFT-8,(a+b)/2,'right',10.5);}
      if(cw<9){const a=inside(colX(start),LEFT,right),b=inside(colX(k),LEFT,right);if(b-a>=9)text(label,(a+b)/2,TOP-6,'left',10.5,INK,-Math.PI/2);}
      start=k;
    }
    g.restore();
    // Axes of the cells once their ticks fit: frequency and time are the same for all of them.
    const fHigh=table?table.freq_top_mhz-(first-.5)*table.channel_width_mhz:0,fLow=table?table.freq_top_mhz-(stop-.5)*table.channel_width_mhz:1;
    const [lo,hi]=range,gap=cw>=60?4:1;
    if(table&&ticks){
      const values=kind==='1d'?valueTicks(quantity,range,Math.floor(ch/20)):roundTicks(fLow,fHigh,Math.floor((ch-gap)/20));
      for(let r=r0;r<=r1;r++)for(const v of values){
        const at=(ch-gap)*(kind==='1d'?(hi-v)/(hi-lo):(fHigh-v)/(fHigh-fLow)),py=rowY(r)+at;
        // The last tick of one cell and the first of the next would share a place.
        if(py<TOP+3||py>bottom-3||kind==='1d'&&(at<5||at>ch-gap-5))continue;
        line(LEFT-4,py,LEFT,py);text(kind==='1d'?tickText(quantity,v):frequencyLabel(v),LEFT-6,py,'right',9.5,SOFT);
      }
      text(kind==='1d'?TITLES[quantity][scale==='pair'?1:0].replace(' of the pair',''):'Frequency (MHz)',LEFT-42,TOP+plot.height/2,'center',10,SOFT,-Math.PI/2);
    }
    if(table&&cw>=110){
      const times=kind==='2d'?spacedTimeTicks(axes.t0,axes.t1,cw-gap,zone):roundTicks(fLow,fHigh,Math.floor((cw-gap)/42));
      for(let c=c0;c<=c1;c++)for(const v of times){
        const px=colX(c)+(cw-gap)*(kind==='2d'?(v-axes.t0)/(axes.t1-axes.t0):(v-fLow)/(fHigh-fLow));if(px<LEFT+2||px>right-2)continue;
        line(px,bottom,px,bottom+4);
        const s=kind==='2d'?clock(v,zone):frequencyLabel(v),near=(px-colX(c))/(cw-gap);
        text(s,px,bottom+11,near<.08?'left':near>.92?'right':'center',9.5,SOFT);
      }
    }
    if(table)text(kind==='2d'?`${cw>=110?'':'In each cell: '}time${cw>=110?'':` →, ${hours} h`} (${zone==='UTC'?'UTC':'OVRO local'})${ticks?'':` · frequency ↑, ${fLow.toFixed(1)} to ${fHigh.toFixed(1)} MHz`}`
      :`${cw>=110?'':'In each cell: '}frequency${cw>=110?'':` →, ${fLow.toFixed(1)} to ${fHigh.toFixed(1)}`} (MHz)${ticks?'':` · ${tickText(quantity,lo)} to ${tickText(quantity,hi)} ↑, ${TITLES[quantity][scale==='pair'?1:0]}`}`,LEFT+plot.width/2,bottom+28,'center',11,SOFT);
    // One scale for every cell.
    if(kind==='2d'){
      const bh=Math.min(360,plot.height*.7),bx=right+16,by=TOP+(plot.height-bh)/2,colours=palette.length-2,bar=g.createLinearGradient(0,by+bh,0,by);
      for(let k=0;k<=32;k++){const w=palette[Math.min(colours-1,Math.round(k/32*(colours-1)))];bar.addColorStop(k/32,`rgb(${w&255},${w>>8&255},${w>>16&255})`);}
      g.fillStyle=bar;g.fillRect(bx,by,13,bh);g.strokeStyle=RULE;g.lineWidth=.8;g.strokeRect(bx,by,13,bh);
      for(const v of valueTicks(quantity,range,8)){const py=by+bh*(hi-v)/(hi-lo);line(bx+13,py,bx+17,py);text(tickText(quantity,v),bx+20,py,'left',10,INK);}
      text(TITLES[quantity][scale==='pair'?1:0],bx+56,by+bh/2,'center',10.5,INK,-Math.PI/2);
    }
  };
  const pending=useRef(0),latest=useRef(paint);latest.current=paint;
  redraw.current=()=>{if(!pending.current)pending.current=requestAnimationFrame(()=>{pending.current=0;latest.current();});};
  useLayoutEffect(()=>{redraw.current();});
  useEffect(()=>()=>cancelAnimationFrame(pending.current),[]);

  // -- pointer, wheel and keys ------------------------------------------------
  const [hit,setHit]=useState<Hit|null>(null),drag=useRef<{x:number;y:number;place:MapPlace;moved:boolean}|null>(null),[dragging,setDragging]=useState(false);
  const pointOf=(e:{clientX:number;clientY:number})=>{const r=canvas.current!.getBoundingClientRect();return {x:e.clientX-r.left-LEFT,y:e.clientY-r.top-TOP};};
  const zoomBy=(factor:number,px=plot.width/2,py=plot.height/2)=>setPlace(p=>zoomAt(frameOf(n,plot.width,plot.height,p),p,factor,px,py,most));
  // From the whole array the buttons zoom to the middle of the triangle, which is on its diagonal's upper right.
  const press=(factor:number)=>place.zoom===1&&factor>1?zoomBy(factor,plot.width*.62,plot.height*.38):zoomBy(factor);
  const wheel=useRef((_:WheelEvent)=>{});
  wheel.current=e=>{
    const p=pointOf(e);if(p.x<0||p.y<0||p.x>plot.width||p.y>plot.height)return;
    // Zoomed out fully, the wheel scrolls the page again.
    if(place.zoom<=1&&e.deltaY>0)return;
    e.preventDefault();setHit(null);
    const pixels=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?plot.height:1);
    zoomBy(Math.exp(-Math.max(-240,Math.min(240,pixels))*(e.ctrlKey?.01:.0022)),p.x,p.y);
  };
  useEffect(()=>{const el=canvas.current!,f=(e:WheelEvent)=>wheel.current(e);el.addEventListener('wheel',f,{passive:false});return()=>el.removeEventListener('wheel',f);},[]);
  const move=(dx:number,dy:number)=>setPlace(p=>{const f=frameOf(n,plot.width,plot.height,{...p,x:frame.x+dx,y:frame.y+dy});return {zoom:p.zoom,x:f.x,y:f.y};});
  const keys=(e:React.KeyboardEvent)=>{
    const step=.25,act:Record<string,()=>void>={'+':()=>press(1.6),'=':()=>press(1.6),'-':()=>press(1/1.6),'0':()=>setPlace({zoom:1,x:0,y:0}),
      ArrowLeft:()=>move(-plot.width*step,0),ArrowRight:()=>move(plot.width*step,0),ArrowUp:()=>move(0,-plot.height*step),ArrowDown:()=>move(0,plot.height*step)};
    if(act[e.key]&&!e.metaKey&&!e.ctrlKey){e.preventDefault();act[e.key]();}
  };
  const busy=!!store?.busy||!table&&!tableError,ready=!!store&&store.ready;
  useEffect(()=>{onReady?.(ready);},[ready]);
  const error=version||tableError||store?.error||'';
  useEffect(()=>{onError?.(error);},[error]);
  useEffect(()=>()=>onError?.(''),[]);

  // -- the line under the pointer ----------------------------------------------
  const readout=()=>{
    if(!hit||!table)return null;
    const a=rows[hit.row],b=rows[hit.col],auto=hit.row===hit.col,fx=(hit.x+frame.x)/frame.cw-hit.col,fy=(hit.y+frame.y)/frame.ch-hit.row;
    const lines=[auto?`${nameOf(a)} · autocorrelation`:`${nameOf(a)} × ${nameOf(b)}`,auto?wiringLabel(a):`${baselineLabel(b,a)}`];
    if(!known(hit))return [...lines,'Not recorded in this window'];
    const id=idOf(hit),sheets=sheetsOf(id),units=quantity==='phase'?'rad':quantityUnits(quantity);
    const say=(code:number,channel:number,t:number|null)=>{
      const v=valueOf(quantity,code,conjugate(hit));
      lines.push(`${(table.freq_top_mhz-channel*table.channel_width_mhz).toFixed(3)} MHz${t===null?'':` · ${clock(t,zone,true)} ${zone==='UTC'?'UTC':'OVRO local'}`}`,
        v===null?'No data':`${quantity==='amp'?`|V| ${v.toPrecision(3)} ${units} · ${(10*Math.log10(v)).toFixed(1)} dB`:quantity==='phase'?`${v.toFixed(2)} rad`:`${v.toPrecision(3)} ${units}`}`);
    };
    if(!sheets.length)return [...lines,'Loading…'];
    if(kind==='1d'){
      const s=sourceOf(sheets);if(!s)return [...lines,'Loading…'];
      const c=stop-fx*(stop-first)-.5;let k=0;s.channels.forEach((v,i)=>{if(Math.abs(v-c)<Math.abs(s.channels[k]-c))k=i;});
      const sh=sheets[s.sheet[k]];say(sh.data[sh.slots.get(id)!*sh.stride+s.offset[k]],s.channels[k],mean?null:s.time);
      if(mean)lines.push(`mean of ${s.integrations} integrations`);
      return lines;
    }
    const W=512,l=cellLookup(sheets,axes,saved,W,W,Math.min(W-1,Math.floor(fx*W)),Math.min(W-1,Math.floor(fx*W))+1,Math.min(W-1,Math.floor(fy*W)),Math.min(W-1,Math.floor(fy*W))+1);
    if(l.sheet[0]===255)return [...lines,'No integration saved then'];
    if(!l.sheet[0])return [...lines,'Loading…'];
    const sh=sheets[l.sheet[0]-1],T=sh.times.length;say(sh.data[sh.slots.get(id)!*sh.stride+l.offset[0]],sh.channels[Math.floor(l.offset[0]/T)],sh.times[l.offset[0]%T]);
    return lines;
  };
  const tip=dragging?null:readout(),pairs=n*(n-1)/2;
  const shownSource=kind==='1d'&&store&&cells.length?(()=>{const c=cells.find(known);return c?sourceOf(sheetsOf(idOf(c))):null;})():null;
  const resolution=!table?'':kind==='2d'?`Drawn: ${nth(2**need.b)} integration, ${nth(2**need.a)} channel, for the size of these cells`
    :mean?`Mean of ${shownSource?.integrations??'…'} integrations of the ${hours} h window, ${nth(2**need.a)} channel`:`One integration${shownSource?`, ${clock(shownSource.time,zone,true)}`:''}, ${nth(2**need.a)} channel`;
  const choice=<T extends string>(label:string,value:T,set:(v:T)=>void,options:[T,string][])=><div className="pair-map-choice" role="group" aria-label={label}><span>{label}</span>
    {options.map(([v,l])=><button key={v} aria-pressed={v===value} onClick={()=>set(v)}>{l}</button>)}</div>;
  return <div className="pair-map" data-kind={kind} data-ready={ready} data-busy={busy}>
    <div className="pair-map-tools">
      {choice('Cells',kind,setKind,[['2d','2D waterfalls'],['1d','1D spectra']])}
      {kind==='1d'&&choice('Spectrum',statistic,setStatistic,[['latest','Latest integration'],['mean',`Mean of ${hours} h`]])}
      {quantity!=='phase'&&choice('Scale',scale,setScale,[['pair','Each pair to its median'],['absolute','Absolute']])}
      {choice('Order',order,setOrder,[['pol','Pol, then station'],['snap','SNAP']])}
      <div className="pair-map-zoom" role="group" aria-label="Zoom"><button aria-label="Zoom out" disabled={place.zoom<=1} onClick={()=>press(1/1.6)}>−</button><output>{place.zoom<10?place.zoom.toFixed(1):Math.round(place.zoom)}×</output>
        <button aria-label="Zoom in" disabled={place.zoom>=most} onClick={()=>press(1.6)}>+</button><button disabled={place.zoom===1} onClick={()=>setPlace({zoom:1,x:0,y:0})}>Whole array</button></div>
    </div>
    <p className="pair-map-status" role="status">{error?<>{error} <button onClick={()=>{store?.retryNow();refresh();}}>Try again</button></>
      :<>V(row, column) · {n} inputs, {pairs.toLocaleString('en-US')} pairs, autocorrelations on the diagonal · {processingText(processingOf(reference,!!selection.night,selection.nightEstimator as NightEstimator|undefined))}{table?` · ${clock(from,zone,true)} to ${clock(to,zone,true)} ${zone==='UTC'?'UTC':'OVRO local'}`:''} · {busy?'loading…':resolution}</>}</p>
    {table?.window_note&&<p className="pair-map-status">{table.window_note}</p>}
    <div ref={box} className={`pair-map-figure${dragging?' dragging':''}`} style={{height:size.height||undefined}}>
      <canvas ref={canvas} tabIndex={0} role="img" aria-label={`All pairs, ${n} inputs, ${quantity}, ${kind==='2d'?'waterfalls':'spectra'}. Plus and minus zoom, arrow keys move, 0 shows the whole array.`}
        style={{width:size.width,height:size.height}} onKeyDown={keys}
        onPointerDown={e=>{if(e.button)return;drag.current={x:e.clientX,y:e.clientY,place:{...place,x:frame.x,y:frame.y},moved:false};e.currentTarget.setPointerCapture(e.pointerId);}}
        onPointerMove={e=>{
          const d=drag.current;
          if(d){const dx=e.clientX-d.x,dy=e.clientY-d.y;if(!d.moved&&Math.hypot(dx,dy)<4)return;d.moved=true;setDragging(true);
            const f=frameOf(n,plot.width,plot.height,{zoom:d.place.zoom,x:d.place.x-dx,y:d.place.y-dy});setPlace({zoom:d.place.zoom,x:f.x,y:f.y});return;}
          const p=pointOf(e),c=cellAt(frame,p.x,p.y);setHit(c?{...c,...p}:null);
        }}
        onPointerUp={e=>{const d=drag.current;drag.current=null;setDragging(false);if(!d||d.moved)return;const p=pointOf(e),c=cellAt(frame,p.x,p.y);if(c&&known(c)&&table)onOpen({a:rows[c.row],b:rows[c.col],kind,statistic,table});}}
        onPointerCancel={()=>{drag.current=null;setDragging(false);}} onPointerLeave={()=>setHit(null)}/>
      {tip&&hit&&<div className="pair-map-tip" style={{left:Math.min(size.width-250,hit.x+LEFT+16),top:hit.y+TOP>size.height-120?hit.y+TOP-104:hit.y+TOP+16}}>{tip.map((l,k)=>k?<span key={k}>{l}</span>:<strong key={k}>{l}</strong>)}</div>}
    </div>
    <p className="pair-map-note">Each pixel is one saved channel of one saved integration; nothing is averaged{mean?', except the window mean you chose':''}. Scroll or use + and − to zoom, drag to move, click a cell for its full plot with every channel.</p>
  </div>;
}
