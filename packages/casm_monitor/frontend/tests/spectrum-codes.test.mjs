import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const {decodeSpectrum,panelSpectrum,boardSpectrum}=await import(tsModule(new URL('../src/lib/spectrumCodes.ts',import.meta.url)));
const selection=await import(tsModule(new URL('../src/components/vis/visSelection.ts',import.meta.url)));
// Written by the server's encoder; tests/test_spectrum_codes.py checks that it still writes the same.
const fixture=JSON.parse(readFileSync(new URL('./spectrum-codes.json',import.meta.url)));

test('server codes decode to every channel within half a step; zero and missing stay exact',()=>{
  for(const [name,{scale,text,values,db_error,error}] of Object.entries(fixture)){
    const out=decodeSpectrum(text,scale);
    assert.equal(out.length,values.length,name);
    values.forEach((v,i)=>{
      if(v===null)assert.ok(Number.isNaN(out[i]),`${name} ${i} missing`);
      else if(v===0&&scale.kind==='log')assert.equal(out[i],0);
      else if(scale.kind==='log'){
        assert.equal(Math.sign(out[i]),Math.sign(v));
        assert.ok(Math.abs(scale.factor*Math.log10(out[i]/v))<=db_error+1e-5,`${name} ${i}: ${out[i]} for ${v}`);
      }else assert.ok(Math.abs(out[i]-v)<=error*(1+1e-6)+1e-5,`${name} ${i}: ${out[i]} for ${v}`);
    });
  }
  assert.throws(()=>decodeSpectrum(btoa('abc'),fixture.db.scale),/Incomplete/);
});

test('a plot keeps the same array for one reply, and a quantity the reply does not hold is empty',()=>{
  const {scale,text}=fixture.amp,panel={spectra:{amp:{latest:text}}},data={spectrum_codes:scale};
  const first=panelSpectrum(data,panel,'amp','latest');
  assert.equal(panelSpectrum(data,panel,'amp','latest'),first);
  assert.equal(panelSpectrum(data,panel,'phase','latest').length,0);assert.equal(panelSpectrum(data,panel,'amp','mean').length,0);
  const board={spectra_codes:[fixture.db.text]},frame={spectrum_step_db:fixture.db.scale.step};
  assert.equal(boardSpectrum(frame,board,0),boardSpectrum(frame,board,0));
  for(const [f,b] of [[frame,{spectra_codes:null}],[frame,null],[null,board]])assert.equal(boardSpectrum(f,b,0),null);
});

test('Spectrum asks for the drawn quantity only; the others are the other addresses',()=>{
  const D=selection.VIS_DEFAULTS,q=u=>new URL(u,'http://page').searchParams.get('spectra');
  assert.equal(q(selection.arraySnapshotUrl(D)),'real','autocorrelation |V| is drawn as native power');
  const cross={...D,mode:'cross',quantity:'phase'};
  assert.equal(q(selection.arraySnapshotUrl(cross)),'phase');
  assert.deepEqual(selection.otherSpectrumUrls(cross).map(q),['amp','real','imag']);
  assert.deepEqual(selection.otherSpectrumUrls(D).map(q),['phase','imag']);
});
