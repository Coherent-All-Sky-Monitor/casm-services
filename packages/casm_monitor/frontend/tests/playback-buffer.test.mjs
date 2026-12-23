import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {PlaybackCache,PlaybackLoader,SlotPool}=await import(tsModule(new URL('../src/lib/playbackBuffer.ts',import.meta.url)));
const {duration,nextRead,spectrumAvailability}=await import(tsModule(new URL('../src/lib/dataAvailability.ts',import.meta.url)));
const tick=()=>new Promise(r=>setTimeout(r,0));
test('full preload survives replay and reopening without repeated loads',async()=>{
 const cache=new PlaybackCache(100),calls=[];
 const load=async key=>{calls.push(key);return {value:key,bytes:10};};
 const loader=new PlaybackLoader(cache,load,()=>{});
 loader.plan(['0','1','2','3']);await tick();await tick();
 loader.plan(['3','0','1','2']);await tick();loader.plan(['0','1','2','3']);await tick();
 loader.stop();const reopened=new PlaybackLoader(cache,load,()=>{});reopened.plan(['0','1','2','3']);await tick();
 assert.deepEqual(calls,['0','1','2','3']);assert.equal(cache.bytes,40);reopened.stop();
});
test('seek and explicit cancellation never exceed two active requests or admit late data',async()=>{
 const cache=new PlaybackCache(30),pending=new Map();let active=0,max=0;
 const load=(key,signal)=>new Promise((resolve,reject)=>{active++;max=Math.max(max,active);pending.set(key,()=>{active--;resolve({value:key,bytes:10});});signal.addEventListener('abort',()=>{active--;pending.delete(key);reject(new DOMException('Cancelled','AbortError'));});});
 const loader=new PlaybackLoader(cache,load,()=>{});loader.plan(['0','1','2']);loader.plan(['8','9']);await tick();
 assert(max<=2);assert.deepEqual([...pending.keys()],['8','9']);
 loader.plan(['8','9'],false);await tick();assert.equal(active,0);assert.equal(cache.bytes,0);
 loader.plan(['8','9']);pending.get('8')();pending.delete('8');pending.get('9')();pending.delete('9');await tick();
 assert.equal(cache.bytes,20);assert(max<=2);loader.stop();
});
test('failed reads expose retry; retry keeps already buffered frames',async()=>{
 const cache=new PlaybackCache(30),calls=[];let fail=true;
 const loader=new PlaybackLoader(cache,async key=>{calls.push(key);if(key==='1'&&fail)throw Error('Disconnected');return {value:key,bytes:10};},()=>{});
 loader.plan(['0','1']);await tick();assert.equal(loader.error(),'Disconnected');
 fail=false;loader.retry();await tick();assert.equal(loader.error(),'');assert.deepEqual(calls,['0','1','1']);loader.stop();
});

test('four-request preparation remains bounded and replay uses every saved batch',async()=>{
 const cache=new PlaybackCache(100),pending=new Map(),calls=[];let active=0,max=0;
 const load=(key,signal)=>new Promise(resolve=>{calls.push(key);active++;max=Math.max(max,active);pending.set(key,()=>{active--;resolve({value:key,bytes:10});});});
 const loader=new PlaybackLoader(cache,load,()=>{},4),keys=Array.from({length:8},(_,i)=>String(i));
 loader.plan(keys);assert.equal(pending.size,4);
 while(pending.size){const batch=[...pending.values()];pending.clear();batch.forEach(f=>f());await tick();}
 assert.equal(max,4);assert.equal(cache.bytes,80);
 loader.plan([...keys].reverse());await tick();assert.deepEqual(calls,keys);loader.stop();
});
test('cache eviction preserves the active playback window and respects its byte limit',()=>{
 const c=new PlaybackCache(30);for(const k of ['old','0','1','2'])c.put(k,k,10,new Set(['0','1','2']));
 assert.equal(c.bytes,30);assert.equal(c.get('old'),undefined);assert.equal(c.get('0'),'0');
});
test('History boards share one cache: a board buffering evicts no chunk another board holds; a stopped board releases its chunks',async()=>{
 const cache=new PlaybackCache(40),load=async key=>({value:key,bytes:10});
 const a=new PlaybackLoader(cache,load,()=>{}),b=new PlaybackLoader(cache,load,()=>{});
 a.plan(['a0','a1']);await tick();await tick();
 b.plan(['b0','b1']);await tick();await tick();
 assert.deepEqual([...cache.entries.keys()],['a0','a1','b0','b1']);
 // A third board over the limit: nothing held is evicted (the dialog admits boards within the budget).
 const c=new PlaybackLoader(cache,load,()=>{});c.plan(['c0']);await tick();await tick();
 assert.ok(['a0','a1','b0','b1','c0'].every(k=>cache.entries.has(k)));
 // Board a scrolled away: its chunks go first when room is needed.
 a.stop();c.plan(['c0','c1']);await tick();await tick();
 assert.deepEqual([...cache.entries.keys()].sort(),['b0','b1','c0','c1']);
 b.stop();c.stop();
});

test('History boards share CHUNK_CONCURRENCY slots: never more at once, a board on screen gets the next free slot, a cancelled wait leaves the queue',async()=>{
 const pool=new SlotPool(2),order=[];let running=0,most=0;
 const job=async(name,rank,signal)=>{
  const release=await pool.acquire(()=>rank(),signal);
  running++;most=Math.max(most,running);order.push(name);await tick();running--;release();
 };
 let nearRank=1;
 const near=['n1','n2','n3','n4'].map(n=>job(n,()=>nearRank));
 const controller=new AbortController();
 const cancelled=job('x',()=>0,controller.signal).catch(e=>e.name);
 controller.abort();
 const shown=['v1','v2'].map(n=>job(n,()=>0));
 await Promise.all([...near,...shown]);
 assert.equal(await cancelled,'AbortError');
 assert.equal(most,2);assert.equal(pool.running,0);assert.equal(pool.waiting,0);
 assert.deepEqual(order,['n1','n2','v1','v2','n3','n4']);
 // Priorities are read when a slot frees: a board scrolled on screen moves ahead.
 order.length=0;
 const later=['a1','a2','a3'].map(n=>job(n,()=>1));
 let rank=2;const moved=job('m',()=>rank);rank=0;
 await Promise.all([...later,moved]);
 assert.deepEqual(order,['a1','a2','m','a3']);
});

test('outage labels distinguish missing history, failed attempts and the next schedule',()=>{
 assert.equal(duration(7205),'2 h 0 min');
 assert.equal(nextRead({next_read_utc:'1970-01-01T00:20:00Z'},1000),'Next scheduled attempt in 3 min 20 s');
 assert.equal(nextRead({next_read_utc:'1970-01-01T00:20:00Z'},1300),'Scheduled read overdue by 1 min 40 s');
 assert.match(nextRead({latest_job:{state:'queued'}},0),/queued/);
 assert.equal(spectrumAvailability({ts:100},8000,900),'No new spectrum for 2 h 11 min · showing the last saved read');
 assert.equal(spectrumAvailability({ts:null,historical:true},8000,900),'No saved spectrum in this read');
 assert.equal(spectrumAvailability({ts:7900},8000,900),null);
});
