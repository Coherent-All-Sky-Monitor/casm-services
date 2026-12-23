import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {HEADER_WAIT_MS,PlaybackCache,PlaybackLoader,PlaybackRequestError,readWithStall,readJson,responseError,retryDelay,withRetries,transportRetryable}=await import(tsModule(new URL('../src/lib/playbackBuffer.ts',import.meta.url)));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const tick=()=>sleep(0);

/** Response whose body delivers `parts` with `gap` ms between them, then optionally stalls. */
function streamed(parts,gap,{status=200,stall=false}={}){
  const body=new ReadableStream({async start(c){for(const p of parts){await sleep(gap);c.enqueue(new TextEncoder().encode(p));}if(!stall)c.close();}});
  return new Response(body,{status});
}

test('slow transfers that keep delivering bytes never hit the stall limit',async()=>{
  const fetcher=async()=>streamed(['{"a"',':1','}'],25);
  const r=await readWithStall('/x',undefined,40,fetcher);
  assert.equal(r.ok,true);assert.deepEqual(JSON.parse(new TextDecoder().decode(r.bytes)),{a:1});
});
test('a silent body or missing headers abort as a retryable stall',async()=>{
  let signal;
  await assert.rejects(readWithStall('/x',undefined,30,async(_u,init)=>{signal=init.signal;return streamed(['{'],1,{stall:true});}),
    e=>e instanceof PlaybackRequestError&&e.status===0&&e.retryable&&/No data received/.test(e.message));
  assert.equal(signal.aborted,true);
  await assert.rejects(readWithStall('/x',undefined,30,()=>new Promise(()=>{}),60),e=>e.retryable&&/No reply within/.test(e.message));
});
test('waiting for a connection or first byte is bounded separately from a stalled body',async()=>{
  // Headers after 80 ms: longer than the 30 ms no-progress limit, within the header wait.
  const queued=async()=>{await sleep(80);return streamed(['{"a":1}'],5);};
  const r=await readWithStall('/x',undefined,30,queued,500);
  assert.deepEqual(JSON.parse(new TextDecoder().decode(r.bytes)),{a:1});
  assert(HEADER_WAIT_MS>=4*45000);
  // After the headers, the no-progress limit applies again.
  const silent=async()=>{await sleep(80);return streamed(['{'],1,{stall:true});};
  await assert.rejects(readWithStall('/x',undefined,30,silent,500),/No data received/);
});
test('caller cancellation is not reported as a stall or retried',async()=>{
  const controller=new AbortController(),pending=readWithStall('/x',controller.signal,1000,()=>new Promise(()=>{}));
  controller.abort();await assert.rejects(pending,e=>e.name==='AbortError');
});
test('status classes: transport retries, 409/410 renew, explained failures stop',()=>{
  for(const s of [0,408,429,500,502,503])assert.equal(new PlaybackRequestError('x',s).retryable,true);
  for(const s of [400,404,409,410,413])assert.equal(new PlaybackRequestError('x',s).retryable,false);
  assert.equal(new PlaybackRequestError('x',409).renewable,true);assert.equal(new PlaybackRequestError('x',410).renewable,true);
  assert.equal(new PlaybackRequestError('x',404).renewable,false);
  const reason=responseError(410,new TextEncoder().encode('{"detail":"Saved integrations changed"}').buffer,'Saved chunk unavailable');
  assert.equal(reason.message,'Saved integrations changed');
  assert.equal(responseError(502,new TextEncoder().encode('<html>').buffer,'Saved chunk unavailable').message,'Saved chunk unavailable (502)');
});
test('bounded retry policy: delays in order, then null',()=>{
  assert.deepEqual([0,1,2,3].map(a=>retryDelay([1000,3000,8000],a)),[1000,3000,8000,null]);
  assert.equal(retryDelay([],0),null);
});
test('manifest retries ride out a restart but stop at an explained failure',async()=>{
  const waits=[];let calls=0;
  const value=await withRetries(async()=>{calls++;if(calls<3)throw new PlaybackRequestError('down',calls===1?0:503);return 'ok';},[10,20,40],undefined,async ms=>{waits.push(ms);});
  assert.equal(value,'ok');assert.deepEqual(waits,[10,20]);
  calls=0;
  await assert.rejects(withRetries(async()=>{calls++;throw new PlaybackRequestError('Choose fewer inputs',400);},[10],undefined,async()=>{}),/fewer/);
  assert.equal(calls,1);
  calls=0;
  await assert.rejects(withRetries(async()=>{calls++;throw new PlaybackRequestError('down',0);},[1,1],undefined,async()=>{}),/down/);
  assert.equal(calls,3);
});
test('a streamed preparation reply carries errors in its JSON body',async()=>{
  const fetcher=async()=>streamed(['  ',' {"detail":"Playback session expired; reopen history","status":410}'],5);
  await assert.rejects(readJson('/ready',undefined,100,'History preparation unavailable',fetcher),e=>e.status===410&&e.renewable&&/expired/.test(e.message));
  const ok=async()=>streamed(['   ','{"id":"m","prepared":true,"status":3}'],5);
  assert.deepEqual(await readJson('/ready',undefined,100,'x',ok),{id:'m',prepared:true,status:3});
});
test('chunk loader retries transport failures with backoff and keeps buffered chunks',async()=>{
  const cache=new PlaybackCache(100),calls=[];let failures=2;
  const load=async key=>{calls.push(key);if(key==='1'&&failures-->0)throw new PlaybackRequestError('Connection to the monitor was interrupted');return {value:key,bytes:10};};
  const loader=new PlaybackLoader(cache,load,()=>{},2,{delays:[5,5,5],retryable:transportRetryable});
  loader.plan(['0','1']);await tick();
  assert.equal(loader.error(),'');  // a scheduled retry is not a failure yet
  await sleep(30);
  assert.equal(loader.error(),'');assert.equal(cache.get('1'),'1');assert.equal(cache.get('0'),'0');
  assert.deepEqual(calls,['0','1','1','1']);loader.stop();
});
test('retries are bounded; renewable and explained failures are not retried',async()=>{
  const cache=new PlaybackCache(100),calls=[];
  const load=async key=>{calls.push(key);throw new PlaybackRequestError(key==='a'?'down':'Saved integrations changed',key==='a'?503:409);};
  const loader=new PlaybackLoader(cache,load,()=>{},2,{delays:[2,2],retryable:transportRetryable});
  loader.plan(['b','a']);await sleep(30);
  assert.deepEqual(calls.filter(k=>k==='a').length,3);assert.deepEqual(calls.filter(k=>k==='b').length,1);
  assert.equal(loader.failure().status,409);assert.equal(loader.failure().renewable,true);
  loader.plan(['a']);assert.equal(loader.error(),'down');
  loader.retry();await sleep(30);assert.equal(calls.filter(k=>k==='a').length,6);loader.stop();
});
test('stop cancels scheduled retries',async()=>{
  const calls=[];const loader=new PlaybackLoader(new PlaybackCache(10),async k=>{calls.push(k);throw new PlaybackRequestError('down');},()=>{},1,{delays:[20],retryable:transportRetryable});
  loader.plan(['x']);await tick();loader.stop();await sleep(40);assert.deepEqual(calls,['x']);
});
