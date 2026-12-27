import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
import {mount} from './fake-react.mjs';

// useSnapMovie with a fake React and a fake server; one cache and loader for this file, as in a browser tab.
const react=new URL('./fake-react.mjs',import.meta.url).href,here=name=>tsModule(new URL(`../src/${name}.ts`,import.meta.url),{react});
globalThis.location={origin:'http://monitor'};globalThis.document={hidden:false,addEventListener(){}};globalThis.window=globalThis;globalThis.addEventListener??=()=>{};
const {useSnapMovie,readAhead}=await import(here('components/useSnapMovie'));
const {snapMovie}=await import(here('components/snapMovie'));
const tick=(ms=0)=>new Promise(r=>setTimeout(r,ms));
async function until(check,what){const t=Date.now();while(!check()){if(Date.now()-t>5000)throw new Error(`timed out: ${what}`);await tick(2);}}

const server={asked:[],open:0,most:0,hold:null};
/** Every channel of a read is at (ID of the read)/20 dB. */
function reply(q){
  const inputs=q.get('inputs').split(','),frames=q.get('frames').split(';').map(g=>({ids:g.split(',').map(Number)})),rows=frames.length*inputs.length;
  for(const f of frames)f.boards=[{ip:'a',ts:f.ids[0],zero_channels:{},invalid_channels:{}}];
  const text=new TextEncoder().encode(JSON.stringify({version:2,encoding:'steps8',step_db:.05,escapes:rows,shape:[frames.length,inputs.length,4096],inputs,frames})),size=Math.ceil(text.length/4)*4;
  const out=new Uint8Array(4+size+2*rows+rows*4096),view=new DataView(out.buffer);
  view.setUint32(0,size,true);out.fill(32,4,4+size);out.set(text,4);
  for(let r=0;r<rows;r++){view.setUint16(4+size+2*r,0xffff-2*frames[Math.floor(r/inputs.length)].ids[0],true);out[4+size+2*rows+r*4096]=255;}
  return out;
}
globalThis.fetch=async(url,init)=>{
  const q=new URL(String(url),'http://monitor').searchParams,ids=q.get('frames');
  server.asked.push(ids);server.most=Math.max(server.most,++server.open);
  try{while(server.hold?.(ids)){await tick(2);if(init?.signal?.aborted)throw new DOMException('Cancelled','AbortError');}return new Response(reply(q),{status:200});}
  finally{server.open--;}
};
const reset=()=>{server.asked=[];server.most=0;server.hold=null;};
const INPUTS=['a/0','a/1'],FREQ=[],period=first=>Array.from({length:12},(_,i)=>({ids:[first+i],at:1e6+900*(first+i),start:1e6+900*(first+i),end:1e6+900*(first+i)}));
const watch=(snapshots,index,last={current:null})=>mount(p=>useSnapMovie(p.snapshots,INPUTS,FREQ,p.index,p.last),{snapshots,index,last});

test('the read at the picture comes first and draws alone; the rest follows, four at a time',async()=>{
  reset();const snapshots=period(100),h=watch(snapshots,6);
  assert.equal(h.result.frame,null);
  await until(()=>h.result.current,'first picture');
  assert.equal(server.asked[0],'106');assert.ok(Math.abs(h.result.frame.spectrum('a/1')[4095]-5.3)<1e-5);
  await until(()=>h.result.complete,'every read');
  assert.equal(h.result.loaded,12);assert.ok(server.most<=4);
  const before=server.asked.length;h.update({...h.props,index:2});
  assert.equal(h.result.current,true,'a seek within the period draws in the same moment');assert.equal(server.asked.length,before);
  h.unmount();
});
test('the last picture stays, with its own times, until the new one is here',async()=>{
  reset();const last={current:null},h=watch(period(100),2,last);await until(()=>h.result.current,'picture');
  h.unmount();server.hold=()=>true;
  const next=watch(period(200),0,last);
  assert.equal(next.result.current,false);assert.equal(next.result.frame.snapshot.ids[0],102);
  server.hold=null;await until(()=>next.result.current,'new period');
  assert.equal(next.result.frame.snapshot.ids[0],200);next.unmount();
});
test('a closed window goes on with one download at a time, so it opens again at once',async()=>{
  reset();const snapshots=period(300),h=watch(snapshots,0);server.hold=ids=>ids!=='300';
  await until(()=>server.open===4,'the blocks after the first picture');h.unmount();
  const before=[...server.asked];server.hold=ids=>!before.includes(ids);
  await until(()=>server.asked.length>before.length,'the next block');await tick(20);assert.equal(server.open,1);
  server.hold=null;await until(()=>server.asked.length===before.length+2&&!server.open,'the rest');await tick(20);
  const again=watch(snapshots,11);
  assert.ok(again.result.current&&again.result.complete);again.unmount();
});
test('a read asked for before the window opens is downloaded once',async()=>{
  reset();const snapshots=period(400),url=snapMovie(snapshots,INPUTS,FREQ).single(0);
  server.hold=ids=>ids==='400';const early=readAhead(url),h=watch(snapshots,0);await tick(10);
  assert.equal(h.result.current,false);server.hold=null;await early;await until(()=>h.result.current,'picture');
  await until(()=>h.result.complete,'every read');assert.equal(server.asked.filter(ids=>ids==='400').length,1);h.unmount();
});
