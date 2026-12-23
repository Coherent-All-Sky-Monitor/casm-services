import {useEffect,useLayoutEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {RangeGesture,usePlotRange} from './PlotRange';
import {SearchPanel,searchHover} from './searchHoverModel';
import {niceTicks,timeTicks} from './vis/PlotTicks';
import {Pointer,pointerAt} from './vis/DynamicHover';
import type {Json} from './Workspace';

const space=(v:number,scale:string)=>scale==='log'?Math.log10(v):v;
const value=(v:number,scale:string)=>scale==='log'?10**v:v;
const number=(v:number)=>Number(v.toPrecision(4)).toString();
function ticks(lo:number,hi:number,scale:string,count:number){
  if(scale!=='log')return niceTicks(lo,hi,count);
  const out:number[]=[];
  for(let p=Math.floor(lo);p<=Math.ceil(hi);p++)for(const k of [1,2,3,5]){const n=p+Math.log10(k);if(n>=lo&&n<=hi)out.push(n);}
  return out.length>=2&&out.length<=count*2?out:niceTicks(lo,hi,count);
}

/** Redraw the selected axes from the same saved bins and fixed colour limits.
 * No resampling, server render, or data fetch. Other panels retain their PNG.
 */
export function SearchRangePanel({data,url,panel:p}:{data:Json;url:string;panel:SearchPanel}) {
  const target=useRef<HTMLDivElement>(null),canvas=useRef<HTMLCanvasElement>(null);
  const beamRaster=useRef<{data:Json;canvas:HTMLCanvasElement}|null>(null);
  const [pointer,setPointer]=useState<Pointer|null>(null);
  const nav=usePlotRange([space(p.xlim[0],p.xscale),space(p.xlim[1],p.xscale),space(p.ylim[0],p.yscale),space(p.ylim[1],p.yscale)],`${url}/${p.kind}`);
  const [x0,x1,y0,y1]=nav.range;
  const [left,top,width,height]=p.bounds,W=1950,H=1875,pw=width*W,ph=height*H;
  // Match the saved PNG coordinate system, including room for tick labels.
  const pad={left:125,top:35,right:45,bottom:60},cw=pw+pad.left+pad.right,ch=ph+pad.top+pad.bottom;
  useEffect(()=>{const clear=()=>setPointer(null);window.addEventListener('scroll',clear,true);window.addEventListener('resize',clear);return()=>{window.removeEventListener('scroll',clear,true);window.removeEventListener('resize',clear);};},[]);
  useLayoutEffect(()=>{
    if(!nav.changed||!canvas.current)return;
    const ctx=canvas.current.getContext('2d')!;ctx.clearRect(0,0,cw,ch);ctx.save();ctx.translate(pad.left,pad.top);
    const colors=data.plot_hover.colors,palette:number[][]=data.plot_hover.count_palette;
    const px=(v:number)=>(space(v,p.xscale)-x0)/(x1-x0)*pw,py=(v:number)=>(y1-space(v,p.yscale))/(y1-y0)*ph;
    ctx.fillStyle='white';
    for(const [l,t,w,h] of p.tick_boxes??[])ctx.fillRect((l-left)*W-3,(t-top)*H-3,w*W+6,h*H+6);
    ctx.fillRect(-7,0,7,ph);ctx.fillRect(0,ph,pw,8);
    const heat=p.kind==='stream'||p.kind==='beam'||p.kind==='dm_time';
    ctx.fillStyle=heat?colors.missing:'white';ctx.fillRect(0,0,pw,ph);
    ctx.save();ctx.beginPath();ctx.rect(0,0,pw,ph);ctx.clip();
    const fill=(a:number,b:number,c:number,d:number,color:string)=>{
      const l=Math.max(0,px(a)),r=Math.min(pw,px(b)),t=Math.max(0,py(d)),bottom=Math.min(ph,py(c));
      if(r>l&&bottom>t){ctx.fillStyle=color;ctx.fillRect(l,t,r-l,bottom-t);}
    };
    const color=(n:number,gulps:number)=>{
      if(n>0){const rgb=palette[Math.round(Math.max(0,Math.min(1,Math.log(n)/Math.log(data.plot_hover.count_max)))*255)];return `rgb(${rgb.join(',')})`;}
      return gulps>0?colors.empty:colors.missing;
    };
    if(p.kind==='beam'){
      // One byte-colour raster per opened beam panel. All 512 beam rows and
      // saved time bins remain distinct; subsequent zooms are a single blit.
      if(beamRaster.current?.data!==data){
        const source=document.createElement('canvas'),rows:number[][]=data.beam_time_counts;
        source.width=rows.length;source.height=512;
        const draw=source.getContext('2d')!,pixels=draw.createImageData(source.width,512);
        const rgb=(hex:string)=>[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)),empty=rgb(colors.empty),missing=rgb(colors.missing);
        const lookup=new Map<number,number[]>();
        for(let t=0;t<rows.length;t++)for(let b=0;b<512;b++){
          const n=rows[t][b];let c=lookup.get(n);
          if(n>0&&!c){c=palette[Math.round(Math.max(0,Math.min(1,Math.log(n)/Math.log(data.plot_hover.count_max)))*255)];lookup.set(n,c);}
          const index=((511-b)*rows.length+t)*4;
          pixels.data.set(n>0?c!:data.activity.gulps[t][Math.floor(b/64)]>0?empty:missing,index);pixels.data[index+3]=255;
        }
        draw.putImageData(pixels,0,0);beamRaster.current={data,canvas:source};
      }
      const source=beamRaster.current.canvas,edges:number[]=data.time_edges_unix,start=edges[0],end=edges[edges.length-1];
      ctx.imageSmoothingEnabled=false;
      ctx.drawImage(source,(x0-start)/(end-start)*source.width,512-y1,(x1-x0)/(end-start)*source.width,y1-y0,0,0,pw,ph);
      ctx.strokeStyle=colors.spine;ctx.lineWidth=.8;
      for(const b of [64,128,192,256,320,384,448]){ctx.beginPath();ctx.moveTo(0,py(b));ctx.lineTo(pw,py(b));ctx.stroke();}
    }else if(heat){
      const edges:number[]=data.time_edges_unix,rows:number[][]=p.kind==='stream'?data.activity.cands:data.dm_time_counts;
      for(let t=0;t<edges.length-1;t++){
        if(edges[t+1]<=x0||edges[t]>=x1)continue;
        const gulps:number[]=data.activity.gulps[t],sum=gulps.reduce((a,b)=>a+b,0);
        for(let b=p.kind==='dm_time'?1:0;b<rows[t].length;b++){
          const a=p.kind==='dm_time'?data.dm_edges[b]:b,c=p.kind==='dm_time'?data.dm_edges[b+1]:b+1;
          if(space(c,p.yscale)<=y0||space(a,p.yscale)>=y1)continue;
          fill(edges[t],edges[t+1],a,c,color(rows[t][b],p.kind==='dm_time'?sum:gulps[b]));
          if(p.kind==='stream'&&data.activity.cap_hits[t][b]>0)fill(edges[t],edges[t+1],b+.82,b+1,colors.cap);
        }
      }
      if(p.kind==='stream'){
        ctx.strokeStyle=colors.spine;ctx.lineWidth=.8;
        ctx.beginPath();ctx.moveTo(0,py(4));ctx.lineTo(pw,py(4));ctx.stroke();
      }
    }else{
      const counts:number[]=p.kind==='width'?data.width_counts.slice(0,7):data.dm_counts;
      counts.forEach((n,i)=>{if(p.kind==='width')fill(i-.41,i+.41,0,n,colors.histogram);else if(i>0)fill(data.dm_edges[i],data.dm_edges[i+1],0,n,colors.histogram);});
    }
    ctx.restore();
    const xt=heat?timeTicks(x0,x1,pw*.6,data.time_tz):ticks(x0,x1,p.xscale,8);
    const yt=p.kind==='stream'?Array.from({length:8},(_,i)=>i+.5).filter(v=>v>=y0&&v<=y1):ticks(y0,y1,p.yscale,6);
    ctx.strokeStyle=colors.spine;ctx.lineWidth=.9;ctx.strokeRect(0,0,pw,ph);ctx.fillStyle=colors.foreground;ctx.font='18px "DejaVu Sans", Arial, sans-serif';
    const stamp=new Intl.DateTimeFormat('en-GB',{timeZone:data.time_tz,month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:x1-x0<120?'2-digit':undefined,hour12:false});
    ctx.textAlign='center';
    for(const v of xt){const x=(v-x0)/(x1-x0)*pw;ctx.beginPath();ctx.moveTo(x,ph);ctx.lineTo(x,ph+5);ctx.stroke();
      if(heat){const parts=stamp.formatToParts(new Date(v*1000)),part=(k:string)=>parts.find(p=>p.type===k)?.value;
        ctx.fillText(`${part('month')}-${part('day')}`,x,ph+24);ctx.fillText(`${part('hour')}:${part('minute')}${x1-x0<120?':'+part('second'):''}`,x,ph+46);
      }else ctx.fillText(number(value(v,p.xscale)),x,ph+26);
    }
    ctx.textAlign='right';
    for(const v of yt){const y=(y1-v)/(y1-y0)*ph;ctx.beginPath();ctx.moveTo(-5,y);ctx.lineTo(0,y);ctx.stroke();ctx.fillText(p.kind==='stream'?String(Math.floor(v)):number(value(v,p.yscale)),-10,y+6);}
    ctx.restore();
  },[data,p,nav.changed,x0,x1,y0,y1,cw,ch,pw,ph,left,top]);
  const hoverPanel={...p,bounds:[0,0,1,1],xlim:[value(x0,p.xscale),value(x1,p.xscale)],ylim:[value(y0,p.yscale),value(y1,p.yscale)]};
  const readout=pointer?searchHover({...data,plot_hover:{...data.plot_hover,panels:[hoverPanel]}},url,pointer.x,pointer.y):null;
  return <div ref={target} className="search-range-panel" data-panel={p.kind} data-x-min={hoverPanel.xlim[0]} data-x-max={hoverPanel.xlim[1]} data-y-min={hoverPanel.ylim[0]} data-y-max={hoverPanel.ylim[1]}
    style={{left:`${left*100}%`,top:`${top*100}%`,width:`${width*100}%`,height:`${height*100}%`}}
    onPointerMove={e=>setPointer(e.buttons?null:pointerAt(e))} onPointerDown={()=>setPointer(null)} onPointerLeave={()=>setPointer(null)}>
    {nav.changed&&<canvas ref={canvas} width={Math.ceil(cw)} height={Math.ceil(ch)} style={{left:`${-pad.left/pw*100}%`,top:`${-pad.top/ph*100}%`,width:`${cw/pw*100}%`,height:`${ch/ph*100}%`}}/>}
    <RangeGesture target={target} region={[0,0,1,1]} nav={nav} onStart={()=>setPointer(null)}/>
    {pointer&&readout&&createPortal(<div role="tooltip" className="dynamic-hover-readout search-hover-readout" style={{left:Math.max(8,Math.min(window.innerWidth-310,pointer.clientX+14)),top:Math.max(8,Math.min(window.innerHeight-220,pointer.clientY+16))}}><strong>{readout.title}</strong>{readout.lines.map((line,i)=><div key={i}>{line}</div>)}</div>,pointer.target.closest('dialog')??document.body)}
  </div>;
}
