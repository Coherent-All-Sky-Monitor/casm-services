import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {movieOrder,sharedSpectrumRange,VISIBILITY_SPEEDS,visibilityCompactColumns,visibilityDuration}=await import(tsModule(new URL('../src/components/vis/visibilityPlaybackModel.ts',import.meta.url)));
const {movieFloats}=await import(tsModule(new URL('../src/lib/movieFloats.ts',import.meta.url)));

test('shared auto-power limits contain all antenna levels without normalizing them',()=>{
  const ranges=[[10,100],[1000,10000],[2,20]];
  assert.deepEqual(sharedSpectrumRange(ranges),[2,10000]);
  assert.deepEqual(ranges,[[10,100],[1000,10000],[2,20]]);
  assert.deepEqual(sharedSpectrumRange([[-8,2],[0,15]]),[-8,15]);
  assert.deepEqual(sharedSpectrumRange([[NaN,1],[0,Infinity],[3,2]]),[1,10]);
});

test('compact visibility movies keep four readable columns, regardless of screen height',()=>{
  for(const width of [1244,1464,1884,2524])assert.equal(visibilityCompactColumns(16,width),4);
  assert.equal(visibilityCompactColumns(16,1000),3);
  assert.equal(visibilityCompactColumns(16,720),2);
  assert.equal(visibilityCompactColumns(16,390),1);
  assert.equal(visibilityCompactColumns(2,1900),2);
  assert.equal(visibilityCompactColumns(0,0),1);
  for(const width of [300,720,1000,1244,1900]){
    const cols=visibilityCompactColumns(16,width);
    assert((width-(cols-1)*8)/cols>=300);
  }
});

test('visibility speed choices and duration estimates count saved frames, not look-back context',()=>{
  assert.deepEqual(VISIBILITY_SPEEDS,[.5,1,2,4,8,16,32]);
  assert.equal(visibilityDuration(1258,4),'5m 15s');
  assert.equal(visibilityDuration(1258,8),'2m 38s');
  assert.equal(visibilityDuration(1258,16),'1m 19s');
  assert.equal(visibilityDuration(1258,32),'40s');
  assert.equal(visibilityDuration(1,.5),'2s');assert.equal(visibilityDuration(0,32),'0s');
});

test('SNAP order follows wiring metadata and compact follows the stations',()=>{
  // N21E2 stands a centimetre north of N21E1; the row still runs west to east.
  const a=[{packet_idx:18,snap:1,adc:6,station:'N20E1',position_enu_m:[0,-5,0]},{packet_idx:8,snap:0,adc:8,station:'N21E1',position_enu_m:[0,0,0]},{packet_idx:2,snap:0,adc:2,station:'N21E2',position_enu_m:[1,.01,0]}];
  assert.deepEqual(movieOrder(a,[2,8,18],'snap').map(a=>a.packet_idx),[2,8,18]);
  assert.deepEqual(movieOrder(a,[2,8,18],'compact').map(a=>a.packet_idx),[8,2,18]);
});

test('lossless shuffled floats preserve signed zero, infinities and NaN payload bytes',()=>{
  const words=new Uint32Array([0x7fc01234,0x80000000,0,0x7f800000,0xff800000,0x80000001,0x40812345]);
  const bytes=new Uint8Array(words.buffer),shuffled=new Uint8Array(bytes.length);
  for(let b=0;b<4;b++)for(let i=0;i<words.length;i++)shuffled[b*words.length+i]=bytes[4*i+b];
  assert.deepEqual(new Uint8Array(movieFloats(shuffled.buffer,0,4).buffer),bytes);
  assert.throws(()=>movieFloats(shuffled.buffer,0,2),/Unsupported/);
});
