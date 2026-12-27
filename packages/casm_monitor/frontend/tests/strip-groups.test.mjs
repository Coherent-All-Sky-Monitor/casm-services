import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const lib=await import(tsModule(new URL('../src/lib/visibilityStrips.ts',import.meta.url)));
const grp=await import(tsModule(new URL('../src/lib/stripGroups.ts',import.meta.url)));
const {StripStore}=await import(tsModule(new URL('../src/lib/stripStore.ts',import.meta.url)));

const settle=async()=>{for(let i=0;i<8;i++)await new Promise(r=>setTimeout(r,0));};
const url=(k,inputs='2,8')=>`/api/science/array/strip?inputs=${inputs}&mode=cross&format=3&bucket=${k}&t0=${k}.5&t1=${k}.75&v=a${k}&encoding=amp`;

test('a joined address keeps the shared parameters once and lists each strip in order',()=>{
  const u=new URL(grp.groupUrl([url(3),url(1)]),'http://page');
  assert.equal(u.pathname,'/api/science/array/strip-group');
  assert.deepEqual(u.searchParams.getAll('part'),['3,3.5,3.75,a3','1,1.5,1.75,a1']);
  assert.deepEqual([...u.searchParams.keys()].filter(k=>k!=='part'),['inputs','mode','format','encoding']);
});

test('strips come out of a joined reply whole however the bytes are cut, and a wrong size is refused',async()=>{
  const strips=[Uint8Array.of(1,2,3),Uint8Array.of(4),new Uint8Array(300).fill(7)];
  const body=Uint8Array.from(strips.flatMap(s=>[s.length&255,s.length>>8,0,0,...s]));
  for(const cut of [1,3,5,body.length]){
    const out=[],frames=new grp.StripFrames(s=>out.push(s));
    for(let i=0;i<body.length;i+=cut)frames.push(body.subarray(i,i+cut));
    assert.deepEqual(out,strips);
  }
  assert.throws(()=>new grp.StripFrames(()=>{}).push(Uint8Array.of(0,0,0,0)),/Invalid/);
  assert.throws(()=>new grp.StripFrames(()=>{}).push(Uint8Array.of(255,255,255,255)),/Invalid/);
  const {gzipSync}=await import('node:zlib');
  assert.deepEqual(new Uint8Array(await grp.gunzip(gzipSync(strips[2]))),strips[2]);
});

/** Cache API of one name: addresses come back absolute, as in a browser. */
function fakeCache(){
  const held=new Map(),abs=u=>new URL(typeof u==='string'?u:u.url,'http://localhost:8061').href;
  return {held,keys:async()=>[...held.keys()].map(u=>({url:u})),match:async u=>held.get(abs(u))?.clone(),
    put:async(u,r)=>{held.set(abs(u),r);},delete:async u=>held.delete(abs(u))};
}

test('the strip store keeps strips across reloads, drops the oldest over its bound and forgets evicted ones',async()=>{
  const cache=fakeCache(),store=new StripStore(async()=>cache,6);
  assert.equal(store.usable,false);await store.ready;assert.equal(store.usable,true);
  for(const k of [1,2,3])await store.put(url(k),Uint8Array.of(k));
  assert.deepEqual(await store.get(url(2)),Uint8Array.of(2));
  await store.put(url(4),Uint8Array.of(4));await settle();
  assert.equal(store.has(url(1)),false,'2 antennas a strip: three fit');assert.equal(cache.held.size,3);
  const again=new StripStore(async()=>cache,6);await again.ready;
  assert.deepEqual([1,2,3,4].map(k=>again.has(url(k))),[false,true,true,true]);
  await cache.delete(url(3));
  assert.equal(await again.get(url(3)),undefined);assert.equal(again.has(url(3)),false,'asked for again');
});

test('a store that does not open or is full costs only the store',async()=>{
  const none=new StripStore(async()=>{throw new Error('blocked');},6);await none.ready;
  assert.equal(none.usable,false);await none.put(url(1),Uint8Array.of(1));assert.equal(await none.get(url(1)),undefined);
  const full=new StripStore(async()=>({...fakeCache(),put:async()=>{throw new Error('QuotaExceededError');}}),6);await full.ready;
  await full.put(url(1),Uint8Array.of(1));assert.equal(full.has(url(1)),false);
});

/** A loader whose joined requests hold up to `size` strips; names starting with `s` go alone. */
function rig({size=3,concurrency=2,extra=0}={}){
  const joined=[],single=[],faults=[];
  const strip=u=>({url:u,bytes:1,wire:1});
  const run=(list,entry,signal)=>new Promise((resolve,reject)=>{
    Object.assign(entry,{resolve,reject,signal});list.push(entry);
    signal.addEventListener('abort',()=>reject(new DOMException('aborted','AbortError')));
  });
  const cache=new lib.StripCache(1e9);
  const loader=new lib.StripLoader(cache,(u,signal,background,origin)=>run(single,{url:u,background,origin},signal).then(()=>strip(u)),()=>{},
    {concurrency,prefetch:true,paused:()=>false,estimate:()=>1,keep:()=>new Set(),
      groups:{size:u=>u.startsWith('s')?0:size,same:(a,b)=>a[0]===b[0],
        load:(urls,signal,background,origin,arrived)=>run(joined,{urls,background,origin,bring:u=>arrived(u,strip(u))},signal)},
      origins:extra?{of:()=>'',live:()=>['X'],limit:()=>extra,total:concurrency+extra,fault:o=>{faults.push(o);return true;},ok:()=>{}}:undefined});
  return {loader,cache,joined,single,faults};
}

test('neighbours that can share a request do; concurrency counts requests',()=>{
  const r=rig();
  r.loader.plan(['s1','a1','a2','a3','a4','b1'],[]);
  assert.deepEqual(r.single.map(e=>e.url),['s1']);
  assert.deepEqual(r.joined.map(e=>e.urls),[['a1','a2','a3']]);
  assert.equal(r.loader.active,2);r.loader.stop();
});

test('a strip that arrived no longer holds its request: a new plan keeps the reply that still brings wanted ones',async()=>{
  const r=rig();
  r.loader.plan(['a1','a2','a3'],[]);
  const [g]=r.joined;
  g.bring('a1');assert.ok(r.cache.has('a1'));assert.equal(r.loader.isPending('a1'),false);
  r.loader.plan(['a2','a3'],[]);assert.equal(g.signal.aborted,false);
  g.bring('a2');g.bring('a3');
  // All strips are here; the plan after the last one must not cut the reply before it ends.
  r.loader.plan([],[]);assert.equal(g.signal.aborted,false);
  g.resolve();await settle();assert.equal(r.loader.active,0);
  r.loader.plan(['a4','a5'],[]);r.loader.plan(['b1'],[]);
  assert.equal(r.joined[1].signal.aborted,true,'nothing of it is wanted any more');r.loader.stop();
});

test('strips a joined reply does not bring are asked for one by one, and only those',async()=>{
  const r=rig();
  r.loader.plan(['a1','a2','a3'],[]);
  r.joined[0].bring('a1');r.joined[0].resolve();await settle();
  assert.deepEqual(r.single.map(e=>e.url),['a2','a3']);
  assert.equal(r.loader.failure(['a2','a3']),undefined,'no failure to show yet');
  r.single[0].reject(new Error('gone'));await settle();
  assert.match(r.loader.failure(['a2']).message,/gone/);r.loader.stop();
});

test('joined requests spread over the page\'s two names; a dead name\'s strips come from the page\'s own',async()=>{
  const r=rig({size:1,concurrency:1,extra:2});
  r.loader.plan(['a1','a2','a3'],[]);
  assert.deepEqual(r.joined.map(e=>e.origin),['X','','X']);
  r.joined[0].reject(new TypeError('Failed to fetch'));await settle();
  assert.deepEqual(r.faults,['X']);
  r.joined[1].bring('a2');r.joined[1].resolve();await settle();
  assert.deepEqual(r.single.map(e=>[e.url,e.origin]),[['a1','']]);r.loader.stop();
});

test('a joined prefetch holds the one background connection',async()=>{
  const r=rig();
  r.loader.plan([],['a1','a2','a3','a4']);
  assert.deepEqual(r.joined.map(e=>[e.urls,e.background]),[[['a1','a2','a3'],true]]);
  for(const u of ['a1','a2','a3'])r.joined[0].bring(u);
  assert.equal(r.loader.recentPrefetchBytes,3);assert.equal(r.joined.length,1);
  r.joined[0].resolve();await settle();
  assert.deepEqual(r.joined[1].urls,['a4']);r.loader.stop();
});
