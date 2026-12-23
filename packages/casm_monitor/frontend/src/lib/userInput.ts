/** Time of the latest pointer, wheel or key input in this tab (ms clock), for
 * background work that runs only while someone uses the tab. Loading the page
 * counts as input. Listeners run when input comes after a minute without any. */
let last=-Infinity;
const listeners=new Set<()=>void>();
export const userInput={
  last:()=>last,
  subscribe:(listener:()=>void)=>{listeners.add(listener);return()=>{listeners.delete(listener);};},
};

/** Record this tab's input; once. */
let installed=false;
export function installUserInput(now:()=>number=Date.now){
  if(installed||typeof window==='undefined')return;
  installed=true;last=now();
  const seen=()=>{const t=now(),before=last;last=t;if(t-before>60_000)listeners.forEach(f=>f());};
  for(const type of ['pointerdown','pointermove','keydown','wheel'])window.addEventListener(type,seen,{passive:true,capture:true});
}
