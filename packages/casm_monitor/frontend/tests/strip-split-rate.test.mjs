import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const {LinkRate,linkRate}=await import(tsModule(new URL('../src/lib/linkRate.ts',import.meta.url)));
const model=await import(tsModule(new URL('../src/components/vis/stripWaterfallModel.ts',import.meta.url)));

const entry=(name,bytes,ms,transfer=bytes+300)=>({name,encodedBodySize:bytes,transferSize:transfer,responseStart:1000,responseEnd:1000+ms});
const SNAP='http://127.0.0.1:8061/api/science/array?mode=cross&images=none',STRIP='http://127.0.0.1:8061/api/science/array/strip?bucket=1&encoding=amp';
const rate=(busy=()=>false)=>{const r=new LinkRate({snapshot:url=>/\/api\/science\/array\?/.test(url),minBytes:256*1024,
  strip:url=>/\/api\/science\/array\/strip\?/.test(url)&&!/[?&]encoding=hover/.test(url),stripMinBytes:64*1024,keep:5});r.setBusy(busy);return r;};

test('the link rate is the median of the last 5 snapshots read from the network: body bytes over body time',()=>{
  const r=rate();
  assert.equal(r.rate(),null);
  r.record(entry(SNAP,1_500_000,1000));
  assert.equal(r.rate(),1_500_000);
  r.record(entry('http://127.0.0.1:8061/api/science/array/strips?inputs=1',3_000_000,10));  // a table
  r.record(entry('http://127.0.0.1:8061/api/science/array?mode=auto',100_000,1));           // too small to time
  r.record(entry('http://127.0.0.1:8061/api/science/array?mode=auto',600_000,10,300));      // revalidated: no body transfer
  r.record(entry('http://127.0.0.1:8061/api/science/array?mode=auto',600_000,0));           // no body time
  assert.equal(r.rate(),1_500_000);
  r.record(entry(SNAP,600_000,150));assert.equal(r.rate(),(1_500_000+4_000_000)/2);
  r.record(entry(SNAP,600_000,6000));assert.equal(r.rate(),1_500_000,'one slow read moves the median, not the estimate to it');
  for(const ms of [100,100,100])r.record(entry(SNAP,600_000,ms));
  assert.equal(r.rate(),6_000_000,'the oldest samples leave the window of 5');
  assert.equal(linkRate.rate(),null,'the tab estimate starts unknown');
});

test('snapshots read while strips download are skipped; with no snapshot the first strip from the page origin gives the rate',()=>{
  let strips=true;const r=rate(()=>strips);
  r.record(entry(SNAP,1_500_000,300));assert.equal(r.rate(),null,'strips were running');
  r.record(entry(STRIP+'&pair=0&encoding=hover',300_000,10));assert.equal(r.rate(),null,'hover strips do not count');
  r.record(entry('http://127.0.0.1:18062/api/science/array/strip?bucket=2',0,50,0));assert.equal(r.rate(),null,'another origin: no timing');
  r.record(entry(STRIP,200_000,100));assert.equal(r.rate(),2_000_000,'the first strip');
  r.record(entry(STRIP,200_000,10));assert.equal(r.rate(),2_000_000,'only the first');
  strips=false;r.record(entry(SNAP,1_500_000,300));assert.equal(r.rate(),5_000_000,'a snapshot sample replaces it');
});

test('the first load splits only on a slow link: the measured rate under the threshold; unknown counts as slow',()=>{
  // Estimates measured in Chromium: 1.27, 3.17 and 5.44 MB/s on 1.4, 4 and 8 MB/s links; 1.6 MB/s per 1.8 MB/s connection.
  const max=4e6;
  assert.equal(model.slowLink(null,max),true);
  assert.equal(model.slowLink(1.27e6,max),true);
  assert.equal(model.slowLink(3.17e6,max),true);
  assert.equal(model.slowLink(5.44e6,max),false);
  assert.equal(model.slowLink(1.6e6,max),true,'1.8 MB/s SSH connections, however many extra tunnels');
});
