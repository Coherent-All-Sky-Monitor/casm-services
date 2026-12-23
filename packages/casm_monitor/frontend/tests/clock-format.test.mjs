import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const {clock,clockFormats}=await import(tsModule(new URL('../src/components/vis/clockFormat.ts',import.meta.url)));

test('clock text is unchanged with cached formatters, for every zone and option',()=>{
  // The previous implementation, verbatim.
  const old=(t,zone,dated=false,span=Infinity)=>new Intl.DateTimeFormat("en-US",{...(dated?{month:"short",day:"numeric"}:{}),timeZone:zone,hour:"2-digit",minute:"2-digit",
    ...(span<120?{second:'2-digit'}:{}),...(span<2?{fractionalSecondDigits:3}:{}),hour12:false}).format(new Date(t*1000));
  const times=[0,1796082389.903,1796082389.0005,1790000000.5,1801234567.999,-1.25,1796083200];
  for(const zone of ['UTC','America/Los_Angeles','Asia/Kolkata'])for(const dated of [false,true,undefined])
    for(const span of [undefined,Infinity,86400,120,119.9,60,2,1.999,0.5,NaN])for(const t of times)
      assert.equal(clock(t,zone,dated,span),old(t,zone,dated,span),`${t} ${zone} ${dated} ${span}`);
  assert.equal(clockFormats(),18,'one formatter per zone and option set: 3 zones, dated or not, 3 precisions');
  assert.throws(()=>clock(0,'Not/AZone'),RangeError,'an unknown zone still throws');
  // Bounded: at most 64 formatters.
  for(let h=-12;h<=14;h++)for(const span of [Infinity,60,1])clock(0,`Etc/GMT${h<0?'+':'-'}${Math.abs(h)}`,false,span);
  assert.ok(clockFormats()<=64);
});

test('clock with a cached formatter is much cheaper than building one per call',()=>{
  const old=(t,zone)=>new Intl.DateTimeFormat("en-US",{timeZone:zone,hour:"2-digit",minute:"2-digit",hour12:false}).format(new Date(t*1000));
  const n=3000,t0=performance.now();for(let i=0;i<n;i++)old(1796082389+i*60,'America/Los_Angeles');
  const t1=performance.now();for(let i=0;i<n;i++)clock(1796082389+i*60,'America/Los_Angeles');
  const t2=performance.now();
  assert.ok(t2-t1<(t1-t0)/3,`cached ${(t2-t1).toFixed(1)} ms against ${(t1-t0).toFixed(1)} ms for ${n} calls`);
});
