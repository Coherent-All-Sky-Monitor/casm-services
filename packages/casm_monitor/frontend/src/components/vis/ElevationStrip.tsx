import {useMemo,useState} from 'react';
import {SOURCE_LABELS} from '../../lib/sourceLabels';
import {ElevationReadout} from './DynamicHover';
import {elevationCover,elevationLines,elevationPath,elevationY,SKY_SOURCES,type SkyEvents,type SkySource} from './skyEvents';
import '../../elevation-strip.css';

/** Ticks of the strip's elevation axis, deg. */
const TICKS=[90,45,0];
const TICK_LINE=10;

/** The source elevation strip of a dynamic spectrum: grid row 3 of the plot,
 * under the raster and above the time labels, in the raster's column so the
 * two share their width; `width` is the raster's drawn width and [t0, t1] its
 * plotted range, so a time lands at the same x in both. `height` (CSS px)
 * includes the bottom border. `sky` null: the height is kept, nothing drawn.
 * One SVG path per source and no names (the legend and the hover name them);
 * nothing where the plotted range has no samples. Hovering shows the
 * elevations at the pointer. */
export function ElevationStrip({sky,t0,t1,width,height,zone,sources=SKY_SOURCES}:{sources?:readonly SkySource[];sky:SkyEvents|null;t0:number;t1:number;width:number;height:number;zone:string}){
  const [pointer,setPointer]=useState<{time:number;clientX:number;clientY:number;target:HTMLElement}|null>(null);
  const h=height-1;
  const paths=useMemo(()=>sky?sources.map(s=>[s,elevationPath(sky.elevation,s,t0,t1,width,h)] as [SkySource,string]):[],[sky,t0,t1,width,h,sources]);
  const cover=sky?elevationCover(sky.elevation,t0,t1):null;
  return <>
    <ElevationLegend sources={sources}/>
    <div className="elevation-axis" style={{height}} aria-hidden="true">
      {sky&&TICKS.map(deg=>{const y=elevationY(deg,h),top=Math.min(Math.max(y-TICK_LINE/2,0),h-TICK_LINE);
        return <span key={deg} style={{top,['--tick' as string]:`${y-top}px`}}>{deg}°</span>;})}
    </div>
    <div className="elevation-strip" style={{height}} role="img" aria-label={sky?`${sources.map(s=>SOURCE_LABELS[s]).join(', ')} elevation, 0 to 90 deg`:'Source elevation unavailable'}
      data-x-min={t0} data-x-max={t1} data-width={width}
      onPointerMove={e=>{
        const r=e.currentTarget.getBoundingClientRect(),inner=r.width-2,p=(e.clientX-r.left-1)/inner;
        setPointer(sky&&inner>0?{time:t0+Math.min(Math.max(p,0),1)*(t1-t0),clientX:e.clientX,clientY:e.clientY,target:e.currentTarget}:null);
      }} onPointerLeave={()=>setPointer(null)}>
      {sky&&<>
        {cover&&<span className="elevation-horizon" style={{top:elevationY(0,h),left:`${100*cover[0]}%`,width:`${100*(cover[1]-cover[0])}%`}}/>}
        <svg className="elevation-curves" viewBox={`0 0 ${width} ${h}`} preserveAspectRatio="none" aria-hidden="true">
          {paths.map(([s,d])=>d&&<path key={s} className={`elevation-curve ${s}`} d={d} vectorEffect="non-scaling-stroke"/>)}
        </svg>
      </>}
      <ElevationReadout pointer={pointer} time={pointer?.time??0} zone={zone} lines={pointer?elevationLines(sky,t0,t1,pointer.time,sources):[]}/>
    </div>
  </>;
}

/** A source's line in the legend: its colour, dash and 1.5 px weight as drawn in
 * the strip, compact enough for a two-column legend on narrow panels. */
function Swatch({source}:{source:SkySource}){
  return <svg className="elevation-swatch" width="28" height="12" viewBox="0 0 28 12" aria-hidden="true"><path className={`elevation-curve ${source}`} d="M2 6H26"/></svg>;
}
/** A local legend in every plot, above the curves; included in enlarged plots and downloads. */
export function ElevationLegend({sources=SKY_SOURCES}:{sources?:readonly SkySource[]}){
  return <div className="elevation-legend" role="note" aria-label="Source elevation legend" title="Elevation, 0 to 90 degrees. No curve: source below the horizon.">
    {sources.map(source=><span key={source}><Swatch source={source}/>{SOURCE_LABELS[source]}</span>)}
  </div>;
}
