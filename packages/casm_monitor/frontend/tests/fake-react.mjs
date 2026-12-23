// Hooks for node tests: one component per mount(), effects run after each
// render in order, a state change re-renders on the next microtask.
let current=null;
class Effect{constructor(deps,cleanup){this.deps=deps;this.cleanup=cleanup;}}
const same=(a,b)=>!!a&&!!b&&a.length===b.length&&a.every((x,i)=>Object.is(x,b[i]));
const hook=()=>{if(!current)throw new Error('hook outside a component');return [current,current.i++];};
export function useState(initial){
  const [h,i]=hook();
  if(!(i in h.slots))h.slots[i]={value:typeof initial==='function'?initial():initial};
  const slot=h.slots[i];
  return [slot.value,next=>{const v=typeof next==='function'?next(slot.value):next;if(Object.is(v,slot.value))return;slot.value=v;h.schedule();}];
}
export function useRef(value){const [h,i]=hook();if(!(i in h.slots))h.slots[i]={current:value};return h.slots[i];}
export function useMemo(make,deps){
  const [h,i]=hook(),slot=h.slots[i];
  if(slot&&same(slot.deps,deps))return slot.value;
  const value=make();h.slots[i]={deps,value};return value;
}
export const useCallback=(f,deps)=>useMemo(()=>f,deps);
export function useEffect(run,deps){
  const [h,i]=hook(),slot=h.slots[i];
  if(slot instanceof Effect&&deps&&same(slot.deps,deps))return;
  h.effects.push({i,run,deps});
}
export const useLayoutEffect=useEffect;
/** Render `component(props)` now; `update` re-renders with new props, `unmount` runs every cleanup. */
export function mount(component,props){
  const h={slots:[],effects:[],props,result:undefined,alive:true,queued:false,renders:0};
  h.schedule=()=>{if(h.queued||!h.alive)return;h.queued=true;queueMicrotask(()=>{h.queued=false;h.render();});};
  h.render=()=>{
    if(!h.alive)return;
    current=h;h.i=0;h.effects=[];
    try{h.result=component(h.props);}finally{current=null;}
    h.renders++;
    for(const e of h.effects){const old=h.slots[e.i];if(old instanceof Effect)old.cleanup?.();h.slots[e.i]=new Effect(e.deps,e.run());}
  };
  h.update=next=>{h.props=next;h.render();};
  h.unmount=()=>{h.alive=false;for(const s of h.slots)if(s instanceof Effect)s.cleanup?.();};
  h.render();
  return h;
}
