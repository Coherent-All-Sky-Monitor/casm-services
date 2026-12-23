import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
const source=readFileSync(new URL('../src/components/plotRange.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext}}).outputText;
const {boxRange,panRange}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
test('box selection updates both axes, accepts reverse drag, and clips outside',()=>{
  assert.deepEqual(boxRange([0,100,10,20],[.2,.25],[.8,.75]),[20,80,12.5,17.5]);
  assert.deepEqual(boxRange([0,100,10,20],[.8,.75],[.2,.25]),[20,80,12.5,17.5]);
  assert.deepEqual(boxRange([0,100,10,20],[.2,.25],[2,-1]),[20,100,17.5,20]);
  assert.equal(boxRange([0,100,10,20],[.5,.5],[.5,.7]),null);
});
test('axis space handles log ranges without linear interpolation of values',()=>{
  const b=boxRange([0,1,1,3],[0,.25],[1,.75]);
  assert.deepEqual(b,[0,1,1.5,2.5]);assert.equal(10**b[2],Math.sqrt(1000));
});
test('pan preserves span and clamps to full data bounds',()=>{
  assert.deepEqual(panRange([20,60,12,16],[0,100,10,20],[.5,.5],[.75,.75]),[10,50,13,17]);
  assert.deepEqual(panRange([20,60,12,16],[0,100,10,20],[.5,.5],[8,-8]),[0,40,10,14]);
  assert.deepEqual(panRange([20,60,12,16],[0,100,10,20],[.5,.5],[-8,8]),[60,100,16,20]);
});
test('invalid or precision-exhausted boxes cannot enter range history',()=>{
  assert.equal(boxRange([0,1,0,1],[NaN,0],[1,1]),null);
  assert.equal(boxRange([1e18,1e18+128,0,1],[.4,.4],[.4000001,.5]),null);
});
