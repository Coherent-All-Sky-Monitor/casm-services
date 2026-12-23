import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {MovieBuffer}=await import(tsModule(new URL('../src/components/vis/useVisibilityFrames.ts',import.meta.url)));

const ref=(first,count,bucket)=>({first,count,url:`/api/science/array/playback-chunk?bucket=${bucket}&v=v${bucket}`,v:`v${bucket}`});
const manifest=(chunks)=>({id:'m'+chunks.length,chunks});

test('one buffered chunk serves a 24 h and a 48 h movie at their own frame numbers',()=>{
  const cache=new MovieBuffer(),day=manifest([ref(0,32,10),ref(32,32,11)]),two=manifest([ref(0,20,8),ref(20,32,9),ref(52,32,10),ref(84,32,11)]);
  const values=new Float32Array(32);
  cache.store.put(cache.key(day,0,'power'),{base:0,count:32,pairs:1,channels:1,components:1,values,times:[],v:'v10'},values.byteLength,new Set());
  assert.equal(cache.key(day,0,'power'),cache.key(two,2,'power'));
  assert.equal(cache.key(day,0,'power'),'/api/science/array/playback-chunk?bucket=10&v=v10&encoding=power&shuffle=true');
  const a=cache.chunk(day,0,'power'),b=cache.chunk(two,2,'power');
  assert.equal(a.base,0);assert.equal(b.base,52);
  // Views share the decoded values and are stable, so raster caches keyed by values are reused.
  assert.equal(b.values,a.values);assert.equal(cache.chunk(two,2,'power'),b);
  assert.equal(cache.get(two,60,'power'),b);assert.equal(cache.get(two,51,'power'),undefined);
  assert.equal(cache.chunk(day,0,'complex'),undefined);
});
