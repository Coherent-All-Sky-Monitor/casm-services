import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const {playbackStamp,playbackNext,playbackGap,playbackColumns}=await import(tsModule(new URL('../src/components/snapPlaybackModel.ts',import.meta.url)));
test('play saved frames in order, stop at end unless looping, empty/single safe',()=>{
  assert.equal(playbackNext(0,3,false),1);
  assert.equal(playbackNext(2,3,false),null);
  assert.equal(playbackNext(2,3,true),0);
  assert.equal(playbackNext(0,0,true),null);
  assert.equal(playbackNext(0,1,true),null);
});
test('UTC and observatory time include date and daylight-saving abbreviation',()=>{
  const stamp=Date.parse('2026-09-29T01:23:45Z')/1000;
  assert.equal(playbackStamp(stamp,'UTC'),'2026-09-29  01:23:45 UTC');
  assert.equal(playbackStamp(stamp,'America/Los_Angeles'),'2026-09-28  18:23:45 PDT');
  assert(playbackStamp(Date.parse('2026-12-29T01:23:45Z')/1000,'America/Los_Angeles').endsWith('PST'));
});
test('missing hours are labelled, not interpolated or hidden by uniform playback',()=>{
  assert.equal(playbackGap(100,3700,3600),null);
  assert.equal(playbackGap(100,10900,3600),'Gap between reads: 3.0 h');
});
test('grid adapts to input count and viewport, keeping legible panel widths',()=>{
  for(const width of [300,700,1400,1900])for(const count of [1,16,24,48]){
    const cols=playbackColumns(count,width,800);
    assert(cols>=1&&cols<=count);
    assert((width-(cols-1)*8)/cols>=200);
  }
  assert.equal(playbackColumns(16,1500,850),4);
});
