import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {LIVE_SPECTRA_URL,JOB_MARGIN_S,liveRefresh,prefetchAllowed}=await import(tsModule(new URL('../src/lib/snapLiveSpectra.ts',import.meta.url)));

const live=(at)=>({at,selected_ids:null});

test('live spectra request does not wait for the acquisition status',()=>{
  const page=readFileSync(new URL('../src/pages/SnapSpectraPage.tsx',import.meta.url),'utf8');
  const call=page.match(/useSnapResource\(mode==='live'\?([^:]+):/);
  assert.ok(call,'live spectra URL expression');
  assert.equal(call[1],'LIVE_SPECTRA_URL');
  assert.equal(LIVE_SPECTRA_URL,'/api/snap-workspace/spectra?codes=true');
});

test('no decision until both the live frame and the status are loaded',()=>{
  assert.deepEqual(liveRefresh(undefined,undefined,live(1000)),{seen:undefined,refresh:false});
  assert.deepEqual(liveRefresh(undefined,1000,null),{seen:undefined,refresh:false});
  // A saved-ID (history) frame shown while live loads cannot decide either.
  assert.deepEqual(liveRefresh(undefined,5000,{at:1000,selected_ids:[1,2]}),{seen:undefined,refresh:false});
});

test('first decision re-reads only a frame older than the newest finished job',()=>{
  // The job that wrote the shown reads finished seconds after them.
  assert.deepEqual(liveRefresh(undefined,1000+30,live(1000)),{seen:1030,refresh:false});
  // A job finished after the frame was read (cached or in flight at mount).
  assert.deepEqual(liveRefresh(undefined,1000+JOB_MARGIN_S+1,live(1000)),{seen:1000+JOB_MARGIN_S+1,refresh:true});
  assert.deepEqual(liveRefresh(undefined,1000,live(null)),{seen:1000,refresh:true});
  // No job yet, or a queued one without a finish time.
  assert.deepEqual(liveRefresh(undefined,null,live(1000)),{seen:null,refresh:false});
});

test('each newly finished job forces one re-read; queued jobs do not',()=>{
  let step=liveRefresh(undefined,1030,live(1000));
  step=liveRefresh(step.seen,1030,live(1000));assert.equal(step.refresh,false);
  step=liveRefresh(step.seen,null,live(1000));assert.deepEqual(step,{seen:null,refresh:false});
  step=liveRefresh(step.seen,2000,live(1000));assert.deepEqual(step,{seen:2000,refresh:true});
  // The re-read frame does not trigger another read for the same job.
  step=liveRefresh(step.seen,2000,live(1990));assert.deepEqual(step,{seen:2000,refresh:false});
  step=liveRefresh(step.seen,2000,live(1000));assert.equal(step.refresh,false);
});

test('idle prefetch skips busy pages, Save-Data and slow links',()=>{
  for(const path of ['/observation','/search','/cal','/antennas'])assert.equal(prefetchAllowed(path,null),true,path);
  for(const path of ['/vis','/snaps','/vis/x'])assert.equal(prefetchAllowed(path,null),false,path);
  assert.equal(prefetchAllowed('/visibility-notes',null),true);
  assert.equal(prefetchAllowed('/observation',{saveData:true}),false);
  assert.equal(prefetchAllowed('/observation',{effectiveType:'3g'}),false);
  assert.equal(prefetchAllowed('/observation',{effectiveType:'4g'}),true);
});
