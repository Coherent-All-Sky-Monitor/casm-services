import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const module=name=>import(tsModule(new URL(`../src/components/vis/${name}.ts`,import.meta.url)));
const {byStation,isPlaced,location,noPositions,rowName,stationRows}=await module('stations');
const {antennaMap,clickAntenna,levelText,pairOf,pickedAntennas,place,signalChecks,signalState,togglePair}=await module('antennaMap');
const {movieOrder}=await module('visibilityPlaybackModel');

// Two boards whose ADC pairs reach the elements of the plank in exchanged
// pairs, one element in the centre row with pol 2 alone, one in a southern row
// with both, and an input that no antenna uses.
const ELEMENT=[2,1,4,3,6,5],PLANK={A:['N21',2.5],B:['N20',2]};
const input=(packet_idx,slot,adc,name,pol,position)=>({packet_idx,slot,adc,pol,provisional:true,antenna:9000+packet_idx,
  station:`${name?`${name} ${pol} · `:''}${slot} ADC ${adc}`,position_enu_m:position});
const boards=Object.entries(PLANK).flatMap(([slot,[plank,north]],b)=>[...Array(12).keys()].map(adc=>{
  const e=ELEMENT[adc>>1];
  // The elements of a row differ by centimetres in north.
  return input(12*b+adc,slot,adc,`${plank}E${e}`,adc%2?'P2':'P1',[.44*(e-1),north+.01*(e%3),0]);
}));
const others=[input(111,'J',3,'C00E1','P2',[0,-7.8,0]),input(116,'J',8,'S19E1','P1',[0,-17.3,0]),input(117,'J',9,'S19E1','P2',[0,-17.3,0]),
  input(108,'J',0,null,null,null)];
const inputs=[...others,...boards].reverse();

test('a station name gives its row, also in the centre and to the south',()=>{
  assert.deepEqual(['N21E2 P1 · A ADC 0','C00E1 P2 · J ADC 3','S19E1'].map(station=>location({station})),[{row:21,col:2},{row:0,col:1},{row:-19,col:1}]);
  assert.deepEqual([21,5,0,-19].map(rowName),['N21','N05','C00','S19']);
});

test('the map holds both polarizations of a station at the cell the layout gives, not at the ADC order',()=>{
  const {rows,unplaced}=stationRows(inputs);
  assert.deepEqual(rows.map(r=>r.name),['N21','N20','C00','S19']);
  assert.deepEqual(rows[0].cells.map(cell=>cell.map(a=>a.adc)),[[2,3],[0,1],[6,7],[4,5],[10,11],[8,9]]);
  assert.deepEqual(rows[2].cells.map(cell=>cell.map(a=>a.pol)),[['P2'],[],[],[],[],[]]);
  assert.deepEqual(rows[3].cells[0].map(a=>a.pol),['P1','P2']);
  assert.deepEqual(unplaced.map(a=>a.packet_idx),[108]);
  // Every input is on the map or in the list beside it, once.
  assert.deepEqual([...rows.flatMap(r=>r.cells.flat()),...unplaced].map(a=>a.packet_idx).sort((a,b)=>a-b),inputs.map(a=>a.packet_idx).sort((a,b)=>a-b));
});

test('station order runs north to south, west to east, pol 1 before pol 2, inputs without an antenna last',()=>{
  const order=[...inputs].sort(byStation).map(a=>a.packet_idx);
  assert.deepEqual(order.slice(0,12),[2,3,0,1,6,7,4,5,10,11,8,9]);
  assert.deepEqual(order.slice(-4),[111,116,117,108]);
  const all=inputs.map(a=>a.packet_idx);
  assert.deepEqual(movieOrder(inputs,all,'physical').map(a=>a.packet_idx),order);
  assert.deepEqual(movieOrder(inputs,all,'snap').map(a=>a.packet_idx),[...all].sort((a,b)=>a-b));
});

test('without any position there is no map; numbered antennas are always on it',()=>{
  assert.equal(noPositions(inputs),false);
  assert.equal(noPositions(inputs.map(a=>({...a,position_enu_m:null}))),true);
  assert.equal(noPositions([]),false,'nothing is known before the first reply');
  assert.equal(isPlaced({packet_idx:2,station:'N21E1'}),true);
});

test('the core is drawn to scale, and a far row close to it with its true distance',()=>{
  const {antennas,rows,columns,height}=antennaMap(inputs),of=name=>antennas.find(a=>a.name===name);
  assert.equal(antennas.length,14);
  assert.deepEqual(columns.map(c=>c.name),['E1','E2','E3','E4','E5','E6']);
  assert.deepEqual(rows.map(r=>[r.name,r.slots.join()]),[['N21','A'],['N20','B'],['C00','J'],['S19','J']]);
  // Metres between marks are metres on the ground, east to the right and south down.
  assert.ok(Math.abs(of('N21E6').x-of('N21E1').x-2.2)<1e-9&&Math.abs(of('N20E1').y-of('N21E1').y-.5)<.01);
  assert.deepEqual(rows.map(r=>r.far&&`${r.far.metres.toFixed(1)} m ${r.far.side} of ${r.far.from}`),[null,null,'9.8 m south of N20','9.5 m south of C00']);
  assert.ok(height<2&&of('S19E1').y>of('C00E1').y&&of('C00E1').y>of('N20E1').y);
  // One line per row and column, although the elements differ by centimetres; the card keeps the position.
  assert.equal(new Set(antennas.filter(a=>a.row===21).map(a=>a.y)).size,1);
  assert.deepEqual([of('N21E2').east,of('N21E2').north],[.44,2.52]);
  assert.deepEqual(of('N21E2').inputs.map(a=>[a.pol,a.adc]),[['P1',0],['P2',1]]);
  // The labels select these: every input of the row.
  assert.deepEqual(rows[3].ids,[116,117]);
  assert.equal(antennaMap(inputs.map(a=>({...a,position_enu_m:null}))),null);
});

test('an antenna away from its row or column is drawn where it stands',()=>{
  const moved=inputs.map(a=>[4,5].includes(a.packet_idx)?{...a,position_enu_m:[1.2,2.3,0]}:a),{antennas}=antennaMap(moved),of=name=>antennas.find(a=>a.name===name);
  assert.ok(Math.abs(of('N21E4').y-of('N21E1').y-.2)<.05&&of('N21E4').x!==of('N20E4').x);
});

test('a row north of the core names its distance itself',()=>{
  const {rows}=antennaMap([...inputs,input(99,'K',0,'N43E1','P1',[0,13,0])]);
  assert.deepEqual(rows.map(r=>r.name),['N43','N21','N20','C00','S19']);
  assert.equal(`${rows[0].far.metres.toFixed(1)} ${rows[0].far.side} of ${rows[0].far.from}`,'10.5 north of N21');
  assert.equal(rows[1].far,null);
});

const {antennas}=antennaMap(inputs),all={mode:'auto',view:'spectrum',selected:null,referenceInput:8,pol:'both'};
const click=(view,...names)=>names.reduce((v,n)=>({...v,...clickAntenna(antennas,v,n)}),view);

test('one click shows an antenna in both polarizations, a second one the pair, and clicks take them away again',()=>{
  const one=click(all,'N20E3');
  assert.deepEqual([one.mode,one.view,one.selected,pickedAntennas(antennas,one)],['auto','spectrum',[18,19],['N20E3']]);
  const pair=click(one,'S19E1');
  // A baseline joins inputs of one polarization; cross-correlations open as Dynamic spectrum.
  assert.deepEqual([pair.mode,pair.view,pair.referenceInput,pair.selected,pair.pol],['cross','dynamic',18,[116],'P1']);
  assert.deepEqual(pickedAntennas(antennas,pair),['N20E3','S19E1']);
  assert.deepEqual(pickedAntennas(antennas,click(pair,'N21E1')),['N20E3','N21E1'],'the first antenna stays');
  const back=click(pair,'S19E1');
  assert.deepEqual([back.mode,back.view,back.selected,back.pol],['auto','spectrum',[18,19],'both']);
  assert.deepEqual(pickedAntennas(antennas,click(pair,'N20E3')),['S19E1']);
  assert.equal(click(back,'N20E3').selected,null);
});

test('a pair takes a polarization both antennas have',()=>{
  const p2=click(all,'N21E1','C00E1');
  assert.deepEqual([p2.referenceInput,p2.selected,p2.pol],[3,[111],'P2']);
  assert.deepEqual(click({...click(all,'N21E1'),pol:'P2'},'N20E1').selected,[15]);
  const inputsOf=name=>antennas.find(a=>a.name===name).inputs;
  assert.equal(pairOf(inputsOf('C00E1'),inputsOf('S19E1').slice(0,1),'both'),null);
});

test('with cross-correlations open a click pairs an antenna with the reference, in the view shown',()=>{
  const cross={...all,mode:'cross',view:'spectrum'};
  assert.deepEqual(pickedAntennas(antennas,cross),['N21E6']);
  const pair=click(cross,'N20E1');
  assert.deepEqual([pair.mode,pair.view,pair.referenceInput,pair.selected],['cross','spectrum',8,[14]]);
  // A reference without an antenna pairs with nothing: the click shows the antenna.
  assert.deepEqual(click({...cross,referenceInput:108},'N20E1').mode,'auto');
});

test('on All pairs clicks collect antennas, and the last one taken away shows all again',()=>{
  const matrix={...all,mode:'cross',view:'matrix'},two=click(matrix,'N21E1','C00E1');
  assert.deepEqual([two.view,two.selected],['matrix',[2,3,111]]);
  assert.deepEqual(pickedAntennas(antennas,two),['N21E1','C00E1']);
  assert.equal(click(two,'N21E1','C00E1').selected,null);
});

test('an antenna is marked for its level, for no power, and never on missing levels',()=>{
  const levels=Object.fromEntries(inputs.map(a=>[a.packet_idx,-1.2])),of=name=>antennas.find(a=>a.name===name).inputs;
  const s={t:0,limit_db:3,levels:{...levels,111:8.2,14:null,108:-57}};
  assert.deepEqual(['N21E1','C00E1','N20E1'].map(n=>signalState(of(n),s)),['ok','check','check']);
  // The input without an antenna is on no list.
  assert.deepEqual(signalChecks(antennas,s).map(c=>c.text),['N20E1 pol 1, no signal','C00E1 pol 2, 8 dB above the median']);
  assert.equal(signalState(of('N21E1'),null),'unknown');
  assert.equal(signalState(of('N21E1'),{...s,levels:{2:0}}),'unknown');
  assert.deepEqual([levelText(-.8),levelText(8.24),levelText(null),levelText(undefined)],['−0.8 dB','+8.2 dB','None','–']);
});

test('positions and picked antennas read as text',()=>{
  assert.deepEqual([place(1.19,-1),place(2,0),place(-.2,3),place(0,0)],['1.19 m east, 1.00 m south','2.00 m east','0.20 m west, 3.00 m north','']);
  assert.deepEqual(['a','b','c','a'].reduce((p,n)=>togglePair(p,n),[]),['c']);
});
