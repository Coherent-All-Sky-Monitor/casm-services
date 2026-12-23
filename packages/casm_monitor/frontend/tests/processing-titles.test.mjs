import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const t=await import(tsModule(new URL('../src/components/vis/processingTitles.ts',import.meta.url)));

const raw={reference:'raw'},sun={reference:'sun'};
const nightOf=(reference,estimator)=>({reference,night:true,estimator});
const dates='Dec 6 11:00–Dec 7 11:00 OVRO local';

test('without processing the titles read as before the night template',()=>{
  // The base page: `${reference==='raw'?'Raw':'Sun fringe-stopped'} · dates`; the options summary names its contents, then the processing.
  assert.deepEqual(t.resultsHeading({view:'dynamic',mode:'cross',station:'N21E1',label:'|V|',q:'amp',p:raw,dates}),
    {subject:'Baselines to N21E1',label:'|V|',detail:`Raw · ${dates}`});
  assert.deepEqual(t.resultsHeading({view:'spectrum',mode:'auto',station:'N21E1',label:'Power',q:'amp',p:raw,dates}),
    {subject:'Autocorrelations',label:'Power',detail:`Raw · ${dates}`});
  assert.deepEqual(t.resultsHeading({view:'matrix',mode:'cross',station:'N21E1',label:'|V|',q:'amp',p:raw,dates}),{subject:'All baselines',label:'',detail:''});
  assert.equal(t.crossLabel('|V|','amp',raw),'|V|');
  assert.equal(t.crossAxisLabel('|V| (counts)','amp',raw),undefined,'the plot keeps its own colour-bar label');
  assert.equal(t.optionsSummary('24',raw),'Time & scales · 24 h · Raw');
  assert.equal(t.processingText(raw),'Raw');
  assert.equal(t.zoomTitle('N21E1','|V|','dynamic'),'N21E1 · |V| dynamic spectrum');
  assert.equal(t.zoomTitle('N21E1','Phase','spectrum'),'N21E1 · Phase spectrum');
  assert.equal(t.processed(raw),false);
});

test('Sun fringe-stopped: every title names it',()=>{
  assert.equal(t.processingText(sun),'Sun fringe-stopped');
  assert.deepEqual(t.resultsHeading({view:'dynamic',mode:'cross',station:'N21E1',label:'|V|',q:'amp',p:sun,dates}),
    {subject:'Baselines to N21E1',label:'|V|',detail:`Sun fringe-stopped · ${dates}`});
  assert.deepEqual(t.resultsHeading({view:'matrix',mode:'cross',station:'N21E1',label:'|V|',q:'amp',p:sun,dates}),
    {subject:'All baselines · Sun fringe-stopped',label:'',detail:''});
  assert.equal(t.crossLabel('Phase','phase',sun),'Phase · Sun fringe-stopped');
  assert.equal(t.crossAxisLabel('Phase (rad)','phase',sun),'Phase (rad) · Sun fringe-stopped');
  assert.equal(t.optionsSummary('6',sun),'Time & scales · 6 h · Sun fringe-stopped');
  assert.equal(t.zoomTitle('N21E1 × N22E1',t.crossLabel('Real','real',sun),'dynamic'),'N21E1 × N22E1 · Real · Sun fringe-stopped dynamic spectrum');
});

test('night template, each statistic with and without the Sun: every title names both',()=>{
  const cases=[
    [nightOf('raw','mean'),'Night mean subtracted · Raw','|V - night mean|','|V - night mean| (counts)'],
    [nightOf('raw','median'),'Night median subtracted · Raw','|V - night median|','|V - night median| (counts)'],
    [nightOf('sun','mean'),'Night mean subtracted · Sun fringe-stopped','|V - night mean| · Sun fringe-stopped','|V - night mean| (counts) · Sun fringe-stopped'],
    [nightOf('sun','median'),'Night median subtracted · Sun fringe-stopped','|V - night median| · Sun fringe-stopped','|V - night median| (counts) · Sun fringe-stopped'],
  ];
  for(const [p,text,label,axis] of cases){
    assert.equal(t.processingText(p),text);
    assert.equal(t.processed(p),true);
    assert.equal(t.crossLabel('|V|','amp',p),label);
    assert.equal(t.crossAxisLabel('|V| (counts)','amp',p),axis);
    assert.equal(t.optionsSummary('24',p),`Time & scales · 24 h · ${text}`);
    const h=t.resultsHeading({view:'dynamic',mode:'cross',station:'N21E1',label:'|V|',q:'amp',p,dates});
    assert.deepEqual(h,{subject:'Baselines to N21E1',label:`|V - night ${p.estimator}|`,detail:`${text} · ${dates}`});
    assert.deepEqual(t.resultsHeading({view:'matrix',mode:'cross',station:'N21E1',label:'|V|',q:'amp',p,dates}),{subject:`All baselines · ${text}`,label:'',detail:''});
    assert.equal(t.zoomTitle('N21E1',label,'dynamic'),`N21E1 · ${label} dynamic spectrum`);
  }
  assert.equal(t.crossLabel('Phase','phase',nightOf('sun','median')),'Phase(V - night median) · Sun fringe-stopped');
  assert.equal(t.crossAxisLabel('Imag (counts)','imag',nightOf('raw','mean')),'Imag(V - night mean) (counts)');
  assert.equal(t.processingText({reference:'raw',night:true}),'Night mean subtracted · Raw','the statistic defaults to mean');
  // The reference autocorrelation of a cross view keeps its plain label, saying so once subtraction is on.
  assert.equal(t.referenceAutoLabel('|V|',raw),'|V|');
  assert.equal(t.referenceAutoLabel('|V|',sun),'|V|');
  assert.equal(t.zoomTitle('N21E1',t.referenceAutoLabel('|V|',nightOf('sun','mean')),'dynamic'),'N21E1 · |V| · reference auto, not subtracted dynamic spectrum');
  // Autocorrelations are never subtracted: their heading names the reference only.
  assert.deepEqual(t.resultsHeading({view:'dynamic',mode:'auto',station:'N21E1',label:'Power',q:'amp',p:nightOf('sun','mean'),dates}),
    {subject:'Autocorrelations',label:'Power',detail:`Sun fringe-stopped · ${dates}`});
});

test('Cyg A and Cas A fringe-stopped: labels from the source table, titles and the elevation line',()=>{
  assert.deepEqual(t.REFERENCE_LABELS,{raw:'Raw',sun:'Sun fringe-stopped','cyg-a':'Cyg A fringe-stopped','cas-a':'Cas A fringe-stopped'});
  assert.deepEqual([...t.FRINGE_SOURCES],['sun','cyg-a','cas-a']);
  const cyg={reference:'cyg-a'},cas=nightOf('cas-a','median');
  assert.equal(t.processingText(cyg),'Cyg A fringe-stopped');
  assert.equal(t.processingText(cas),'Night median subtracted · Cas A fringe-stopped');
  assert.equal(t.crossLabel('|V|','amp',cyg),'|V| · Cyg A fringe-stopped');
  assert.equal(t.crossAxisLabel('Phase (rad)','phase',cas),'Phase(V - night median) (rad) · Cas A fringe-stopped');
  assert.deepEqual(t.resultsHeading({view:'dynamic',mode:'cross',station:'N21E1',label:'|V|',q:'amp',p:cas,dates}),
    {subject:'Baselines to N21E1',label:'|V - night median|',detail:`Night median subtracted · Cas A fringe-stopped · ${dates}`});
  assert.deepEqual(t.resultsHeading({view:'matrix',mode:'cross',station:'N21E1',label:'|V|',q:'amp',p:cyg,dates}),
    {subject:'All baselines · Cyg A fringe-stopped',label:'',detail:''});
  assert.equal(t.optionsSummary('24',cyg),'Time & scales · 24 h · Cyg A fringe-stopped');
  assert.equal(t.referenceAutoLabel('|V|',cyg),'|V|');
  // 2026-12-07 03:10 to 11:20 UTC is Dec 6 19:10 to Dec 7 03:20 PST.
  const below=[[Date.UTC(2026,11,7,3,10)/1000,Date.UTC(2026,11,7,11,20)/1000]];
  assert.equal(t.altitudeLine({source:'cyg-a',min_deg:-12.4,max_deg:71.2,below},'America/Los_Angeles'),
    'Cyg A elevation over the window: -12 to 71 deg; below the horizon Dec 6 19:10 to Dec 7 03:20 OVRO local');
  assert.equal(t.altitudeLine({source:'cyg-a',min_deg:-12.4,max_deg:71.2,below},'UTC'),
    'Cyg A elevation over the window: -12 to 71 deg; below the horizon Dec 7 03:10 to Dec 7 11:20 UTC');
  assert.equal(t.altitudeLine({source:'cas-a',min_deg:6.2,max_deg:68.4,below:[]},'UTC'),'Cas A elevation over the window: 6 to 68 deg; above the horizon throughout');
  assert.equal(t.altitudeLine({source:'cyg-a',min_deg:-40,max_deg:-2,below:[[0,1]]},'UTC'),'Cyg A elevation over the window: -40 to -2 deg; below the horizon throughout');
});

test('All pairs: the titles name the drawn matrix, which a statistic switch holds until the new one is final',()=>{
  const asked=nightOf('raw','median'),drawn=nightOf('raw','mean');
  assert.deepEqual(t.titleProcessing('matrix',asked,drawn),drawn);
  assert.deepEqual(t.titleProcessing('matrix',asked,null),asked,'nothing drawn yet: the page choice');
  assert.deepEqual(t.titleProcessing('dynamic',asked,drawn),asked,'other views name their own drawn view');
  assert.equal(t.resultsHeading({view:'matrix',mode:'cross',station:'',label:'',q:'amp',p:t.titleProcessing('matrix',asked,drawn),dates}).subject,
    'All baselines · Night mean subtracted · Raw');
  assert.deepEqual(t.processingOf('sun',true),{reference:'sun',night:true,estimator:'mean'});
  assert.deepEqual(t.processingOf('sun',false,'median'),{reference:'sun',night:false,estimator:undefined});
  assert.deepEqual(t.drawnProcessing({data:{reference:'cyg-a'},night:true,nightEstimator:'median'}),nightOf('cyg-a','median'));
  assert.deepEqual(t.drawnProcessing({data:{reference:'raw'}}),{reference:'raw',night:false,estimator:undefined});
  // A clicked cell: the zoom title follows the pixels; the diagonal autos are never subtracted.
  assert.deepEqual(t.cellProcessing(drawn,false),drawn);
  assert.deepEqual(t.cellProcessing(nightOf('sun','median'),true),{reference:'sun',night:false});
  assert.equal(t.zoomTitle('N21E1 × N22E1',t.crossLabel('|V|','amp',t.cellProcessing(drawn,false)),'dynamic'),'N21E1 × N22E1 · |V - night mean| dynamic spectrum');
});

test('Plot notes name the statistic and the selected fringe-stop source',()=>{
  assert.match(t.nightNote(nightOf('raw','mean')),/^Night template: per channel, the stored cross pair's complex mean over the window named above, subtracted in complex before display conjugation; amplitude/);
  assert.match(t.nightNote(nightOf('sun','median')),/median of the real and imaginary parts .* before display conjugation and Sun fringe-stopping; /);
  assert.match(t.nightNote(nightOf('cyg-a','mean')),/before display conjugation and Cyg A fringe-stopping; /);
  assert.match(t.nightNote(nightOf('cas-a','mean')),/before display conjugation and Cas A fringe-stopping; /);
  assert.ok(!t.nightNote(nightOf('cas-a','mean')).includes('Sun'));
});
