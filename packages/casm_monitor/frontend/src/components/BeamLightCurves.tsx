import {useId,useMemo,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {useCachedResource} from './CachedResource';
import {RangeGesture,usePlotRange} from './PlotRange';
import {niceTicks,timeTicks} from './vis/PlotTicks';
import type {PlotRange} from './plotRange';

type Curve={label:string;frequency:number|null;values:(number|null)[]};
export type BeamCurveData={status:string;id:string;t0:number;t1:number;view_t0?:number;view_t1?:number;display_dt?:number;freq:number[];extent:number[];channel_curves:Curve[];curve_label?:string;curve_scale?:string};
export const beamTimeBin=(span:number)=>[1.001,2,5,10,15,30,60,120,300,600,900,1800,3600,7200].find(v=>span/v<=700)??7200;
export const beamOverviewBin=(span:number)=>[10,15,30,60,120,300,600,900,1800,3600,7200].find(v=>span/v<=9000)??7200;
export const beamZone=(zone:string,start:number,end=start)=>{
  if(zone==='UTC')return 'UTC';
  const name=(t:number)=>new Intl.DateTimeFormat('en-US',{timeZone:zone,timeZoneName:'short'}).formatToParts(new Date(t*1000)).find(p=>p.type==='timeZoneName')?.value??'local';
  const a=name(start),b=name(end);return a===b?a:`${a}/${b}`;
};
const colors:Record<string,string>={'ch 504–511':'#0072b2','ch 1200–1207':'#d55e00','ch 1496–1503':'#009e73','ch 2000–2007':'#9c4d9f','Band mean':'#222'};
const stamp=(t:number,zone:string,seconds=false)=>new Intl.DateTimeFormat('en-GB',{timeZone:zone,month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',...(seconds?{second:'2-digit' as const}:{}),hour12:false}).format(new Date(t*1000));
export function beamTicks(start:number,end:number,zone:string,width:number){
  const day=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'});
  const same=day.format(new Date(start*1000))===day.format(new Date(end*1000));
  const format=new Intl.DateTimeFormat('en-GB',{timeZone:zone,hour12:false,
    ...(end-start>=172800?{month:'short',day:'2-digit'}:same?{hour:'2-digit',minute:'2-digit',...(end-start<120?{second:'2-digit'}:{})}:{month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit'})} as Intl.DateTimeFormatOptions);
  const ticks=timeTicks(start,end,width*.7,zone),limit=same||end-start>=172800?7:4;
  return ticks.filter((_,i)=>i%Math.ceil(ticks.length/limit)===0).map(t=>({time:t,label:format.format(new Date(t*1000))}));
}

/** The same cached time bins as the waterfall; zoom fetches finer cache bins. */
export function BeamLightCurves({plot,series,statistic,zone}:{plot:BeamCurveData;series:string;statistic:string;zone:string}){
  const bounds=useMemo(()=>{
    const values=plot.channel_curves.flatMap(c=>c.values.filter((v):v is number=>v!==null&&Number.isFinite(v)));
    if(!values.length)return [0,2];
    const lo=Math.min(...values),hi=Math.max(...values),pad=Math.max((hi-lo)*.08,.02);
    return [lo<0?lo-pad:Math.max(0,lo-pad),hi+pad];
  },[plot]);
  const full:PlotRange=[plot.view_t0??plot.t0,plot.view_t1??plot.t1,bounds[0],bounds[1]];
  const nav=usePlotRange(full,`${series}/${statistic}/${plot.extent.join(',')}/${plot.curve_label??''}`);
  const [x0,x1,y0,y1]=nav.range;
  const query=new URLSearchParams({series,t0:String(x0),t1:String(x1),f0:String(plot.extent[0]),f1:String(plot.extent[1]),time_bin:String(Math.min(plot.display_dt??Infinity,beamTimeBin(x1-x0))),statistic,scale:plot.curve_scale??'relative',v:plot.id});
  const zoomed=x0!==full[0]||x1!==full[1];
  const {data,error}=useCachedResource<BeamCurveData>(zoomed?'/api/beams/plot?'+query:null,0,{maxAge:300000,debounce:80});
  const sameUnits=data?.curve_label===plot.curve_label;
  const shown=zoomed&&data?.status==='ok'&&sameUnits?data:plot;
  const label=shown.curve_label??'Normalised channel power';
  const svg=useRef<SVGSVGElement>(null),[pointer,setPointer]=useState<{col:number;x:number;y:number}|null>(null);
  const clip=useId().replace(/:/g,'');
  const W=760,H=280,L=65,T=55,PW=590,PH=165;
  const x=(v:number)=>L+(v-x0)/(x1-x0)*PW,y=(v:number)=>T+(y1-v)/(y1-y0)*PH;
  const paths=useMemo(()=>shown.channel_curves.map(c=>{
    let d='',pen=false;
    c.values.forEach((v,i)=>{
      if(v===null||!Number.isFinite(v)){pen=false;return;}
      const t=shown.t0+(i+.5)*(shown.t1-shown.t0)/c.values.length;
      d+=`${pen?'L':'M'}${(L+(t-x0)/(x1-x0)*PW).toFixed(2)},${(T+(y1-v)/(y1-y0)*PH).toFixed(2)} `;pen=true;
    });return d;
  }),[shown,x0,x1,y0,y1]);
  const n=shown.channel_curves[0]?.values.length??1;
  const hoverTime=pointer?shown.t0+(pointer.col+.5)*(shown.t1-shown.t0)/n:x0;
  return <div className="beam-light-curves" data-range={nav.range.join(',')}>
    <svg ref={svg} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${label} versus time`}
      onPointerLeave={()=>setPointer(null)} onPointerMove={e=>{
        if(e.buttons){setPointer(null);return;}
        const r=e.currentTarget.getBoundingClientRect(),px=(e.clientX-r.left)/r.width*W,py=(e.clientY-r.top)/r.height*H;
        const t=x0+(px-L)/PW*(x1-x0),col=Math.floor((t-shown.t0)/(shown.t1-shown.t0)*n);
        setPointer(px<L||px>L+PW||py<T||py>T+PH||col<0||col>=n?null:{col,x:e.clientX,y:e.clientY});
      }}>
      <rect width={W} height={H} fill="white"/>
      <defs><clipPath id={clip}><rect x={L} y={T} width={PW} height={PH}/></clipPath></defs>
      {shown.channel_curves.map((c,i)=><g key={c.label} transform={`translate(${L+(i%3)*205} ${14+Math.floor(i/3)*19})`}>
        <path d="M 0 0 h 18" stroke={colors[c.label]} strokeWidth="2"/>
        <text x={23} y={4} fontSize="11">{c.label}{c.frequency!==null?` · ${c.frequency.toFixed(1)} MHz`:''}</text>
      </g>)}
      {niceTicks(y0,y1,5).map(v=><g key={v}><path d={`M ${L} ${y(v)} h ${PW}`} stroke="#e3e7ea"/><text x={L-9} y={y(v)+4} textAnchor="end" fontSize="12">{Number(v.toPrecision(4))}</text></g>)}
      <g clipPath={`url(#${clip})`}>
        {y0<0&&y1>0&&<path data-zero-line d={`M ${L} ${y(0)} h ${PW}`} stroke="#888" strokeDasharray="4 3"/>}
        {shown.channel_curves.map((c,i)=><path key={c.label} data-curve={c.label} d={paths[i]} fill="none" stroke={colors[c.label]} strokeWidth={c.frequency===null?1.8:1.1}/>)}
      </g>
      <rect x={L} y={T} width={PW} height={PH} fill="none" stroke="#555"/>
      {beamTicks(x0,x1,zone,PW).map(v=><g key={v.time}><path d={`M ${x(v.time)} ${T+PH} v 5`} stroke="#555"/><text x={x(v.time)} y={T+PH+22} textAnchor="middle" fontSize="12">{v.label}</text></g>)}
      <text x={L+PW/2} y={H-12} textAnchor="middle" fontSize="14">Time ({beamZone(zone,x0,x1)})</text>
      <text transform={`translate(18 ${T+PH/2}) rotate(-90)`} textAnchor="middle" fontSize="13">{label}</text>
      {error&&<text x={L+8} y={T+16} fontSize="12">Curve refresh failed</text>}
      {zoomed&&data?.status==='ok'&&!sameUnits&&<text x={L+8} y={T+16} fontSize="12">Reference unavailable · showing saved curve samples</text>}
    </svg>
    <RangeGesture target={svg} region={[L/W,T/H,PW/W,PH/H]} nav={nav} onStart={()=>setPointer(null)}/>
    {pointer&&createPortal(<div className="dynamic-hover-readout beam-curve-readout" role="tooltip" style={{left:Math.max(8,Math.min(window.innerWidth-310,pointer.x+14)),top:Math.max(8,Math.min(window.innerHeight-190,pointer.y+16))}}>
      <div>{stamp(hoverTime,zone,true)} {beamZone(zone,hoverTime)}</div>
      <div>{label}</div>
      {shown.channel_curves.map(c=><div key={c.label}><span style={{color:c.frequency===null?'#ddd':colors[c.label]}}>{c.label}</span>: {c.values[pointer.col]===null?'No data':Number(c.values[pointer.col]!.toPrecision(6))}</div>)}
    </div>,svg.current?.closest('dialog')??document.body)}
  </div>;
}
