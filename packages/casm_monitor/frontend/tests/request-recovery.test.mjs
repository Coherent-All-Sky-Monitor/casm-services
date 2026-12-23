import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {createMonitorApi,RequestError,retryableRead,requestWithDeadline}=await import(tsModule(new URL('../src/lib/monitorApi.ts',import.meta.url)));
const {ReadCache}=await import(tsModule(new URL('../src/lib/readCache.ts',import.meta.url)));
const never=()=>new Promise(()=>{}),ok=value=>new Response(JSON.stringify(value));
const tick=()=>new Promise(resolve=>setTimeout(resolve,0));

test('hung shared fetch aborts and releases both caches; late response cannot replace the new result',async()=>{
  const api=createMonitorApi(20),cache=new ReadCache();let calls=0,late,signal;
  globalThis.fetch=async(_url,init)=>{calls++;signal=init.signal;return new Promise(resolve=>{late=resolve;});};
  const first=cache.read('plot',()=>api('/plot'));
  const same=cache.read('plot',()=>api('/plot'));assert.equal(first,same);
  await assert.rejects(first,/timed out/);assert.equal(signal.aborted,true);assert.equal(calls,1);
  globalThis.fetch=async()=>{calls++;return ok({version:2});};
  assert.deepEqual(await cache.read('plot',()=>api('/plot')),{version:2});
  late(ok({version:1}));await tick();assert.deepEqual(cache.peek('plot').data,{version:2});assert.equal(calls,2);
});
test('deadline covers successful and error response bodies, not just headers',async()=>{
  const api=createMonitorApi(15);
  for(const success of [true,false]){
    globalThis.fetch=async()=>({ok:success,json:never});
    await assert.rejects(api('/body'),/timed out/);
  }
  globalThis.fetch=async()=>ok({recovered:true});assert.deepEqual(await api('/body'),{recovered:true});
});
test('network/503 recover on a fresh read; Retry-After is bounded; invalid selection is not retryable',async()=>{
  const api=createMonitorApi(30);
  globalThis.fetch=async()=>{throw new TypeError('offline');};
  await assert.rejects(api('/read'),retryableRead);
  globalThis.fetch=async()=>new Response(JSON.stringify({detail:'busy'}),{status:503,headers:{'Retry-After':'30'}});
  await assert.rejects(api('/read'),e=>retryableRead(e)&&e.retryAfter===30000);
  globalThis.fetch=async()=>new Response('{}',{status:429,headers:{'Retry-After':'9999'}});
  await assert.rejects(api('/read'),e=>e.retryAfter===120000);
  globalThis.fetch=async()=>new Response(JSON.stringify({detail:'bad range'}),{status:422});
  await assert.rejects(api('/read'),e=>e.message==='bad range'&&!retryableRead(e));
  globalThis.fetch=async()=>ok(3);assert.equal(await api('/read'),3);
});
test('action timeout runs exactly once and reports unknown result',async()=>{
  const api=createMonitorApi(10,15);let calls=0;
  globalThis.fetch=async()=>{calls++;return never();};
  await assert.rejects(api('/api/jobs',{kind:'fixture'}),/result is unknown/);
  await new Promise(resolve=>setTimeout(resolve,25));assert.equal(calls,1);
});
test('stalled render and queued expiry do not poison later renders or replay expired work',async()=>{
  const api=createMonitorApi(15,25);const bodies=[];
  globalThis.fetch=async(_url,init)=>{bodies.push(JSON.parse(init.body).id);return never();};
  const a=api('/api/science/render',{id:1}),b=api('/api/science/render',{id:2}),c=api('/api/science/render',{id:3});
  const results=await Promise.allSettled([a,b,c]);assert(results.every(r=>r.status==='rejected'));
  await tick();const expiredCount=bodies.length;
  globalThis.fetch=async(_url,init)=>{bodies.push(JSON.parse(init.body).id);return ok('ready');};
  assert.equal(await api('/api/science/render',{id:4}),'ready');
  assert.equal(bodies.length,expiredCount+1);assert.equal(bodies.at(-1),4);
});
test('queued render skipped when its whole wait deadline expires before start',async()=>{
  // A shared deadline must not let an expired queued task start new work.
  const api=createMonitorApi(15,20);const bodies=[];
  globalThis.fetch=async(_url,init)=>{bodies.push(JSON.parse(init.body).id);return never();};
  const tasks=Array.from({length:50},(_,id)=>api('/api/science/render',{id}));
  await Promise.allSettled(tasks);await tick();
  assert(bodies.length<50);const count=bodies.length;await tick();assert.equal(bodies.length,count);
});
test('caller cancellation settles even a non-cooperative transport; cancelled work never starts',async()=>{
  let calls=0;globalThis.fetch=async()=>{calls++;return never();};
  const controller=new AbortController();
  const request=requestWithDeadline('/value',{signal:controller.signal},r=>r.arrayBuffer(),100);
  await tick();controller.abort();await assert.rejects(request,e=>e.name==='AbortError');assert.equal(calls,1);
  await assert.rejects(requestWithDeadline('/value',{signal:controller.signal},r=>r.json()),e=>e.name==='AbortError');assert.equal(calls,1);
});

test('native waterfall has its own bounded deadline; ordinary reads keep the short deadline',async()=>{
 const api=createMonitorApi(10);
 globalThis.fetch=async()=>{await new Promise(r=>setTimeout(r,35));return ok({native:true});};
 assert.deepEqual(await api('/api/science/array?resolution=full&images=amp'),{native:true});
 await assert.rejects(api('/api/science/array?resolution=full&images=none'),/timed out/);
});
