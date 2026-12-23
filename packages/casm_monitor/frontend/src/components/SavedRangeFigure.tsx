import {useEffect,useLayoutEffect,useRef,useState} from 'react';
import {RangeGesture,usePlotRange} from './PlotRange';
import {niceTicks,timeTicks} from './vis/PlotTicks';

type Line={x:(number|null)[];y:(number|null)[];color:string;width:number;dash:boolean;connected:boolean;marker:boolean};
type Mesh={x:number[];y:number[];src:string};
type Panel={bounds:number[];tick_boxes:number[][];xlim:number[];ylim:number[];xscale:string;yscale:string;xlabel:string;ylabel:string;time:{origin:number;scale:number}|null;time_tz:string;face:string;lines:Line[];meshes:Mesh[]};
type Figure={version:number;plot_url:string;width:number;height:number;panels:Panel[]};
const axis=(v:number,scale:string)=>scale==='log'?Math.log10(v):v;
const inverse=(v:number,scale:string)=>scale==='log'?10**v:v;
const number=(v:number)=>Number(v.toPrecision(4)).toString();

/** This module and its immutable artist sidecar load only on explicit expansion. */
export default function SavedRangeFigure({url,rangeUrl,label}:{url:string;rangeUrl:string;label:string}){
  const [data,setData]=useState<Figure|null>(null),[error,setError]=useState('');
  useEffect(()=>{
    const controller=new AbortController();setData(null);setError('');
    fetch(rangeUrl,{signal:controller.signal}).then(async r=>{if(!r.ok)throw new Error('Saved range data unavailable');return r.json();}).then((d:Figure)=>{
      if(d.version!==1||d.plot_url!==url)throw new Error('Saved range data does not match this image');
      setData(d);
    }).catch(e=>{if(e.name!=='AbortError')setError(e.message);});
    return()=>controller.abort();
  },[url,rangeUrl]);
  return <><div className="saved-range-figure"><img src={url} alt={label} draggable={false}/>
    {data&&data.panels.map((p,i)=><SavedPanel key={i} panel={p} figure={data} index={i}/>)}</div>
    {error&&<p role="status">{error}. Display magnification remains available.</p>}</>;
}

function SavedPanel({panel:p,figure:fig,index}:{panel:Panel;figure:Figure;index:number}){
  const target=useRef<HTMLDivElement>(null),canvas=useRef<HTMLCanvasElement>(null);
  const [images,setImages]=useState<HTMLImageElement[]>([]),[hover,setHover]=useState('');
  useEffect(()=>{let active=true;Promise.all(p.meshes.map(async m=>{const img=new Image();img.src=m.src;await img.decode();return img;})).then(a=>{if(active)setImages(a);});return()=>{active=false;};},[p]);
  const nav=usePlotRange([axis(p.xlim[0],p.xscale),axis(p.xlim[1],p.xscale),axis(p.ylim[0],p.yscale),axis(p.ylim[1],p.yscale)],`${fig.plot_url}/${index}`);
  const [x0,x1,y0,y1]=nav.range,[left,top,width,height]=p.bounds,pw=fig.width*width,ph=fig.height*height;
  const pad={left:110,top:30,right:45,bottom:60},cw=Math.ceil(pw+pad.left+pad.right),ch=Math.ceil(ph+pad.top+pad.bottom);
  useLayoutEffect(()=>{
    if(!canvas.current||!nav.changed)return;
    const ctx=canvas.current.getContext('2d')!;
    ctx.clearRect(0,0,cw,ch);ctx.save();ctx.translate(pad.left,pad.top);ctx.fillStyle='white';
    for(const [l,t,w,h] of p.tick_boxes)ctx.fillRect((l-left)*fig.width-3,(t-top)*fig.height-3,w*fig.width+6,h*fig.height+6);
    ctx.fillRect(-7,0,7,ph);ctx.fillRect(0,ph,pw,8);
    ctx.fillStyle=p.face;ctx.fillRect(0,0,pw,ph);ctx.save();ctx.beginPath();ctx.rect(0,0,pw,ph);ctx.clip();
    const x=(v:number)=>(axis(v,p.xscale)-x0)/(x1-x0)*pw,y=(v:number)=>(y1-axis(v,p.yscale))/(y1-y0)*ph;
    ctx.imageSmoothingEnabled=false;
    p.meshes.forEach((mesh,i)=>{
      const img=images[i];if(!img)return;
      const xs=mesh.x.map(x),ys=mesh.y.map(y);
      // Merge equally spaced cells, but keep explicit irregular/gap edges.
      const runs=(a:number[])=>{const out:number[][]=[];for(let first=0;first<a.length-1;){let last=first+1;const step=a[last]-a[first];while(last<a.length-1&&Math.abs(a[last+1]-a[last]-step)<Math.max(1e-8,Math.abs(step)*1e-6))last++;out.push([first,last]);first=last;}return out;};
      for(const [a,b] of runs(xs))for(const [c,d] of runs(ys)){
        if(xs[b]<0||xs[a]>pw||ys[d]<0||ys[c]>ph)continue;
        ctx.drawImage(img,a,c,b-a,d-c,xs[a],ys[c],xs[b]-xs[a],ys[d]-ys[c]);
      }
    });
    for(const line of p.lines){
      ctx.strokeStyle=line.color;ctx.fillStyle=line.color;ctx.lineWidth=line.width*130/72;ctx.setLineDash(line.dash?[7,4]:[]);ctx.beginPath();let active=false;
      line.x.forEach((v,i)=>{
        const value=line.y[i];if(v===null||value===null||!Number.isFinite(x(v)+y(value))){active=false;return;}
        const px=x(v),py=y(value);
        if(line.connected){if(active)ctx.lineTo(px,py);else ctx.moveTo(px,py);active=true;}
        if(line.marker&&px>=0&&px<=pw&&py>=0&&py<=ph)ctx.fillRect(px-1.1,py-1.1,2.2,2.2);
      });ctx.stroke();
    }
    ctx.restore();ctx.setLineDash([]);ctx.lineWidth=1;ctx.strokeStyle='#555';ctx.strokeRect(0,0,pw,ph);ctx.fillStyle='#252525';ctx.font='16px "DejaVu Sans", Arial, sans-serif';
    const clock=p.time,xt=clock?timeTicks(clock.origin+x0*clock.scale,clock.origin+x1*clock.scale,pw*.6,p.time_tz).map(t=>(t-clock.origin)/clock.scale):niceTicks(x0,x1,7);
    const stamp=new Intl.DateTimeFormat('en-GB',{timeZone:p.time_tz,month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:clock&&(x1-x0)*clock.scale<120?'2-digit':undefined,hour12:false});
    ctx.textAlign='center';
    for(const v of xt){const px=(v-x0)/(x1-x0)*pw;ctx.beginPath();ctx.moveTo(px,ph);ctx.lineTo(px,ph+5);ctx.stroke();
      if(clock){const parts=stamp.formatToParts(new Date((clock.origin+v*clock.scale)*1000)),part=(s:string)=>parts.find(p=>p.type===s)?.value;ctx.fillText(`${part('month')}-${part('day')}`,px,ph+22);ctx.fillText(`${part('hour')}:${part('minute')}${part('second')?':'+part('second'):''}`,px,ph+41);}
      else ctx.fillText(number(inverse(v,p.xscale)),px,ph+24);
    }
    ctx.textAlign='right';for(const v of niceTicks(y0,y1,6)){const py=(y1-v)/(y1-y0)*ph;ctx.beginPath();ctx.moveTo(-5,py);ctx.lineTo(0,py);ctx.stroke();ctx.fillText(number(inverse(v,p.yscale)),-9,py+5);}
    ctx.restore();
  },[p,fig,images,nav.changed,x0,x1,y0,y1,cw,ch,pw,ph,left,top]);
  return <div ref={target} className="saved-range-panel" data-panel={index} data-x-min={inverse(x0,p.xscale)} data-x-max={inverse(x1,p.xscale)} data-y-min={inverse(y0,p.yscale)} data-y-max={inverse(y1,p.yscale)}
    style={{left:`${left*100}%`,top:`${top*100}%`,width:`${width*100}%`,height:`${height*100}%`}}
    onPointerMove={e=>{const r=e.currentTarget.getBoundingClientRect(),vx=inverse(x0+(e.clientX-r.left)/r.width*(x1-x0),p.xscale),vy=inverse(y1-(e.clientY-r.top)/r.height*(y1-y0),p.yscale);
      const label=p.time?new Intl.DateTimeFormat('en-GB',{timeZone:p.time_tz,dateStyle:'short',timeStyle:'medium'}).format(new Date((p.time.origin+vx*p.time.scale)*1000))+' '+p.time_tz:number(vx);
      setHover(e.buttons?'':`Cursor: ${p.xlabel} ${label}; ${p.ylabel} ${number(vy)}`);}} onPointerLeave={()=>setHover('')} title={hover}>
    {nav.changed&&<canvas ref={canvas} width={cw} height={ch} style={{left:`${-pad.left/pw*100}%`,top:`${-pad.top/ph*100}%`,width:`${cw/pw*100}%`,height:`${ch/ph*100}%`}}/>}
    <RangeGesture target={target} region={[0,0,1,1]} nav={nav} onStart={()=>setHover('')}/>
  </div>;
}
