import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const night=await import(tsModule(new URL('../src/components/vis/nightTemplate.ts',import.meta.url)));
const settings=await import(tsModule(new URL('../src/components/vis/stripSettings.ts',import.meta.url)));
const selection=await import(tsModule(new URL('../src/components/vis/visSelection.ts',import.meta.url)));
const lib=await import(tsModule(new URL('../src/lib/visibilityStrips.ts',import.meta.url)));
const {StripFamilies}=await import(tsModule(new URL('../src/lib/stripFamilies.ts',import.meta.url)));
const hooks=await import(tsModule(new URL('../src/components/vis/useStripWaterfalls.ts',import.meta.url)));
const model=await import(tsModule(new URL('../src/components/vis/stripWaterfallModel.ts',import.meta.url)));
const matrix=await import(tsModule(new URL('../src/components/vis/stripMatrixModel.ts',import.meta.url)));

const page=(extra={})=>({data:{mode:'cross',reference:'raw',reference_input:8,t1:1000},quantity:'amp',view:'dynamic',powerScale:'db',hours:'24',
  band:[390.625,484.375],...extra});
// The table URL and target identity before the option existed.
const baseUrl=(inputs,mode='cross')=>'/api/science/array/strips?'+new URLSearchParams({inputs:inputs.join(','),mode,reference_input:'8',reference:'raw',
  hours:'24',end:'1000',fmin:'390.625',fmax:'484.375'});
const baseIdentity=(inputs,mode='cross',encoding='amp',kind='amp')=>JSON.stringify([mode,'raw',mode==='cross'?8:null,'24',[390.625,484.375],encoding,kind,inputs]);
// 2026-12-07 01:10 to 03:10 PST is 09:10 to 11:10 UTC.
const W=[Date.UTC(2026,11,7,9,10)/1000,Date.UTC(2026,11,7,11,10)/1000];

test('control: off by default with Mean and the automatic window, remembered per tab, disabled with a reason outside cross waterfalls',()=>{
  assert.equal(settings.NIGHT_TEMPLATE,true);
  assert.deepEqual(selection.VIS_DEFAULTS.night,{night:false,estimator:'mean',window:null});
  assert.deepEqual(night.NIGHT_DEFAULTS,{night:false,estimator:'mean',window:null});
  assert.deepEqual([...night.NIGHT_ESTIMATORS],['mean','median']);
  assert.equal(selection.visStateKey('night'),'vis.night');
  assert.match(night.nightBlocked('auto','dynamic',true),/Cross-correlations only/);
  assert.match(night.nightBlocked('cross','spectrum',true),/Dynamic spectrum and All pairs only/);
  assert.match(night.nightBlocked('cross','dynamic',false),/strip waterfalls/);
  assert.equal(night.nightBlocked('cross','dynamic',true),'');
  assert.equal(night.nightBlocked('cross','matrix',false),'','All pairs tiles have a subtracted variant');
  assert.equal(night.nightOn(true,'cross','dynamic',true),true);
  assert.equal(night.nightOn(false,'cross','dynamic',true),false);
  assert.equal(night.nightOn(true,'auto','dynamic',true),false,'a remembered choice does nothing in autocorrelations');
  assert.equal(night.nightOn(true,'cross','spectrum',true),false);
  assert.equal(night.validEstimator('median'),true);assert.equal(night.validEstimator('clipped'),false);
  assert.equal(night.validWindow(W),true);
  assert.equal(night.validWindow([W[0],W[0]+3599]),false);assert.equal(night.validWindow([W[0],W[0]+3*3600+1]),false);
});

test('URLs: off is byte-identical to the base; on names the statistic and the window, chosen for the whole view',()=>{
  assert.equal(hooks.manifestUrl(page(),[2,8,9]),baseUrl([2,8,9]));
  assert.equal(hooks.manifestUrl(page({night:false,nightEstimator:'median',nightWindow:W}),[2,9],undefined,[2,8,9]),baseUrl([2,9]),
    'a view without the option names neither statistic nor window');
  const auto='&night=auto&night_estimator=mean&night_inputs=2%2C8%2C9';
  assert.equal(hooks.manifestUrl(page({night:true}),[2,8,9]),baseUrl([2,8,9])+auto,'the statistic defaults to mean');
  assert.equal(hooks.manifestUrl(page({night:true,nightEstimator:'mean'}),[2,8,9]),baseUrl([2,8,9])+auto);
  assert.equal(hooks.manifestUrl(page({night:true,nightEstimator:'median'}),[2,8,9]),baseUrl([2,8,9])+'&night=auto&night_estimator=median&night_inputs=2%2C8%2C9');
  assert.equal(hooks.manifestUrl(page({night:true,nightEstimator:'median',nightWindow:W}),[2,8,9]),
    baseUrl([2,8,9])+`&night=${W[0]}%2C${W[1]}&night_estimator=median&night_inputs=2%2C8%2C9`);
  // Groups and subsets name the whole view's antennas (and the reference), so their window is the view's.
  assert.equal(hooks.manifestUrl(page({night:true}),[9],undefined,[2,9,40]),baseUrl([9])+'&night=auto&night_estimator=mean&night_inputs=2%2C8%2C9%2C40');
  // The other mode's prefetch (autocorrelations) never asks for a subtracted variant.
  assert.equal(hooks.manifestUrl(page({night:true,nightEstimator:'median'}),[2,8,9],'auto'),baseUrl([2,8,9],'auto'));
  assert.deepEqual(night.nightQuery([9,2,9,8]),{night:'auto',night_estimator:'mean',night_inputs:'2,8,9'});
  assert.deepEqual(night.nightQuery([9,2],'median',W),{night:`${W[0]},${W[1]}`,night_estimator:'median',night_inputs:'2,9'});
});

test('target identity: off is the base identity; each statistic and window is another view; autocorrelations never change',()=>{
  const id=extra=>hooks.targetOf(page(extra),[2,8,9]).identity;
  const base=JSON.parse(baseIdentity([2,8,9]));
  assert.equal(id(),baseIdentity([2,8,9]));
  assert.equal(id({night:false,nightEstimator:'median'}),baseIdentity([2,8,9]));
  assert.equal(id({night:true}),JSON.stringify([...base,'night','mean','auto']));
  assert.equal(id({night:true,nightEstimator:'median'}),JSON.stringify([...base,'night','median','auto']));
  assert.equal(id({night:true,nightWindow:W}),JSON.stringify([...base,'night','mean',`${W[0]},${W[1]}`]));
  assert.equal(new Set([id(),id({night:true}),id({night:true,nightEstimator:'median'}),id({night:true,nightWindow:W})]).size,4);
  assert.equal(hooks.targetOf(page({night:true,nightEstimator:'median'}),[2,8,9],'auto').identity,baseIdentity([2,8,9],'auto','power','db'));
});

test('a statistic switch keeps the drawn view until the new one is final; other changes fill in as before',()=>{
  const mean=page({night:true,nightEstimator:'mean'}),median=page({night:true,nightEstimator:'median'});
  assert.equal(hooks.estimatorSwitch(mean,median,[2,8,9],[2,8,9]),true);
  assert.equal(hooks.estimatorSwitch(median,page({night:true}),[2,8,9],[2,8,9]),true,'the default is mean');
  assert.equal(hooks.estimatorSwitch(mean,mean,[2,8,9],[2,8,9]),false);
  assert.equal(hooks.estimatorSwitch(undefined,median,[2,8,9],[2,8,9]),false);
  assert.equal(hooks.estimatorSwitch(page(),median,[2,8,9],[2,8,9]),false,'switching subtraction on is another view');
  assert.equal(hooks.estimatorSwitch(mean,page({night:true,nightEstimator:'median',nightWindow:W}),[2,8,9],[2,8,9]),false,'and so is another window');
  assert.equal(hooks.estimatorSwitch(mean,median,[2,8,9],[2,9]),false,'and other antennas');
  assert.equal(hooks.estimatorSwitch(mean,{...median,quantity:'phase'},[2,8,9],[2,8,9]),false,'and another quantity');
  const shown={mk:'a',identity:'mean',complete:true},partial={mk:'b',identity:'median',complete:false},full={mk:'b',identity:'median',complete:true};
  assert.equal(model.shouldCommit(shown,partial,false),true,'another view fills in');
  assert.equal(model.shouldCommit(shown,partial,false,true),false,'a statistic switch waits');
  assert.equal(model.shouldCommit(shown,full,false,true),false,'until its limits are final');
  assert.equal(model.shouldCommit(shown,full,true,true),true);
  const drawn={identity:'mean',mks:['a','b']},next={identity:'median',mks:['c','d'],failed:[false,false],complete:true};
  assert.equal(matrix.matrixCommit(drawn,next,false),false,'another complete matrix waits for its limits');
  assert.equal(matrix.matrixCommit(drawn,{...next,complete:false},false),true,'a matrix still downloading fills in');
  assert.equal(matrix.matrixCommit(drawn,{...next,complete:false},false,true),false,'a statistic switch does not');
  assert.equal(matrix.matrixCommit(drawn,next,true,true),true);
});

const template=(extra={})=>({start:Date.UTC(2026,11,7,12,3)/1000,end:Date.UTC(2026,11,7,14,3)/1000,integrations:52,expected:52.39,minimum:42,
  estimator:'mean',rule:'table',minutes:120,target_minutes:120,short_night:false,dark_minutes:612,score_jy:420.3,sun_limit_deg:-10,
  altitude_range_deg:{sun:[-47.1,-17.2],'cyg-a':[-9.8,-0.08],'cas-a':[6.2,10.1],'tau-a':[30.2,40.8],'vir-a':[-31,-4.9],'galactic-centre':[-60.1,-50.3]},
  warnings:[],inputs:[8,9],...extra});

test('labels name the statistic; the operator line states the window in PT and UTC, the counts, the Sun and the sources',()=>{
  assert.equal(night.nightQuantityLabel('amp'),'|V - night mean|');
  assert.equal(night.nightQuantityLabel('phase','median'),'Phase(V - night median)');
  assert.equal(night.nightAxisLabel('real'),'Real(V - night mean) (counts)');
  assert.equal(night.nightAxisLabel('phase','median'),'Phase(V - night median) (rad)');
  assert.equal(night.nightHeading('median'),'night median subtracted');
  // 2026-12-07 04:03 to 06:03 PST is 12:03 to 14:03 UTC.
  assert.equal(night.windowText(template().start,template().end),'Dec 7 04:03 to 06:03 PT (12:03 to 14:03 UTC)');
  assert.equal(night.nightLine(template()),'Night mean subtracted: Dec 7 04:03 to 06:03 PT (12:03 to 14:03 UTC), 52 integrations (42 needed), '
    +'Sun below about -10 deg, Cyg A below horizon, Cas A 6 to 10 deg');
  assert.equal(night.nightLine(template({estimator:'median',rule:'explicit',altitude_range_deg:{...template().altitude_range_deg,sun:[-12.4,-8.6]},
    warnings:['Sun up to -8.6 deg, above -10 deg']})),'Night median subtracted: set window Dec 7 04:03 to 06:03 PT (12:03 to 14:03 UTC), '
    +'52 integrations (42 needed), Sun -12 to -9 deg, Cyg A below horizon, Cas A 6 to 10 deg; warning: Sun up to -8.6 deg, above -10 deg');
  assert.equal(night.nightLine(template({short_night:true,minutes:75,dark_minutes:75,end:template().start+4500})),
    'Night mean subtracted: Dec 7 04:03 to 05:18 PT (12:03 to 13:18 UTC), 52 integrations (42 needed), 75 min window (dark time 75 min, '
    +'under 120 min), Sun below about -10 deg, Cyg A below horizon, Cas A 6 to 10 deg');
  assert.equal(night.nightInfo(template()),'Not scored: Tau A 30 to 41 deg, Vir A below horizon, Galactic centre below horizon');
  const t=template();
  assert.equal(night.sameNight(t,{...t,integrations:51}),true);
  assert.equal(night.sameNight(t,{...t,start:t.start+60}),false);
  assert.equal(night.sameNight(t,{...t,estimator:'median'}),false);
  assert.equal(night.sameNight(t,undefined),false);
});

test('window form: PT date and times, next-day ends, daylight saving, length and newest-data checks with plain messages',()=>{
  assert.deepEqual(night.windowFromForm('2026-12-07','01:10','03:10'),{window:W});
  assert.deepEqual(night.ptFields(W[0]),{date:'2026-12-07',time:'01:10'});
  assert.deepEqual(night.windowFromForm('2026-12-06','23:30','01:30'),{window:[Date.UTC(2026,11,7,7,30)/1000,Date.UTC(2026,11,7,9,30)/1000]});
  // 2027-03-14: 01:00 PST is 09:00 UTC, 03:30 PDT is 10:30 UTC.
  assert.deepEqual(night.windowFromForm('2027-03-14','01:00','03:30'),{window:[Date.UTC(2027,2,14,9,0)/1000,Date.UTC(2027,2,14,10,30)/1000]});
  assert.deepEqual(night.windowFromForm('2026-07-01','01:00','02:00'),{window:[Date.UTC(2026,6,1,8,0)/1000,Date.UTC(2026,6,1,9,0)/1000]});
  assert.deepEqual(night.windowFromForm('','01:00','02:00'),{error:'Enter a date and the start and end times in PT.'});
  assert.deepEqual(night.windowFromForm('2026-12-07','01:10','01:50'),{error:'A night window is 60 minutes to 3 hours long.'});
  assert.deepEqual(night.windowFromForm('2026-12-07','01:00','04:30'),{error:'A night window is 60 minutes to 3 hours long.'});
  assert.deepEqual(night.windowFromForm('2026-12-07','01:10','03:10',W[0]+3600),{error:'The window must end by the newest data (Dec 7 02:10 PT).'});
  assert.deepEqual(night.windowFromForm('2026-12-07','01:10','03:10',W[1]),{window:W});
  // Across midnight into a daylight saving change: the end is read on the next calendar date.
  const len='A night window is 60 minutes to 3 hours long.';
  // 2027-03-13 23:00 PST is 03-14 07:00 UTC; 03-14 03:30 PDT is 10:30 UTC: 3.5 h.
  assert.deepEqual(night.windowFromForm('2027-03-13','23:00','03:30'),{error:len});
  // 23:30 PST to 03:00 PDT is 2.5 h (07:30 to 10:00 UTC); a fixed 24 h step would read 3.5 h.
  assert.deepEqual(night.windowFromForm('2027-03-13','23:30','03:00'),{window:[Date.UTC(2027,2,14,7,30)/1000,Date.UTC(2027,2,14,10,0)/1000]});
  // 2027-11-06 23:00 PDT is 11-07 06:00 UTC; 11-07 03:00 PST is 11:00 UTC: 5 h.
  assert.deepEqual(night.windowFromForm('2027-11-06','23:00','03:00'),{error:len});
  // 23:30 PDT to 02:30 PST is 4 h (06:30 to 10:30 UTC); a fixed 24 h step would read 3 h.
  assert.deepEqual(night.windowFromForm('2027-11-06','23:30','02:30'),{error:len});
  assert.deepEqual(night.windowFromForm('2027-11-06','23:30','00:30'),{window:[Date.UTC(2027,10,7,6,30)/1000,Date.UTC(2027,10,7,7,30)/1000]});
  assert.equal(night.nextDate('2027-12-31'),'2028-01-01');assert.equal(night.nextDate('2028-02-28'),'2028-02-29');
});

test('restored choices: an unknown statistic or an invalid window gives the default; an expired window is recognised by its server text',()=>{
  assert.deepEqual(night.restoreNight({night:true,estimator:'median',window:W}),{night:true,estimator:'median',window:W});
  assert.deepEqual(night.restoreNight({night:true,estimator:'clipped',window:[W[0],W[0]+600]}),{night:true,estimator:'mean',window:null});
  assert.deepEqual(night.restoreNight({night:'yes',window:'auto'}),{night:false,estimator:'mean',window:null});
  assert.deepEqual(night.restoreNight(undefined),night.NIGHT_DEFAULTS);
  assert.equal(night.expiredWindow('Night template unavailable: the requested window starts before the oldest retained data (Dec 1 01:10 PT)'),true);
  assert.equal(night.expiredWindow('Night template unavailable: antenna layout changed after the template night, set a window after the change'),false);
  assert.equal(night.expiredWindow(''),false);assert.equal(night.expiredWindow(undefined),false);
});

test('operator line: packet inputs absent from the whole window are named, their baselines blank',()=>{
  assert.equal(night.nightLine(template({unrecorded:[40]})),'Night mean subtracted: Dec 7 04:03 to 06:03 PT (12:03 to 14:03 UTC), 52 integrations (42 needed), '
    +'Sun below about -10 deg, Cyg A below horizon, Cas A 6 to 10 deg; packet input 40 not recorded in the window, baselines blank');
  assert.match(night.nightLine(template({unrecorded:[40,41]})),/; packet inputs 40, 41 not recorded in the window, baselines blank$/);
  assert.ok(!night.nightLine(template({unrecorded:[]})).includes('not recorded'));
});

// A table of 2 parts for `inputs`, its strip URLs as the server writes them.
function table(inputs,windowText,estimator='mean'){
  const n=windowText?`&night=${windowText}&night_estimator=${estimator}`:'';
  const chunks=[0,1].map(k=>({first:k,count:1,v:`v${k}${n?'n':''}`,source:`s${k}`,
    url:`/api/science/array/strip?bucket=${k}&t0=${k}&t1=${k}&resolution=full&inputs=${inputs.join(',')}&mode=cross&reference_input=8&reference=raw&fmin=390.625&fmax=484.375${n}&v=v${k}${n?'n':''}&format=2`}));
  return {version:2,format:2,id:'T'+inputs.join('.')+n,inputs,pairs:inputs.map(a=>[a,8]),mode:'cross',times:[0,1],first:0,end:1,chunks,freq_mhz:[400],palettes:{}};
}
const held=(url,targets)=>({url,v:'',source:'s'+new URLSearchParams(url.split('?')[1]).get('bucket'),encoding:'amp',code:'log16',times:[Number(new URLSearchParams(url.split('?')[1]).get('t0'))],
  targets,pairs:targets.length,channels:1,count:1,cells:targets.length,finite:new Uint16Array(targets.length),bytes:8});

test('reuse: plain, mean and median strips never stand in for each other, even with equal sources; subtracted ones of other antenna sets do',()=>{
  const w='1796476980.0,1796484180.0';
  const plain=table([2,8,9]),mean=table([2,8,9],w),median=table([2,8,9],w,'median'),meanGroup=table([9],w);
  for(const [have,want] of [[mean,plain],[plain,mean],[mean,median],[median,mean]]){
    const cache=new lib.StripCache(1e9);
    have.chunks.forEach(c=>cache.put(`${c.url}&encoding=amp`,held(`${c.url}&encoding=amp`,have.inputs),new Set()));
    const {missing}=lib.coverage(want,'amp',want.inputs,cache);
    assert.deepEqual(missing,[[2,8,9],[2,8,9]],'nothing reused across the option or the statistic');
    assert.notEqual(lib.positionKey(`${have.chunks[0].url}&encoding=amp`),lib.positionKey(`${want.chunks[0].url}&encoding=amp`));
  }
  // A subtracted group strip serves the subtracted full table of the same statistic for its antenna.
  const cache=new lib.StripCache(1e9);
  meanGroup.chunks.forEach(c=>cache.put(`${c.url}&encoding=amp`,held(`${c.url}&encoding=amp`,[9]),new Set()));
  const {sources,missing}=lib.coverage(mean,'amp',[2,8,9],cache);
  assert.deepEqual(missing,[[2,8],[2,8]]);
  assert.ok(sources.get(9).every(Boolean));
});

const recordView=(extra={})=>({mode:'cross',reference:'raw',referenceInput:8,hours:'24',band:[390.625,484.375],quantity:'amp',powerScale:'db',inputs:[2,8,9],...extra});
const data={mode:'cross',reference:'raw',reference_input:8,t1:1000,inputs:[{packet_idx:2},{packet_idx:8},{packet_idx:9}]};

test('early download: a subtracted variant only for a view recorded with it, with its statistic, every table naming the whole view; never a set window',()=>{
  const plainId=hooks.targetOf(page(),[2,8,9]).identity,subId=hooks.targetOf(page({night:true}),[2,8,9]).identity;
  const plain=hooks.recordedViews({identity:plainId,first:null,at:1,view:recordView()},data);
  assert.equal(plain.length,1);assert.equal(plain[0].table,baseUrl([2,8,9]));
  const sub=hooks.recordedViews({identity:subId,first:[8],at:1,view:recordView({night:true,nightEstimator:'mean'})},data);
  const q='&night=auto&night_estimator=mean&night_inputs=2%2C8%2C9';
  assert.deepEqual(sub.map(v=>v.table),[baseUrl([8])+q,baseUrl([2,9])+q]);
  assert.equal(sub[0].target.identity,hooks.targetOf(page({night:true}),[8]).identity);
  const medianId=hooks.targetOf(page({night:true,nightEstimator:'median'}),[2,8,9]).identity;
  const median=hooks.recordedViews({identity:medianId,first:null,at:1,view:recordView({night:true,nightEstimator:'median'})},data);
  assert.deepEqual(median.map(v=>v.table),[baseUrl([2,8,9])+'&night=auto&night_estimator=median&night_inputs=2%2C8%2C9']);
  // A set window can leave retention (404) while its record lives: never asked for early.
  const setId=hooks.targetOf(page({night:true,nightEstimator:'median',nightWindow:W}),[2,8,9]).identity;
  assert.deepEqual(hooks.recordedViews({identity:setId,first:null,at:1,view:recordView({night:true,nightEstimator:'median',nightWindow:W})},data),[]);
  // A record whose fields do not give its identity is not followed.
  assert.deepEqual(hooks.recordedViews({identity:plainId,first:null,at:1,view:recordView({night:true,nightEstimator:'mean'})},data),[]);
  assert.deepEqual(hooks.recordedViews({identity:subId,first:null,at:1,view:recordView()},data),[]);
  assert.deepEqual(hooks.recordedViews({identity:subId,first:null,at:1,view:recordView({night:true,nightEstimator:'median'})},data),[]);
});

test('family records keep the statistic and window, accept records without the option, and drop malformed ones',()=>{
  const m=new Map(),s={getItem:k=>m.has(k)?m.get(k):null,setItem:(k,v)=>{m.set(k,v);}};
  const f=new StripFamilies({storage:()=>s,key:'k',limit:8,now:()=>5});
  f.put('a',null,recordView({night:true,nightEstimator:'median',nightWindow:W}));f.put('b',null,recordView());
  assert.deepEqual([f.get('a',1e9).view.night,f.get('a',1e9).view.nightEstimator,f.get('a',1e9).view.nightWindow],[true,'median',W]);
  assert.equal(f.get('b',1e9).view.night,undefined);
  const bad=[{night:'yes',nightEstimator:'mean'},{night:true},{night:true,nightEstimator:'clipped'},{night:true,nightEstimator:'mean',nightWindow:[W[1],W[0]]},
    {nightEstimator:'mean'},{night:true,nightEstimator:'mean',nightWindow:[W[0],W[0]+600]},{night:true,nightEstimator:'mean',nightWindow:[W[0],W[0]+4*3600]},
    {night:true,nightEstimator:'mean',nightWindow:[W[0],'x']}];
  m.set('k',JSON.stringify([...bad.map((b,i)=>({identity:`x${i}`,first:null,at:1,view:recordView(b)})),{identity:'d',first:null,at:2,view:recordView()},
    {identity:'e',first:null,at:3,view:recordView({night:true,nightEstimator:'mean'})}]));
  assert.deepEqual(new StripFamilies({storage:()=>s,key:'k',limit:8,now:()=>5}).recent(1e9,8).map(r=>r.identity).sort(),['d','e']);
});

test('a source reference names itself in table URLs and identities, with or without the night template',()=>{
  const cyg=extra=>page({data:{mode:'cross',reference:'cyg-a',reference_input:8,t1:1000},...extra});
  const url=hooks.manifestUrl(cyg(),[2,8,9]);
  assert.equal(url,baseUrl([2,8,9]).replace('reference=raw','reference=cyg-a'));
  assert.equal(hooks.manifestUrl(cyg({night:true,nightEstimator:'median'}),[2,8,9]),url+'&night=auto&night_estimator=median&night_inputs=2%2C8%2C9');
  const ids=['raw','sun','cyg-a','cas-a'].map(r=>hooks.targetOf(page({data:{mode:'cross',reference:r,reference_input:8,t1:1000}}),[2,8,9]).identity);
  assert.equal(new Set(ids).size,4);
  assert.equal(ids[0],baseIdentity([2,8,9]));
});

test('a night template refusal (404 from the server) is kept until another URL or view, or Refresh; the expired one still falls back',async()=>{
  const {PlaybackRequestError}=await import(tsModule(new URL('../src/lib/playbackBuffer.ts',import.meta.url)));
  // The server's texts and statuses (tests/test_night_mean.py: every night table refusal is a 404).
  const expired=new PlaybackRequestError(`${night.UNAVAILABLE}: ${night.EXPIRED} (Dec 1 09:00 PT)`,404);
  const short=new PlaybackRequestError(`${night.UNAVAILABLE}: no night window in the retained data holds 80% of its integrations for these antennas`,404);
  const empty=new PlaybackRequestError('No saved integrations in this window',404);
  const refused=new PlaybackRequestError('Delay model unavailable: antenna layout changed after the fit window',422);
  assert.deepEqual([expired,short,empty,refused,new PlaybackRequestError('down',0)].map(hooks.tableRefused),[true,true,false,true,false]);
  let now=0;const reads=[];const errors={e:expired,s:short,n:empty};
  const tables=new lib.StripTables(url=>{reads.push(url);return Promise.reject(errors[url]);},()=>{},
    {limit:8,errorMs:30_000,now:()=>now,schedule:()=>{},kept:hooks.tableRefused});
  for(const u of ['e','s','n'])tables.want(u);
  await new Promise(r=>setTimeout(r,0));
  now=60_000;
  assert.equal(tables.error('e'),expired);assert.equal(tables.error('s'),short);assert.equal(tables.error('n'),undefined,'other 404s expire');
  for(const u of ['e','s','n'])tables.want(u);
  await new Promise(r=>setTimeout(r,0));
  assert.deepEqual(reads,['e','s','n','n'],'kept refusals are not asked again');
  assert.equal(night.expiredWindow(tables.error('e')?.message),true,'the page still sees the expired text and falls back to Auto');
  tables.clearErrors(true);assert.equal(tables.error('s'),short,'tab shown or online: kept');
  tables.forgetKept();assert.equal(tables.error('s'),undefined,'another view asks once more');
});
