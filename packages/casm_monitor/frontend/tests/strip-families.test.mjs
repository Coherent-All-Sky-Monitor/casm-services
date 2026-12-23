import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const {StripFamilies}=await import(tsModule(new URL('../src/lib/stripFamilies.ts',import.meta.url)));
const lib=await import(tsModule(new URL('../src/lib/visibilityStrips.ts',import.meta.url)));
const model=await import(tsModule(new URL('../src/components/vis/stripWaterfallModel.ts',import.meta.url)));
const {recordedViews}=await import(tsModule(new URL('../src/components/vis/useStripWaterfalls.ts',import.meta.url)));

const DAY=24*3600_000;
const view=(inputs=[2,8,9],mode='cross')=>({mode,reference:'raw',referenceInput:8,hours:'24',band:[390.625,484.375],quantity:'amp',powerScale:'db',inputs});
function storage(){const m=new Map();return {m,getItem:k=>m.has(k)?m.get(k):null,setItem:(k,v)=>{m.set(k,v);}};}

test('families: per view identity, newest kept, at most the limit, followed while younger than the max age',()=>{
  let now=1_000;const s=storage(),f=new StripFamilies({storage:()=>s,key:'k',limit:3,now:()=>now});
  assert.equal(f.get('a',7*DAY),undefined);
  f.put('a',[8],view());now+=10;f.put('b',null,view([2,8]));
  assert.deepEqual(f.get('a',7*DAY).first,[8]);assert.equal(f.get('b',7*DAY).first,null);
  // Another tab of the same browser reads the same storage.
  const other=new StripFamilies({storage:()=>s,key:'k',limit:3,now:()=>now});
  assert.deepEqual(other.get('a',7*DAY).first,[8]);
  now+=10;f.put('a',null,view());
  assert.equal(other.get('a',7*DAY).first,null,'the latest download decides');
  for(const id of ['c','d']){now+=10;f.put(id,null,view());}
  assert.deepEqual(f.recent(7*DAY,9).map(r=>r.identity),['d','c','a'],'b, the oldest, dropped at the limit of 3');
  assert.deepEqual(f.recent(7*DAY,2).map(r=>r.identity),['d','c']);
  assert.ok(s.m.get('k').length<3*600,'bounded storage');
  now+=7*DAY;assert.equal(f.get('d',7*DAY),undefined,'older than the strips\' max-age: not followed');
  assert.deepEqual(f.recent(7*DAY,2),[]);
});

test('families: blocked, throwing or corrupt storage keeps records in this tab only, without errors',()=>{
  const blocked=new StripFamilies({storage:()=>{throw new DOMException('denied','SecurityError');},key:'k',limit:4,now:()=>5});
  blocked.put('a',[8],view());assert.deepEqual(blocked.get('a',DAY).first,[8]);
  const full={getItem:()=>null,setItem:()=>{throw new DOMException('full','QuotaExceededError');}};
  const f=new StripFamilies({storage:()=>full,key:'k',limit:4,now:()=>5});
  f.put('a',null,view());assert.equal(f.get('a',DAY)?.first,null);
  const s=storage();s.m.set('k','{not json');
  const g=new StripFamilies({storage:()=>s,key:'k',limit:4,now:()=>5});
  assert.deepEqual(g.recent(DAY,4),[]);g.put('a',[2],view());assert.deepEqual(JSON.parse(s.m.get('k')).map(r=>r.identity),['a']);
  s.m.set('k',JSON.stringify([{identity:'x',first:'bad',at:1,view:view()},{identity:'y',first:null,at:2,view:view()}]));
  assert.deepEqual(g.recent(DAY,4).map(r=>r.identity),['y'],'malformed records are dropped');
  const none=new StripFamilies({storage:()=>null,key:'k',limit:4,now:()=>5});none.put('a',null,view());assert.equal(none.get('a',DAY).first,null);
});

// A cross table of 6 parts for antennas 2, 8, 9 with no strip held.
function rev(inputs=[2,8,9],cache=new lib.StripCache(1e9)){
  const chunks=[0,1,2,3,4,5].map(k=>({first:k,count:1,url:`/api/science/array/strip?bucket=${k}&t0=${k}&t1=${k}&inputs=${inputs.join(',')}&mode=cross&v=v${k}&format=2`,v:`v${k}`,source:`s${k}`}));
  const m={version:2,format:2,id:'T',inputs,pairs:inputs.map(a=>[a,8]),mode:'cross',times:[0,1,2,3,4,5],first:0,end:5,chunks,freq_mhz:[400],palettes:{}};
  return model.revision({identity:'view',encoding:'amp',kind:'amp',inputs},m,cache);
}
const table=(group,r)=>({...r.m,id:'G'+group.join(','),inputs:group,chunks:r.m.chunks.map(c=>({...c,url:c.url.replace(/inputs=[^&]+/,'inputs='+group.join(','))}))});
function step(session,r,{refresh=false,record,slow=true,failed=new Set(),held=new Map()}={}){
  return session.state({rev:r,refresh,screenFirst:true,record:()=>record,slow:()=>slow,minParts:4,groupUrl:g=>'/t?inputs='+g.join(','),
    table:url=>held.get(url),failed:url=>failed.has(url)});
}

test('split choice: a recorded family decides; without one, many missing parts on a slow link; a refresh never splits',()=>{
  const r=rev();
  assert.deepEqual(model.splitChoice({screenFirst:true,refresh:false,unsplit:false,record:undefined,inputs:r.inputs,worthwhile:true,slow:true}),{split:true});
  assert.deepEqual(model.splitChoice({screenFirst:true,refresh:false,unsplit:false,record:undefined,inputs:r.inputs,worthwhile:true,slow:false}),{split:false});
  assert.deepEqual(model.splitChoice({screenFirst:true,refresh:false,unsplit:false,record:{first:null},inputs:r.inputs,worthwhile:true,slow:true}),{split:false},
    'recorded all-antenna strips: no split even on a slow link');
  assert.deepEqual(model.splitChoice({screenFirst:true,refresh:false,unsplit:false,record:{first:[8]},inputs:r.inputs,worthwhile:false,slow:false}),{split:true,first:[8]},
    'recorded split: split with its group even on a fast link');
  assert.deepEqual(model.splitChoice({screenFirst:true,refresh:false,unsplit:false,record:{first:[8,40]},inputs:r.inputs,worthwhile:true,slow:false}),{split:false},
    'a group outside the inputs is no record');
  assert.deepEqual(model.splitChoice({screenFirst:true,refresh:true,unsplit:false,record:{first:[8]},inputs:r.inputs,worthwhile:true,slow:true}),{split:false});
  assert.deepEqual(model.splitChoice({screenFirst:true,refresh:false,unsplit:true,record:{first:[8]},inputs:r.inputs,worthwhile:true,slow:true}),{split:false});
});

test('split session: a recorded group loads without measuring the screen and is recorded again once its table is read',()=>{
  const s=new model.SplitSession(),r=rev(),held=new Map();
  let st=step(s,r,{record:{first:[8]},held});
  assert.equal(st.choosing,false);assert.equal(st.firstUrl,'/t?inputs=8');assert.equal(st.family,null,'not before the group table is read');
  assert.deepEqual(model.plan(r,undefined,st.split).urls,[],'all-missing parts wait for the group table');
  held.set('/t?inputs=8',table([8],r));st=step(s,r,{held});
  assert.deepEqual(st.family,{first:[8]});
  assert.equal(model.plan(r,undefined,st.split).urls.length,6);
  s.recordedFor(r.mk);assert.equal(step(s,r,{held}).family,null,'recorded once per table');
});

test('split session: a failed first-group table loads all-antenna strips and stays unsplit after the error expires',()=>{
  const s=new model.SplitSession(),r=rev(),failed=new Set();
  let st=step(s,r,{slow:true});assert.equal(st.choosing,true,'no record: measure the screen first');
  s.choose('view',[8]);st=step(s,r);assert.equal(st.firstUrl,'/t?inputs=8');
  assert.deepEqual(model.plan(r,undefined,st.split).urls,[],'waiting for the group table');
  failed.add('/t?inputs=8');st=step(s,r,{failed});
  assert.equal(st.split,undefined);assert.equal(model.plan(r,undefined,st.split).urls.length,6,'all-antenna strips at once');
  assert.deepEqual(st.family,{first:null},'recorded as unsplit');
  failed.clear();st=step(s,r,{failed});  // the table error expired (30 s): before, the split came back and the plan emptied
  assert.equal(st.split,undefined);assert.equal(model.plan(r,undefined,st.split).urls.length,6);
});

test('split session: a refresh of the view on screen neither splits nor rewrites the record; no group on screen means no split',()=>{
  const s=new model.SplitSession(),r=rev();
  const st=step(s,r,{refresh:true,record:{first:[8]}});
  assert.equal(st.split,undefined);assert.equal(st.choosing,false);assert.equal(st.family,null);
  const s2=new model.SplitSession(),r2=rev();step(s2,r2);s2.choose('view',null);
  assert.deepEqual(step(s2,r2).family,{first:null},'no group: all-antenna strips, recorded so');
});

test('a failed second-group table is the page\'s error, so the view stops showing "Loading" without a message',()=>{
  assert.equal(model.stripError([undefined,undefined,'Waterfall table (500)'],''),'Waterfall table (500)');
  assert.equal(model.stripError([undefined,undefined,undefined],'Waterfall strip unavailable (503)'),'Waterfall strip unavailable (503)');
  assert.equal(model.stripError(['View table (404)',undefined,'Waterfall table (500)'],'x'),'View table (404)');
});

test('the early download rebuilds a recorded view\'s tables from its snapshot: one table, or the two groups of a split',()=>{
  const data={mode:'cross',reference:'raw',reference_input:8,t1:1000,inputs:[{packet_idx:2},{packet_idx:8},{packet_idx:9}]};
  const identity=JSON.stringify(['cross','raw',8,'24',[390.625,484.375],'amp','amp',[2,8,9]]);
  const all=recordedViews({identity,first:null,at:1,view:view()},data);
  assert.equal(all.length,1);assert.match(all[0].table,/inputs=2%2C8%2C9&mode=cross&reference_input=8&reference=raw&hours=24&end=1000/);
  assert.equal(all[0].target.identity,identity,'the page\'s own identity');
  const split=recordedViews({identity,first:[8],at:1,view:view()},data);
  assert.deepEqual(split.map(v=>new URL(v.table,'http://x').searchParams.get('inputs')),['8','2,9']);
  assert.deepEqual(recordedViews({identity:'other',first:null,at:1,view:view()},data),[],'another identity: nothing');
  assert.deepEqual(recordedViews({identity,first:null,at:1,view:view()},{...data,inputs:[{packet_idx:2},{packet_idx:8}]}),[],'an input no longer wired: nothing');
});
