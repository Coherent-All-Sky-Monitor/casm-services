import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const selection=await import(tsModule(new URL('../src/components/vis/visSelection.ts',import.meta.url)));
const source=path=>readFileSync(new URL(path,import.meta.url),'utf8');

test('Visibilities, its playback and the calibration inspector open in SNAP order',()=>{
  assert.equal(selection.VIS_DEFAULTS.arrangement,'snap');
  const page=source('../src/pages/ArrayVisibilityPage.tsx');
  assert.match(page,/useSelection\('arrangement',D\.arrangement\)/);
  assert.match(page,/arrangement:shownArrangement/);
  assert.match(source('../src/components/CalibrationInspector.tsx'),/\[arrangement,setArrangement\]=useState\('snap'\)/);
  assert.match(source('../src/pages/SnapSpectraPage.tsx'),/useSelection\('layout','snap'\)/);
});

test('arrangement buttons keep their order and labels',()=>{
  const page=source('../src/pages/ArrayVisibilityPage.tsx');
  const labels=[...page.matchAll(/onClick=\{\(\)=>setArrangement\('(\w+)'\)\}>([^<]+)</g)].map(m=>[m[1],m[2]]);
  assert.deepEqual(labels,[['compact','Compact panels'],['snap','SNAP order'],['physical','Station grid']]);
  assert.match(source('../src/components/CalibrationInspector.tsx'),
    /options=\{\[\["compact","Compact panels"\],\["snap","SNAP order"\],\["physical","Station grid"\]\]\}/);
});
