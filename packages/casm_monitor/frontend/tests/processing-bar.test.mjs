import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const bar=await import(tsModule(new URL('../src/components/vis/processingBar.ts',import.meta.url)));
const titles=await import(tsModule(new URL('../src/components/vis/processingTitles.ts',import.meta.url)));
const read=path=>readFileSync(new URL(path,import.meta.url),'utf8');

test('the bar groups follow the processing order, then the display toggle',()=>{
  assert.deepEqual([...bar.BAR_GROUPS],['Night template','Fringe-stop','Source elevation']);
});

test('fringe-stop choices: Off is the API raw; titles keep the main wording',()=>{
  assert.deepEqual(bar.FRINGE_CHOICES,[['raw','Off'],['sun','Sun'],['cyg-a','Cyg A'],['cas-a','Cas A']]);
  assert.equal(titles.REFERENCE_LABELS.raw,'Raw');
  assert.equal(titles.REFERENCE_LABELS['cas-a'],'Cas A fringe-stopped');
});

test('disabled controls keep their reasons per view',()=>{
  const off='Choose a fringe-stop source first';
  assert.deepEqual(bar.barReasons('cross','dynamic',true),{night:'',fringe:'',delay:off,sky:''});
  assert.deepEqual(bar.barReasons('cross','dynamic',true,'cas-a'),{night:'',fringe:'',delay:'',sky:''});
  assert.deepEqual(bar.barReasons('cross','matrix',true,'sun'),{night:'',fringe:'',delay:'',sky:''});
  assert.deepEqual(bar.barReasons('cross','spectrum',true,'sun'),{night:'Dynamic spectrum and All pairs only',fringe:'',delay:'Dynamic spectrum and All pairs only',sky:'Dynamic spectrum and All pairs only'});
  assert.equal(bar.barReasons('auto','dynamic',true,'sun').delay,'Cross-correlations only');
  assert.equal(bar.barReasons('auto','dynamic',true).night,'Cross-correlations only');
  assert.equal(bar.barReasons('auto','dynamic',true).sky,'');
  assert.equal(bar.barReasons('cross','dynamic',false).night,'Needs strip waterfalls');
});

test('controls exist once: no Processing row in the top block, one bar above the results',()=>{
  const page=read('../src/pages/ArrayVisibilityPage.tsx');
  assert.ok(!/<legend>Processing<\/legend>|>Processing</.test(page),'no Processing row');
  assert.ok(!page.includes('<NightControls'),'night controls only inside the bar');
  assert.equal((page.match(/<ProcessingBar /g)||[]).length,1);
  // In the results: heading, then the bar, then the plots.
  const results=page.slice(page.indexOf('array-results-heading'));
  const at=results.indexOf('{bar}');
  assert.ok(at>0&&at<results.indexOf('<PairMatrix'),'bar between the heading and All pairs');
  // Operator lines in the bar's order: night window, fringe-stop source elevation, fit window.
  const notes=page.slice(page.indexOf('notes={'));
  const order=['<NightLine','array-reference-line','array-delay-line'].map(s=>notes.indexOf(s));
  assert.ok(order.every((i,k)=>i>=0&&(k===0||i>order[k-1])),JSON.stringify(order));
  // The delay control sits in the Fringe-stop group, after its select.
  assert.ok(page.includes('extra:<DelayControl'),'delay control nested under Fringe-stop');
  const component=read('../src/components/vis/ProcessingBar.tsx');
  const groups=[...component.matchAll(/aria-label=\{BAR_GROUPS\[(\d)\]\}/g)].map(m=>+m[1]);
  assert.deepEqual(groups,[0,1,2],'groups in reading (and Tab) order');
  assert.ok(component.indexOf('array-processing-bar')<component.indexOf('array-processing-notes'),'notes under the bar');
});
