import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
const source=readFileSync(new URL('../src/components/vis/dynamicHoverModel.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext}}).outputText;
const {integrationAt,rasterCell,previewFrequencies,dynamicBounds,decodeHover}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
test('hover does not invent integrations across restarts or beyond the playhead',()=>{
  const t=[100,237,700,837];
  assert.equal(integrationAt(t,430,137),-1);
  assert.equal(integrationAt(t,700,137),2);
  assert.equal(integrationAt(t,690,137,1),-1);
  assert.equal(integrationAt(t,10,137),-1);
  assert.equal(integrationAt(t,169,137),1);
});
test('frequency order and ragged tail match the preview; margins are not data',()=>{
  assert.deepEqual(previewFrequencies([500,490,480,470,460],2),[490,465]);
  assert.deepEqual(rasterCell(.25,.01,8,128),{column:2,channel:1});
  assert.equal(rasterCell(-.01,.5,8,128),null);
  assert.equal(rasterCell(.5,1,8,128),null);
  assert.deepEqual(dynamicBounds(900,500,false),{left:76,top:12,width:804,height:395,large:true});
  assert.equal(dynamicBounds(120,50,true).width,120);
});
test('live binary hover retains missing cells and numeric values, not palette colours',()=>{
  let meta=JSON.stringify({version:1,shape:[2,2],times:[100,374],columns:[0,-1,1]});meta+=' '.repeat((4-meta.length%4)%4);
  const buffer=new ArrayBuffer(4+meta.length+16);new DataView(buffer).setUint32(0,meta.length,true);
  new Uint8Array(buffer,4,meta.length).set(new TextEncoder().encode(meta));new Float32Array(buffer,4+meta.length).set([10000,-3,NaN,1]);
  const grid=decodeHover(buffer);assert.deepEqual(grid.columns,[0,-1,1]);assert.equal(grid.values[0],10000);assert(Number.isNaN(grid.values[2]));
  assert.throws(()=>decodeHover(buffer.slice(0,-1)));
});
