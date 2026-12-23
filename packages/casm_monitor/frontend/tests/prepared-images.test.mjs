import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
const {prepareImages}=await import(tsModule(new URL('../src/components/RefreshState.ts',import.meta.url)));
globalThis.window=globalThis;
let created=0,fail=false,release=null,size=100;
globalThis.Image=class {
  constructor(){created++;this.complete=true;this.naturalWidth=size;this.naturalHeight=size;}
  decode(){return fail?Promise.reject(Error('bad image')):release?new Promise(resolve=>{release=resolve;}):Promise.resolve();}
};

test('returning to decoded plots reuses images; new URLs still decode',async()=>{
  await prepareImages(['saved','saved']);assert.equal(created,1);
  await prepareImages(['saved']);assert.equal(created,1);
  await prepareImages(['new']);assert.equal(created,2);
});
test('failed and aborted images never become saved successful plots',async()=>{
  fail=true;await assert.rejects(prepareImages(['broken']));fail=false;
  const afterFailure=created;await prepareImages(['broken']);assert.equal(created,afterFailure+1);
  release=()=>{};const controller=new AbortController();
  const pending=prepareImages(['cancelled'],controller.signal);controller.abort();
  await assert.rejects(pending);release();release=null;
  const afterAbort=created;await prepareImages(['cancelled']);assert.equal(created,afterAbort+1);
  const aborted=new AbortController();aborted.abort();
  await assert.rejects(prepareImages(['saved'],aborted.signal));
});
test('decoded image storage has byte and entry bounds',async()=>{
  size=6000;await prepareImages(['large-1']);await prepareImages(['large-2']);
  // Two 144 MB images cannot both fit in the 256 MiB cache.
  let before=created;await prepareImages(['large-1']);assert.equal(created,before+1);
  size=9000;await prepareImages(['oversized']);before=created;
  await prepareImages(['oversized']);assert.equal(created,before+1);
  size=10;
  for(let i=0;i<65;i++)await prepareImages(['small-'+i]);
  before=created;await prepareImages(['small-0']);assert.equal(created,before+1);
});
