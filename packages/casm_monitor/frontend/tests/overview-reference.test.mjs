import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const {referenceBaseline}=await import(tsModule(new URL('../src/components/overviewReference.ts',import.meta.url)));
const at=h=>new Date(Date.UTC(2026,0,10)+h*3600_000).toISOString(),unix=h=>Date.parse(at(h))/1000;
const inputs=[{packet_idx:2,station:'N1E1'},{packet_idx:8,station:'N1E3'}];
const catalog=(extra={})=>({inputs,layouts:[{id:'a',date:'2026-01-01'}],baselines:[],reference_pair:[2,8],
  availability:[{stream:'vis_avg8',t0:unix(-1000)},{stream:'vis_full',t0:unix(-72)}],...extra});
const read=(c,t0,t1,dated=async()=>c)=>referenceBaseline(c,t0,t1,dated);

test('a day inside the native cache is drawn with every channel; a longer or older window is not',async()=>{
  const c=catalog();
  assert.equal((await read(c,at(-24),at(0))).native,true);
  assert.equal((await read(c,at(-25),at(0))).native,false,'longer than one strip table');
  assert.equal((await read(c,at(-80),at(-60))).native,false,'starts before the oldest native shard');
  assert.equal((await read(catalog({availability:[]}),at(-24),at(0))).native,false);
});

test('the window starts at the newest layout change inside it, with that layout and its pair',async()=>{
  const c=catalog({layouts:[{id:'a',date:'2026-01-01'},{id:'b',start:unix(-6)}]});
  const later={...c,baselines:[{i:2,j:8,length_m:5,orientation:'NS'}],inspection_inputs:[2,8]},asked=[];
  const r=await read(c,at(-30),at(0),async id=>{asked.push(id);return later;});
  assert.deepEqual(asked,['b']);
  assert.deepEqual(r,{pair:[2,8],start:at(-6),layoutId:'b',label:'N1E1 × N1E3 · 5.00 m NS',native:true});
});

test('the current layout needs no second catalog read',async()=>{
  const layouts=[{id:'a',date:'2026-01-01',path:'/layouts/a'},{id:'b',start:unix(-6),path:'/layouts/b'}],asked=[];
  const c=catalog({layouts,current_layout:{path:'/layouts/b'}}),dated=async id=>{asked.push(id);return c;};
  assert.equal((await read(c,at(-3),at(0),dated)).layoutId,'b');assert.deepEqual(asked,[]);
  assert.equal((await read(c,at(-30),at(-20),dated)).layoutId,'a');assert.deepEqual(asked,['a']);
});

test('no pair in the layout is an error that names the reason',async()=>{
  const none={reference_pair:[2,99]};
  await assert.rejects(read(catalog(none),at(-24),at(0)),/No reference pair available/);
  await assert.rejects(read(catalog({...none,layouts:[{id:'p',date:'2026-01-01',provisional:true}]}),at(-24),at(0)),/positions are not assigned/);
});

test('the configured pair of a provisional map has its length once the layout gives positions',async()=>{
  const map={layouts:[{id:'p',date:'2026-01-01',provisional:true}],inspection_inputs:[]};
  assert.equal((await read(catalog(map),at(-24),at(0))).label,'N1E1 × N1E3');
  // Listed either way round; the pair keeps its configured order.
  const placed=catalog({...map,baselines:[{i:8,j:2,length_m:2.2,orientation:'EW'}]});
  const r=await read(placed,at(-24),at(0));
  assert.deepEqual([r.pair,r.label],[[2,8],'N1E1 × N1E3 · 2.20 m EW']);
});
