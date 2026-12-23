import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
const source=readFileSync(new URL('../src/components/vis/visibilityPixels.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}}).outputText;
const {visibilityPixels}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));

test('native waterfall colours match reference values, gaps, pair order and conjugation',()=>{
 const palette=Array.from({length:256},(_,i)=>[i,255-i,i]);
 const pairs=3,channels=3072,count=2;
 for(const components of [1,2,3]){
  const values=Float32Array.from({length:count*pairs*channels*components},(_,i)=>Math.sin(i*.31)*10**(i%20-10));
  for(let pair=0;pair<pairs;pair++)values.set([0,0,0,NaN,Infinity,-Infinity,3.4e38,1.4e-45],pair*channels*components);
  const original=values.slice(),c={count,pairs,channels,components,values};
  for(const q of ['amp','real','imag','phase'])for(const power of q==='amp'?[undefined,'linear','db']:[undefined])for(const conjugate of [false,true]){
   const lo=q==='amp'&&!power?1e-8:-10,hi=q==='amp'&&!power?1e8:10;
   const image=visibilityPixels(c,1,q,conjugate,power,[lo,hi],palette);
   for(let t=0;t<count;t++)for(let ch=0;ch<channels;ch++){
    const k=((t*pairs+1)*channels+ch)*components,re=values[k],im=components===1?0:values[k+1];
    let value=Number.isFinite(re)&&Number.isFinite(im)?power||q==='real'?re:q==='imag'?im:q==='phase'?re===0&&im===0?NaN:Math.atan2(im,re):components===3?values[k+2]:Math.hypot(re,im):NaN;
    if(power==='db')value=value>0?10*Math.log10(value):NaN;
    if(conjugate&&(q==='phase'||q==='imag'))value=-value;
    const log=q==='amp'&&!power,a=log?Math.log10(lo):lo,b=log?Math.log10(hi):hi;
    const expected=Number.isFinite(value)?palette[Math.round(Math.max(0,Math.min(1,((log?Math.log10(Math.max(lo,value)):value)-a)/(b-a)))*255)]:[29,35,43];
    assert.deepEqual([...image.slice((ch*count+t)*4,(ch*count+t)*4+4)],[...expected,255]);
   }
  }
  assert.deepEqual(values,original);
 }
});
