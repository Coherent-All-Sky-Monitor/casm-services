import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {admitBlocks,antennaTag,blockLoad,boardBlocks,boards,mapLine,nextBlock,pageLine,pageOf,polFilter,polsOf,rebuiltLines,sketchBlocks,snapGroupName,PAGE_LIMIT}=await import(tsModule(new URL('../src/components/vis/provisionalInputs.ts',import.meta.url)));

// Six boards of the rebuilt array on the F-engine ids of 2026-12-19; names by
// the rough ADC-order map (ADC 2k and 2k+1 are element k+1, P1 and P2).
const PLANK={A:'N21',B:'N20',C:'N19',D:'N18',E:'N17',F:'N16'};
const FENG={A:0,B:1,C:2,D:3,E:4,F:6};
const pol=adc=>adc%2===0?'P1':'P2';
const inputs=Object.keys(PLANK).flatMap(slot=>[...Array(12).keys()].map(adc=>({
  packet_idx:12*FENG[slot]+adc,antenna:9000+12*FENG[slot]+adc,
  station:`${PLANK[slot]}E${Math.floor(adc/2)+1} ${pol(adc)} · ${slot} ADC ${adc}`,
  slot,adc,snap:FENG[slot],plank:PLANK[slot],pol:pol(adc),provisional:true,position_enu_m:null})));

test('provisional inputs carry no antenna number and group by slot and plank',()=>{
  assert.equal(inputs.length,72);
  assert.equal(inputs[3].station,'N21E2 P2 · A ADC 3');
  assert.equal(antennaTag(inputs[0]),'');
  assert.equal(antennaTag({packet_idx:8,antenna:19}),'ant 19');
  assert.equal(snapGroupName(inputs[0]),'Slot A · N21');
  assert.equal(snapGroupName({packet_idx:8,snap:0,slot:'A'}),'SNAP 0 · SLOT A');
  const order=boards(inputs);
  assert.deepEqual(order.map(([slot])=>slot),['A','B','C','D','E','F']);
  assert.deepEqual(order[5][1].map(a=>a.packet_idx),[...Array(12).keys()].map(adc=>72+adc));
});

test('a board with no plank groups by slot alone, after the plank boards',()=>{
  // Slot J: no plank; ADC 3, 8 and 9 named, the other nine have no antenna and no pol.
  const POL={3:'P2',8:'P1',9:'P2'};
  const j=[...Array(12).keys()].map(adc=>({packet_idx:108+adc,antenna:9108+adc,station:`J ADC ${adc}`,slot:'J',adc,snap:9,
    plank:null,pol:POL[adc]??null,provisional:true,position_enu_m:null}));
  assert.equal(snapGroupName(j[0]),'Slot J');
  const order=boards([...inputs,...j]);
  assert.deepEqual(order.map(([slot])=>slot),['A','B','C','D','E','F','J']);
  assert.deepEqual(order[6][1].map(a=>a.packet_idx),[...Array(12).keys()].map(adc=>108+adc));
  assert.deepEqual(polFilter(order[6][1].map(a=>a.packet_idx),j,'P1'),[116]);
});

test('the polarization filter reads the layout pol column',()=>{
  const all=inputs.map(a=>a.packet_idx);
  assert.deepEqual(polsOf(inputs),['P1','P2']);
  assert.deepEqual(polsOf(inputs.map(a=>({...a,pol:'?'}))),[]);
  assert.deepEqual(polFilter(all,inputs,'both'),all);
  const b=inputs.filter(a=>a.slot==='B').map(a=>a.packet_idx);
  const p1=polFilter(b,inputs,'P1');
  assert.deepEqual(p1,[12,14,16,18,20,22]);
  assert.equal(p1.length*(p1.length+1)/2,21);  // All pairs of one board, one pol
  assert.deepEqual(polFilter(b,inputs,'P2'),[13,15,17,19,21,23]);
  // By the column, not by ADC parity: a swapped row follows its column.
  const swapped=inputs.map(a=>a.packet_idx===12?{...a,pol:'P2'}:a);
  assert.deepEqual(polFilter(b,swapped,'P2'),[12,13,15,17,19,21,23]);
});

test('views limited to 32 inputs page by board, keeping every native input of it',()=>{
  const all=inputs.map(a=>a.packet_idx);
  const first=pageOf(all,inputs,null);
  assert.equal(first.paged,true);
  assert.deepEqual(first.boards,['A','B','C','D','E','F']);
  assert.equal(first.board,'A');
  assert.deepEqual(first.shown,[...Array(12).keys()]);
  const e=pageOf(all,inputs,'E');
  assert.deepEqual(e.shown,[...Array(12).keys()].map(adc=>48+adc));
  // An unknown board falls back to the first chosen one.
  assert.equal(pageOf(all,inputs,'Z').board,'A');
  const few=all.slice(0,PAGE_LIMIT);
  assert.deepEqual(pageOf(few,inputs,'E'),{paged:false,board:null,boards:[],shown:few});
});

test('the all-boards page: one block per board in SNAP order, at most PAGE_LIMIT inputs each, every chosen input once',()=>{
  const all=inputs.map(a=>a.packet_idx);
  const blocks=boardBlocks(all,inputs);
  assert.deepEqual(blocks.map(b=>b.key),['A','B','C','D','E','F']);
  assert.deepEqual(blocks.map(b=>b.label),['Slot A · N21','Slot B · N20','Slot C · N19','Slot D · N18','Slot E · N17','Slot F · N16']);
  assert.deepEqual(blocks[5].inputs,[...Array(12).keys()].map(adc=>72+adc));
  assert.equal(blocks[0].id,'board-A');
  assert.deepEqual(blocks.flatMap(b=>b.inputs).sort((a,b)=>a-b),[...all].sort((a,b)=>a-b));
  // One pol: six per board.
  assert.deepEqual(boardBlocks(polFilter(all,inputs,'P1'),inputs).map(b=>b.inputs.length),[6,6,6,6,6,6]);
  // A board over the limit splits in ADC order.
  const big=[...Array(40).keys()].map(adc=>({packet_idx:100+adc,slot:'G',adc,plank:'N15',provisional:true}));
  const parts=boardBlocks(big.map(a=>a.packet_idx),big);
  assert.deepEqual(parts.map(b=>[b.key,b.inputs.length,b.label]),[['G',32,'Slot G · N15 · 1 of 2'],['G.2',8,'Slot G · N15 · 2 of 2']]);
  assert.ok(parts.every(b=>b.inputs.length<=PAGE_LIMIT));
  assert.match(pageLine(true),/loads as it scrolls into view/);
  assert.match(pageLine(false),/All pairs shows one board at a time/);
});

test('a board block loads only once near; out of range again it is parked; on screen it goes first',()=>{
  const load=(...a)=>{const {sketchOnly,...rest}=blockLoad(...a);assert.equal(sketchOnly,false);return rest;};
  assert.deepEqual(load({near:false,visible:false,seen:false}),{on:false,parked:false,priority:2});
  assert.deepEqual(load({near:true,visible:false,seen:true}),{on:true,parked:false,priority:1});
  assert.deepEqual(load({near:true,visible:true,seen:true}),{on:true,parked:false,priority:0});
  assert.deepEqual(load({near:false,visible:false,seen:true}),{on:true,parked:true,priority:2});
  // Its turn in the background: it reads, behind every board in range, and then keeps its plots.
  assert.deepEqual(load({near:false,visible:false,seen:false},true),{on:true,parked:false,priority:2});
  assert.deepEqual(load({near:false,visible:false,seen:false},false,true),{on:true,parked:true,priority:2});
  assert.deepEqual(load({near:true,visible:true,seen:true},true),{on:true,parked:false,priority:0});
  // Boards in range load in full whether or not the others may read their sketches.
  assert.deepEqual(load({near:true,visible:true,seen:true},false,true,true),{on:true,parked:false,priority:0});
  assert.deepEqual(load({near:false,visible:false,seen:false},true,true,true),{on:true,parked:false,priority:2});
});

test('boards out of range read their sketches once every board in range has its picture',()=>{
  const sketched={on:true,parked:false,sketchOnly:true,priority:2};
  assert.deepEqual(blockLoad({near:false,visible:false,seen:false},false,true,true),sketched);
  assert.deepEqual(blockLoad({near:false,visible:false,seen:true},false,true,true),sketched);
  const near={near:true,pictured:false,error:''},drawn={near:true,pictured:true,error:''},far={near:false,pictured:false,error:''};
  assert.equal(sketchBlocks([]),false);
  assert.equal(sketchBlocks([undefined,far]),false);
  assert.equal(sketchBlocks([near,drawn,far]),false);
  assert.equal(sketchBlocks([drawn,drawn,far]),true);
  assert.equal(sketchBlocks([drawn,{...near,error:'refused'},far]),true);
});

test('History over more than 32 inputs: near boards buffered while they fit, on-screen ones first, the first always',()=>{
  const MiB=1024**2,budget=768*MiB,cross=371e6;
  const blocks=[{key:'A',priority:1,bytes:cross},{key:'B',priority:0,bytes:cross},{key:'C',priority:1,bytes:cross},{key:'D',priority:2,bytes:cross},
    {key:'E',priority:0,bytes:null}];
  // B on screen first, then A; C would pass the budget; D is far; E has no manifest yet.
  assert.deepEqual([...admitBlocks(blocks,budget)],['B','A']);
  // Auto power (half the bytes): three near boards fit.
  assert.deepEqual([...admitBlocks(blocks.map(b=>({...b,bytes:b.bytes&&b.bytes/2})),budget)],['B','A','C']);
  // One board over the budget alone still loads (it streams).
  assert.deepEqual([...admitBlocks([{key:'A',priority:0,bytes:2*budget},{key:'B',priority:1,bytes:1}],budget)],['A']);
  assert.deepEqual([...admitBlocks([{key:'A',priority:2,bytes:1}],budget)],[]);
});

test('operator lines name the map date, the selection, positions and the origin of monitor data',()=>{
  const lines=rebuiltLines({provisional:{date:'2026-12-19',
      note:'Antenna names are a rough map (ADC order), not from CAsMan. Positions not assigned.',
      order_note:'Within-SNAP coherence suggests the order of pairs along the plank is ADC (2,3),(0,1),(6,7),(4,5),(10,11),(8,9); not confirmed.'},
    selection_note:'No beamforming set for the rebuilt array, showing all wired inputs.',
    positions_note:'Antenna positions are unknown for the rebuilt array. Fringe-stopping, delay models and baseline geometry need them; use Raw.',
    not_correlated:[{packet_idx:64,label:'N19E? · C ADC 4',note:'not correlated (dropped by the 64-antenna selection)'},
      {packet_idx:65,label:'N19E? · C ADC 5',note:'not correlated (dropped by the 64-antenna selection)'}],
    rewired:{ts:1797552000,note:'Array rebuilt 2026-12-18. Inputs before this date are different antennas.'},
    reindexed:{ts:1797661344,note:'Monitor data start at the F-engine ID change, 2026-12-18 22:22 PST (2026-12-19 06:22 UTC).'},
    frequency_note:'Sample clock about 170 ppm slow since 2026-12-18: frequency labels are about 76 kHz high at 440 MHz.'});
  assert.deepEqual(lines,[
    'Antenna names are a rough map (ADC order), not from CAsMan. Positions not assigned · map dated 2026-12-19.',
    'Within-SNAP coherence suggests the order of pairs along the plank is ADC (2,3),(0,1),(6,7),(4,5),(10,11),(8,9); not confirmed.',
    'No beamforming set for the rebuilt array, showing all wired inputs.',
    'Antenna positions are unknown for the rebuilt array. Fringe-stopping, delay models and baseline geometry need them; use Raw.',
    'N19E? · C ADC 4, N19E? · C ADC 5: not correlated (dropped by the 64-antenna selection).',
    'Monitor data start at the F-engine ID change, 2026-12-18 22:22 PST (2026-12-19 06:22 UTC).',
    'Sample clock about 170 ppm slow since 2026-12-18: frequency labels are about 76 kHz high at 440 MHz.']);
  assert.ok(lines.every(l=>!l.includes('\u2014')));
  // Without an id change the rebuild line stands alone.
  assert.ok(rebuiltLines({provisional:{date:'2026-12-19'},rewired:{ts:1,note:'Array rebuilt.'}}).includes('Array rebuilt.'));
  assert.deepEqual(rebuiltLines({}),[]);
  assert.deepEqual(rebuiltLines(null),[]);
});

test('unset notes add no line and no fallback text',()=>{
  const lines=rebuiltLines({provisional:{date:'2026-12-19',note:null,order_note:null},
    selection_note:'No beamforming set for the rebuilt array, showing all wired inputs.',
    positions_note:'Antenna positions are unknown for the rebuilt array. Fringe-stopping, delay models and baseline geometry need them; use Raw.',
    rewired:{ts:1797552000,note:'Array rebuilt 2026-12-18. Inputs before this date are different antennas.'},
    reindexed:{ts:1797661344,note:null},frequency_note:null});
  // The origin is set but has no note: the rebuild note does not stand in for it.
  assert.deepEqual(lines,[
    'No beamforming set for the rebuilt array, showing all wired inputs.',
    'Antenna positions are unknown for the rebuilt array. Fringe-stopping, delay models and baseline geometry need them; use Raw.']);
  assert.equal(mapLine({date:'2026-12-19'}),'');
});

test('boards out of range load one at a time once the boards in range have arrived',()=>{
  const near={near:true,held:false,error:''},drawn={near:true,held:true,error:''},far={near:false,held:false,error:''},done={near:false,held:true,error:''};
  assert.equal(nextBlock([]),-1);
  assert.equal(nextBlock([near,far,far]),-1);
  assert.equal(nextBlock([undefined,far]),-1);
  assert.equal(nextBlock([drawn,far,far]),1);
  // It keeps its turn until its strips are here.
  assert.equal(nextBlock([drawn,{...far},far]),1);
  assert.equal(nextBlock([drawn,done,far]),2);
  assert.equal(nextBlock([drawn,done,done]),-1);
  // Scrolling to the last board: it comes first, then the ones passed over.
  assert.equal(nextBlock([done,far,near]),-1);
  assert.equal(nextBlock([done,far,drawn]),1);
  assert.equal(nextBlock([drawn,{...far,error:'refused'},far]),2);
});
