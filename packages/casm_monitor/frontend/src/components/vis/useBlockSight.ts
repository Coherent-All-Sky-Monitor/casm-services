import {useEffect,useState,type RefObject} from 'react';
import type {BlockSight} from './provisionalInputs';

/** Whether the element is within `screens` heights of the scroll viewport
 * (`root`, else the window) and whether it is on screen; `seen` latches once it
 * was near. Without IntersectionObserver every block counts as on screen. */
export function useBlockSight(ref:RefObject<Element|null>,screens:number,root?:RefObject<Element|null>):BlockSight{
  const [near,setNear]=useState(false),[visible,setVisible]=useState(false),[seen,setSeen]=useState(false);
  useEffect(()=>{
    const el=ref.current;if(!el)return;
    if(typeof IntersectionObserver==='undefined'){setNear(true);setVisible(true);setSeen(true);return;}
    const r=root?.current??null,pad=`${Math.round(screens*100)}%`;
    const around=new IntersectionObserver(es=>{const on=es[es.length-1].isIntersecting;setNear(on);if(on)setSeen(true);},{root:r,rootMargin:`${pad} 0px ${pad} 0px`});
    const inside=new IntersectionObserver(es=>setVisible(es[es.length-1].isIntersecting),{root:r});
    around.observe(el);inside.observe(el);
    return()=>{around.disconnect();inside.disconnect();};
  },[ref,root,screens]);
  return {near,visible,seen};
}
