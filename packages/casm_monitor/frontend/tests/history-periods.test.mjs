import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
const source=readFileSync(new URL('../src/lib/historyPeriods.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}}).outputText;
const {visibilityPeriods,snapPeriods,selectedPeriod}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
const hour=3600,day=24*hour;
test('native presets follow actual safe coverage and label partial periods',()=>{
 const coverage={start:0,end:3*day,retained_start:2*hour,integration_s:137};
 assert.deepEqual(visibilityPeriods(coverage,3*day),[{days:1,label:'24 hours'},{days:2,label:'48 hours'},{days:3,label:'Available data'}]);
 assert.deepEqual(visibilityPeriods(coverage,8*hour),[{days:1,label:'Available data'}]);
 assert.deepEqual(visibilityPeriods(coverage,hour),[]);
 assert.deepEqual(visibilityPeriods(null,3*day),[]);
 assert.equal(selectedPeriod(visibilityPeriods(coverage,3*day),7),1);
 assert.equal(selectedPeriod(visibilityPeriods(coverage,3*day),3),3);
 assert.equal(visibilityPeriods({...coverage,retained_start:0},3*day).at(-1).label,'72 hours');
 assert.equal(visibilityPeriods({...coverage,retained_start:0},3*day).find(p=>p.days===3).label,'72 hours');
});
test('an exact day does not offer a duplicate available-data tab',()=>{
 const periods=visibilityPeriods({start:0,end:day-137,integration_s:137},day);
 assert.deepEqual(periods,[{days:1,label:'24 hours'}]);
});
test('SNAP presets use their saved dates, not visibility retention',()=>{
 const t=Date.parse('2026-12-02T12:00:00Z')/1000;
 const rows=[{day:'2026-12-02',first:t-12*hour,last:t},{day:'2026-11-01',first:t-31*day,last:t-30*day}];
 assert.deepEqual(snapPeriods(rows,'2026-12-02',t).map(p=>p.days),[1,2,3,4,7]);
 assert.deepEqual(snapPeriods(rows.slice(0,1),'2026-12-02',t),[{days:1,label:'Day'}]);
 assert.deepEqual(snapPeriods([],'2026-12-02',t),[]);
 assert.deepEqual(snapPeriods(rows,'2026-10-01',t),[]);
 // No available data inside these rolling ranges, even though older data exist.
 assert.deepEqual(snapPeriods(rows.slice(1),'2026-12-02',t),[]);
});
