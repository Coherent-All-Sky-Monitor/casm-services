import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
const source=readFileSync(new URL('../src/components/searchHoverModel.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext}}).outputText;
const {binAt,axisValue,searchHover}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
function fixture(kind='stream'){
  const d={time_tz:'UTC',time_edges_unix:[0,10,20],activity:{cands:[[0,12,0,0,0,0,0,0],[0,0,0,0,0,0,0,0]],
    gulps:[[1,2,0,0,0,0,0,0],[0,0,0,0,0,0,0,0]],cap_hits:[[0,1,0,0,0,0,0,0],[0,0,0,0,0,0,0,0]]},
    beam_time_counts:[Array(512).fill(0),Array(512).fill(0)],
    dm_edges:[0,10,100,1000,1200],dm_time_counts:[[8,3,4,5],[0,0,0,0]],
    dm_counts:[8,3,4,5],width_counts:[7,6,5,4,3,2,1,99,99],ledger:{rows_in_window:3}};
  d.beam_time_counts[0][65]=12;
  d.plot_hover={version:1,plot_url:'/saved.png',panels:[{kind,bounds:[.1,.1,.8,.8],
    xlim:kind==='width'?[-.5,6.5]:kind==='dm_hist'?[10,1000]:[0,20],
    ylim:kind==='stream'?[0,8]:kind==='beam'?[0,512]:kind==='dm_time'?[10,1000]:[0,10],
    xscale:kind==='dm_hist'?'log':'linear',yscale:kind==='dm_time'?'log':'linear'}]};
  return d;
}
const hover=(d,x,y)=>searchHover(d,'/saved.png',.1+.8*x,.1+.8*(1-y));
test('axis and bin lookup respect logarithmic spacing and half-open boundaries',()=>{
  assert.equal(binAt([0,10,20],10),1);assert.equal(binAt([0,10,20],20),-1);
  assert.equal(binAt([0,10,20],-1),-1);assert.equal(binAt([0,10,20],NaN),-1);
  assert(Math.abs(axisValue(.5,[10,1000],'log')-100)<1e-10);
});
test('stream shows exact counts, cap and log coverage with a time range',()=>{
  const h=hover(fixture(),.25,1.5/8);
  assert.equal(h.title,'Stream 1 · local');
  assert(h.lines.includes('Candidates: 12'));assert(h.lines.includes('Stream cap hits: 1 (log clock)'));
  assert(h.lines.includes('Recorded gulps: 2 (log clock)'));
  assert.match(h.lines[0],/00:00:00.*00:00:10/);
});
test('zero, missing and independent-clock positive evidence remain different',()=>{
  const d=fixture();
  assert(hover(d,.25,.5/8).lines.includes('Candidates: 0'));
  assert(hover(d,.75,.5/8).lines.includes('Candidates: no data'));
  d.activity.gulps[0][1]=0;
  const h=hover(d,.25,1.5/8);
  assert(h.lines.includes('Candidates: 12'));assert(h.lines.includes('No gulp recorded (log clock)'));
});
test('beam mapping uses global beam and its parent stream',()=>{
  const h=hover(fixture('beam'),.25,65.5/512);
  assert.equal(h.title,'Beam 65 · Stream 1 · Local beam 1');assert(h.lines.includes('Candidates: 12'));
  assert(hover(fixture('beam'),.25,511.5/512).title.startsWith('Beam 511 · Stream 7'));
});
test('DM panels use the full stored bin, omit low DM and preserve partial edge bins',()=>{
  const h=hover(fixture('dm_time'),.25,.75);
  assert(h.lines.includes('DM: 100–1000 pc cm⁻³'));assert(h.lines.includes('Candidates: 4'));
  assert(h.lines.includes('Streams with recorded gulps: 2/8'));
  const d=fixture('dm_hist');d.dm_edges=[0,10,100,921.75,1122.1];
  assert(hover(d,.999,.5).lines.includes('DM: 921.75–1122.1 pc cm⁻³'));
  assert(hover(d,.999,.5).lines.includes('Candidates: 5'));
});
test('width is an index, histograms use the whole window, and partial counts are labelled',()=>{
  const d=fixture('width');d.status='partial';
  const h=hover(d,6.5/7,.5);
  assert(h.lines.includes('Hella width index: 6'));assert(!h.lines.some(line=>line.includes('FWHM')));assert(h.lines.includes('Candidates: 1'));
  assert(h.lines.includes('Selected interval · all streams'));assert(h.lines.includes('Incomplete candidate coverage'));
});
test('no extrapolation into margins, old payloads, missing arrays or a different image',()=>{
  const d=fixture();
  assert.equal(searchHover(d,'/saved.png',.01,.5),null);
  assert.equal(searchHover(d,'/new.png',.5,.5),null);
  assert.equal(searchHover({},'/saved.png',.5,.5),null);
  delete d.activity.cands;
  assert(hover(d,.25,.5/8).lines.includes('Candidates: no data'));
});
test('time labels follow the pinned response timezone',()=>{
  const d=fixture();d.time_tz='America/Los_Angeles';
  assert.match(hover(d,.25,.5/8).lines[0],/16:00:00/);
});
