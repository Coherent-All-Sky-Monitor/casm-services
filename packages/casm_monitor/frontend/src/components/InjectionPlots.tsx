import {ReactNode,useId,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {FigureZoom} from './FigureZoom';
import {InlinePlot,RangeGesture,usePlotRange} from './PlotRange';
import {PlotRange} from './plotRange';
import {niceTicks,timeTicks} from './vis/PlotTicks';
import {Diagnostics,Field,FIELD_LABELS,fmt,Measurement,measurementHistogram,percent,recoveryBars,Selection,Trial} from './injectionDiagnostics';
import '../injections.css';
import '../dynamic-hover.css';

const BLUE='#426b92',RED='#b84c45',GREY='#8b9299';
const stamp=(value:number,zone:string)=>new Intl.DateTimeFormat('en-GB',{timeZone:zone,month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false,timeZoneName:'short'}).format(new Date(value*1000));
const trialLabel=(t:Trial,zone:string)=>`${stamp(Date.parse(t.inject_utc)/1000,zone)}\n${t.outcome??'Pending'} · beam ${t.beam}\nDM ${fmt(t.dm,3)} · injected width ${fmt(t.injected_fwhm_ms,2)} ms\nInjected S/N ${fmt(t.inject_snr,2)} · recovered S/N ${fmt(t.rec_snr,2)}\nExpected kernel ${fmt(t.expected_width_ms,2)} ms · recovered ${fmt(t.recovered_width_ms,2)} ms`;
type Mark={x:number;y:number;label:string;colour?:string;cross?:boolean;bar?:[number,number];stackBase?:number;hbar?:[number,number];rect?:PlotRange;text?:string;onClick?:()=>void};

export function PlotCard({title,caption,children,actions}:{title:string;caption:string;children:ReactNode;actions?:ReactNode}){
  const [zoom,setZoom]=useState<ReactNode|null>(null);
  const open=()=>setZoom(<div className="injection-zoom"><h3>{title}</h3>{children}<p>{caption}</p></div>);
  return <section className="inj-plot-card"><header><h3>{title}</h3><div>{actions}</div></header>
    <InlinePlot onExpand={open}><div className="inj-chart">{children}</div></InlinePlot><p className="inj-caption">{caption}</p>
    {zoom&&<FigureZoom title={title} onClose={()=>setZoom(null)}>{zoom}</FigureZoom>}</section>;
}

/** Numeric SVG, shared range controls, and a cursor readout. No hover fetches. */
function Chart({name,full,xLabel,yLabel,marks,zone,time=false,diagonal=false,xTicks,yTicks,yFormat=(v:number)=>fmt(v,2),wide=false,heatMax,categorical=false,compact=false,logX=false,integerY=false,references=[]}:{name:string;full:PlotRange;xLabel:string;yLabel:string;marks:Mark[];zone:string;time?:boolean;diagonal?:boolean;xTicks?:number[];yTicks?:number[];yFormat?:(v:number)=>string;wide?:boolean;heatMax?:number;categorical?:boolean;compact?:boolean;logX?:boolean;integerY?:boolean;references?:{axis:'x'|'y';value:number;colour?:string}[]}){
  const transform=(v:number)=>logX?Math.log10(v):v,inverse=(v:number)=>logX?10**v:v;
  const target=useRef<SVGSVGElement>(null),id=useId().replace(/:/g,''),nav=usePlotRange([transform(full[0]),transform(full[1]),full[2],full[3]],name+zone);
  const [hover,setHover]=useState<{cx:number;cy:number;x:number;y:number;mark?:Mark}|null>(null);
  const w=wide?1000:compact?480:620,h=wide?285:compact?270:heatMax?420:categorical?Math.max(360,90+marks.length*38):360,L=categorical?220:compact?60:72,T=22,B=h-65,R=heatMax?L+B-T:w-24;
  const [a,b,y0,y1]=nav.range,x0=inverse(a),x1=inverse(b),x=(v:number)=>L+(transform(v)-a)/(b-a)*(R-L),y=(v:number)=>B-(v-y0)/(y1-y0)*(B-T);
  const rawXt=time?timeTicks(x0,x1,R-L,zone):!nav.changed&&xTicks?xTicks:logX?niceTicks(a,b,6).map(inverse):niceTicks(x0,x1,7),xt=rawXt.filter((v,i)=>v>=x0&&v<=x1&&(!categorical||Number.isInteger(v))&&i%Math.max(1,Math.ceil(rawXt.length/12))===0),yt=((categorical||!nav.changed)&&yTicks?yTicks:niceTicks(y0,y1,6)).filter(v=>v>=y0&&v<=y1&&(!integerY||Number.isInteger(v)));
  const xl=(v:number)=>time?new Intl.DateTimeFormat('en-GB',{timeZone:zone,...(x1-x0>172800?{day:'2-digit' as const,month:'short' as const}:{hour:'2-digit' as const,minute:'2-digit' as const,hour12:false})}).format(new Date(v*1000)):fmt(v,3);
  return <div className="inj-numeric-chart">
    <svg ref={target} viewBox={`0 0 ${w} ${h}`} role="img" aria-label={name} data-range={[x0,x1,y0,y1].join(',')} data-x-scale={logX?'log':'linear'}
      onPointerLeave={()=>setHover(null)} onPointerMove={e=>{
        const r=e.currentTarget.getBoundingClientRect(),px=(e.clientX-r.left)/r.width*w,py=(e.clientY-r.top)/r.height*h;
        if(e.buttons||px<L||px>R||py<T||py>B){setHover(null);return;}
        const vx=inverse(a+(px-L)/(R-L)*(b-a)),vy=y1-(py-T)/(B-T)*(y1-y0);
        let nearest:Mark|undefined,distance=14;
        for(const m of marks){
          if(m.hbar){if(vy>=m.hbar[0]&&vy<m.hbar[1]){nearest=m;break;}}
          else if(m.bar){if(vx>=m.bar[0]&&vx<m.bar[1]){nearest=m;break;}}
          else if(m.rect){if(vx>=m.rect[0]&&vx<m.rect[1]&&vy>=m.rect[2]&&vy<m.rect[3]){nearest=m;break;}}
          else if(m.x>=x0&&m.x<=x1&&m.y>=y0&&m.y<=y1){const d=Math.hypot((x(m.x)-px)*r.width/w,(y(m.y)-py)*r.height/h);if(d<distance){distance=d;nearest=m;}}
        }
        setHover({cx:e.clientX,cy:e.clientY,x:vx,y:vy,mark:nearest});
      }}>
      <rect width={w} height={h} fill="white"/>
      <defs><clipPath id={id}><rect x={L} y={T} width={R-L} height={B-T}/></clipPath><linearGradient id={id+'scale'} x1="0" y1="1" x2="0" y2="0"><stop offset="0" stopColor="#f7fafc"/><stop offset="1" stopColor="#30638f"/></linearGradient></defs>
      {yt.map(v=><g key={v}><line className="inj-guide" x1={L} x2={R} y1={y(v)} y2={y(v)}/><text x={L-9} y={y(v)+4} textAnchor="end">{yFormat(v)}</text></g>)}
      {xt.map(v=><g key={v}><line className="inj-axis" x1={x(v)} x2={x(v)} y1={B} y2={B+4}/><text x={x(v)} y={B+23} textAnchor="middle">{xl(v)}</text></g>)}
      <g clipPath={`url(#${id})`}>
        {diagonal&&<path d={`M${x(0)},${y(0)}L${x(Math.max(x1,y1))},${y(Math.max(x1,y1))}`} stroke="#8c969e" strokeDasharray="5 5"/>}
        {marks.map((m,i)=><g key={i} data-inj-mark={i} role={m.onClick?'button':undefined} tabIndex={m.onClick?0:undefined} aria-label={m.label}
          onClick={m.onClick} onKeyDown={e=>{if(m.onClick&&(e.key==='Enter'||e.key===' ')){e.preventDefault();m.onClick();}}}>
          <title>{m.label}</title>
          {m.hbar?<>
            <rect data-reason-hit x={L} y={y(m.hbar[1])} width={R-L} height={y(m.hbar[0])-y(m.hbar[1])} fill="transparent"/>
            <rect data-reason-bar x={x(0)} y={y(m.hbar[1]-.12)} width={Math.max(0,x(m.x)-x(0))} height={y(m.hbar[0]+.12)-y(m.hbar[1]-.12)} fill={m.colour??BLUE}/>
            <text data-reason-count x={x(m.x)+7} y={y(m.y)+4} fill="#25313d">{m.text}</text>
          </>:m.bar?<>
            <rect data-recovery-hit x={x(m.bar[0])} y={T} width={x(m.bar[1])-x(m.bar[0])} height={B-T} fill="transparent"/>
            <rect data-recovery-bar x={x(m.bar[0])+1} y={y(m.y)} width={Math.max(0,x(m.bar[1])-x(m.bar[0])-2)} height={Math.max(0,y(0)-y(m.y))} fill={m.colour??BLUE}/>
            {m.stackBase!==undefined&&m.stackBase<m.y&&<rect data-missed-stack x={x(m.bar[0])+1} y={y(m.y)} width={Math.max(0,x(m.bar[1])-x(m.bar[0])-2)} height={y(m.stackBase)-y(m.y)} fill={RED}/>}
            {m.y===0&&<line x1={x(m.bar[0])+1} x2={x(m.bar[1])-1} y1={y(0)} y2={y(0)} stroke={m.colour??BLUE} strokeWidth="2"/>}
            {m.text&&<text data-recovery-count x={x(m.x)} y={y(m.y)-7} textAnchor="middle" fill="#25313d">{m.text}</text>}
          </>:m.rect?<><rect x={x(m.rect[0])} y={y(m.rect[3])} width={x(m.rect[1])-x(m.rect[0])} height={y(m.rect[2])-y(m.rect[3])} fill={m.colour} stroke="white"/>{m.text&&<text x={x(m.x)} y={y(m.y)+4} textAnchor="middle" fill="white">{m.text}</text>}</>:<>
            {m.cross?<path d={`M${x(m.x)-4},${y(m.y)-4}l8 8m0 -8l-8 8`} stroke={m.colour??RED} strokeWidth="1.7"/>:<circle cx={x(m.x)} cy={y(m.y)} r="4" fill={m.colour??BLUE} opacity=".85"/>}
          </>}
        </g>)}
        {references.map((r,i)=><line key={i} pointerEvents="none" data-reference={r.value} x1={r.axis==='x'?x(r.value):L} x2={r.axis==='x'?x(r.value):R} y1={r.axis==='y'?y(r.value):T} y2={r.axis==='y'?y(r.value):B} stroke={r.colour??GREY} strokeWidth="1.6" strokeDasharray="5 5"/>)}
        {hover&&<g pointerEvents="none" stroke="#8293a3" strokeDasharray="3 4"><line x1={x(hover.x)} x2={x(hover.x)} y1={T} y2={B}/><line x1={L} x2={R} y1={y(hover.y)} y2={y(hover.y)}/></g>}
      </g>
      <path className="inj-axis" d={`M${L},${T}V${B}H${R}`}/>
      {heatMax&&<g><rect x={R+38} y={T+30} width="16" height={B-T-60} fill={`url(#${id}scale)`}/><text x={R+38} y={T+12}>Trials</text>{[0,.5,1].map(p=><text key={p} x={R+62} y={B-26-p*(B-T-60)}>{fmt(p*heatMax)}</text>)}</g>}
      <text x={(L+R)/2} y={h-13} textAnchor="middle">{xLabel}</text>{!categorical&&<text transform={`translate(18 ${(T+B)/2}) rotate(-90)`} textAnchor="middle">{yLabel}</text>}
      {!marks.length&&<text x={(L+R)/2} y={(T+B)/2} textAnchor="middle">No completed trials to plot</text>}
    </svg>
    <RangeGesture target={target} region={[L/w,T/h,(R-L)/w,(B-T)/h]} nav={nav} onStart={()=>setHover(null)}/>
    {hover&&createPortal(<div role="tooltip" className="dynamic-hover-readout inj-hover" style={{left:Math.max(8,Math.min(window.innerWidth-330,hover.cx+14)),top:Math.max(8,Math.min(window.innerHeight-190,hover.cy+14))}}>
      {hover.mark?hover.mark.label:<>{time?stamp(hover.x,zone):`${xLabel}: ${fmt(hover.x,3)}`}<br/>{yLabel}: {yFormat(hover.y)}<br/><small>Cursor position · move near a point for its values</small></>}
    </div>,target.current?.closest('dialog')??document.body)}
  </div>;
}

export function ParameterSummary({data,field,onSelect}:{data:Diagnostics;field:Field;onSelect:(s:Selection)=>void}){
  const {bins,edges,omitted}=data.curves[field],logX=field==='injected_fwhm_ms',label=FIELD_LABELS[field];
  const start=field==='inject_snr'?10:edges[0],end=edges[edges.length-1];
  const visible=bins.map((b,index)=>({...b,index})).filter(b=>b.lo>=start),ticks=edges.filter(e=>e>=start);
  const centre=(lo:number,hi:number)=>logX?Math.sqrt(lo*hi):(lo+hi)/2;
  const select=(lo:number,hi:number,index:number)=>()=>onSelect({label:`${label} ${fmt(lo)}–${fmt(hi)}`,field,lo,hi,last:index===bins.length-1});
  const marks:Mark[]=visible.flatMap(b=>{
    if(!b.completed_fired)return [];
    const missed=b.missed_t1+b.missed_t2,common={x:centre(b.lo,b.hi),bar:[b.lo,b.hi] as [number,number],
      label:`${label} ${fmt(b.lo)}–${fmt(b.hi)}\n${b.completed_fired} injections · ${b.recovered} recovered · ${missed} missed\n${percent(b.fraction)} recovered`,onClick:select(b.lo,b.hi,b.index)};
    return [{...common,y:b.completed_fired,stackBase:b.recovered,colour:BLUE,text:String(b.completed_fired)}];
  });
  return <div className="inj-parameter-plots">
    <Chart name={`Injection counts by ${label}`} zone={data.window.time_tz} compact logX={logX} integerY
      full={[start,end,0,Math.max(1,...visible.map(b=>b.completed_fired))*1.22]} xTicks={ticks} xLabel={label} yLabel="Injections" marks={marks}/>
    <Chart name={`Recovery by ${label} interval`} zone={data.window.time_tz} compact logX={logX}
      full={[start,end,0,115]} xTicks={ticks} yTicks={[0,25,50,75,100]} xLabel={label} yLabel="Recovered (%)"
      marks={recoveryBars(bins,label).filter(m=>m.bar[0]>=start).map(m=>({...m,x:centre(...m.bar),onClick:select(...m.bar,m.index)}))}/>
    {!!omitted&&<p className="inj-omitted">{omitted} trials have no plottable {field==='dm'?'DM':field==='inject_snr'?'S/N':'width'}.</p>}
  </div>;
}

export function MeasurementDistribution({data,metric,onSelect}:{data:Diagnostics;metric:Measurement;onSelect:(s:Selection)=>void}){
  const {bins,edges,reference,median,count,omitted}=measurementHistogram(data.trials,metric);
  const label=metric==='snr_ratio'?'Recovered / injected S/N':'Recovered − injected DM (pc cm⁻³)';
  return <>
    <Chart name={label+' distribution'} zone={data.window.time_tz} integerY full={[edges[0],edges[edges.length-1],0,Math.max(1,...bins.map(b=>b.count))*1.2]}
      xLabel={label} yLabel="Recovered injections" references={[{axis:'x',value:reference},...(median===null?[]:[{axis:'x' as const,value:median,colour:'#173957'}])]}
      marks={bins.flatMap((b,i)=>b.count?[{x:(b.lo+b.hi)/2,y:b.count,bar:[b.lo,b.hi] as [number,number],text:String(b.count),
        label:`${label}\n${fmt(b.lo,3)} to ${fmt(b.hi,3)}\n${b.count} recovered injections`,
        onClick:()=>onSelect({label:`${label}: ${fmt(b.lo,3)} to ${fmt(b.hi,3)}`,measurement:metric,lo:b.lo,hi:b.hi,last:i===bins.length-1})}]:[])}/>
    <div className="inj-measurement-stat"><span>Median <strong>{fmt(median,3)}</strong></span><span>{count} measured{omitted?` · ${omitted} unavailable`:''}</span></div>
  </>;
}
export function MissReasons({data,stage,onSelect}:{data:Diagnostics;stage:'t1'|'t2';onSelect:(s:Selection)=>void}){
  const group=data.miss_reasons?.[stage],rows=group?.categories??[],n=rows.length;
  return <Chart name={`${stage.toUpperCase()} miss reasons`} zone={data.window.time_tz} categorical
    full={[0,Math.max(1,...rows.map(r=>r.count))*1.2,-.5,Math.max(.5,n-.5)]}
    xLabel={`Missed injections (${group?.total??0} total)`} yLabel="Recorded category"
    yTicks={rows.map((_,i)=>i)} yFormat={v=>rows[n-1-Math.round(v)]?.label??''}
    marks={rows.map((r,i)=>({x:r.count,y:n-1-i,hbar:[n-1-i-.5,n-1-i+.5],text:String(r.count),colour:r.code.includes('unclassified')||r.code==='not_recorded'?GREY:BLUE,
      label:`${r.label}\n${r.count} / ${group?.total??0} ${stage.toUpperCase()} misses${group?.total?` (${fmt(100*r.count/group.total)}%)`:''}\n${r.detail}`,
      onClick:()=>onSelect({label:`${stage.toUpperCase()} · ${r.label}`,reason:{stage,code:r.code}})}))}/>;
}
export function SnrComparison({data,onTrial}:{data:Diagnostics;onTrial:(t:Trial)=>void}){
  const rows=data.trials.filter(t=>t.outcome==='recovered'&&t.inject_snr!==null&&t.rec_snr!==null);
  const max=Math.max(20,...rows.flatMap(t=>[t.inject_snr!,t.rec_snr!]))*1.1;
  return <Chart name="Injected versus recovered S/N" zone={data.window.time_tz} full={[0,max,0,max]} diagonal xLabel="Injected S/N" yLabel="Recovered S/N"
    marks={rows.map(t=>({x:t.inject_snr!,y:t.rec_snr!,label:trialLabel(t,data.window.time_tz),onClick:()=>onTrial(t)}))}/>;
}
export function WidthHeatmap({data,measured}:{data:Diagnostics;measured:boolean}){
  const rows=data.trials.filter(t=>t.eligible&&t.injected_fwhm_ms!==null&&(measured?t.recovered_width_ms:t.expected_width_ms)!=null);
  const step=2.5,cells=new Map<string,{lo:number;bottom:number;rows:Trial[]}>();
  for(const t of rows){const lo=Math.floor(t.injected_fwhm_ms!/step)*step,bottom=Math.floor((measured?t.recovered_width_ms:t.expected_width_ms)!/step)*step,key=`${lo}/${bottom}`;const cell=cells.get(key)??{lo,bottom,rows:[]};cell.rows.push(t);cells.set(key,cell);}
  const max=Math.max(1,...[...cells.values()].map(c=>c.rows.length));
  const marks:Mark[]=[...cells.values()].map(c=>{const p=c.rows.length/max;
    return {x:c.lo+step/2,y:c.bottom+step/2,rect:[c.lo,c.lo+step,c.bottom,c.bottom+step],colour:`rgb(${247-199*p},${250-151*p},${252-109*p})`,label:`Injected FWHM ${fmt(c.lo)}–${fmt(c.lo+step)} ms\n${measured?'Recovered':'Expected'} kernel FWHM ${fmt(c.bottom)}–${fmt(c.bottom+step)} ms\nKernel values: ${[...new Set(c.rows.map(t=>fmt(measured?t.recovered_width_ms:t.expected_width_ms,3)))].join(', ')} ms\n${c.rows.length} injections · ${c.rows.filter(t=>t.outcome==='recovered').length} recovered`};});
  const end=Math.ceil(Math.max(30,...[...cells.values()].flatMap(c=>[c.lo+step,c.bottom+step]))/10)*10;
  return <Chart name={`${measured?'Recovered':'Expected'} versus injected width`} zone={data.window.time_tz} full={[0,end,0,end]} diagonal heatMax={max} xLabel="Injected FWHM (ms)" yLabel={`${measured?'Recovered':'Expected'} kernel FWHM (ms)`} marks={marks}/>;
}
