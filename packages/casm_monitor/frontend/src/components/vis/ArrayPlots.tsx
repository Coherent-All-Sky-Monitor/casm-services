import { useEffect, useId, useMemo, useRef, useState } from "react";
import { frequencyLabel, niceTicks, spacedTimeTicks } from "./PlotTicks";
import {PowerScale,powerValue,powerLabel} from '../powerScale';
import {Pointer,pointerAt,TileReadout} from './DynamicHover';
import {RangeGesture,usePlotRange} from '../PlotRange';
import {StripCanvas,StripReadout} from './StripRaster';
import type {StripPanel} from './useStripWaterfalls';
import {sampledRaster} from '../../lib/visibilityStrips';
import {clock} from './clockFormat';
import type {ReferenceAltitude} from './processingTitles';
import {ElevationStrip} from './ElevationStrip';
import {rasterPlace} from './rasterPlace';
import {elevationLines,stripHeight,SKY_SOURCES} from './skyEvents';
import type {SkyEvents,SkySource} from './skyEvents';
import type {CodeScale} from '../../lib/spectrumCodes';
import {baselineComponents,baselineDescription,baselineMetres} from './baselineGeometry';
import {boards,isProvisional} from './provisionalInputs';

export type Quantity = "amp" | "real" | "imag" | "phase";
/** `provisional`: a provisional-layout input; `station` is its full label, `antenna` is no antenna number and `position_enu_m` is null. */
export type Antenna = {packet_idx:number; antenna:number; station:string; position_enu_m:number[]; snap?:number|null; slot?:string|null; adc?:number|null; beamforming?:boolean|null;
  provisional?:boolean; label?:string; plank?:string|null; pol?:string|null};
export function wiringLabel(a:Antenna) {return `SNAP ${a.snap??'?'} · SLOT ${a.slot??'?'} · ADC ${a.adc??'?'}`;}
export function BaselineLabel({antenna,reference}:{antenna:Antenna;reference:Antenna|undefined}){
  if(antenna.packet_idx===reference?.packet_idx||antenna.provisional)return null;
  const b=baselineComponents(antenna,reference);
  return <small className="baseline-label" title={baselineDescription(antenna,reference)} data-reference={reference?.packet_idx}>
    <span>NS {baselineMetres(b?.ns)} m</span><span>EW {baselineMetres(b?.ew)} m</span>
  </small>;
}
export type Tile = {src:string;scale:string;min:number;max:number;log:boolean;width:number;height:number;time_start?:number;time_end?:number;hover_url?:string};
export type Panel = {input:number;pair:number[];is_auto:boolean;valid_fraction:number;
  /** The quantity asked for, as codes (lib/spectrumCodes.ts). */
  spectra:Partial<Record<Quantity,{latest?:string;mean?:string}>>;images:Partial<Record<Quantity,Tile>>;power_images?:Partial<Record<PowerScale,Tile>>};
export type Snapshot = {native_resolution?:boolean;channel_width_mhz?:number;preview_channel_width_mhz?:number;preview_channels?:number;inputs:Antenna[];default_inputs:number[];membership:{status:string;product_id:string|null};reference_input:number;reference:string;reference_altitude?:ReferenceAltitude;mode:string;panels:Panel[];freq_mhz:number[];t0:number;t1:number;samples:number;integration_s:number;spectrum_codes?:CodeScale;provenance:Record<string,unknown>;
  /** Provisional layout only (rebuiltLines). */
  provisional?:{date?:string|null;note?:string|null;id?:string}|null;positions_note?:string;selection_note?:string;
  not_correlated?:{packet_idx:number;label?:string|null;note:string}[];rewired?:{ts:number;note?:string|null}|null;reindexed?:{ts:number;note?:string|null}|null;frequency_note?:string|null;
  /** Set when many inputs at native resolution cut the rolling window short. */
  window_note?:string};
export const QUANTITIES: [Quantity,string][] = [["amp","|V|"],["real","Real(V)"],["imag","Imag(V)"],["phase","Phase"]];
export function number(v:number|null|undefined) {if(v==null||!Number.isFinite(v))return "N/A";if(v===0)return "0";return Math.abs(v)>=1e4||Math.abs(v)<.01?v.toExponential(1):Number(v.toPrecision(3)).toString();}
export {clock};
export function location(a:Antenna) {const m=/N(\d+)E(\d+)/.exec(a.station??"");return {row:m?Number(m[1]):0,col:m?Number(m[2]):1};}

export function LayoutMap({inputs,selected,reference,mode,onToggle}:{inputs:Antenna[];selected:number[];reference:number;mode:string;onToggle:(p:number)=>void}) {
  if(isProvisional(inputs))return <InputMap inputs={inputs} selected={selected} reference={reference} mode={mode} onToggle={onToggle}/>;
  const rows=[...new Set(inputs.map(a=>location(a).row))].sort((a,b)=>b-a);
  return <div className="array-map" aria-label="Antenna layout. North is up; east is right."><div className="array-map-heading"><span>North ↑</span><span>East →</span></div><div className="array-map-grid"><span/>{[1,2,3,4,5,6].map(c=><span className="map-col" key={c}>E{c}</span>)}{rows.map(row=><div className="array-map-row" key={row}><span className="map-row">N{String(row).padStart(2,"0")}</span>{[1,2,3,4,5,6].map(col=>{const a=inputs.find(i=>location(i).row===row&&location(i).col===col);return a?<button type="button" key={col} aria-pressed={selected.includes(a.packet_idx)} aria-label={`${a.station}, antenna ${a.antenna}`} title={`${a.station} · ant ${a.antenna} · ${a.beamforming===true?'Beamforming':a.beamforming===false?'Wired, outside beamforming':'Membership unknown'} · ${selected.includes(a.packet_idx)?'shown':'hidden'}${mode==='cross'&&a.packet_idx===reference?' · reference':''}`} className={`map-antenna ${a.beamforming?'beamforming':''} ${selected.includes(a.packet_idx)?'selected':''} ${mode==='cross'&&a.packet_idx===reference?'reference':''}`} onClick={()=>onToggle(a.packet_idx)}>{a.antenna}</button>:<span key={col} className="map-empty" title={`N${String(row).padStart(2,"0")}E${col}: no wired antenna`} aria-label={`N${String(row).padStart(2,"0")}E${col}: no wired antenna`}>×</span>;})}</div>)}</div><p>Green: beamforming · blue: other wired · dashed: hidden · × empty</p></div>;
}

const ADCS=[0,1,2,3,4,5,6,7,8,9,10,11];
/** Provisional layout: one row per board (slot and plank), one column per ADC; no positions. */
function InputMap({inputs,selected,reference,mode,onToggle}:{inputs:Antenna[];selected:number[];reference:number;mode:string;onToggle:(p:number)=>void}) {
  return <div className="array-map input-map" aria-label="Correlated inputs by board and ADC. Antenna positions are not assigned.">
    <div className="array-map-heading"><span>Board</span><span>ADC →</span></div>
    <div className="array-map-grid input-map-grid"><span/>{ADCS.map(c=><span className="map-col" key={c}>{c}</span>)}
      {boards(inputs).map(([slot,members])=><div className="array-map-row" key={slot}><span className="map-row" title={`Slot ${slot} · ${members[0]?.plank??'plank unknown'}`}>{slot}<small>{members[0]?.plank??''}</small></span>
        {ADCS.map(adc=>{const a=members.find(m=>m.adc===adc) as Antenna|undefined;const on=!!a&&selected.includes(a.packet_idx);
          return a?<button type="button" key={adc} aria-pressed={on} aria-label={a.station} title={`${a.station} · ${on?'shown':'hidden'}${mode==='cross'&&a.packet_idx===reference?' · reference':''}`}
            className={`map-antenna ${on?'selected':''} ${mode==='cross'&&a.packet_idx===reference?'reference':''}`} onClick={()=>onToggle(a.packet_idx)}>{adc}</button>
            :<span key={adc} className="map-empty" title={`Slot ${slot} ADC ${adc}: not correlated`} aria-label={`Slot ${slot} ADC ${adc}: not correlated`}>×</span>;})}</div>)}
    </div><p>Blue: shown · dashed: hidden · × not correlated. Positions not assigned.</p></div>;
}

export const quantityLabel = (q:Quantity) => QUANTITIES.find(([key])=>key===q)![1];
export const quantityUnits = (q:Quantity) => q==='phase'?'rad':'counts';
export const axisLabel = (q:Quantity) => `${quantityLabel(q)} (${quantityUnits(q)})`;

export function Spectrum({values,freq,quantity,log=false,range,powerScale}:{values:(number|null)[]|Float32Array;freq:number[];quantity:Quantity;log?:boolean;range?:[number,number];powerScale?:PowerScale}) {
  const [hover,setHover]=useState<number|null>(null);
  const target=useRef<SVGSVGElement>(null),clip=useId().replace(/:/g,'');
  const label=powerScale?powerLabel(powerScale):axisLabel(quantity);
  const base=useMemo(()=>{
    const transform=(v:number|null)=>powerScale?powerValue(v,powerScale):v==null||!Number.isFinite(v)||(log&&v<=0)?null:log?Math.log10(v):v;
    const data=Array.from(values,transform),finite=data.filter((v):v is number=>v!==null);
    let lo=range?transform(range[0])??0:Math.min(...finite),hi=range?transform(range[1])??1:Math.max(...finite);
    if(quantity==='phase'){lo=-Math.PI;hi=Math.PI;}
    else if(!Number.isFinite(lo)||!Number.isFinite(hi)){lo=0;hi=1;}
    else if(lo===hi){const pad=Math.max(Math.abs(lo)*.05,1);lo-=pad;hi+=pad;}
    return {lo,hi,data,f0:Math.min(...freq),f1:Math.max(...freq)};
  },[values,freq,quantity,log,range,powerScale]);
  const nav=usePlotRange([base.f0,base.f1,base.lo,base.hi],`${quantity}/${log}/${powerScale}`);
  const [f0,f1,lo,hi]=nav.range;
  const chart=useMemo(()=>{
    let path="",active=false,previous:number|null=null;
    const {data}=base;
    data.forEach((v,i)=>{
      if(v===null){active=false;previous=null;return;}
      const x=64+(freq[i]-f0)/(f1-f0)*244,y=12+(hi-v)/(hi-lo)*137;
      const wrap=quantity==='phase'&&previous!==null&&Math.abs(v-previous)>Math.PI;
      path+=`${active&&!wrap?'L':'M'}${x.toFixed(2)},${y.toFixed(2)} `;
      active=true;previous=v;
    });
    const ticks=quantity==='phase'&&!nav.changed?[-Math.PI,-Math.PI/2,0,Math.PI/2,Math.PI]:niceTicks(lo,hi,6);
    let frequencyTicks=niceTicks(f0,f1,11);
    // SVG text scales with the figure, so reserve space in viewBox units.
    const longest=Math.max(...frequencyTicks.map(f=>frequencyLabel(f).length));
    const count=Math.floor(244/(longest*5+8))+1;
    if(frequencyTicks.length>count)frequencyTicks=niceTicks(f0,f1,count);
    const label=(v:number)=>quantity==='phase'&&!nav.changed?(v===0?'0':v===Math.PI?'π':v===-Math.PI?'−π':v<0?'−π/2':'π/2'):number(log&&!powerScale?10**v:v);
    return {lo,hi,path,f0,f1,ticks,frequencyTicks,label};
  },[base,freq,quantity,log,powerScale,f0,f1,lo,hi,nav.changed]);
  return <div className="array-spectrum" data-power-scale={powerScale}>
    <svg ref={target} viewBox="0 0 324 192" role="img" aria-label={`${label} versus Frequency (MHz)`} data-x-min={f0} data-x-max={f1} data-y-min={chart.lo} data-y-max={chart.hi}
      onMouseLeave={()=>setHover(null)} onMouseMove={e=>{
        const r=e.currentTarget.getBoundingClientRect();
        const px=(e.clientX-r.left)/r.width*324,py=(e.clientY-r.top)/r.height*192;
        if(e.buttons||px<64||px>308||py<12||py>149){setHover(null);return;}
        const f=chart.f0+(((e.clientX-r.left)/r.width*324)-64)/244*(chart.f1-chart.f0);
        let k=0;freq.forEach((v,i)=>{if(Math.abs(v-f)<Math.abs(freq[k]-f))k=i;});setHover(k);
      }}>
      <defs><clipPath id={clip}><rect x="64" y="12" width="244" height="137"/></clipPath></defs>
      <line x1="64" y1="12" x2="64" y2="149"/><line x1="64" y1="149" x2="308" y2="149"/>
      {chart.ticks.map(v=>{const y=12+(chart.hi-v)/(chart.hi-chart.lo)*137;return <g key={v}>
        <line className="spectrum-guide" x1="64" y1={y} x2="308" y2={y}/>
        <line x1="61" y1={y} x2="64" y2={y}/>
        <text className="spectrum-y-tick" x="59" y={y+3} textAnchor="end">{chart.label(v)}</text>
      </g>;})}
      {chart.frequencyTicks.map(f=>{const x=64+(f-chart.f0)/(chart.f1-chart.f0)*244;return <g key={f}><line x1={x} y1="149" x2={x} y2="152"/><text className="spectrum-x-tick" x={x} y="163" textAnchor="middle">{frequencyLabel(f)}</text></g>;})}
      <text className="axis-label" x="186" y="183" textAnchor="middle">Frequency (MHz)</text>
      <text className="axis-label" transform="translate(14 80) rotate(-90)" textAnchor="middle">{label}{log&&!powerScale?' · log scale':''}</text>
      <path d={chart.path} clipPath={`url(#${clip})`}/>
    </svg>
    <RangeGesture target={target} region={[64/324,12/192,244/324,137/192]} nav={nav} onStart={()=>setHover(null)}/>
    <span className="spectrum-readout">{hover!==null?`${freq[hover].toFixed(3)} MHz · ${number(powerScale?powerValue(values[hover],powerScale):values[hover])} ${powerScale==='db'?'dB':quantityUnits(quantity)}`:powerScale==='db'&&Array.from(values).some(v=>v!==null&&Number.isFinite(v)&&v<=0)?'Non-positive power is blank in dB · use Linear':nav.context?.mode==='box'?'Drag to zoom · hover for values':'Hover for values'}</span>
  </div>;
}

export type DynamicAxes = Pick<Snapshot,'freq_mhz'|'t0'|'t1'|'integration_s'>;
/** `value` once it has held for `ms`; a change to or from a non-finite value applies at once. */
function useSettled(value:number,ms:number){
  const [settled,setSettled]=useState(value);
  useEffect(()=>{
    if(value===settled)return;
    if(!Number.isFinite(settled)||!Number.isFinite(value)){setSettled(value);return;}
    const timer=setTimeout(()=>setSettled(value),ms);
    return()=>clearTimeout(timer);
  },[value,settled,ms]);
  return settled;
}
/** Waterfall from a server tile, or from browser-coloured strips (`strip`).
 * A strip canvas is at most as wide as it is drawn in device pixels (zoom
 * included), sampled as nearest-neighbour scaling would; `fine` keeps the full
 * raster (the zoom viewer). With neither, the snapshot's axes around the
 * loading shade (strips not listed yet). `sky`: the source elevation strip
 * between the raster and the time labels (null: strip height kept, nothing
 * drawn, while loading or after a failed read; undefined: no strip, as
 * before); `skyExpanded`: the enlarged plots' taller strip. */
/** `note`: a hover line under the value (the panel's delay fit). */
export function DynamicSpectrum({tile,strip,data,zone,quantity,valueLabel,marker,fine=false,sky,skyExpanded=false,skySources=SKY_SOURCES,note}:{tile?:Tile;strip?:StripPanel;data:DynamicAxes;zone:string;quantity:Quantity;valueLabel?:string;marker?:{time:number;label:string};fine?:boolean;sky?:SkyEvents|null;skyExpanded?:boolean;skySources?:readonly SkySource[];note?:string}) {
  const raster=useRef<HTMLDivElement>(null);
  const [pointer,setPointer]=useState<Pointer|null>(null);
  const [size,setSize]=useState({width:300,height:170,measured:false});
  useEffect(()=>{
    const observer=new ResizeObserver(([entry])=>{
      const width=Math.round(entry.contentRect.width),height=Math.round(entry.contentRect.height);
      setSize(old=>old.width===width&&old.height===height&&old.measured?old:{width,height,measured:true});
    });
    if(raster.current)observer.observe(raster.current);
    return()=>observer.disconnect();
  },[]);
  const fullF0=Math.min(...data.freq_mhz),fullF1=Math.max(...data.freq_mhz);
  const fullT0=strip?strip.rev.raster.start:tile?.time_start??data.t0,fullT1=strip?strip.rev.raster.end:tile?.time_end??data.t1;
  const scale=strip?{scale:strip.scale,min:strip.limits?.[0]??NaN,max:strip.limits?.[1]??NaN,log:strip.log}:tile??{scale:'',min:NaN,max:NaN,log:false};
  const nav=usePlotRange([fullT0,fullT1,fullF0,fullF1],`${quantity}/${valueLabel??''}`);
  const [t0,t1,f0,f1]=nav.range;
  // Canvas columns for the drawn width; applied once a resize or zoom settles.
  const drawn=strip&&!fine&&size.measured?Math.ceil(size.width*(fullT1-fullT0)/(t1-t0)*(window.devicePixelRatio||1)):Infinity;
  const columns=useSettled(drawn,250);
  const sampled=useMemo(()=>strip&&Number.isFinite(columns)?sampledRaster(strip.rev.raster,columns):undefined,[strip?.rev.raster,columns]);
  const frequencyTicks=niceTicks(f0,f1,Math.min(25,size.height/17+1));
  const frequencyWidth=Math.max(37,...frequencyTicks.map(f=>frequencyLabel(f).length*6+4));
  // New tiles carry their true integration-cell edges. Saved legacy figures
  // retain their original axes until regenerated.
  const times=spacedTimeTicks(t0,t1,size.width,zone);
  // The hover readouts' elevation lines at their time, with the gap note for this plotted range.
  const elevation=useMemo(()=>sky?(t:number)=>elevationLines(sky,t0,t1,t,skySources):undefined,[sky,t0,t1,skySources]);
  return <div className="dynamic-figure">
    <div className={sky===undefined?'array-dynamic':'array-dynamic elevation-on'} style={{gridTemplateColumns:`15px ${frequencyWidth}px minmax(0, 1fr)`}}>
      <span className="dynamic-y-label">Frequency (MHz)</span>
      <div className="dynamic-frequency">{frequencyTicks.map(f=>{const p=(f1-f)/(f1-f0),anchor=p<.03?0:p>.97?100:50;return <span key={f} style={{top:`${p*100}%`,transform:`translateY(-${anchor}%)`,['--tick-anchor' as string]:`${anchor}%`}}>{frequencyLabel(f)}</span>;})}</div>
      <div ref={raster} className="dynamic-raster" role="img" aria-label={`${valueLabel??quantityLabel(quantity)} dynamic spectrum`}
        data-x-min={t0} data-x-max={t1} data-y-min={f0} data-y-max={f1}
        onPointerDown={()=>setPointer(null)} onPointerMove={e=>{
          if(e.buttons){setPointer(null);return;}
          const p=pointerAt(e);setPointer({...p,x:(t0+p.x*(t1-t0)-fullT0)/(fullT1-fullT0),y:(fullF1-f1+p.y*(f1-f0))/(fullF1-fullF0)});
        }} onPointerLeave={()=>setPointer(null)}>
        {(()=>{const at=rasterPlace([fullT0,fullT1,fullF0,fullF1],nav.range),place={width:`${100*at.width}%`,height:`${100*at.height}%`,left:`${100*at.left}%`,top:`${100*at.top}%`};
          return strip?(fine||sampled?<StripCanvas panel={strip} style={place} raster={sampled}/>:null):tile?<img src={tile.src} alt="" draggable={false} style={place}/>
            :<div className="dynamic-loading" style={place} aria-label="Loading dynamic spectrum"/>;})()}
        <RangeGesture target={raster} region={[0,0,1,1]} nav={nav} onStart={()=>setPointer(null)}/>
      </div>
      {sky!==undefined&&<ElevationStrip sky={sky} sources={skySources} t0={t0} t1={t1} width={size.width} height={stripHeight(skyExpanded,size.measured?size.width:Infinity)} zone={zone}/>}
      {marker&&marker.time>=t0&&marker.time<=t1&&<div className="dynamic-marker"><span style={{left:`${(marker.time-t0)/(t1-t0)*100}%`}}><small>{marker.label}</small></span></div>}
      <div className="dynamic-time">{times.map(t=>{const p=(t-t0)/(t1-t0),anchor=p<.05?0:p>.95?100:50;return <span key={t} title={clock(t,zone,true)} style={{left:`${p*100}%`,transform:`translateX(-${anchor}%)`,['--tick-anchor' as string]:`${anchor}%`}}>{clock(t,zone,false,t1-t0)}</span>;})}</div>
      <div className="dynamic-x-label">Time ({zone==='UTC'?'UTC':zone})<small>{clock(data.t0,zone,true)} – {clock(data.t1,zone,true)}</small></div>
    </div>
    <div className="tile-scale" aria-label={`${valueLabel??axisLabel(quantity)} colour scale`}>
      <span>{valueLabel??axisLabel(quantity)}{scale.log?' · log scale':''}</span>
      <div className="tile-scale-bar">{scale.scale?<img src={scale.scale} alt="" draggable={false}/>:<span className="dynamic-loading-scale"/>}<div><span>{quantity==='phase'?'−π':number(scale.min)}</span><span>{quantity==='phase'?'0':number(scale.log?Math.sqrt(scale.min*scale.max):(scale.min+scale.max)/2)}</span><span>{quantity==='phase'?'π':number(scale.max)}</span></div></div>
    </div>
    {strip?<StripReadout panel={strip} zone={zone} label={valueLabel??axisLabel(quantity)} pointer={pointer} t0={fullT0} t1={fullT1} note={note} elevation={elevation}/>
      :tile?<TileReadout tile={tile} freq={data.freq_mhz} zone={zone} label={valueLabel??axisLabel(quantity)} pointer={pointer} t0={fullT0} t1={fullT1} note={note} elevation={elevation}/>:null}
  </div>;
}
