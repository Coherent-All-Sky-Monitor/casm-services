import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';

const source=readFileSync(new URL('../src/components/vis/PlotTicks.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext}}).outputText;
const {niceTicks,frequencyLabel,timeTicks,spacedTimeTicks}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));

test('default frequency band gets round ten-MHz ticks, finer when enlarged',()=>{
  assert.deepEqual(niceTicks(390.76,484.27,11),[400,410,420,430,440,450,460,470,480]);
  assert.equal(niceTicks(390.76,484.27,22).length,18);
});
test('narrow bands and signed ranges have distinct in-range labels',()=>{
  for(const [lo,hi] of [[412.01,412.09],[-3,7],[0,0.001],[390.76,484.27]]){
    const ticks=niceTicks(lo,hi,10);
    assert(ticks.every(t=>t>=lo&&t<=hi));
    assert.equal(new Set(ticks.map(frequencyLabel)).size,ticks.length);
  }
  assert.deepEqual(niceTicks(1,1),[]);
  assert.deepEqual(niceTicks(NaN,2),[]);
});
test('time labels fit the available width and use round local clock hours',()=>{
  const lo=Date.parse('2026-09-23T20:03:00Z')/1000,hi=lo+86400;
  const narrow=timeTicks(lo,hi,300,'America/Los_Angeles');
  const wide=timeTicks(lo,hi,1000,'America/Los_Angeles');
  assert(narrow.length>=4&&wide.length>narrow.length);
  for(const t of narrow){
    const h=Number(new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',hour:'2-digit',hourCycle:'h23'}).format(t*1000));
    assert.equal(h%6,0);
    assert(t>=lo&&t<=hi);
  }
});
test('short windows and DST crossings keep monotonic, bounded timestamps',()=>{
  for(const [lo,span] of [[Date.parse('2026-09-24T20:03:00Z')/1000,1800],[Date.parse('2026-11-01T05:00:00Z')/1000,86400]]){
    const ticks=timeTicks(lo,lo+span,350,'America/Los_Angeles');
    assert(ticks.length>=2);
    assert(ticks.every((t,i)=>t>=lo&&t<=lo+span&&(!i||t>ticks[i-1])));
  }
});
test('a narrow panel over 24 h plus a cell gets distinct hour ticks, not its two ends',()=>{
  const zone='America/Los_Angeles',lo=Date.parse('2026-12-07T02:06:00Z')/1000,hi=lo+86400+137.44;
  // Two wanted ticks: the step rounds up to a day, one tick falls inside, so timeTicks gives the ends.
  assert.deepEqual(timeTicks(lo,hi,149,zone),[lo,hi]);
  const ticks=spacedTimeTicks(lo,hi,149,zone);
  const hours=ticks.map(t=>new Intl.DateTimeFormat('en-US',{timeZone:zone,hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(t*1000));
  assert.deepEqual(hours,['00:00','12:00']);
  assert.ok(ticks.every(t=>t>lo&&t<hi));
  // Narrower than two labels' room: the retry still asks for three ticks.
  assert.deepEqual(timeTicks(lo,hi,100,zone),[lo,hi]);
  assert.deepEqual(spacedTimeTicks(lo,hi,100,zone),ticks);
  // Wide panels and spans that already have ticks are unchanged.
  for(const [w,span] of [[412,86400+137.44],[149,6*3600],[1054,86400]])
    assert.deepEqual(spacedTimeTicks(lo,lo+span,w,zone),timeTicks(lo,lo+span,w,zone));
});

test('drawing the same axis again makes no new time formatter',()=>{
  const Real=Intl.DateTimeFormat;let made=0;
  Intl.DateTimeFormat=function(...a){made++;return new Real(...a);};
  try{
    const first=timeTicks(1_798_000_000,1_798_086_400,600,'Pacific/Auckland');
    for(let k=0;k<50;k++)assert.deepEqual(timeTicks(1_798_000_000,1_798_086_400,600,'Pacific/Auckland'),first);
    assert.equal(made,1);
  }finally{Intl.DateTimeFormat=Real;}
});
