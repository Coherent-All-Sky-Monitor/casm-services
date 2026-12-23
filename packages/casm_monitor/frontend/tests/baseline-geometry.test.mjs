import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {baselineComponents,baselineLabel,baselineMetres}=await import(tsModule(new URL('../src/components/vis/baselineGeometry.ts',import.meta.url)));

test('NS and EW use north and east coordinates relative to the reference, independent of packet ordering',()=>{
  const reference={packet_idx:8,station:'ref',position_enu_m:[101,205,3]};
  const antenna={packet_idx:2,station:'ant',position_enu_m:[112.347,201.891,20]};
  assert.equal(baselineLabel(antenna,reference),'NS −3.11 m · EW +11.35 m');
  assert.equal(baselineLabel(reference,antenna),'NS +3.11 m · EW −11.35 m');
  assert.deepEqual(baselineComponents(reference,reference),{ns:0,ew:0});
  assert.equal(baselineMetres(-0.0001),'0');
});

test('unknown reference or missing/non-finite positions are unavailable, not invented zero lengths',()=>{
  const antenna={packet_idx:2,station:'ant',position_enu_m:[10,20,0]};
  for(const reference of [undefined,{packet_idx:8,station:'ref',position_enu_m:null},{packet_idx:8,station:'ref',position_enu_m:[NaN,2,0]}]){
    assert.equal(baselineComponents(antenna,reference),null);
    assert.equal(baselineLabel(antenna,reference),'NS ? m · EW ? m');
  }
});
