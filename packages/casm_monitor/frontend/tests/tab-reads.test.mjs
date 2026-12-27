import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const load=name=>import(tsModule(new URL(`../src/${name}.ts`,import.meta.url)));
const {TabReads,TAB_READ_EVERY_MS,CANDIDATES_URL,candidatePlots,historyPlots,plotTabs}=await load('lib/tabReads');
const {sourceHistoryUrl,HISTORY_SOURCE}=await load('lib/sourceHistory');
const {openingSnapshotUrl}=await load('components/vis/visSelection');
const {tabSelections}=await load('lib/tabState');
const settle=()=>new Promise(r=>setTimeout(r));

function setup(paths=['/a','/b']){
  const s={at:1000,rest:true,log:[],open:[]};
  s.reads=new TabReads(paths.map(path=>({path,read:()=>{s.log.push(path);return new Promise((done,fail)=>s.open.push({done,fail}));}})),()=>s.rest,()=>s.at);
  return s;
}

test('one tab is read at a time, and none while the open page loads',async()=>{
  const s=setup();
  s.rest=false;assert.equal(s.reads.step('/x'),false);
  s.rest=true;assert.equal(s.reads.step('/x'),true);
  assert.equal(s.reads.step('/x'),false);await settle();assert.deepEqual(s.log,['/a']);
  s.open[0].done();await settle();
  s.reads.step('/x');await settle();assert.deepEqual(s.log,['/a','/b']);
});
test('the open page reads its own data',async()=>{
  const s=setup();s.reads.step('/a');await settle();assert.deepEqual(s.log,['/b']);
});
test('a tab is read again after its turn, also after a failure',async()=>{
  const s=setup(['/a']);s.reads.step('/x');await settle();s.open[0].fail(new Error('lost'));await settle();
  assert.equal(s.reads.step('/x'),false);
  s.at+=TAB_READ_EVERY_MS;assert.equal(s.reads.step('/x'),true);
});
test('a read with nothing to do ends its turn',async()=>{
  const reads=new TabReads([{path:'/a',read:()=>undefined},{path:'/b',read:()=>{throw new Error('no');}}],()=>true,()=>5000);
  assert.equal(reads.step('/x'),true);await settle();assert.equal(reads.step('/x'),true);await settle();assert.equal(reads.step('/x'),false);
});

const events=[{name:'none',plots:[]},{name:'one',plots:['one_raw.png','one.png']},{name:'two',plots:['two_raw.png']},{name:'three',plots:['three.png']}];
const history={sources:[{attempts:[
  {date:'2026-12-27',status:'recorded_attempt',headline_artifact:{url:'/not-a-detection'}},
  {date:'2026-12-26T01:00',status:'detection'},{date:'2026-12-26T02:00',status:'detection',headline_artifact:{url:'/26'}},
  {date:'2026-12-25',status:'detection',headline_artifact:{url:'/25'}},{date:'2026-12-24',status:'detection',headline_artifact:{url:'/24'}}]}]};
test('the plots read ahead are the first ones each tab shows',()=>{
  assert.deepEqual(candidatePlots({events}),['/api/cands/events/one/plot/one.png','/api/cands/events/two/plot/two_raw.png']);
  assert.deepEqual(historyPlots(history),['/26','/25']);
  assert.deepEqual(historyPlots({sources:[{attempts:[{date:'2026-12-26',status:'detection'}]}]}),[]);
});
test('the reply comes first, then its plots one after another',async()=>{
  const log=[],tabs=plotTabs(async url=>{log.push(url);return url===CANDIDATES_URL?{events}:history;},async url=>{log.push(url);});
  for(const tab of tabs)await tab.read();
  assert.deepEqual(log,[CANDIDATES_URL,...candidatePlots({events}),sourceHistoryUrl(HISTORY_SOURCE),'/26','/25']);
});
test('the replies read ahead are the ones the pages ask for',()=>{
  const opening=JSON.parse(readFileSync(new URL('../src/pages/opening.json',import.meta.url),'utf8'));
  assert.ok(opening['/cands'].includes(CANDIDATES_URL));
  assert.ok(opening['/sources'].includes(sourceHistoryUrl(HISTORY_SOURCE)));
  assert.ok(opening['/vis'].includes(openingSnapshotUrl()));
  tabSelections.set('vis.mode','cross');assert.match(openingSnapshotUrl(),/mode=cross/);tabSelections.clear();
});
