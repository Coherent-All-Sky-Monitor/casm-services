import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';

const source=readFileSync(new URL('../src/components/injectionRecovery.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext}}).outputText;
const {injectionRecovery}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
const evidence=(recovered=25,completed=25)=>({status:'ok',counts_complete:true,counts:{
  recovered,completed_fired:completed,missed_t1:completed-recovered,missed_t2:0,
  fire_failed:0,pending:0,unknown:0,
}});

test('rolling 24-hour recovered count sets green/yellow/red at 20 and 15',()=>{
  for(const [count,health] of [[0,'silent'],[14,'silent'],[15,'yellow'],[19,'yellow'],[20,'ok'],[24,'ok'],[25,'ok']]) {
    const label=health==='ok'?'Recovery OK':'Needs attention';
    assert.deepEqual(injectionRecovery(evidence(count),true),{health,label});
  }
});
test('count bands apply regardless of recovery fraction',()=>{
  assert.equal(injectionRecovery(evidence(20,100),true).health,'ok');
  assert.equal(injectionRecovery(evidence(15,15),true).health,'yellow');
  assert.equal(injectionRecovery(evidence(1,1),true).health,'silent');
});
test('stale, incomplete, unavailable and empty evidence cannot turn green',()=>{
  assert.equal(injectionRecovery(evidence(),false).health,'late');
  assert.equal(injectionRecovery({...evidence(),counts_complete:false},true).health,'late');
  assert.equal(injectionRecovery({...evidence(),status:'unavailable'},true).health,'unknown');
  assert.equal(injectionRecovery(null,true).health,'unknown');
  assert.equal(injectionRecovery(evidence(0,0),true).health,'unknown');
});
test('other outcomes do not override the verified recovered count',()=>{
  for(const field of ['fire_failed','unconfirmed','pending','unknown']) {
    const data=evidence(20,25);data.counts[field]=1;
    assert.equal(injectionRecovery(data,true).health,'ok',field);
  }
});
test('unconfirmed-only evidence remains incomplete, not measured zero recovery',()=>{
  const data=evidence(0,0);data.counts.unconfirmed=1;
  assert.equal(injectionRecovery(data,true).health,'late');
});
