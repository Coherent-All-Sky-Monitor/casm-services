import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const {LinkFlow}=await import(tsModule(new URL('../src/lib/linkFlow.ts',import.meta.url)));
const lib=await import(tsModule(new URL('../src/lib/visibilityStrips.ts',import.meta.url)));
const OPTIONS={least:3,most:10,first:4,gain:2,windowMs:3000,keep:12};

/** Downloads of `size` bytes over one shared link: `rate` bytes/ms, `trip` ms round trip. */
function run(flow,{rate,trip,size,seconds,parts=3}){
  let now=0,free=0;const running=[];const limits=[];
  while(now<seconds*1000){
    while(running.length<flow.limit()){flow.asked(now);const r={at:now,left:parts,bytes:0};running.push(r);
      const start=Math.max(now+trip,free);r.ends=Array.from({length:parts},(_,k)=>start+(k+1)*size/parts/rate);free=start+size/rate;}
    const r=running.reduce((a,b)=>b.ends[0]<a.ends[0]?b:a);
    now=r.ends.shift();flow.arrived(now,size/parts,r.at,r.left===parts);r.left--;r.bytes+=size/parts;
    if(!r.left){running.splice(running.indexOf(r),1);flow.ended(r.bytes,running.length);}
    limits.push(flow.limit());
  }
  return {limit:limits.at(-1),queued:flow.limit()*size/rate-trip};
}

test('a slow link gets few downloads at once, a fast or long one as many as fill it',()=>{
  const at=(rate,trip=290)=>run(new LinkFlow(OPTIONS),{rate,trip,size:250_000,seconds:20});
  assert.equal(new LinkFlow(OPTIONS).limit(),4);
  const slow=at(700),middle=at(1500),fast=at(10_000);
  assert.ok(slow.limit>=3&&slow.limit<=4,`${slow.limit} at 0.7 MB/s`);
  assert.ok(middle.limit>slow.limit&&middle.limit<10,`${middle.limit} at 1.5 MB/s`);
  assert.equal(fast.limit,10);
  // What a click waits behind: under a second and a half of the slow link, not the 3.3 s of ten downloads.
  assert.ok(slow.queued<1500);
  // On the site's own network one download at a time would do.
  assert.equal(at(100_000,1).limit,3);
});

test('the rate is measured only while downloads run and follows a change of the link',()=>{
  const flow=new LinkFlow(OPTIONS);
  assert.equal(flow.rate(),null);
  run(flow,{rate:1000,trip:290,size:250_000,seconds:10});
  assert.ok(Math.abs(flow.rate()/1e6-1)<.15,`${flow.rate()}`);
  const before=flow.rate();
  flow.ended(0,0);  // a pause: nothing asked for
  assert.equal(flow.rate(),before);
  flow.asked(1e6);flow.arrived(1e6+100,0,1e6,true);  // from the browser's store: no wire bytes
  assert.equal(flow.rate(),before);
});

test('the loader runs no more strips at once than the link carries',async()=>{
  let limit=2;const started=[],pending=new Map();
  const flow={asked:()=>{},arrived:()=>{},ended:()=>{},limit:()=>limit};
  const loader=new lib.StripLoader(new lib.StripCache(1e9),url=>new Promise(resolve=>{started.push(url);pending.set(url,()=>resolve({url,bytes:1,wire:1}));}),()=>{},
    {concurrency:6,flow,prefetch:false,hidden:()=>false,estimate:()=>1,keep:()=>new Set()});
  loader.plan(['a','b','c','d','e','f'],[]);
  assert.deepEqual(started,['a','b']);
  limit=4;pending.get('a')();await new Promise(r=>setTimeout(r,5));
  assert.deepEqual(started,['a','b','c','d','e']);
  loader.stop();
});
