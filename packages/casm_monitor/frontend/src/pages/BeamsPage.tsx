import {useEffect,useId,useMemo,useRef,useState} from 'react';
import {useCachedResource,useTabState} from '../components/CachedResource';
import {InlinePlot,RangeGesture,usePlotRange} from '../components/PlotRange';
import {FigureZoom} from '../components/FigureZoom';
import {BeamLightCurves,beamTicks,beamZone,beamTimeBin,beamOverviewBin,type BeamCurveData} from '../components/BeamLightCurves';
import {BeamSkyStatus,type BeamSun} from '../components/BeamSkyStatus';
import {BeamSunMarker,type SolarPassage} from '../components/BeamSunMarker';
import {useDelayedBusy,usePreparedView} from '../components/RefreshState';
import {DynamicReadout,Pointer} from '../components/vis/DynamicHover';
import {niceTicks} from '../components/vis/PlotTicks';
import type {PlotRange} from '../components/plotRange';
import '../beams.css';
import {requestWithDeadline} from '../lib/monitorApi';

type Beam={series:string;display_key?:string;beam:string;host:string;observation:string;observations?:{observation:string;series:string;first:number|null;last:number|null;parts:number}[];active:boolean;first:number|null;last:number|null;parts:number;window?:string[]|null;order_basis?:string|null;alt_deg?:number;az_deg?:number;solar_passages?:SolarPassage[];solar_model_day?:string;fwhm_az_deg?:number|null;fwhm_alt_deg?:number|null};
type Catalog={enabled:boolean;status:string;series:Beam[];window:number[];today?:{date:string;start:number;end:number;zone:string};checked?:number;hosts:Record<string,string[]>;pending_parts:number;sun?:BeamSun|null};
type Plot=BeamCurveData&{message?:string;image:string;values:string;width:number;height:number;limits:number[];scale:string;preview_dt:number;display_dt:number;normalisers:(number|null)[];value_label?:string;normalisation_notice?:string|null;colour_stops?:{offset:number;color:string}[]};
type Choices={start:number;end:number;statistic:string;scale:string;zone:string;timeBin:number};
const stamp=(t:number,zone:string)=>new Intl.DateTimeFormat('en-GB',{timeZone:zone,month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(t*1000));
const title=(b:Beam)=>b.beam==='IB'?'IB · Incoherent beam':`CB ${b.beam}`;
const hoverCache=new Map<string,Float32Array>();
type PreparedBeam={plot:Plot;range:PlotRange;zone:string;statistic:string;scale:string};
const beamImages=(v:PreparedBeam)=>v.plot.status==='ok'?[v.plot.image]:[];
const beamWidth=(beam:Beam)=><p className="beam-fwhm" title="Full width at half maximum of the band-averaged array model along azimuthal and altitude cuts. Azimuthal width is on sky. The element beam is not included.">{beam.beam==='IB'?'FWHM: IB element beam not characterised':`FWHM: ${beam.fwhm_az_deg!=null?beam.fwhm_az_deg.toFixed(1)+'° az':'az unavailable'} × ${beam.fwhm_alt_deg!=null?beam.fwhm_alt_deg.toFixed(1)+'° alt':'alt unavailable'}`}</p>;

type Sky={sun?:BeamSun|null;serverTime:number};
function BeamPlot({beam,choices,sky}:{beam:Beam;choices:Choices;sky:Sky}){
  const {start,end,statistic:requestedStatistic,scale:requestedScale,zone:requestedZone}=choices;
  const full:PlotRange=[start,end,390.6402587890625,484.3902587890625];
  const nav=usePlotRange(full,(beam.display_key??beam.series)+'/'+requestedStatistic+'/'+requestedScale);
  const [rx0,rx1,ry0,ry1]=nav.range;
  const timeBin=nav.changed?Math.min(choices.timeBin,beamTimeBin(rx1-rx0)):choices.timeBin;
  const query=new URLSearchParams({series:beam.series,t0:String(rx0),t1:String(rx1),f0:String(ry0),f1:String(ry1),time_bin:String(timeBin),statistic:requestedStatistic,scale:requestedScale,v:`${beam.last??0}/${beam.parts}`});
  const {data:loaded,error,busy}=useCachedResource<Plot>('/api/beams/plot?'+query,60000,{maxAge:300000,debounce:nav.changed?80:0});
  // Exactly as in Visibilities, keep a complete snapshot until the replacement
  // raster has decoded. Never put new coordinates or hover metadata on old pixels.
  const candidate=useMemo<PreparedBeam|null>(()=>loaded?{plot:loaded,range:[rx0,rx1,ry0,ry1],zone:requestedZone,statistic:requestedStatistic,scale:requestedScale}:null,
    [loaded,rx0,rx1,ry0,ry1,requestedZone,requestedStatistic,requestedScale]);
  const {shown,preparing,error:imageError}=usePreparedView(candidate,beamImages);
  const data=shown?.plot??null,[x0,x1,y0,y1]=shown?.range??nav.range;
  const zone=shown?.zone??requestedZone,statistic=shown?.statistic??requestedStatistic,scale=shown?.scale??requestedScale;
  const colourLabel=data?.value_label??(scale==='relative'?'Normalised channel power':'Power (counts)');
  const updating=useDelayedBusy(busy||preparing),failure=error||imageError;
  const [pointer,setPointer]=useState<Pointer|null>(null),[values,setValues]=useState<{id:string;array:Float32Array}|null>(null),[hoverError,setHoverError]=useState('');
  const svg=useRef<SVGSVGElement>(null),clip=useId().replace(/:/g,'');
  const active=!!pointer;
  useEffect(()=>{
    if(!active||data?.status!=='ok')return;
    const saved=hoverCache.get(data.id);if(saved){setValues({id:data.id,array:saved});return;}
    const abort=new AbortController();setHoverError('');
    requestWithDeadline(data.values,{signal:abort.signal},async r=>{if(!r.ok)throw new Error('Values expired; reset to refresh');return r.arrayBuffer();}).then(buf=>{
      if(buf.byteLength!==data.width*data.height*4)throw new Error('Invalid preview dimensions');
      const a=new Float32Array(buf);hoverCache.set(data.id,a);
      while([...hoverCache.values()].reduce((n,v)=>n+v.byteLength,0)>32*1024**2)hoverCache.delete(hoverCache.keys().next().value!);
      setValues({id:data.id,array:a});
    }).catch(e=>{if(e.name!=='AbortError')setHoverError(e.message);});
    return()=>abort.abort();
  },[active,data?.id]);
  const W=760,H=360,L=65,T=20,PW=590,PH=260;
  const x=(v:number)=>L+(v-x0)/(x1-x0)*PW,y=(v:number)=>T+(y1-v)/(y1-y0)*PH;
  let ht=x0,hf=y1,hv:number|null=null;
  if(pointer&&data?.status==='ok'){
    ht=x0+pointer.x*(x1-x0);hf=y1-pointer.y*(y1-y0);
    const col=Math.floor((ht-data.t0)/(data.t1-data.t0)*data.width),step=data.freq.length>1?data.freq[0]-data.freq[1]:.244140625;
    const channel=Math.round((data.freq[0]-hf)/step);
    if(col>=0&&col<data.width&&channel>=0&&channel<data.height){
      ht=data.t0+(col+.5)*(data.t1-data.t0)/data.width;hf=data.freq[channel];
      const v=values?.id===data.id?values.array[col*data.height+channel]:NaN;
      const norm=data.normalisers?.[channel];
      hv=Number.isFinite(v)?((data.scale??scale)==='relative'?(norm!==null&&norm>0?v/norm:null):v):null;
    }
  }
  return <div className="beam-plot" data-range={[x0,x1,y0,y1].join(',')} data-requested-range={nav.range.join(',')} data-plot-id={data?.id} data-display-bin={data?.status==='ok'?data.display_dt:undefined} aria-busy={busy||preparing}>
    {beam.beam!=='IB'&&<BeamSunMarker beam={beam} {...sky} zone={zone} start={x0} end={x1}/>}
    <svg ref={svg} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${title(beam)} power waterfall`}
      onPointerLeave={()=>setPointer(null)} onPointerMove={e=>{
        if(e.buttons){setPointer(null);return;}
        const r=e.currentTarget.getBoundingClientRect(),px=(e.clientX-r.left)/r.width*W,py=(e.clientY-r.top)/r.height*H;
        setPointer(px<L||px>L+PW||py<T||py>T+PH?null:{x:(px-L)/PW,y:(py-T)/PH,clientX:e.clientX,clientY:e.clientY,target:e.currentTarget as unknown as HTMLElement});
      }}>
      <defs><clipPath id={clip}><rect x={L} y={T} width={PW} height={PH}/></clipPath>
        <linearGradient id={clip+'bar'} x1="0" y1="1" x2="0" y2="0">{data?.colour_stops?data.colour_stops.map(s=><stop key={s.offset} offset={s.offset} stopColor={s.color}/>):<><stop offset="0" stopColor="#440154"/><stop offset=".25" stopColor="#3b528b"/><stop offset=".5" stopColor="#21918c"/><stop offset=".75" stopColor="#5ec962"/><stop offset="1" stopColor="#fde725"/></>}</linearGradient>
      </defs>
      <rect width={W} height={H} fill="white"/>
      <rect x={L} y={T} width={PW} height={PH} fill="#edf0f3"/>
      {data?.status==='ok'&&<g clipPath={`url(#${clip})`}><image href={data.image} x={x(data.t0)} y={y(data.extent[1])} width={x(data.t1)-x(data.t0)} height={y(data.extent[0])-y(data.extent[1])} preserveAspectRatio="none" style={{imageRendering:'pixelated'}}/></g>}
      <rect x={L} y={T} width={PW} height={PH} fill="none" stroke="#555"/>
      {beamTicks(x0,x1,zone,PW).map(v=><g key={v.time}><path d={`M ${x(v.time)} ${T+PH} v 5`} stroke="#555"/><text x={x(v.time)} y={T+PH+22} textAnchor="middle" fontSize="12">{v.label}</text></g>)}
      {niceTicks(y0,y1,6).map(v=><g key={v}><path d={`M ${L-5} ${y(v)} h 5`} stroke="#555"/><text x={L-9} y={y(v)+4} textAnchor="end" fontSize="13">{Number(v.toPrecision(5))}</text></g>)}
      <text x={L+PW/2} y={H-15} textAnchor="middle" fontSize="14">Time ({beamZone(zone,x0,x1)})</text>
      <text transform={`translate(18 ${T+PH/2}) rotate(-90)`} textAnchor="middle" fontSize="14">Frequency (MHz)</text>
      {data?.status==='ok'?<><rect x={665} y={T} width={14} height={PH} fill={`url(#${clip}bar)`}/>
        {[0,.25,.5,.75,1].map(f=><g key={f} data-colour-tick><path d={`M 679 ${T+(1-f)*PH} h 5`} stroke="#555"/><text x={686} y={T+(1-f)*PH+4} fontSize="11">{Number((data.limits[0]+f*(data.limits[1]-data.limits[0])).toPrecision(4))}</text></g>)}
        <text transform={`translate(748 ${T+PH/2}) rotate(-90)`} textAnchor="middle" fontSize="12">{colourLabel}</text></>:
        <text x={L+PW/2} y={T+PH/2} textAnchor="middle" fontSize="15">{failure||data?.message||'Loading preview…'}</text>}
    </svg>
    <RangeGesture target={svg} region={[L/W,T/H,PW/W,PH/H]} nav={{...nav,range:[x0,x1,y0,y1]}} onStart={()=>setPointer(null)}/>
    <DynamicReadout pointer={pointer} time={ht} freq={hf} value={hv} label={colourLabel} zone={zone}
      message={data?.status==='ok'&&values?.id!==data.id?(hoverError||'Loading values…'):undefined}/>
    <p className="beam-resolution">{data?.status==='ok'?`Display bins ${Math.max(data.preview_dt,data.display_dt).toPrecision(3)} s × 0.2441 MHz. Grey: missing or undefined data.`:'Previews appear after a complete raw part is read.'}</p>
    {data?.normalisation_notice&&<p className="beam-resolution" role="status">{data.normalisation_notice}</p>}
    {data?.status==='ok'&&(failure||updating)&&<span className="beam-update" role="status">{failure?'Update unavailable · showing the saved plot.':'Updating…'}</span>}
    {data?.status==='ok'&&data.channel_curves&&<BeamLightCurves plot={data} series={beam.series} statistic={statistic} zone={zone}/>}
  </div>;
}

function BeamCard({beam,choices,status,sky,eager}:{beam:Beam;choices:Choices;status:string;sky:Sky;eager:boolean}){
  const ref=useRef<HTMLElement>(null),[visible,setVisible]=useState(eager),[expanded,setExpanded]=useState<{beam:Beam;choices:Choices}|null>(null);
  // A long IB history must not pad or repeatedly invalidate shorter CB plots.
  const start=Math.max(choices.start,beam.first??choices.start),end=Math.min(choices.end,beam.last??choices.end);
  const covered=start<end?{...choices,start,end}:choices;
  // Start the first row immediately: IntersectionObserver may wait for an idle
  // frame for about a second even when these cards are already on screen.
  useEffect(()=>{if(eager){setVisible(true);return;}const observer=new IntersectionObserver(rows=>{if(rows.some(r=>r.isIntersecting)){setVisible(true);observer.disconnect();}},{rootMargin:'400px'});if(ref.current)observer.observe(ref.current);return()=>observer.disconnect();},[eager]);
  return <article ref={ref} className={`beam-card${beam.beam==='IB'?' beam-ib':''}`} data-beam={beam.beam} data-series={beam.series}>
    <header><h3>{title(beam)}{beam.beam!=='IB'&&<span className="beam-pointing">{Number.isFinite(beam.alt_deg)&&Number.isFinite(beam.az_deg)?` · Alt ${beam.alt_deg!.toFixed(1)}° · Az ${beam.az_deg!.toFixed(1)}°`:' · Pointing unavailable'}</span>}</h3><small>{beam.active?(status==='recording'?'Recording':'Last seen recording'):'Cached history'} · {beam.host}</small></header>
    {beamWidth(beam)}
    <p className="beam-window">{beam.window?`File retention window: ${beam.window.map(s=>stamp(Date.parse(s)/1000,choices.zone)).join(' – ')}`:beam.beam==='IB'?'Incoherent beam power':'File retention: no window scheduled today'}{beam.last&&` · Latest ${stamp(beam.last,choices.zone)}`}</p>
    {visible?<InlinePlot onExpand={()=>setExpanded({beam,choices:covered})}><BeamPlot beam={beam} choices={covered} sky={sky}/></InlinePlot>:<div className="beam-placeholder">Loading preview…</div>}
    {expanded&&<FigureZoom title={title(beam)} onClose={()=>setExpanded(null)}>{beamWidth(expanded.beam)}<BeamPlot beam={expanded.beam} choices={expanded.choices} sky={sky}/></FigureZoom>}
  </article>;
}

export default function BeamsPage(){
  const [interval,setInterval]=useTabState<number|'available'|'today'>('beams.interval','today'),[zone,setZone]=useTabState('beams.zone','America/Los_Angeles');
  const [statistic,setStatistic]=useTabState('beams.statistic','mean'),[scale,setScale]=useTabState('beams.scale','relative');
  // Fetch metadata for retained history once, so choosing a short interval
  // cannot hide the evidence needed to offer a longer one.
  const {data,error,refresh,updating}=useCachedResource<Catalog>('/api/beams?hours=720&combine=true',60000,{maxAge:30000});
  const active=data?.series.filter(b=>b.active)??[];
  const shown=data?.series??[];
  const cached=shown.filter(b=>b.parts>0&&b.first!==null&&b.last!==null&&b.last>b.first);
  const available=cached.length?[Math.min(...cached.map(b=>b.first!)),Math.max(...cached.map(b=>b.last!))]:null;
  const rollingEnd=Math.floor((data?.window?.[1]??Date.now()/1000)/300)*300;
  const today=data?.today;
  const hasToday=!!today&&cached.some(b=>b.last!>today.start&&b.first!<today.end);
  const intervals: [number,string][]=[[1,'1 h'],[6,'6 h'],[24,'24 h'],[48,'48 h'],[168,'Week'],[720,'Month']];
  const offered=intervals.filter(([h])=>available&&available[1]-available[0]>=h*3600&&available[1]>rollingEnd-h*3600&&available[0]<rollingEnd);
  const selected=interval==='today'?(hasToday?'today':'available'):interval==='available'||!offered.some(([h])=>h===interval)?'available':interval;
  // Preserve the Today preference while awaiting the first data of a new day.
  // An explicitly chosen All available data view remains selected on refresh.
  useEffect(()=>{if(data&&typeof interval==='number'&&selected!==interval)setInterval('today');},[data,selected,interval,setInterval]);
  // Check the lightweight catalog before mounting any plot. Historical series
  // can still be present when all writers have stopped; do not render them.
  if(data?.enabled&&data.status==='idle')return <div className="workspace-page beams-page">
    <div className="page-heading"><h2>Beams</h2><button onClick={refresh}>Refresh</button></div>
    <p className="beams-banner" role="status">No beams are dumped at the moment.</p>
    {error&&<p role="alert">Cannot check beam recording: {error}</p>}
  </div>;
  const [start,end]=selected==='available'?(available??[rollingEnd-300,rollingEnd]):selected==='today'?[today!.start,Math.min(today!.end,data!.window[1])]:[rollingEnd-selected*3600,rollingEnd];
  const choices={start,end,statistic,scale,zone,timeBin:beamOverviewBin(end-start)};
  const visible=selected==='available'?shown:shown.filter(b=>b.active||(b.last!==null&&b.first!==null&&b.last>start&&b.first<end));
  const selection=selected==='today'?`today/${today!.date}`:selected;
  return <div className="workspace-page beams-page">
    <div className="page-heading"><h2>Beams</h2><span>{updating?'Updating…':'Completed parts · automatic updates'}</span></div>
    {data?.enabled&&<BeamSkyStatus serverTime={data.window[1]} sun={data.sun} zone={zone}/>}
    <section className="beams-controls" aria-label="Beam display controls">
      {available&&<div role="tablist" aria-label="Beam interval">{hasToday&&<button role="tab" aria-selected={selected==='today'} onClick={()=>setInterval('today')} title={`Data from local midnight on ${today!.date} at OVRO`}>Today</button>}<button role="tab" aria-selected={selected==='available'} onClick={()=>setInterval('available')}>All available data</button>{offered.map(([n,label])=><button key={n} role="tab" aria-selected={selected===n} onClick={()=>setInterval(n)}>{label}</button>)}</div>}
      <label>Power <select aria-label="Beam power statistic" value={statistic} onChange={e=>setStatistic(e.target.value)}><option value="mean">Average</option><option value="peak">Peak</option></select></label>
      <label>Colour <select aria-label="Beam colour scale" value={scale} onChange={e=>setScale(e.target.value)}><option value="relative">Normalised</option><option value="raw">Raw power</option></select></label>
      <div role="group" aria-label="Beam timezone" className="beams-timezone"><button aria-pressed={zone==='America/Los_Angeles'} onClick={()=>setZone('America/Los_Angeles')}>Local ({beamZone('America/Los_Angeles',start,end)})</button><button aria-pressed={zone==='UTC'} onClick={()=>setZone('UTC')}>UTC</button></div>
      <button onClick={refresh}>Refresh</button>
    </section>
    {error&&<p role="alert">Cannot check beam previews: {error}</p>}
    {!data&&!error&&<p role="status">Checking beam recording…</p>}
    {data&&!data.enabled&&<p role="status">Beams preview is switched off.</p>}
    {data?.enabled&&<>
      {data.status==='unknown'&&<p className="beams-banner" role="status">Current beam recording status unavailable. Showing saved previews where available.</p>}
      {!!Object.keys(data.hosts??{}).length&&<p role="status">Could not verify {Object.keys(data.hosts).join(', ')}. Other nodes remain visible.</p>}
      {data.status==='recording'&&<p className="beams-summary">{active.filter(b=>b.beam!=='IB').length} coherent beams{active.some(b=>b.beam==='IB')?' + IB':''} · CBs in solar-passage order · {data.pending_parts} available parts awaiting preview</p>}
      <div className="beams-grid">{visible.map((b,i)=><BeamCard key={`${b.display_key??b.series}/${selection}/${zone}/${statistic}/${scale}`} beam={b} choices={choices} status={data.status} sky={{sun:data.sun,serverTime:data.window[1]}} eager={i<3}/>)}</div>
    </>}
  </div>;
}
