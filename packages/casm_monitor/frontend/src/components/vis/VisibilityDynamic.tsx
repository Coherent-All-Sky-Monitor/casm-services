import {memo,useLayoutEffect,useRef,useState} from 'react';
import {axisLabel,clock,number} from './ArrayPlots';
import {frequencyLabel,niceTicks,timeTicks} from './PlotTicks';
import {powerLabel} from '../powerScale';
import {DynamicReadout,Pointer,pointerAt} from './DynamicHover';
import {dynamicBounds,integrationAt} from './dynamicHoverModel';
import {RangeGesture,usePlotRange} from '../PlotRange';
import {hoverValue,hoverView,paletteName} from '../../lib/visibilityStrips';
import {drawnChannels,rowPixels} from './historyStrips';
import type {HistoryFrame} from './useHistoryStrips';
import {colours} from './useStripWaterfalls';
import {useHoverValues} from './StripRaster';

/** Drawn buckets of the History waterfalls: one small canvas per saved bucket
 * and pair, one pixel per integration and drawn channel. A bucket is painted
 * once, then only where a strip arrived; moving the window only copies. */
type Bucket={canvas:HTMLCanvasElement;base:string;rows:unknown[]};
const buckets=new Map<string,Bucket>();let bucketBytes=0;
const BUCKET_BYTES=256*1024**2;
function bucket(f:HistoryFrame,p:number,pair:number,conjugate:boolean,height:number){
  const {strips:s,m}=f,{first,count}=s.buckets[p],key=`${m.id}|${s.encoding}|${pair}|${conjugate}|${height}|${p}`,limits=f.limits[pair],base=`${f.kind}|${limits.join()}`;
  let b=buckets.get(key);
  if(b){buckets.delete(key);buckets.set(key,b);}
  else{
    const canvas=document.createElement('canvas');canvas.width=count;canvas.height=height;
    b={canvas,base:'',rows:[]};buckets.set(key,b);bucketBytes+=4*count*height;
    for(const [k,old] of buckets){if(bucketBytes<=BUCKET_BYTES)break;if(old===b)break;buckets.delete(k);bucketBytes-=4*old.canvas.width*old.canvas.height;}
  }
  const rows=Array.from({length:count},(_,j)=>s.at(first+j)),ids=rows.map(r=>r&&`${r.strip.url}#${r.row}`),all=b.base!==base;
  let a=0;while(!all&&a<count&&ids[a]===b.rows[a])a++;
  let e=count;while(!all&&e>a&&ids[e-1]===b.rows[e-1])e--;
  if(all)e=count;
  if(e>a){
    const image=new ImageData(e-a,height);
    rowPixels(rows.slice(a,e),pair,drawnChannels(m.freq_mhz.length,height),f.kind,limits,colours(m.strips,paletteName(f.kind)),conjugate,new Uint32Array(image.data.buffer));
    b.canvas.getContext('2d')!.putImageData(image,a,0);b.base=base;b.rows=ids;
  }
  return b.canvas;
}

/** One pair's moving window ending at the frame's integration, drawn from strips. */
export const VisibilityDynamic=memo(function VisibilityDynamic({frame:f,pair,zone,mini=false,conjugate=false}:{frame:HistoryFrame;pair:number;zone:string;mini?:boolean;conjugate?:boolean}){
  const {m,index,strips,view:{quantity:q,mode}}=f,powerScale=mode==='auto'&&q==='amp'?f.view.powerScale:undefined;
  const ref=useRef<HTMLCanvasElement>(null),box=useRef<HTMLDivElement>(null);
  const [pointer,setPointer]=useState<Pointer|null>(null);
  const [size,setSize]=useState({width:640,height:360,ratio:1});
  const channels=m.freq_mhz.length,fullF0=Math.min(m.freq_mhz[0],m.freq_mhz[channels-1]),fullF1=Math.max(m.freq_mhz[0],m.freq_mhz[channels-1]),fullEnd=m.times[index];
  const nav=usePlotRange([fullEnd-m.window_s,fullEnd,fullF0,fullF1],`${index}/${pair}/${q}/${powerScale}`);
  const [start,end,f0,f1]=nav.range,limits=f.limits[pair];
  useLayoutEffect(()=>{
    const measure=()=>{
      const el=box.current!;const width=Math.round(el.clientWidth),height=Math.round(el.clientHeight);
      if(width&&height)setSize(old=>old.width===width&&old.height===height?old:{width,height,ratio:Math.min(2,window.devicePixelRatio||1)});
    };
    measure();const observer=new ResizeObserver(measure);observer.observe(box.current!);return()=>observer.disconnect();
  },[]);
  useLayoutEffect(()=>{
    const canvas=ref.current!,ctx=canvas.getContext('2d');if(!ctx)return;
    const w=size.width,h=size.height,{left:l,top,width:pw,height:ph,large}=dynamicBounds(w,h,mini),font=large?13:10;
    ctx.setTransform(size.ratio,0,0,size.ratio,0,0);
    ctx.fillStyle='white';ctx.fillRect(0,0,w,h);ctx.fillStyle='#1d232b';ctx.fillRect(l,top,pw,ph);
    ctx.save();ctx.beginPath();ctx.rect(l,top,pw,ph);ctx.clip();ctx.imageSmoothingEnabled=false;
    // The channels this height shows; every channel once zoomed.
    const rows=nav.changed?channels:Math.min(channels,Math.max(1,Math.round(ph*size.ratio)));
    for(let p=strips.bucketOf[f.first];p<=strips.bucketOf[index];p++){
      const image=bucket(f,p,pair,conjugate,rows),{first:base,count}=strips.buckets[p],T=m.times;
      // Split each bucket at actual gaps. No interpolation or holding across gaps.
      for(let first=0;first<count&&base+first<=index;){
        let last=first;while(last+1<count&&base+last+1<=index&&Math.abs(T[base+last+1]-T[base+last]-m.integration_s)<m.integration_s*.05)last++;
        const a=T[base+first]-m.integration_s/2,b=T[base+last]+m.integration_s/2;
        ctx.drawImage(image,first,0,last-first+1,rows,l+(a-start)/(end-start)*pw,top+(f1-fullF1)/(f1-f0)*ph,(b-a)/(end-start)*pw,(fullF1-fullF0)/(f1-f0)*ph);
        first=last+1;
      }
    }
    ctx.restore();if(mini)return;
    ctx.strokeStyle='#4e5967';ctx.lineWidth=1;ctx.strokeRect(l,top,pw,ph);
    ctx.fillStyle='#263247';ctx.font=`${font}px Arial, sans-serif`;ctx.textAlign='right';
    for(const v of niceTicks(f0,f1,Math.max(5,Math.min(10,Math.floor(ph/20)+1)))){
      const y=top+(f1-v)/(f1-f0)*ph;ctx.fillText(frequencyLabel(v),l-8,y+4);ctx.beginPath();ctx.moveTo(l-4,y);ctx.lineTo(l,y);ctx.stroke();
    }
    ctx.save();ctx.translate(large?17:12,top+ph/2);ctx.rotate(-Math.PI/2);ctx.textAlign='center';ctx.fillText('Frequency (MHz)',0,0);ctx.restore();
    ctx.textAlign='center';for(const t of timeTicks(start,end,pw,zone)){
      const x=l+(t-start)/(end-start)*pw;ctx.fillText(clock(t,zone,false,end-start),x,top+ph+18);ctx.beginPath();ctx.moveTo(x,top+ph);ctx.lineTo(x,top+ph+4);ctx.stroke();
    }
    ctx.fillText(`Time (${zone==='UTC'?'UTC':'OVRO local'})`,l+pw/2,top+ph+(large?37:31));
    ctx.textAlign='left';ctx.fillText(powerScale?powerLabel(powerScale):axisLabel(q)+(q==='amp'?' · log':''),l,top+ph+(large?61:49));
    const palette=m.strips.palettes[paletteName(f.kind)],bar=Math.min(175,pw*.43),x=l+pw-bar,y=top+ph+(large?48:37);
    palette.forEach((rgb,k)=>{ctx.fillStyle=`rgb(${rgb.join(',')})`;ctx.fillRect(x+k*bar/palette.length,y,bar/palette.length+1,large?9:7);});
    ctx.fillStyle='#263247';const [lo,hi]=limits;ctx.font=`${large?12:9}px Arial, sans-serif`;
    ctx.textAlign='left';ctx.fillText(q==='phase'?'−π':number(lo),x,y+(large?26:20));
    ctx.textAlign='center';ctx.fillText(q==='phase'?'0':number(q==='amp'&&!powerScale?Math.sqrt(lo*hi):(lo+hi)/2),x+bar/2,y+(large?26:20));
    ctx.textAlign='right';ctx.fillText(q==='phase'?'π':number(hi),x+bar,y+(large?26:20));
  },[f,pair,zone,mini,conjugate,size,start,end,f0,f1,nav.changed]);
  const bounds=dynamicBounds(size.width,size.height,mini);
  const x=pointer?(pointer.x*size.width-bounds.left)/bounds.width:-1,y=pointer?(pointer.y*size.height-bounds.top)/bounds.height:-1;
  const inside=x>=0&&x<1&&y>=0&&y<1;
  const time=start+x*(end-start),t=inside?integrationAt(m.times,time,m.integration_s,index):-1;
  const channel=Math.max(0,Math.min(channels-1,Math.floor((fullF1-f1+y*(f1-f0))/(fullF1-fullF0)*channels)));
  // Exact values of the integration under the pointer, not the colour's code.
  const c=t>=0?m.strips.chunks[strips.chunkOf[t]]:undefined;
  const exact=useHoverValues(c&&{strip:{url:strips.full[strips.chunkOf[t]],v:c.v,times:m.times.slice(c.first,c.first+c.count),count:c.count,channels},pair},hoverView(f.kind,q));
  let value=c&&exact?.values?hoverValue(exact.values,t-c.first,channel):null;
  if(value!==null&&conjugate&&(q==='imag'||q==='phase'))value=-value;
  return <div ref={box} className={`vis-movie-dynamic-frame${mini?' mini':''}`}><canvas ref={ref} width={Math.round(size.width*size.ratio)} height={Math.round(size.height*size.ratio)} className="vis-movie-dynamic" role="img"
    data-frame={index} data-pair={pair} data-power-scale={powerScale} aria-label={`${powerScale?powerLabel(powerScale):axisLabel(q)} dynamic spectrum; time ${zone==='UTC'?'UTC':'OVRO local'}, frequency MHz`}
    data-x-min={start} data-x-max={end} data-y-min={f0} data-y-max={f1}
    onPointerDown={()=>setPointer(null)} onPointerMove={e=>setPointer(e.buttons?null:pointerAt(e))} onPointerLeave={()=>setPointer(null)}/>
    <RangeGesture target={ref} region={[bounds.left/size.width,bounds.top/size.height,bounds.width/size.width,bounds.height/size.height]} nav={nav} onStart={()=>setPointer(null)}/>
    {inside&&<DynamicReadout pointer={pointer} time={t>=0?m.times[t]:time} freq={m.freq_mhz[channel]} value={value} label={powerScale?powerLabel(powerScale):axisLabel(q)} zone={zone}
      message={!c||exact?.values?undefined:exact?.error??'Loading values…'}/>}
  </div>;
});
