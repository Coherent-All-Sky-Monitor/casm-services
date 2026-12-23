import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import {tsModule} from './import-ts.mjs';
const {CASM_FACTS,advanceFactDeck,nextCasmFact}=await import(tsModule(new URL('../src/lib/casmFacts.ts',import.meta.url)));
test('facts have unique identities and complete sources, and exhaust the deck before repeating',()=>{
 assert.equal(CASM_FACTS.length,36);
 assert.equal(new Set(CASM_FACTS.map(f=>f.id)).size,36);
 assert(CASM_FACTS.every(f=>f.text.length&&f.source.length));
 let state=null,last;
 for(let round=0;round<3;round++){
  const seen=new Set();
  for(let i=0;i<CASM_FACTS.length;i++){
   const next=advanceFactDeck(state,()=>.2);state=JSON.parse(JSON.stringify(next.state));
   assert.notEqual(next.fact.id,last);last=next.fact.id;seen.add(last);
  }
  assert.equal(seen.size,36);
 }
});
test('damaged stored decks recover and session storage failures keep a usable in-memory deck',()=>{
 for(const state of [null,'bad',{remaining:['unknown']},{remaining:['name','name']},{remaining:5}]){
  assert(CASM_FACTS.includes(advanceFactDeck(state).fact));
 }
 globalThis.sessionStorage={getItem(){throw Error('blocked');},setItem(){throw Error('blocked');}};
 const seen=new Set(Array.from({length:36},()=>nextCasmFact().id));assert.equal(seen.size,36);
});
test('saved figures match their provenance and fit the inline preview budget',()=>{
 const root=new URL('../src/assets/fun-facts/',import.meta.url);
 const figures=JSON.parse(readFileSync(new URL('figures.json',root),'utf8'));
 let bytes=0;const assigned=new Set();
 for(const figure of Object.values(figures)){
  assert(figure.caption&&figure.alt&&figure.source&&figure.preparation);
  for(const id of figure.facts){assert(CASM_FACTS.some(f=>f.id===id));assert(!assigned.has(id));assigned.add(id);}
  assert.match(figure.thumbnail,/^data:image\/webp;base64,/);
  const preview=Buffer.from(figure.thumbnail.split(',')[1],'base64');
  assert.equal(preview.subarray(0,4).toString(),'RIFF');
  assert.equal(preview.subarray(8,12).toString(),'WEBP');
  bytes+=preview.length;
  const original=readFileSync(new URL(figure.original,root));
  assert.equal(createHash('sha256').update(original).digest('hex'),figure.original_sha256);
 }
 assert(assigned.has('solar-burst'));assert(bytes<64*1024);
});
