import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
const source=readFileSync(new URL('../src/components/injectionDiagnostics.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext}}).outputText;
const {matches,inBin,shiftDate,percent,fmt,countTitle,recoveryBars,outcome,OUTCOMES,unresolvedCount,measurementValue,measurementHistogram}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
test('unconfirmed has its own neutral label and remains unresolved, not a T2 miss',()=>{
  assert.deepEqual(outcome('unconfirmed'),['unconfirmed','Unconfirmed','#667085']);
  assert.equal(OUTCOMES.filter(([key])=>key==='unconfirmed').length,1);
  assert.equal(outcome('unexpected')[0],'unknown');
  assert.equal(outcome(null)[0],'pending');
  assert.equal(unresolvedCount({pending:2,unknown:3,unconfirmed:1}),6);
  assert.equal(unresolvedCount({pending:2,unknown:3}),5);
  assert(!matches({outcome:'unconfirmed',eligible:false,miss_reason:null},{reason:{stage:'t2',code:'t2_width_veto'}}));
});
test('bins select exactly one interval, including the final right edge',()=>{
  assert(!inBin(10,0,10));assert(inBin(10,10,20));assert(inBin(20,10,20,true));assert(!inBin(null,0,20));
  const t={date:'2026-10-13',dm:200,inject_snr:15,eligible:true};
  assert(matches(t,{dm:[200,300,false],snr:[15,20,false]}));
  assert(!matches(t,{dm:[100,200,false]}));
  assert(!matches({...t,eligible:false},{field:'dm',lo:100,hi:300}));
  assert(matches({...t,eligible:false},{date:'2026-10-13'}));
});
test('calendar arithmetic and missing measurements are explicit',()=>{
  assert.equal(shiftDate('2026-11-01',1),'2026-11-02');
  assert.equal(shiftDate('2026-01-01',-1),'2025-12-31');
  assert.equal(percent(null),'N/A');assert.equal(percent(0),'0%');assert.equal(fmt(null),'N/A');
});
test('reason drilldown keeps stage and category together',()=>{
  const t={outcome:'missed_t1',miss_reason:{code:'t1_window_model'}};
  assert(matches(t,{reason:{stage:'t1',code:'t1_window_model'}}));
  assert(!matches(t,{reason:{stage:'t2',code:'t1_window_model'}}));
  assert(!matches(t,{reason:{stage:'t1',code:'not_recorded'}}));
});
test('recovery bars preserve bin extent and counts without confidence intervals',()=>{
  const full={lo:5,hi:10,recovered:3,completed_fired:3,fraction:1,low:.4385,high:1};
  const zero={...full,lo:10,hi:15,recovered:0,fraction:0};
  const empty={...full,lo:15,hi:20,recovered:0,completed_fired:0,fraction:null};
  const bars=recoveryBars([full,zero,empty]);
  assert.equal(bars.length,2);
  assert.deepEqual(bars.map(b=>b.bar),[[5,10],[10,15]]);
  assert.deepEqual(bars.map(b=>b.y),[100,0]);
  assert.deepEqual(bars.map(b=>b.text),['3/3','0/3']);
  assert.equal(bars[0].label,'S/N 5–10\n3 / 3 recovered · 100%');
  assert(!('low' in bars[0]));assert(!('high' in bars[0]));
  assert(!countTitle(full).includes('95%'));assert(!countTitle(full).includes('interval'));
  assert(recoveryBars([full],'DM')[0].label.startsWith('DM 5–10'));
});
test('measurement histograms use actual recovered DM and never invent missed measurements',()=>{
  const recovered={outcome:'recovered',inject_snr:20,rec_snr:30,dm:500,rec_dm:498,dm_mismatch:99};
  assert.equal(measurementValue(recovered,'dm_error'),-2);
  assert.equal(measurementValue(recovered,'snr_ratio'),1.5);
  for(const outcome of ['missed_t1','missed_t2','unconfirmed',null]){
    assert.equal(measurementValue({...recovered,outcome},'snr_ratio'),null);
  }
  assert.equal(measurementValue({...recovered,inject_snr:0},'snr_ratio'),null);
  assert.equal(measurementValue({...recovered,rec_dm:undefined},'dm_error'),null);
  assert.equal(measurementValue({...recovered,rec_dm:Infinity},'dm_error'),null);
  const trials=[recovered,{...recovered,rec_dm:502},{...recovered,rec_dm:null},{...recovered,outcome:'missed_t1'}];
  const h=measurementHistogram(trials,'dm_error');
  assert.equal(h.count,2);assert.equal(h.omitted,1);assert.equal(h.median,0);
  assert(h.edges[0]<=-2&&h.edges.at(-1)>=2);
  assert.equal(h.bins.reduce((sum,b)=>sum+b.count,0),2);
  h.bins.forEach((b,i)=>assert.equal(trials.filter(t=>matches(t,{measurement:'dm_error',...b,last:i===h.bins.length-1})).length,b.count));
});
test('histograms conserve identical, zero, sparse and outlying measurements including the last edge',()=>{
  for(const values of [[],[0],[1,1,1],[0,1,2],[.001,.1,1,1.1,30],[.3,.6,.9]]){
    const trials=values.map(v=>({outcome:'recovered',inject_snr:1,rec_snr:v}));
    const h=measurementHistogram(trials,'snr_ratio');
    assert(h.edges[0]<h.edges.at(-1));
    assert(h.bins.length<=14);
    assert.equal(h.count,values.length);assert.equal(h.omitted,0);
    assert.equal(h.bins.reduce((s,b)=>s+b.count,0),values.length);
    assert.equal(h.median,values.length?(values[Math.floor((values.length-1)/2)]+values[Math.floor(values.length/2)])/2:null);
    for(const t of trials)assert.equal(h.bins.filter((b,i)=>matches(t,{measurement:'snr_ratio',...b,last:i===h.bins.length-1})).length,1);
  }
});
