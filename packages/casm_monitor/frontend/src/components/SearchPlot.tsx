import {useEffect,useState} from 'react';
import {createPortal} from 'react-dom';
import {searchHover} from './searchHoverModel';
import type {Json} from './Workspace';
import '../dynamic-hover.css';
import {InlinePlot,useRangeViewer} from './PlotRange';
import {SearchRangePanel} from './SearchRangePanel';
import type {SearchPanel} from './searchHoverModel';

/** Keep the image and evidence together, including inside the pinned zoom. */
export function SearchPlot({data,url,panel}:{data:Json;url:string;panel?:SearchPanel['kind']}){
  const expanded=useRangeViewer();
  const panels:SearchPanel[]=data.plot_hover?.plot_url===url?data.plot_hover.panels??[]:[];
  const selected=panels.find(p=>p.kind===panel),crop=selected?.frame;
  const [pointer,setPointer]=useState<{x:number;y:number;clientX:number;clientY:number;target:HTMLElement}|null>(null);
  useEffect(()=>{
    const clear=()=>setPointer(null);
    window.addEventListener('scroll',clear,true);window.addEventListener('resize',clear);
    return()=>{window.removeEventListener('scroll',clear,true);window.removeEventListener('resize',clear);};
  },[]);
  const readout=pointer?searchHover(data,url,pointer.x,pointer.y):null;
  const figure=<div className="search-range-figure" style={crop?{position:'absolute',width:`${100/crop[2]}%`,left:`${-100*crop[0]/crop[2]}%`,top:`${-100*crop[1]/crop[3]}%`}:undefined}><img className="search-hover-image" src={url}
    alt="Hella candidate counts by stream, beam and DM over time, with width and DM histograms"
    draggable={false} onPointerMove={e=>{
      if(e.buttons){setPointer(null);return;}
      const box=e.currentTarget.getBoundingClientRect();
      setPointer({x:(e.clientX-box.left)/box.width,y:(e.clientY-box.top)/box.height,
        clientX:e.clientX,clientY:e.clientY,target:e.currentTarget});
    }} onPointerLeave={()=>setPointer(null)} onPointerDown={()=>setPointer(null)}/>
    {expanded&&data.plot_hover?.count_palette&&panels.filter(p=>!panel||p.kind===panel).map(p=><SearchRangePanel key={p.kind} panel={p} data={data} url={url}/>)}
    {pointer&&readout&&createPortal(<div className="dynamic-hover-readout search-hover-readout" role="tooltip"
      style={{left:Math.max(8,Math.min(window.innerWidth-310,pointer.clientX+14)),top:Math.max(8,Math.min(window.innerHeight-220,pointer.clientY+16))}}>
      <strong>{readout.title}</strong>{readout.lines.map((line,i)=><div key={i}>{line}</div>)}
    </div>,pointer.target.closest('dialog')??document.body)}
  </div>;
  const stamp=(v:string)=>new Intl.DateTimeFormat('en-US',{timeZone:data.time_tz,month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(v));
  return crop?<div className="search-panel-figure"><div className="search-panel-crop" style={{aspectRatio:`${1950*crop[2]} / ${1875*crop[3]}`}}>{figure}</div>
    <div className="search-panel-interval">{stamp(data.t0)} – {stamp(data.t1)} · {data.time_tz}</div></div>:figure;
}

export const searchPanelTitles:Record<SearchPanel['kind'],string>={stream:'Candidates per stream',beam:'Beam occupancy',dm_time:'DM over time',width:'Width distribution',dm_hist:'DM distribution'};
export function SearchOverview({data,url,selection,onExpand}:{data:Json;url:string;selection:string;onExpand:(data:Json,url:string,panel?:SearchPanel['kind'])=>void}) {
  const panels:SearchPanel[]=data.plot_hover?.plot_url===url?data.plot_hover.panels??[]:[];
  if(panels.length!==5||panels.some(p=>!p.frame))return <InlinePlot key={selection} onExpand={()=>onExpand(data,url)}><SearchPlot data={data} url={url}/></InlinePlot>;
  return <div className="search-panel-grid">{panels.map(p=><section key={p.kind} className={`search-panel-card search-panel-${p.kind}`} aria-label={searchPanelTitles[p.kind]}>
    <InlinePlot key={selection} onExpand={()=>onExpand(data,url,p.kind)}><SearchPlot data={data} url={url} panel={p.kind}/></InlinePlot>
  </section>)}</div>;
}
