import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {inputTitle,inputSubtitle,boardHeading,notReadLine,provisionalLine,readBoards,readOnly,readOnlyLabel,spectraOnly,graded}=await import(tsModule(new URL('../src/lib/snapLabels.ts',import.meta.url)));

const plank={ip:'192.0.2.2',feng_id:1,slot:'B',plank:'N20',state:'up',role:'antenna'};

test('provisional inputs are named by slot, rough element and pol, and ADC, never an antenna',()=>{
  const input={adc:3,label:'B · N20E2 P2 · ADC 3',wiring:'Antenna position not assigned',antenna:null,station:'N20E2',functional:true};
  assert.equal(inputTitle(input),'B · N20E2 P2 · ADC 3');
  assert.equal(inputSubtitle(input,plank),'Antenna position not assigned · F-engine 1');
  assert.deepEqual(boardHeading(plank),{title:'Slot B · N20',detail:'F-engine 1'});
  const j={ip:'192.0.2.10',feng_id:9,slot:'J',plank:null,state:'standby',role:'antenna'};
  assert.deepEqual(boardHeading(j),{title:'Slot J',detail:'F-engine 9'});
  assert.equal(inputSubtitle({adc:0,label:'J · ADC 0',wiring:'No antenna connected'},j),'No antenna connected · F-engine 9');
});

test('a spectra-only board is read and labelled by its state, with no note line',()=>{
  const j={ip:'192.0.2.10',feng_id:9,slot:'J',plank:null,state:'spectra_only',role:'antenna',note:'TX off, no PPS: spectra only'};
  assert.equal(spectraOnly(j),true);
  assert.equal(spectraOnly({...j,state:'up'}),false);
  assert.deepEqual(boardHeading(j),{title:'Slot J',detail:'F-engine 9 · Spectra only'});
  assert.equal(inputSubtitle({adc:3,label:'J · C00E1 P2 · ADC 3',wiring:'Antenna position not assigned'},j),
    'Antenna position not assigned · F-engine 9');
  assert.ok(!boardHeading(j).detail.includes(j.note));
});

test('a TX-off board is read, not correlated, and labelled TX off',()=>{
  const g={ip:'192.0.2.7',feng_id:8,slot:'G',plank:null,state:'tx_off',role:'antenna',note:'TX off; no antennas'};
  assert.equal(readOnly(g),true);
  assert.equal(readOnly({...g,state:'spectra_only'}),true);
  assert.equal(readOnly({...g,state:'up'}),false);
  assert.equal(readOnly({...g,state:'standby'}),false);
  assert.equal(readOnly(null),false);
  assert.equal(spectraOnly(g),false);
  assert.equal(readOnlyLabel(g),'TX off');
  assert.equal(readOnlyLabel({...g,state:'spectra_only'}),'Spectra only');
  assert.deepEqual(boardHeading(g),{title:'Slot G',detail:'F-engine 8 · TX off'});
  assert.deepEqual(boardHeading({...g,state:'up'}),{title:'Slot G',detail:'F-engine 8'});
});

test('reads before the rebuild carry board and ADC only',()=>{
  const old={...plank,before_rewire:true,slot:null,plank:null};
  assert.equal(inputSubtitle({adc:3,label:'192.0.2.2 · ADC 3'},old),'Before the rebuild · another antenna');
  assert.equal(boardHeading(old).title,'192.0.2.2');
});

test('shared-map cards keep their earlier names',()=>{
  const board={ip:'192.0.2.1',feng_id:0,slot:'A',role:'antenna'};
  const input={adc:6,station:'N11E2',antenna:19,functional:true};
  assert.equal(inputTitle(input),'N11E2');
  assert.equal(inputSubtitle(input,board),'Ant 19 · SNAP 0 SLOT A ADC 6');
  assert.deepEqual(boardHeading(board),{title:'SNAP 0',detail:'SLOT A'});
  assert.equal(inputTitle({adc:4,station:null}),'ADC 4');
});

test('boards that are not read say why',()=>{
  assert.equal(notReadLine({ip:'192.0.2.9',slot:'I',state:'standby',role:'antenna',note:'no antennas connected'}),
    'Slot I · 192.0.2.9 · Standby, not polled · no antennas connected');
  assert.equal(notReadLine({ip:'192.0.2.7',slot:'G',state:'not_up',role:'not_up',note:null}),'Slot G · 192.0.2.7 · Not up');
  assert.equal(notReadLine({ip:'203.0.113.7',state:'not_polled',role:'outrigger',note:'Not polled (owner decision 2026-12-18)'}),
    'Outrigger · 203.0.113.7 · Not polled (owner decision 2026-12-18)');
  assert.equal(provisionalLine({note:'Provisional map, antenna positions not assigned (CAsMan not updated)',date:'2026-12-18'}),
    'Provisional map, antenna positions not assigned (CAsMan not updated) · map dated 2026-12-18');
  assert.equal(provisionalLine({note:'Antenna names are a rough map (ADC order), not from CAsMan. Positions not assigned.',date:'2026-12-19'}),
    'Antenna names are a rough map (ADC order), not from CAsMan. Positions not assigned · map dated 2026-12-19');
  // No configured note: no line, not even the date.
  assert.equal(provisionalLine({note:null,order_note:null,date:'2026-12-19'}),'');
  assert.equal(provisionalLine({date:'2026-12-19'}),'');
});

test('page shows every input on a provisional map and hides station layouts',()=>{
  const page=readFileSync(new URL('../src/pages/SnapSpectraPage.tsx',import.meta.url),'utf8');
  assert.match(page,/overrides\[i\.key\]\?\?\(!!provisional\|\|/);
  assert.match(page,/view=provisional\?'snap':layout/);
  assert.match(page,/!membershipKnown&&!provisional&&<Notice>/);
  // Map notes come only from configured fields; no coded fallback text.
  assert.doesNotMatch(page,/Provisional map[:,]/);
  assert.match(page,/\(mapLine\|\|mapNotes\.length>0\)&&<section className="snap-map-notes"/);
});

test('homepage SNAP tile names the core boards the reader reads, from the health reply',()=>{
  const board=(slot,feng_id,extra={})=>({slot,feng_id,role:'antenna',...extra});
  const six=['A','B','C','D','E','F'].map((s,k)=>board(s,k));
  assert.equal(readBoards({boards:six}),'6 core SNAPs, slots A to F');
  // Standby and outrigger cards are not counted; a gap lists the slots.
  assert.equal(readBoards({boards:[...six.slice(0,3),board('E',4),board('J',9,{polled:false}),
    {role:'outrigger',feng_id:4,slot:null}]}),'4 core SNAPs, slots A B C E');
  assert.equal(readBoards({boards:[...six,board('I',10),board('J',9)]}),'8 core SNAPs, slots A B C D E F I J');
  // A spectra-only board is read but not graded: the tile stays over the up boards.
  assert.equal(readBoards({boards:[...six,board('J',9,{state:'spectra_only'})]}),'6 core SNAPs, slots A to F');
  assert.equal(readBoards({boards:[0,1,2,3].map(k=>board(null,k))}),'4 core SNAPs 0 1 2 3');
  assert.equal(readBoards(null),'Core SNAPs');
});

test('streaming and PPS tiles count the boards the health reply grades',()=>{
  const card=(slot,feng_id,state,streaming,pps)=>({slot,feng_id,role:'antenna',state,graded:{streaming,pps}});
  const boards=[...['A','B','C','D','E','F'].map((s,k)=>card(s,[0,1,2,3,4,6][k],'up',true,true)),
    card('G',8,'tx_off',false,true),card('H',7,'tx_off',false,true),card('I',10,'tx_off',false,true),
    card('J',9,'up',true,true),{role:'outrigger',feng_id:4,slot:null,graded:{streaming:false,pps:false}}];
  assert.equal(readBoards({boards}),'7 core SNAPs, slots A B C D E F J');
  assert.equal(readBoards({boards},'streaming'),'7 core SNAPs, slots A B C D E F J');
  assert.equal(readBoards({boards},'pps'),'10 core SNAPs, slots A to J');
  // A spectra-only board is in neither total.
  assert.equal(readBoards({boards:[...boards,card('K',11,'spectra_only',false,false)]},'pps'),'10 core SNAPs, slots A to J');
  // The reply's grading wins over the state; a reply without it counts up boards only.
  assert.equal(graded({state:'up',role:'antenna',graded:{streaming:false,pps:true}},'streaming'),false);
  assert.equal(graded({state:'tx_off',role:'antenna'},'pps'),false);
  assert.equal(graded({state:'up',role:'antenna'},'pps'),true);
  assert.equal(graded({role:'antenna'},'streaming'),true);
});
