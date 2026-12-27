import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const load=name=>import(tsModule(new URL(`../src/lib/${name}.ts`,import.meta.url)));
const {splitDays,headlinePlot,leadRow}=await load('sourceHistory');
const {curvePath,curvePoints,nearest,powerRange,sinceTransit,transitHours}=await load('transitCurves');

const plot=url=>({headline_artifact:{url}});
const data={array_since:'2026-12-18',sources:[{attempts:[
  {date:'2026-12-26',status:'non_detection',...plot('/noise')},
  {date:'2026-12-23',status:'detection',...plot('/new')},
  {date:'2026-12-20',status:'detection',headline_artifact:null},
  {date:'2026-09-02',status:'non_detection',...plot('/control')},
  {date:'2026-09-02',status:'detection',...plot('/old')}]}]};
const dates=days=>days.map(([date])=>date);

test('only a detection of the array as it is now gets a large figure',()=>{
  const all=splitDays(data,'all'),found=splitDays(data,'detections');
  assert.deepEqual(dates(all.figures),['2026-12-23']);
  assert.deepEqual(dates(all.lines),['2026-12-26','2026-12-20','2026-09-02']);
  assert.deepEqual([dates(found.figures),dates(found.lines)],[['2026-12-23'],['2026-12-20','2026-09-02']]);
});
test('without a rebuild every detection with a figure is large',()=>{
  assert.deepEqual(dates(splitDays({...data,array_since:null},'detections').figures),['2026-12-23','2026-09-02']);
  assert.deepEqual(splitDays(null,'all'),{figures:[],lines:[]});
});
test('a date shows the fold of its detection, never a noise fold',()=>{
  const rows=data.sources[0].attempts;
  assert.equal(headlinePlot(rows.slice(3)).url,'/old');
  assert.equal(headlinePlot(rows.slice(0,1)),undefined);
  assert.equal(leadRow([{status:'detection'},{status:'detection',fold:{snr:'9'}}]).fold.snr,'9');
});

const curve={time_unix:[-7200,-3600,0,3600,14400],cross_power:[-2,1,null,4,3]};
const points=curvePoints(curve,0),same=v=>v;
test('missing samples and time gaps split the line, and negative power stays',()=>{
  assert.deepEqual(points.map(p=>p.hours),[-2,-1,0,1,4]);
  assert.equal(curvePath(points,1,same,same),'M-2.00,-2.00 L-1.00,1.00 M1.00,4.00 M4.00,3.00 ');
});
test('the pointer reads a measured sample or nothing',()=>{
  assert.deepEqual(nearest(points,-1.2,1),{hours:-1,power:1});
  assert.equal(nearest(points,2.5,1),null);
});
test('all days share one power axis',()=>{
  const [lo,hi]=powerRange([curve,{cross_power:[10,null]}]);
  assert.ok(lo<-2&&lo>-4&&hi>10&&hi<12);
  assert.deepEqual(powerRange([]),[0,1]);
});
test('the curve has the time edges of the picture under it',()=>{
  assert.deepEqual(transitHours({time_start:1000-7230,time_end:1000+7170},1000),[-7230/3600,7170/3600]);
  assert.equal(transitHours({},1000),null);
});
test('the readout says how far a sample is from the transit',()=>{
  assert.deepEqual([-1.5,0,.4].map(sinceTransit),['1:30 before the transit','At the transit','0:24 after the transit']);
});
