import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const lib=await import(tsModule(new URL('../src/lib/visibilityStrips.ts',import.meta.url)));
const {PlaybackRequestError}=await import(tsModule(new URL('../src/lib/playbackBuffer.ts',import.meta.url)));
const activityLib=await import(tsModule(new URL('../src/lib/foregroundActivity.ts',import.meta.url)));
const {EarlyStripPrefetch}=await import(tsModule(new URL('../src/components/vis/earlyStripPrefetch.ts',import.meta.url)));
const selection=await import(tsModule(new URL('../src/components/vis/visSelection.ts',import.meta.url)));

function clock(){
  const c={now:0,timers:[]};
  c.schedule=(run,ms)=>c.timers.push({at:c.now+ms,run});
  c.tick=()=>new Promise(r=>setTimeout(r,0));
  c.advance=async t=>{c.now=t;let due;while((due=c.timers.filter(x=>x.at<=c.now)).length){for(const x of due)c.timers.splice(c.timers.indexOf(x),1);due.forEach(x=>x.run());}await c.tick();};
  return c;
}
const settle=async()=>{for(let i=0;i<5;i++)await new Promise(r=>setTimeout(r,0));};

// One antenna, two parts; a cross table and an autos table.
function table(mode){
  const chunks=[0,1].map(k=>({first:k,count:1,url:`/api/science/array/strip?bucket=${k}&t0=${k}&t1=${k}&inputs=1&mode=${mode}&v=${mode}${k}&format=2`,v:`${mode}${k}`,source:`${mode}${k}`}));
  return {version:2,format:2,id:mode,inputs:[1],pairs:[[1,mode==='cross'?8:1]],mode,times:[0,1],first:0,end:1,chunks,freq_mhz:[400],palettes:{}};
}
const strip=url=>({url,bytes:100,wire:400,targets:[1],count:1,times:[Number(new URL(url,'http://x').searchParams.get('t0'))],
  source:new URL(url,'http://x').searchParams.get('v'),channels:1,cells:1,finite:new Uint16Array(1)});

/** The early download over a real StripLoader and StripTables, with controllable reads. */
function rig({enabled=true,refreshMs=900_000,retryMs=60_000,inputMs=1_800_000,items,paused=()=>false}={}){
  const c=clock(),cache=new lib.StripCache(1e9),activity={busy:false,last:-Infinity};
  const pending=new Map(),started=[],marked=new Set(),snaps=new Map();let hidden=false,early,snapshotReads=0,input=0;
  const loader=new lib.StripLoader(cache,url=>new Promise((resolve,reject)=>{started.push(url);pending.set(url,{resolve,reject});}),()=>early?.update(),
    {concurrency:4,prefetch:true,hidden:()=>hidden,estimate:()=>100,keep:()=>new Set(),activity:{busy:()=>activity.busy,last:()=>activity.last},
      pacing:{idleMs:10_000,bytesPerMinute:1000,now:()=>c.now,schedule:c.schedule}});
  // As readTable: a marked read is tracked on the background connection and its bytes counted.
  const tables=new lib.StripTables(url=>{
    const read=new Promise((resolve,reject)=>{started.push(url);pending.set(url,{resolve:()=>{loader.spend(300);resolve(table(url.split('/').at(-1)));},reject});});
    return marked.has(url)?loader.track(read):read;
  },()=>early?.update(),{limit:12,errorMs:30_000,now:()=>c.now,schedule:c.schedule});
  const views=()=>[{table:'/t/cross',target:{identity:'c',encoding:'amp',kind:'amp',inputs:[1]}},
    {table:'/t/auto',target:{identity:'a',encoding:'power',kind:'db',inputs:[1]}}];
  early=new EarlyStripPrefetch({enabled,paused,loader,cache,tables,prefetchTable:url=>marked.add(url),items:items??(()=>[{snapshot:'/snap',views}]),
    held:url=>snaps.get(url),readSnapshot:url=>new Promise((resolve,reject)=>{snapshotReads++;started.push(url);
      pending.set(url,{resolve:()=>{loader.spend(600);snaps.set(url,{data:{},at:c.now});resolve();},reject});}),
    setContexts:()=>{},lastInput:()=>input,refreshMs,inputMs,retryMs,now:()=>c.now,schedule:c.schedule});
  const finish=async(url,t,fail=false)=>{c.now=t;const p=pending.get(url);pending.delete(url);
    if(fail)p.reject(new Error('down'));else p.resolve(url.startsWith('/api/')?strip(url):undefined);await settle();};
  return {c,cache,loader,early,started,activity,finish,pending,
    get snapshotReads(){return snapshotReads;},setHidden:h=>{hidden=h;},touch:t=>{input=t;}};
}
const cross=k=>`${table('cross').chunks[k].url}&encoding=amp`,auto=k=>`${table('auto').chunks[k].url}&encoding=power`;

test('the early download waits 10 s after any page request, then reads the snapshot, tables and strips one at a time under the byte cap',async()=>{
  const r=rig();r.activity.last=1_000;r.c.now=2_000;
  r.early.update();assert.deepEqual(r.started,[]);
  await r.c.advance(10_999);assert.deepEqual(r.started,[]);
  await r.c.advance(11_000);assert.deepEqual(r.started,['/snap']);
  await r.finish('/snap',11_500);assert.deepEqual(r.started.slice(1),['/t/cross']);  // 600 B spent
  await r.finish('/t/cross',11_600);assert.deepEqual(r.started.slice(2),[cross(1)]);  // newest first, one connection
  await r.finish(cross(1),11_700);assert.equal(r.started.length,3,'1300 B in the last minute: over the cap');
  await r.c.advance(71_499);assert.equal(r.started.length,3);
  await r.c.advance(71_500);assert.deepEqual(r.started.slice(3),[cross(0)]);  // the snapshot's bytes left the minute
  await r.finish(cross(0),71_600);
  // The other mode's table only once the opening mode is held.
  assert.deepEqual(r.started.slice(4),['/t/auto']);
  await r.finish('/t/auto',71_700);await r.c.advance(71_701);
  assert.ok(r.started.slice(5).every(u=>u===auto(1)||u===auto(0)));
  r.loader.stop();
});

test('the early download yields to every foreground request and stops starting work when the tab is hidden',async()=>{
  const r=rig();r.activity.busy=true;
  await r.c.advance(60_000);r.early.update();assert.deepEqual(r.started,[],'a page request is running');
  r.activity.busy=false;r.activity.last=60_000;r.early.update();
  await r.c.advance(69_999);assert.deepEqual(r.started,[]);
  await r.c.advance(70_000);assert.deepEqual(r.started,['/snap']);
  await r.finish('/snap',70_100);await r.finish('/t/cross',70_200);assert.deepEqual(r.started.slice(2),[cross(1)]);
  // A page request starts while a strip runs: the strip completes, nothing new starts until 10 s after it.
  r.activity.busy=true;r.activity.last=70_300;await r.finish(cross(1),70_400);assert.equal(r.started.length,3);
  r.activity.busy=false;r.activity.last=70_500;r.early.update();
  await r.c.advance(80_499);assert.equal(r.started.length,3);
  // Hidden past the byte-cap minute: nothing starts; shown again: resumes.
  r.setHidden(true);await r.c.advance(130_100);r.early.update();assert.equal(r.started.length,3);
  r.setHidden(false);r.early.update();assert.deepEqual(r.started.slice(3),[cross(0)]);
  r.loader.stop();
});

test('with the switch off the early download reads nothing',async()=>{
  const r=rig({enabled:false});
  r.early.update();for(const t of [10_000,60_000,3_600_000])await r.c.advance(t);
  r.early.update();assert.deepEqual(r.started,[]);
  r.loader.stop();
});

test('stopping drops the queue; a running strip completes into the cache and nothing starts afterwards',async()=>{
  const r=rig();
  await r.c.advance(10_000);r.early.update();await r.finish('/snap',10_100);await r.finish('/t/cross',10_200);
  assert.deepEqual(r.started.slice(2),[cross(1)]);
  r.early.stop();
  await r.finish(cross(1),10_300);assert.ok(r.cache.has(cross(1)),'the running strip lands in the cache');
  for(const t of [20_000,100_000,2_000_000])await r.c.advance(t);
  r.early.update();assert.equal(r.started.length,3);assert.equal(r.loader.active,0);
  r.loader.stop();
});

test('the snapshot is read again after the refresh time; a failed read waits instead of looping',async()=>{
  const r=rig({refreshMs:900_000,retryMs:60_000});
  await r.c.advance(10_000);r.early.update();
  await r.finish('/snap',10_100,true);assert.equal(r.snapshotReads,1);
  await r.c.advance(70_099);assert.equal(r.snapshotReads,1,'no retry before retryMs');
  await r.c.advance(70_100);assert.equal(r.snapshotReads,2);
  await r.finish('/snap',70_200);await r.finish('/t/cross',70_300);
  await r.finish(cross(1),70_400);await r.c.advance(130_400);await r.finish(cross(0),130_500);
  await r.finish('/t/auto',130_600);
  for(const u of [auto(1),auto(0)]){await r.c.advance(r.c.now+61_000);if(r.pending.has(u))await r.finish(u,r.c.now);}
  const reads=r.snapshotReads;
  await r.c.advance(970_199);assert.equal(r.snapshotReads,reads);
  await r.c.advance(970_200);assert.equal(r.snapshotReads,reads+1,'15 min after the last snapshot');
  r.loader.stop();
});

test('while a Visibilities page is mounted the early download leaves the shared loader alone (no abort loop on /vis/)',async()=>{
  // As useStripWaterfalls: one loader whose strip reads look up one contexts map, replaced by whoever plans.
  const c=clock(),cache=new lib.StripCache(1e9),aborted=[],started=[];let contexts=new Map(),keep=new Set(),users=0,early;
  const loader=new lib.StripLoader(cache,(url,signal)=>{
    if(!contexts.has(url))return Promise.reject(new PlaybackRequestError('Waterfall strip is not in the current table',410));
    started.push(url);
    return new Promise((resolve,reject)=>signal.addEventListener('abort',()=>{aborted.push(url);reject(new DOMException('Cancelled','AbortError'));}));
  },()=>early?.update(),{concurrency:4,prefetch:true,hidden:()=>false,estimate:()=>1,keep:()=>keep,
    pacing:{idleMs:10_000,bytesPerMinute:1e9,now:()=>c.now,schedule:c.schedule}});
  const tables=new lib.StripTables(async url=>table(url.split('/').at(-1)),()=>early?.update(),{limit:12,errorMs:30_000,now:()=>c.now,schedule:c.schedule});
  const snaps=new Map([['/snap',{data:{},at:0}]]);
  early=new EarlyStripPrefetch({enabled:true,paused:()=>users>0,loader,cache,tables,prefetchTable:()=>{},
    items:()=>[{snapshot:'/snap',views:()=>[{table:'/t/cross',target:{identity:'c',encoding:'amp',kind:'amp',inputs:[1]}}]}],
    held:url=>snaps.get(url),readSnapshot:async()=>{},setContexts:m=>{contexts=m;keep=new Set();},lastInput:()=>0,
    refreshMs:900_000,inputMs:1_800_000,retryMs:60_000,now:()=>c.now,schedule:c.schedule});
  // The page mounts and plans its strips with its contexts; every notify then calls update.
  users=1;const page=['/api/page?a','/api/page?b'];contexts=new Map(page.map(u=>[u,{}]));loader.plan(page,[]);
  for(let k=0;k<50;k++)early.update();
  await settle();
  assert.deepEqual(started,page);assert.deepEqual(aborted,[]);
  assert.deepEqual([...contexts.keys()],page,'the page\'s contexts stay');
  // Unpaused while the page still runs (the former gate, pathname !== '/vis', on /vis/): its strips are aborted.
  users=0;await c.advance(20_000);early.update();await settle();
  assert.deepEqual(aborted.sort(),[...page].sort());
  loader.stop();
});

test('with no recently opened strip view the early download reads nothing, not even a snapshot',async()=>{
  const r=rig({items:()=>[]});
  for(const t of [10_000,60_000,3_600_000]){await r.c.advance(t);r.early.update();}
  assert.deepEqual(r.started,[]);
  r.loader.stop();
});

test('recorded views are taken in order, each snapshot before its tables; a later view waits for the earlier one',async()=>{
  const v=(t,id,enc)=>({table:t,target:{identity:id,encoding:enc,kind:enc==='amp'?'amp':'db',inputs:[1]}});
  const r=rig({items:()=>[{snapshot:'/s1',views:()=>[v('/t/cross','c','amp')]},{snapshot:'/s2',views:()=>[v('/t/auto','a','power')]}]});
  r.loader.options.pacing.bytesPerMinute=1e9;
  await r.c.advance(10_000);r.early.update();assert.deepEqual(r.started,['/s1']);
  await r.finish('/s1',10_100);assert.deepEqual(r.started.slice(1),['/t/cross']);
  await r.finish('/t/cross',10_200);assert.deepEqual(r.started.slice(2),[cross(1)]);
  await r.finish(cross(1),10_300);await r.finish(cross(0),10_400);
  assert.deepEqual(r.started.slice(4),['/s2'],'the second view only once the first is held');
  await r.finish('/s2',10_500);assert.deepEqual(r.started.slice(5),['/t/auto']);
  r.loader.stop();
});

test('after the first pass a snapshot is read again only while the tab had input within 30 min; input resumes it',async()=>{
  const r=rig({refreshMs:900_000,inputMs:1_800_000});r.loader.options.pacing.bytesPerMinute=1e9;
  await r.c.advance(10_000);r.early.update();await r.finish('/snap',10_100);
  for(const u of ['/t/cross',cross(1),cross(0),'/t/auto'])await r.finish(u,r.c.now+100);
  for(const u of [auto(1),auto(0)])await r.finish(u,r.c.now+100);
  assert.equal(r.snapshotReads,1);assert.equal(r.pending.size,0,'first pass done');
  // Input at 1 s only: at 31 min the snapshot is stale and the tab untouched for 30 min.
  r.touch(1_000);
  await r.c.advance(1_801_000);r.early.update();assert.equal(r.snapshotReads,1,'untouched: no refresh');
  await r.c.advance(7_200_000);r.early.update();assert.equal(r.snapshotReads,1);
  r.touch(7_200_000);r.early.update();assert.equal(r.snapshotReads,2,'input: the stale snapshot is read at once');
  await r.finish('/snap',7_200_100);
  // Touched: the next refresh comes 15 min after this read.
  r.touch(7_900_000);await r.c.advance(8_100_099);assert.equal(r.snapshotReads,2);
  await r.c.advance(8_100_100);assert.equal(r.snapshotReads,3);
  r.loader.stop();
});

test('activity: a failed fetch\'s late timing entry (Chromium sends one) neither counts as foreground nor ends a retry of the same URL',async()=>{
  // Chromium 151: a refused, cut or aborted fetch rejects, then its timing entry follows 1-2 ms later.
  const c=clock(),replies=[];
  const native=(input)=>new Promise((resolve,reject)=>replies.push({input,resolve,reject}));
  c.now=1;const a=activityLib.createActivity(native,{now:()=>c.now,base:'http://h/',bodyWaitMs:60_000,schedule:c.schedule});
  c.now=100;const q=a.quietFetch('/api/s');replies[0].reject(new TypeError('Failed to fetch'));await q.catch(()=>{});
  c.now=102;a.finished('http://h/api/s');assert.equal(a.last(),1,'a background failure is not page work');
  c.now=200;const f=a.fetch('/api/t');replies[1].reject(new TypeError('Failed to fetch'));await f.catch(()=>{});
  assert.equal(a.busy(),false,'a failure releases at once');
  c.now=201;const g=a.fetch('/api/t');assert.equal(a.running,1);
  c.now=202;a.finished('http://h/api/t');assert.equal(a.running,1,'the failed request\'s entry leaves the retry running');
  replies[2].resolve({ok:true});await g;c.now=300;a.finished('http://h/api/t');assert.equal(a.running,0);
  // Unclaimed failure markers expire with the body wait.
  c.now=400;const h=a.fetch('/api/u');replies[3].reject(new TypeError('Failed to fetch'));await h.catch(()=>{});
  await c.advance(60_401);const k=a.fetch('/api/u');a.finished('http://h/api/u');assert.equal(a.running,0);
  replies[4].resolve({ok:true});await k;
});

test('activity: fetches count until their timing entry, a failure or the body wait; quiet fetches never count',async()=>{
  const c=clock(),replies=[];
  const native=(input)=>new Promise((resolve,reject)=>replies.push({input,resolve,reject}));
  c.now=1;
  const a=activityLib.createActivity(native,{now:()=>c.now,base:'http://h/',bodyWaitMs:60_000,schedule:c.schedule});
  assert.equal(a.last(),1,'the page load counts: idle time starts when the monitor is installed');
  let changes=0;a.subscribe(()=>changes++);
  c.now=5;const p=a.fetch('/api/x?a=1,2');assert.equal(a.busy(),true);assert.equal(a.last(),5);
  c.now=7;replies[0].resolve({ok:true});await p;assert.equal(a.busy(),true,'headers only: the body still runs');
  c.now=9;a.finished('http://h/api/x?a=1,2');assert.equal(a.busy(),false);assert.equal(a.last(),9);
  await c.advance(70_000);assert.equal(a.running,0,'the body wait finds nothing left');
  // A failure releases at once.
  const q=a.fetch('/api/y');replies[1].reject(new Error('net'));await q.catch(()=>{});assert.equal(a.busy(),false);
  // An unread or cancelled body is released after the wait.
  const u=a.fetch('/api/z');replies[2].resolve({ok:true});await u;assert.equal(a.busy(),true);
  await c.advance(c.now+59_999);assert.equal(a.busy(),true);await c.advance(c.now+1);assert.equal(a.busy(),false);
  // Quiet fetches: not counted, and their timing entry does not move `last`.
  const before=a.last();c.now=200_000;const s=a.quietFetch('/api/strip?b=1');assert.equal(a.busy(),false);
  replies[3].resolve({ok:true});await s;a.finished('http://h/api/strip?b=1');assert.equal(a.last(),before);
  // Any other finished resource (an image) sets `last`.
  c.now=200_100;a.finished('http://h/plot.png');assert.equal(a.last(),200_100);
  assert.ok(changes>0);
});

test('the page\'s snapshot address and strip inputs come from shared helpers',()=>{
  const D=selection.VIS_DEFAULTS;
  // The page's former inline snapshot address for its defaults.
  assert.equal(selection.arraySnapshotUrl(D),'/api/science/array?resolution=full&statistic=latest&mode=auto&reference=raw&reference_input=8&hours=24&fmin=390.625&fmax=484.375&images=none');
  assert.match(selection.arraySnapshotUrl({...D,mode:'cross',view:'dynamic',referenceInput:9}),/statistic=latest&mode=cross&reference=raw&reference_input=9/);
  const data={inputs:[{packet_idx:8},{packet_idx:9},{packet_idx:31}],default_inputs:[31,8,40]};
  assert.deepEqual(selection.stripInputsOf(null,data),[31,8],'the beamforming preset, wired only');
  assert.deepEqual(selection.stripInputsOf([9],data),[9]);
});
