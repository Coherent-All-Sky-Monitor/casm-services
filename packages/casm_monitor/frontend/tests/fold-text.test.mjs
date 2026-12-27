import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {foldText,foldTime}=await import(tsModule(new URL('../src/lib/foldText.ts',import.meta.url)));

test('a card says what its fold shows',()=>{
  assert.equal(foldText({snr:'302.5',minutes:405,beam:'tracking',antennas:36}),
    'S/N 302.5 in 6.8 h · beam followed the pulsar · 36 antennas');
  assert.equal(foldText({snr:'9.2',minutes:99,beam:'fixed',antennas:null}),
    'S/N 9.2 in 99 min · fixed beam, the pulsar drifts through it');
});

test('what is not recorded is left out',()=>{
  assert.equal(foldText({snr:'14.4',minutes:null,beam:'fixed',antennas:null}),'S/N 14.4 · fixed beam, the pulsar drifts through it');
  assert.equal(foldText(null),'');
});

test('a table cell gives the time of a fold, or stays empty',()=>{
  assert.deepEqual([63,405,null,undefined].map(foldTime),['63 min','6.8 h','','']);
});
