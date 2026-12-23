import {createContext,ReactNode,RefObject,useCallback,useContext,useEffect,useId,useMemo,useRef,useState} from 'react';
import {boxRange,clamp01,panRange,PlotRange,Point} from './plotRange';

type Mode='inspect'|'box'|'pan';
type Commands={back:()=>void;reset:()=>void;changed:boolean};
type Context={mode:Mode;report:(id:string,c:Commands|null)=>void;activate:(id:string)=>void;start:()=>void;finish:(committed:boolean)=>void};
const RangeContext=createContext<Context|null>(null);
export function PlotRangeProvider({children,onStart,onIdle,inline=false,actions}:{children:ReactNode;onStart?:()=>void;onIdle?:()=>void;inline?:boolean;actions?:ReactNode}) {
  const [mode,setMode]=useState<Mode>(inline?'box':'inspect'),[version,update]=useState(0);
  const registry=useRef(new Map<string,Commands>()),active=useRef(''),callbacks=useRef({onStart,onIdle});callbacks.current={onStart,onIdle};
  const report=useCallback((id:string,c:Commands|null)=>{if(c)registry.current.set(id,c);else registry.current.delete(id);update(n=>n+1);},[]);
  const activate=useCallback((id:string)=>{active.current=id;update(n=>n+1);},[]);
  const value=useMemo(()=>({mode,report,activate,start:()=>callbacks.current.onStart?.(),finish:(committed:boolean)=>{
    if(!committed&&![...registry.current.values()].some(c=>c.changed))callbacks.current.onIdle?.();
  }}),[mode,report,activate]);
  const current=registry.current.get(active.current);
  const changed=[...registry.current.values()].some(c=>c.changed);
  useEffect(()=>{if(!changed)callbacks.current.onIdle?.();},[changed]);
  return <RangeContext.Provider value={value}>
    {!!registry.current.size&&<div className={`figure-range-controls${inline?' inline-range-controls':''}`} aria-label="Plot range controls" data-version={version}>
      {(['inspect','box','pan'] as Mode[]).map(m=><button key={m} aria-pressed={mode===m} onClick={()=>setMode(m)}>{m==='inspect'?'Inspect':m==='box'?'Box zoom':'Pan'}</button>)}
      <button disabled={!current?.changed} onClick={()=>current?.back()}>Back</button>
      <button disabled={!changed} onClick={()=>registry.current.forEach(c=>c.reset())}>Reset ranges</button>
      {actions}
      <span>{inline?(changed?'Zoomed · pinned data':mode==='box'?'Drag to zoom · hover for values':mode==='pan'?'Drag to pan':'Hover for values'):mode==='inspect'?'Hover for values. Choose Box zoom to select a region.':mode==='box'?'Drag a rectangle inside one plot. Esc cancels.':'Drag inside a plot to pan its data range.'}</span>
    </div>}
    {children}
  </RangeContext.Provider>;
}

/** Each main-view plot has independent controls. Freeze only the plot being
 * inspected, including its labels and expand action; reset resumes refresh.
 * Use a key for explicit selection changes, never for automatic refreshes.
 */
export function InlinePlot({children,onExpand,onStart}:{children:ReactNode;onExpand?:()=>void;onStart?:()=>void}) {
  const latest=useRef({children,onExpand});latest.current={children,onExpand};
  const [pinned,setPinned]=useState<typeof latest.current|null>(null);
  const shown=pinned??latest.current;
  const clear=useCallback(()=>setPinned(null),[]);
  return <div className="inline-plot" data-pinned={!!pinned}>
    <PlotRangeProvider inline onStart={()=>{setPinned(p=>p??latest.current);onStart?.();}} onIdle={clear}
      actions={shown.onExpand&&<button className="inline-expand" aria-label="Expand plot" title="Expand plot" onClick={shown.onExpand}>↗</button>}>
      {shown.children}
    </PlotRangeProvider>
  </div>;
}

export function usePlotRange(full:PlotRange,identity:string) {
  const context=useContext(RangeContext),id=useId();
  const [state,setState]=useState<{identity:string;history:PlotRange[]}>({identity,history:[]});
  const history=state.identity===identity?state.history:[];
  const changed=history.length>0,range=history[history.length-1]??full;
  const reset=useCallback(()=>setState({identity,history:[]}),[identity]);
  const back=useCallback(()=>setState(s=>({identity,history:s.identity===identity?s.history.slice(0,-1):[]})),[identity]);
  const report=context?.report;
  useEffect(()=>{report?.(id,{back,reset,changed});return()=>report?.(id,null);},[report,id,back,reset,changed]);
  return {context,id,full,range,changed,commit:(next:PlotRange)=>{
    if(!next.some((v,i)=>v!==range[i]))return false;
    setState({identity,history:[...history.slice(-49),next]});return true;
  }};
}

/** Capture gestures on the real plot. Only this light rectangle moves during drag.
 * The scientific plot redraws once on release; normal hover events pass through.
 */
export function RangeGesture({target,region,nav,onStart}:{target:RefObject<HTMLElement|SVGSVGElement>;region:PlotRange;nav:ReturnType<typeof usePlotRange>;onStart?:()=>void}) {
  const box=useRef<HTMLDivElement>(null),latest=useRef({region,nav,onStart});latest.current={region,nav,onStart};
  const enabled=!!nav.context,mode=nav.context?.mode;
  useEffect(()=>{
    const el=target.current as HTMLElement|null;if(!el||!enabled)return;
    el.setAttribute('data-range-mode',mode??'inspect');
    let drag:{a:Point;id:number;rect:DOMRect;mode:Mode;range:PlotRange;full:PlotRange}|null=null,suppressUntil=0;
    const point=(e:PointerEvent):Point=>{const r=drag?.rect??el.getBoundingClientRect(),[l,t,w,h]=latest.current.region;return [((e.clientX-r.left)/r.width-l)/w,((e.clientY-r.top)/r.height-t)/h];};
    const cancel=(notify=true)=>{const d=drag;drag=null;if(d&&el.hasPointerCapture(d.id))el.releasePointerCapture(d.id);if(box.current)box.current.style.display='none';if(d&&notify)latest.current.nav.context?.finish(false);};
    const cancelled=()=>cancel();
    const down=(e:PointerEvent)=>{
      const {nav}=latest.current;if(e.button!==0||e.isPrimary===false||nav.context?.mode==='inspect')return;
      const a=point(e);if(a.some(v=>v<0||v>1))return;
      e.preventDefault();e.stopPropagation();latest.current.onStart?.();nav.context!.activate(nav.id);nav.context!.start();
      drag={a,id:e.pointerId,rect:el.getBoundingClientRect(),mode:nav.context!.mode,range:nav.range,full:nav.full};el.setPointerCapture(e.pointerId);
    };
    const move=(e:PointerEvent)=>{
      if(!drag||e.pointerId!==drag.id)return;e.preventDefault();e.stopPropagation();
      const b=point(e),[l,t,w,h]=latest.current.region,parent=box.current?.parentElement?.getBoundingClientRect();
      if(box.current&&parent){const a=drag.a,r=drag.rect;
        Object.assign(box.current.style,{display:'block',left:`${r.left-parent.left+(l+Math.min(a[0],clamp01(b[0]))*w)*r.width}px`,top:`${r.top-parent.top+(t+Math.min(a[1],clamp01(b[1]))*h)*r.height}px`,width:`${Math.abs(clamp01(b[0])-a[0])*w*r.width}px`,height:`${Math.abs(clamp01(b[1])-a[1])*h*r.height}px`});
      }
    };
    const up=(e:PointerEvent)=>{
      if(!drag||e.pointerId!==drag.id)return;e.preventDefault();e.stopPropagation();
      const d=drag,b=point(e),[, ,w,h]=latest.current.region;
      const dx=Math.abs(clamp01(b[0])-d.a[0])*w*d.rect.width,dy=Math.abs(clamp01(b[1])-d.a[1])*h*d.rect.height;
      const next=d.mode==='pan'?(Math.max(dx,dy)>=5?panRange(d.range,d.full,d.a,b):null):dx>=5&&dy>=5?boxRange(d.range,d.a,b):null;
      suppressUntil=performance.now()+350;cancel(false);const committed=next?latest.current.nav.commit(next):false;latest.current.nav.context?.finish(committed);
    };
    const click=(e:Event)=>{if(performance.now()<suppressUntil){e.preventDefault();e.stopPropagation();}};
    const key=(e:KeyboardEvent)=>{if(drag&&e.key==='Escape'){e.preventDefault();e.stopImmediatePropagation();cancel();}};
    el.addEventListener('pointerdown',down,true);el.addEventListener('pointermove',move,true);el.addEventListener('pointerup',up,true);
    el.addEventListener('pointercancel',cancelled);el.addEventListener('lostpointercapture',cancelled);el.addEventListener('click',click,true);
    window.addEventListener('keydown',key,true);window.addEventListener('resize',cancelled);window.addEventListener('scroll',cancelled,true);
    return()=>{cancel();el.removeEventListener('pointerdown',down,true);el.removeEventListener('pointermove',move,true);el.removeEventListener('pointerup',up,true);el.removeEventListener('pointercancel',cancelled);el.removeEventListener('lostpointercapture',cancelled);el.removeEventListener('click',click,true);window.removeEventListener('keydown',key,true);window.removeEventListener('resize',cancelled);window.removeEventListener('scroll',cancelled,true);};
  },[target,enabled,mode]);
  return enabled?<div ref={box} className="plot-range-selection" aria-hidden="true"/>:null;
}

export function useRangeViewer(){return !!useContext(RangeContext);}
