import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
const source=readFileSync(new URL('../src/lib/searchMask.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext}}).outputText;
const {maskSegments}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
const band={nchan:3072,low_mhz:390.655517578125,high_mhz:484.375};
test('native low channel numbers map to masked high-frequency end',()=>{
  const [kept,masked]=maskSegments(band,{enabled:true,first:0,last:471});
  assert.equal(kept.masked,false);assert.equal(kept.count,2600);
  assert.equal(kept.first,472);assert.equal(kept.last,3071);
  assert.equal(kept.low,band.low_mhz);
  assert.equal(masked.count,472);assert.equal(masked.high,band.high_mhz);
  assert.equal(masked.low,470.001220703125);
  assert.equal(kept.fraction+masked.fraction,1);
});
test('interior and opposite-edge masks preserve both kept ranges',()=>{
  const parts=maskSegments(band,{enabled:true,first:100,last:199});
  assert.deepEqual(parts.map(s=>s.masked),[false,true,false]);
  assert.equal(parts.reduce((n,s)=>n+s.count,0),3072);
  assert(parts.every((s,i)=>!i||s.low>parts[i-1].high));
  assert.deepEqual(maskSegments(band,{enabled:true,first:3000,last:3071}).map(s=>s.masked),[true,false]);
});
test('off, full-band and unknown states cannot imply a missing mask is off',()=>{
  assert.deepEqual(maskSegments(band,{enabled:false}).map(s=>s.count),[3072]);
  assert.equal(maskSegments(band,{enabled:true,first:0,last:3071})[0].fraction,1);
  for(const mask of [undefined,{enabled:null},{enabled:true},{enabled:true,first:-1,last:200},{enabled:true,first:0,last:3072}])assert.equal(maskSegments(band,mask),null);
  assert.equal(maskSegments(undefined,{enabled:false}),null);
});
test('two masks keep the intervening channels and total counts exact',()=>{
  const ranges=[{first:0,last:471},{first:2733,last:2759}];
  const parts=maskSegments(band,{enabled:true,ranges});
  assert.deepEqual(parts.map(s=>[s.first,s.last,s.masked]),[
    [2760,3071,false],[2733,2759,true],[472,2732,false],[0,471,true]]);
  assert.equal(parts.filter(s=>s.masked).reduce((n,s)=>n+s.count,0),499);
  assert.equal(parts.reduce((n,s)=>n+s.count,0),3072);
  assert.deepEqual(maskSegments(band,{enabled:true,ranges:[...ranges].reverse()}),parts);
  for(const ranges of [[],[{first:0,last:471},{first:400,last:500}],
    [{first:0,last:471},{first:2733,last:3072}]]){
    assert.equal(maskSegments(band,{enabled:true,ranges}),null);
  }
});
