import {memo,useEffect,useLayoutEffect,useRef,useState} from 'react';
import {niceTicks} from './vis/PlotTicks';
import {number} from './vis/ArrayPlots';
import {dbOffset,SNAP_FREQ_LIMITS,SNAP_REFERENCE_POWER} from './snapPower';
import type {PowerScale} from './powerScale';
import {dbToLinear} from '../lib/spectrumUtils';
import {drawTrace,type Frame} from './snapTrace';

const TRACE='#194fa3',OUTSIDE='#b9540b';
const [F0,F1]=SNAP_FREQ_LIMITS;

const Axes=memo(function Axes({width,height,box,lo,hi,scale}:{width:number;height:number;box:Frame;lo:number;hi:number;scale:PowerScale}){
  const {left,right,top,bottom}=box,x=(v:number)=>left+(v-F0)/(F1-F0)*(right-left),y=(v:number)=>top+(hi-v)/(hi-lo)*(bottom-top);
  return <svg viewBox={`0 0 ${width} ${height}`} role="img" data-power-scale={scale} data-y-min={lo} data-y-max={hi} aria-label={`Power ${scale==='db'?'(dB)':'(native)'} versus frequency (MHz), 4096 channels`}>
    {niceTicks(lo,hi,Math.min(8,Math.max(2,(bottom-top)/28))).map(v=><g key={v}><line className="snap-guide" x1={left} x2={right} y1={y(v)} y2={y(v)}/><text x={left-7} y={y(v)+4} textAnchor="end">{number(v)}</text></g>)}
    {niceTicks(F0,F1,Math.min(14,(right-left)/42)).map(v=><g key={v}><line className="snap-guide" x1={x(v)} x2={x(v)} y1={top} y2={bottom}/><text x={x(v)} y={bottom+18} textAnchor="middle">{v}</text></g>)}
    <path className="snap-axis" d={`M${left},${top}V${bottom}H${right}`}/>
    <text x={(left+right)/2} y={height-7} textAnchor="middle">Frequency (MHz)</text>
    <text transform={`translate(11 ${(top+bottom)/2}) rotate(-90)`} textAnchor="middle">{scale==='db'?'Power (dB)':'Power (native)'}</text>
  </svg>;
});

/** One input of a played read: axes that stay, and its trace on a canvas, so a step
 * redraws a hundred inputs in a few hundredths of a second. Every channel is drawn. */
export const SnapMoviePlot=memo(function SnapMoviePlot({freq,values,range:[lo,hi],powerScale}:{freq:number[];values:Float32Array|null;range:[number,number];powerScale:PowerScale}){
  const host=useRef<HTMLDivElement>(null),canvas=useRef<HTMLCanvasElement>(null),[size,setSize]=useState({width:0,height:0});
  useEffect(()=>{
    const el=host.current!,measure=()=>{if(el.clientWidth)setSize({width:Math.max(200,el.clientWidth),height:Math.max(105,el.clientHeight)});};
    const observer=new ResizeObserver(measure);observer.observe(el);measure();return()=>observer.disconnect();
  },[]);
  const {width,height}=size,box=useRef<Frame>(null!);
  const left=powerScale==='linear'?65:43,right=width-16,top=7,bottom=height-43;
  if(!box.current||box.current.left!==left||box.current.right!==right||box.current.bottom!==bottom)box.current={left,right,top,bottom};
  useLayoutEffect(()=>{
    const el=canvas.current;if(!el||!width)return;
    const scale=window.devicePixelRatio||1,w=Math.round(width*scale),h=Math.round(height*scale);
    if(el.width!==w||el.height!==h){el.width=w;el.height=h;}
    const g=el.getContext('2d')!;g.clearRect(0,0,w,h);
    if(values&&freq.length===values.length){
      const n=values.length,x=new Float64Array(n),y=new Float64Array(n),shift=dbOffset(SNAP_REFERENCE_POWER);
      const kx=(right-left)*scale/(F1-F0),ky=(bottom-top)*scale/(hi-lo);g.fillStyle=OUTSIDE;
      for(let i=0;i<n;i++){
        const v=powerScale==='linear'?dbToLinear(values[i])??NaN:values[i]+shift;
        x[i]=left*scale+(freq[i]-F0)*kx;y[i]=top*scale+(hi-v)*ky;
        if(v<lo||v>hi)g.fillRect(x[i]-2*scale,(v>hi?top:bottom-4)*scale,4*scale,4*scale);
      }
      drawTrace(g,x,y,{left:left*scale,right:right*scale,top:top*scale,bottom:bottom*scale},scale,TRACE);
    }
    el.dataset.drawn=String(!!values);
  },[values,freq,lo,hi,width,height,powerScale]);
  return <div className="snap-plot snap-plot-compact snap-movie-plot" ref={host}>
    {width>0&&<><Axes width={width} height={height} box={box.current} lo={lo} hi={hi} scale={powerScale}/><canvas ref={canvas} aria-hidden="true"/></>}
    {!values&&<span className="snap-movie-none">No saved spectrum</span>}
  </div>;
});
