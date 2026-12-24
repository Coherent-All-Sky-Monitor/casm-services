import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {startReadLoop}=await import(tsModule(new URL('../src/lib/readLoop.ts',import.meta.url)));
const {RequestError}=await import(tsModule(new URL('../src/lib/monitorApi.ts',import.meta.url)));
async function clockTest(run){
  const saved={setTimeout,clearTimeout,now:Date.now};
  let now=0,id=0;const timers=new Map();
  globalThis.document=new EventTarget();document.hidden=false;
  globalThis.window=new EventTarget();Object.defineProperty(globalThis,'navigator',{value:{onLine:true},configurable:true,writable:true});
  globalThis.setTimeout=(fn,delay)=>{timers.set(++id,{fn,at:now+delay});return id;};
  globalThis.clearTimeout=id=>timers.delete(id);Date.now=()=>now;
  const flush=async()=>{for(let i=0;i<6;i++)await Promise.resolve();};
  const advance=async(ms)=>{
    const end=now+ms;
    while(true){const due=[...timers].filter(([,t])=>t.at<=end).sort((a,b)=>a[1].at-b[1].at)[0];if(!due)break;
      now=due[1].at;timers.delete(due[0]);due[1].fn();await flush();}
    now=end;await flush();
  };
  try{await run({advance,flush,timers});}finally{globalThis.setTimeout=saved.setTimeout;globalThis.clearTimeout=saved.clearTimeout;Date.now=saved.now;}
}
test('one-shot reads recover with bounded exponential retries and stop after success',()=>clockTest(async({advance,timers})=>{
  let calls=0;const stop=startReadLoop(async()=>{if(++calls<7)throw new TypeError('offline');});
  await advance(0);assert.equal(calls,1);
  for(const wait of [5000,10000,20000,40000,60000,60000]){await advance(wait-1);const before=calls;await advance(1);assert.equal(calls,before+1);}
  assert.equal(calls,7);assert.equal(timers.size,0);stop();
}));
test('hidden/offline suppress retries; returning resumes without duplicate requests',()=>clockTest(async({advance,flush})=>{
  let calls=0,release;const stop=startReadLoop(async()=>{calls++;if(calls===1)throw new TypeError('offline');await new Promise(resolve=>release=resolve);});
  await advance(0);document.hidden=true;await advance(10000);assert.equal(calls,1);
  document.hidden=false;navigator.onLine=false;document.dispatchEvent(new Event('visibilitychange'));await advance(0);assert.equal(calls,1);
  navigator.onLine=true;window.dispatchEvent(new Event('online'));await advance(0);assert.equal(calls,2);
  document.dispatchEvent(new Event('visibilitychange'));window.dispatchEvent(new Event('online'));await advance(100000);assert.equal(calls,2);
  stop();release();await flush();await advance(100000);assert.equal(calls,2);
}));
test('Retry-After is respected across visibility events; permanent failures do not loop',()=>clockTest(async({advance})=>{
  let calls=0;const stop=startReadLoop(async()=>{calls++;throw new RequestError('busy',true,30000);});
  await advance(0);document.dispatchEvent(new Event('visibilitychange'));await advance(29999);assert.equal(calls,1);
  await advance(1);assert.equal(calls,2);stop();
  const stopInvalid=startReadLoop(async()=>{calls++;throw new RequestError('bad range');});
  await advance(0);await advance(300000);assert.equal(calls,3);stopInvalid();
}));
test('polling waits for completion and unmount cancels pending retries',()=>clockTest(async({advance,flush,timers})=>{
  let calls=0,release;const stop=startReadLoop(async()=>{calls++;await new Promise(resolve=>release=resolve);throw new TypeError('offline');},{interval:1000});
  await advance(0);await advance(10000);assert.equal(calls,1);
  stop();release();await flush();await advance(300000);assert.equal(calls,1);assert.equal(timers.size,0);
}));


test('requested history can prepare and retry while hidden, with offline backoff intact',()=>clockTest(async({advance})=>{
 document.hidden=true;
 let calls=0;
 const stop=startReadLoop(async()=>{if(++calls<2)throw new TypeError('temporary');},{delay:250,background:true});
 await advance(249);assert.equal(calls,0);
 await advance(1);assert.equal(calls,1);
 await advance(5000);assert.equal(calls,2);
 await advance(60000);assert.equal(calls,2);
 stop();
}));
