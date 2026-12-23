import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const delay=await import(tsModule(new URL('../src/components/vis/delayModel.ts',import.meta.url)));
const titles=await import(tsModule(new URL('../src/components/vis/processingTitles.ts',import.meta.url)));
const selection=await import(tsModule(new URL('../src/components/vis/visSelection.ts',import.meta.url)));
const lib=await import(tsModule(new URL('../src/lib/visibilityStrips.ts',import.meta.url)));
const {StripFamilies}=await import(tsModule(new URL('../src/lib/stripFamilies.ts',import.meta.url)));
const hooks=await import(tsModule(new URL('../src/components/vis/useStripWaterfalls.ts',import.meta.url)));

const page=(extra={})=>({data:{mode:'cross',reference:'sun',reference_input:8,t1:1000},quantity:'phase',view:'dynamic',powerScale:'db',hours:'24',
  band:[390.625,484.375],...extra});
const baseUrl=(inputs,mode='cross')=>'/api/science/array/strips?'+new URLSearchParams({inputs:inputs.join(','),mode,reference_input:'8',reference:'sun',
  hours:'24',end:'1000',fmin:'390.625',fmax:'484.375'});
// 2026-12-07 11:14 to 12:14 PST is 19:14 to 20:14 UTC.
const T=Date.UTC(2026,11,7,19,44)/1000;
const fit=(extra={})=>({model:'linear',source:'sun',transit:T,start:T-1800,end:T+1800,minutes:60,integrations:26,minimum:21,
  sun_elevation_deg:[29.4,30.2],unrecorded:[],...extra});

test('control: Off by default, remembered per tab, disabled with a reason while the fringe-stop source is Off',()=>{
  assert.equal(selection.VIS_DEFAULTS.delayModel,'off');
  assert.equal(selection.visStateKey('delayModel'),'vis.delayModel');
  assert.deepEqual(delay.DELAY_CHOICES,[['off','Off'],['linear','Linear'],['phasor','Per-channel phasor']]);
  assert.equal(delay.delayBlocked('cross','dynamic',true,'raw'),'Choose a fringe-stop source first');
  assert.equal(delay.delayBlocked('cross','dynamic',true,'cyg-a'),'');
  assert.equal(delay.delayBlocked('cross','matrix',false,'sun'),'');
  assert.match(delay.delayBlocked('cross','spectrum',true,'sun'),/Dynamic spectrum and All pairs only/);
  assert.match(delay.delayBlocked('auto','dynamic',true,'sun'),/Cross-correlations only/);
  assert.match(delay.delayBlocked('cross','dynamic',false,'sun'),/strip waterfalls/);
  assert.equal(delay.delayOf('linear','cross','dynamic',true,'sun','phase'),'linear');
  assert.equal(delay.delayOf('phasor','cross','matrix',true,'cas-a','real'),'phasor');
  assert.equal(delay.delayOf('linear','cross','dynamic',true,'raw','phase'),undefined,'a remembered choice does nothing without a source');
  assert.equal(delay.delayOf('linear','cross','dynamic',true,'sun','amp'),undefined,'|V| reuses the strips without it');
  assert.equal(delay.delayOf('off','cross','dynamic',true,'sun','phase'),undefined);
  assert.equal(delay.delayOf('flatten','cross','dynamic',true,'sun','phase'),undefined,'an unknown stored value is Off');
  assert.equal(delay.delayChosen('linear','cross','dynamic',true,'sun'),true);
  assert.equal(delay.delayChosen('linear','cross','dynamic',true,'raw'),false);
});

test('titles and colour bars name the model after the source; without it they read as before',()=>{
  const linear={reference:'sun',night:false,delay:'linear'},phasor={reference:'cas-a',night:false,delay:'phasor'};
  assert.equal(titles.processingText(linear),'Sun fringe-stopped · linear delay model subtracted');
  assert.equal(titles.processingText(phasor),'Cas A fringe-stopped · per-channel phasor subtracted');
  assert.equal(titles.processingText({reference:'sun',night:true,estimator:'median',delay:'linear'}),
    'Night median subtracted · Sun fringe-stopped · linear delay model subtracted');
  assert.equal(titles.crossLabel('Phase','phase',phasor),'Phase · Cas A fringe-stopped · per-channel phasor subtracted');
  assert.equal(titles.crossAxisLabel('Phase (rad)','phase',linear),'Phase (rad) · Sun fringe-stopped · linear delay model subtracted');
  assert.equal(titles.resultsHeading({view:'matrix',mode:'cross',station:'',label:'',q:'phase',p:linear,dates:''}).subject,
    'All baselines · Sun fringe-stopped · linear delay model subtracted');
  // Off: no key, the titles of before.
  assert.deepEqual(titles.processingOf('sun',false),{reference:'sun',night:false,estimator:undefined});
  assert.deepEqual(titles.processingOf('sun',false,undefined,'phasor'),{reference:'sun',night:false,estimator:undefined,delay:'phasor'});
  assert.equal(titles.processingText(titles.processingOf('sun',false)),'Sun fringe-stopped');
  assert.equal(titles.processingText(titles.processingOf('raw',false)),'Raw');
  assert.equal(titles.crossAxisLabel('Phase (rad)','phase',titles.processingOf('raw',false)),undefined);
  assert.deepEqual(titles.cellProcessing(linear,true),{reference:'sun',night:false},'diagonal autos: unchanged');
  assert.deepEqual(titles.drawnProcessing({data:{reference:'sun'},delayModel:'linear'}),{reference:'sun',night:false,estimator:undefined,delay:'linear'});
  for(const text of [titles.processingText(linear),titles.processingText(phasor),delay.delayLine(fit()),delay.DELAY_AMP_LINE,delay.delayNote('linear')])
    assert.ok(!/flatten/i.test(text)&&!text.includes('\u2014'),text);
});

test('operator line: window in PT and UTC around the transit, integrations, Sun elevation; daytime Cyg A or Cas A says so',()=>{
  assert.equal(delay.delayLine(fit()),'Delay model subtracted: linear fit over Dec 7 11:14 to 12:14 PT (19:14 to 20:14 UTC) around Sun transit, '
    +'26 integrations, Sun elevation 29.4 to 30.2 deg. |V| is unaffected.');
  assert.equal(delay.delayLine(fit({model:'phasor',source:'cas-a',sun_elevation_deg:[-40.2,-31]})),
    'Delay model subtracted: per-channel phasor fit over Dec 7 11:14 to 12:14 PT (19:14 to 20:14 UTC) around Cas A transit, '
    +'26 integrations, Sun elevation -40.2 to -31.0 deg. |V| is unaffected.');
  assert.match(delay.delayLine(fit({source:'cyg-a',sun_elevation_deg:[10,20]})),/daytime Cyg A transit, the Sun dominates this fit/);
  assert.match(delay.delayLine(fit({unrecorded:[40]})),/packet input 40 not recorded in the window, baselines blank/);
  assert.equal(delay.sameDelay(fit(),fit()),true);
  assert.equal(delay.sameDelay(fit(),fit({model:'phasor'})),false);
  assert.equal(delay.sameDelay(fit(),fit({start:T})),false);
});

test('request keys: the model is in the table URL, the identity and every strip position key; off and autos as before',()=>{
  assert.equal(hooks.manifestUrl(page(),[2,8,9]),baseUrl([2,8,9]));
  assert.equal(hooks.manifestUrl(page({delayModel:'linear'}),[2,8,9]),baseUrl([2,8,9])+'&delay_model=linear&delay_inputs=2%2C8%2C9');
  assert.equal(hooks.manifestUrl(page({delayModel:'phasor',night:true}),[9],undefined,[2,8,9]),
    baseUrl([9])+'&night=auto&night_estimator=mean&night_inputs=2%2C8%2C9&delay_model=phasor&delay_inputs=2%2C8%2C9');
  assert.equal(hooks.manifestUrl(page({delayModel:'linear'}),[9],undefined,[9,2]),baseUrl([9])+'&delay_model=linear&delay_inputs=2%2C8%2C9',
    'every group names all of the view and the reference');
  assert.deepEqual(delay.delayQuery('linear'),{delay_model:'linear'});
  assert.deepEqual(delay.delayQuery('phasor',[9,2,9]),{delay_model:'phasor',delay_inputs:'2,9'});
  assert.equal(hooks.manifestUrl(page({delayModel:'linear'}),[2,8,9],'auto'),baseUrl([2,8,9],'auto'),'the other-mode prefetch never asks for it');
  const ids=[page(),page({delayModel:'linear'}),page({delayModel:'phasor'})].map(c=>hooks.targetOf(c,[2,8,9]).identity);
  assert.equal(new Set(ids).size,3);
  assert.equal(ids[0],JSON.stringify(['cross','sun',8,'24',[390.625,484.375],'phase','phase',[2,8,9]]));
  const chunk='/api/science/array/strip?bucket=1&t0=1&t1=2&resolution=full&inputs=2,8&mode=cross&reference_input=8&reference=sun&fmin=390.625&fmax=484.375';
  const w='&delay_window=1790001700.0,1790005300.0&delay_digest=0123456789abcdef01234567';
  const keys=[`${chunk}&v=a&format=2`,`${chunk}&delay_model=linear${w}&v=b&format=2`,`${chunk}&delay_model=phasor${w}&v=c&format=2`,
    `${chunk}&delay_model=linear${w.replace('0123','9999')}&v=d&format=2`].map(u=>lib.positionKey(`${u}&encoding=phase`));
  assert.equal(new Set(keys).size,4,'model, window and window shards each separate positions');
  assert.equal(lib.positionKey(`${chunk}&delay_model=linear${w}&v=b&format=2&encoding=phase`),
    lib.positionKey(`${chunk.replace('inputs=2,8','inputs=9')}&delay_model=linear${w}&v=z&format=2&encoding=phase`),'antenna sets share a position');
});

test('family records and the early download: a delay model variant only for a view recorded with it',()=>{
  const families=new StripFamilies({storage:()=>null,key:'k',limit:8});
  const view=(extra={})=>({mode:'cross',reference:'sun',referenceInput:8,hours:'24',band:[390.625,484.375],quantity:'phase',powerScale:'db',inputs:[2,8,9],...extra});
  families.put('a',null,view({delayModel:'phasor'}));
  assert.equal(families.get('a',1e9).view.delayModel,'phasor');
  const stored={getItem:()=>JSON.stringify([{identity:'x',first:null,at:1,view:view({delayModel:'flat'})},{identity:'y',first:null,at:1,view:view()}]),setItem:()=>{}};
  const read=new StripFamilies({storage:()=>stored,key:'k',limit:8,now:()=>2});
  assert.deepEqual(read.recent(1e9,8).map(r=>r.identity),['y'],'an unknown model is not followed');
  const data={mode:'cross',reference:'sun',reference_input:8,t1:1000,inputs:[{packet_idx:2},{packet_idx:8},{packet_idx:9}]};
  const plainId=hooks.targetOf(page(),[2,8,9]).identity,linearId=hooks.targetOf(page({delayModel:'linear'}),[2,8,9]).identity;
  assert.deepEqual(hooks.recordedViews({identity:plainId,first:null,at:1,view:view()},data).map(v=>v.table),[baseUrl([2,8,9])]);
  assert.deepEqual(hooks.recordedViews({identity:linearId,first:[8],at:1,view:view({delayModel:'linear'})},data).map(v=>v.table),
    [baseUrl([8])+'&delay_model=linear&delay_inputs=2%2C8%2C9',baseUrl([2,9])+'&delay_model=linear&delay_inputs=2%2C8%2C9']);
  assert.deepEqual(hooks.recordedViews({identity:plainId,first:null,at:1,view:view({delayModel:'linear'})},data),[],'fields must give the identity');
});

const row=(pair,extra={})=>({pair,channels:2560,missing:false,delay_ns:4.21,r_squared:.93,peak_to_secondary_ratio:3.2,low_quality:false,at_edge:false,...extra});
test('baseline fits: a mark on doubtful panels, delay and r² on hover, counts in the operator line',()=>{
  const rows=[row([2,8]),row([8,9],{delay_ns:-12.5,r_squared:.41,peak_to_secondary_ratio:1.4,low_quality:true}),
    row([2,9],{delay_ns:-996.5,r_squared:.2,low_quality:true,at_edge:true}),row([9,40],{channels:0,missing:true,delay_ns:null,r_squared:null,low_quality:null,at_edge:null})];
  const d=fit({baselines:rows,search_ns:1000,excluded_mhz:[420,430]});
  assert.equal(delay.baselineOf(d,8,2),rows[0],'either order');assert.equal(delay.baselineOf(d,8,8),undefined,'autos have none');
  assert.deepEqual([[2,8],[9,8],[2,9],[40,9]].map(([a,b])=>delay.baselineFlag(delay.baselineOf(d,a,b))),
    ['','delay fit low quality','delay at search limit','no delay fit']);
  assert.equal(delay.baselineNote(delay.baselineOf(d,2,8)),'Delay fit 4.2 ns, r² 0.93');
  assert.equal(delay.baselineNote(delay.baselineOf(d,9,8)),'Delay fit -12.5 ns, r² 0.41 · delay fit low quality');
  assert.equal(delay.baselineNote(delay.baselineOf(d,40,9)),'No delay fit: too few usable samples in the fit window');
  assert.equal(delay.pairNote(d,2,8),'Delay fit 4.2 ns, r² 0.93','V(2, 8): the stored pair');
  assert.equal(delay.pairNote(d,8,2),'Delay fit -4.2 ns, r² 0.93','V(8, 2): its conjugate, the delay changes sign');
  assert.equal(delay.pairNote(d,8,8),'');
  assert.equal(delay.baselineNote(row([2,8],{delay_ns:undefined,r_squared:undefined})),'','phasor rows carry no delay');
  assert.equal(delay.delayLine(d),'Delay model subtracted: linear fit over Dec 7 11:14 to 12:14 PT (19:14 to 20:14 UTC) around Sun transit, '
    +'26 integrations, Sun elevation 29.4 to 30.2 deg, 420 to 430 MHz left out of the fit; 2 of 4 baselines: low-quality fit; '
    +'1 of 4 baselines: delay at the ±1000 ns search limit; 1 of 4 baselines: no fit, blank. |V| is unaffected.');
  assert.equal(delay.delayLine(fit({baselines:[row([2,8])],excluded_mhz:[420,430]})),'Delay model subtracted: linear fit over Dec 7 11:14 to 12:14 PT '
    +'(19:14 to 20:14 UTC) around Sun transit, 26 integrations, Sun elevation 29.4 to 30.2 deg, 420 to 430 MHz left out of the fit. |V| is unaffected.');
  assert.ok(!delay.delayLine(d).includes('\u2014'));
  // Columns or batches: one window, their baselines together.
  const merged=delay.mergedFit([fit({baselines:[rows[1]]}),null,fit({baselines:[rows[0],rows[1]]})]);
  assert.deepEqual(merged.baselines.map(b=>b.pair),[[2,8],[8,9]]);assert.equal(merged.start,T-1800);
  assert.equal(delay.mergedFit([null,undefined]),null);
});

test('reference auto footer: what it does not have',()=>{
  assert.equal(titles.referenceAutoFooter({reference:'sun',night:false}),'Reference auto');
  assert.equal(titles.referenceAutoFooter({reference:'sun',night:true}),'Reference auto · not subtracted');
  assert.equal(titles.referenceAutoFooter({reference:'sun',night:false,delay:'linear'}),'Reference auto · no delay model');
  assert.equal(titles.referenceAutoFooter({reference:'sun',night:true,delay:'phasor'}),'Reference auto · not subtracted, no delay model');
});

test('the drawn fit reported to the page changes with the antenna set, not only with the window',()=>{
  const of=(pairs,unrecorded=[])=>fit({baselines:pairs.map(p=>row(p)),unrecorded});
  const key=delay.delayReportKey;
  assert.equal(key(null),'');
  assert.equal(key(of([[2,8],[8,9]])),key(of([[2,8],[8,9]])));
  assert.notEqual(key(of([[2,8],[8,9]])),key(of([[2,8],[8,18]])),'one antenna swapped for another: same count, other pairs');
  assert.notEqual(key(of([[2,8]])),key(of([[2,8]],[40])),'unrecorded inputs');
  assert.notEqual(key(of([[2,8]])),key(fit({baselines:[row([2,8])],start:T})),'another window');
});
