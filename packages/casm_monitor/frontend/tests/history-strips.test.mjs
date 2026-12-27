import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const lib=await import(tsModule(new URL('../src/lib/visibilityStrips.ts',import.meta.url)));
const {drawnChannels,historyKeep,historyPlan,lowerBound,movieOf,MovieScales,MovieStrips,rowPixels,rowSpectrum,viewEncodings,viewFormat,viewKind,widened,WindowMean,windowFirst}=
  await import(tsModule(new URL('../src/components/vis/historyStrips.ts',import.meta.url)));
const dt=137,C=5,P=2,LEVELS=255;

/** `buckets` saved buckets of 32 integrations in strips of 8, the sketch every
 * 4th integration of a bucket. A gap of an hour precedes the last bucket. */
function table({buckets=4,last=32}={}){
  const times=[],chunks=[],sketch={step:4,times:[],chunks:[]};
  for(let b=0;b<buckets;b++){
    const n=b===buckets-1?last:32,own=Array.from({length:n},(_,i)=>(32*b+i)*dt+(b===buckets-1?3600:0));
    for(let i=0;i<n;i+=8)chunks.push({first:times.length+i,count:Math.min(8,n-i),url:`/strip?bucket=${b}&row=${i}&format=3`,v:`f${b}.${i}`});
    const kept=own.filter((_,i)=>i%4===0);
    sketch.chunks.push({first:sketch.times.length,count:kept.length,url:`/strip?bucket=${b}&step=4&format=4`,v:`s${b}`});
    sketch.times.push(...kept);times.push(...own);
  }
  return {version:4,format:3,id:'m',inputs:[1,2],pairs:[[1,8],[2,8]],mode:'cross',times,integration_s:dt,freq_mhz:Array.from({length:C},(_,i)=>480-i),channel_width_mhz:1,
    chunks,sketch,movie:{id:'m',inputs:[],lst:times.map(()=>'01:00:00'),first_frame:8,data_first_frame:0,start:0,end:times.at(-1),window_s:20*dt}};
}
const LOG={amp:lib.codeTable(20,false,1,-200),power:lib.codeTable(100,false,1,0),real:lib.codeTable(20,true,1,-200)};
/** A strip of `rows` values value(pair, channel, row), as the codes of the server's steps. */
function strip(encoding,count,value){
  const cells=P*C*count,t=LOG[encoding]??LOG.real,s={encoding,pairs:P,channels:C,count,cells,bytes:cells*2};
  if(encoding==='phase'){
    s.bins8=new Uint8Array(cells);s.levels=LEVELS;
    for(let p=0,k=0;p<P;p++)for(let ch=0;ch<C;ch++)for(let r=0;r<count;r++,k++){const v=value(p,ch,r);s.bins8[k]=Number.isFinite(v)?Math.min(LEVELS-1,Math.floor((v/Math.PI+1)/2*LEVELS)):LEVELS;}
    return s;
  }
  s.codes=new Uint16Array(cells);s.tables=[t,t];
  for(let p=0,k=0;p<P;p++)for(let ch=0;ch<C;ch++)for(let r=0;r<count;r++,k++){
    const v=value(p,ch,r);
    s.codes[k]=!Number.isFinite(v)?0:v===0?1:2+Math.round((Math.log10(Math.abs(v))*t.factor-t.origin)/t.step)+(v<0?0x8000:0);
  }
  return s;
}
const cacheOf=()=>{const held=new Map();return {held,peek:u=>held.get(u)};};
const amp={mode:'cross',quantity:'amp',powerScale:'db',spectrum:false,mean:false};
const urls=list=>list.map(u=>u.replace('&encoding=amp',''));

test('a period table gives the movie once; an empty one or one without quick pictures is an error',()=>{
  const m=table(),movie=movieOf(m);
  assert.equal(movieOf(m),movie);assert.equal(movie.times,m.times);assert.equal(movie.strips,m);
  assert.throws(()=>movieOf({...m,times:[],movie:{...m.movie,lst:[]}}),/Empty visibility sequence/);
  assert.throws(()=>new MovieStrips({...m,sketch:undefined},'amp',3,cacheOf()),/without quick pictures/);
});

test('what a view reads: strips of its quantity, both parts for a mean phase, finer steps for one spectrum',()=>{
  const m=table();
  assert.deepEqual(viewEncodings(amp),['amp']);
  assert.deepEqual(viewEncodings({...amp,mode:'auto'}),['power']);
  assert.deepEqual(viewEncodings({...amp,quantity:'phase',spectrum:true}),['phase']);
  assert.deepEqual(viewEncodings({...amp,quantity:'phase',spectrum:true,mean:true}),['real','imag']);
  assert.deepEqual([viewFormat(amp,m),viewFormat({...amp,spectrum:true},m),viewFormat({...amp,spectrum:true,mean:true},m)],[3,2,3]);
  assert.equal(viewKind({...amp,mode:'auto'}),'db');assert.equal(viewKind({...amp,quantity:'imag'}),'signed');
});

test('the panel window follows saved times across a gap',()=>{
  const m=movieOf(table());
  assert.equal(lowerBound(m.times,m.times[5]-1),5);assert.equal(lowerBound(m.times,m.times[5]),5);
  assert.equal(windowFirst(m,40),20);
  // 20 integrations before the first one after the hour's gap: none of the older ones is that recent.
  assert.equal(windowFirst(m,96),96);assert.equal(windowFirst(m,95),75);
});

test('an integration is drawn from its bucket\'s sketch until its own strip is here',()=>{
  const cache=cacheOf(),s=new MovieStrips(table({last:13}),'amp',3,cache);
  assert.equal(s.at(37),undefined);assert.equal(s.pictured(1),false);
  const quick=strip('amp',8,()=>1),own=strip('amp',8,()=>2);
  cache.held.set(s.sketch[1],quick);
  assert.equal(s.pictured(1),true);
  assert.deepEqual([32,33,36,63].map(i=>s.at(i).row),[0,0,1,7]);
  assert.equal(s.at(37).strip,quick);assert.equal(s.at(37).full,false);
  cache.held.set(s.full[4],own);
  assert.deepEqual({...s.at(37)},{strip:own,row:5,full:true});assert.equal(s.at(40).strip,quick);
  // Every full strip of a bucket is a picture too.
  assert.deepEqual(s.chunks(3),[12,13]);assert.equal(s.pictured(3),false);
  cache.held.set(s.full[12],own);assert.equal(s.pictured(3),false);
  cache.held.set(s.full[13],own);assert.equal(s.pictured(3),true);
});

test('download turns: the window\'s picture, the pictures after it, the window in full from the cursor, then the runway',()=>{
  const cache=cacheOf(),s=new MovieStrips(table({buckets:20}),'amp',3,cache),index=5*32+3,first=index-40;
  const p=historyPlan([s],first,index,0,1,false);
  assert.deepEqual(p.sketch,[5,4,3].map(b=>s.sketch[b]));
  assert.deepEqual(p.next.slice(0,3),[6,7,8].map(b=>s.sketch[b]));assert.deepEqual(p.next.slice(-3),[2,1,0].map(b=>s.sketch[b]));
  assert.equal(new Set([...p.sketch,...p.next]).size,20);
  // Playing at 1x draws a strip of 8 in 8 s: six strips ahead, then the window backwards.
  assert.deepEqual(p.foreground.map(u=>s.full.indexOf(u)),[20,21,22,23,24,25,26,19,18,17,16,15]);
  assert.equal(p.background[0],s.full[27]);
  const fast=historyPlan([s],first,index,0,32,false);
  assert.ok(fast.foreground.length>p.foreground.length,'a faster movie reads further ahead');
  const all=[...fast.sketch,...fast.next,...fast.foreground,...fast.background];assert.equal(new Set(all).size,all.length);
  // What is here is not asked for again; a bucket held in full needs no sketch.
  cache.held.set(s.sketch[5],1);cache.held.set(s.full[20],1);for(let k=16;k<20;k++)cache.held.set(s.full[k],1);
  const rest=historyPlan([s],first,index,0,1,false);
  assert.deepEqual(rest.sketch,[s.sketch[3]]);assert.deepEqual(rest.foreground.map(u=>s.full.indexOf(u)),[21,22,23,24,25,26,15]);
});

test('a single spectrum waits for its own strip only, then the ones a step needs',()=>{
  const s=new MovieStrips(table(),'amp',2,cacheOf()),p=historyPlan([s],35,35,8,1,true);
  assert.deepEqual(urls(p.sketch),['/strip?bucket=1&row=0&format=2']);
  assert.deepEqual(p.next.slice(0,2),[s.full[5],s.full[6]]);
  assert.deepEqual(p.next.slice(2),[s.sketch[1],s.sketch[2],s.sketch[3],s.sketch[0]]);
});

test('kept strips: every sketch, the window and what plays next',()=>{
  const s=new MovieStrips(table({buckets:40}),'amp',3,cacheOf()),keep=historyKeep([s],320,360,1);
  assert.ok(s.sketch.every(u=>keep.has(u)));
  assert.equal(keep.has(s.full[39]),false);assert.equal(keep.has(s.full[40]),true);assert.equal(keep.has(s.full[45+86]),true);assert.equal(keep.has(s.full[45+87]),false);
});

/** Percentile with numpy's linear interpolation. */
const percentile=(v,q)=>{const a=[...v].sort((x,y)=>x-y),r=(a.length-1)*q/100,i=Math.floor(r);return a[i]+(a[Math.min(i+1,a.length-1)]-a[i])*(r-i);};
const noise=(p,ch,r)=>{const x=Math.sin(p*91+ch*37.7+r*12.9898)*43758.5453;return x-Math.floor(x);};

test('colour limits are the 2nd and 98th percentiles of every counted integration within a colour step',()=>{
  const kinds={amp:['amp',(...a)=>1+40*noise(...a)],db:['power',(...a)=>1e4*(1+20*noise(...a))],signed:['real',(...a)=>100*(noise(...a)-.5)],linear:['power',(...a)=>1e4*(1+20*noise(...a))]};
  for(const [kind,[encoding,value]] of Object.entries(kinds)){
    const scales=new MovieScales(P),values=[[],[]];
    for(let n=0;n<30;n++){
      const s=strip(encoding,8,(p,ch,r)=>value(p,ch,r+8*n));
      for(let p=0;p<P;p++)for(let ch=0;ch<C;ch++)for(let r=0;r<8;r++)values[p].push(value(p,ch,r+8*n));
      scales.add(`s${n}`,s);scales.add(`s${n}`,s);
    }
    assert.equal(scales.strips,30);
    for(let p=0;p<P;p++){
      const [lo,hi]=scales.dynamic(p,kind),v=kind==='db'?values[p].map(x=>10*Math.log10(x)):kind==='signed'?values[p].map(Math.abs):values[p];
      const near=(a,b)=>kind==='db'?Math.abs(a-b)<=.1:Math.abs(20*Math.log10(a/b))<=.5;
      assert.ok(near(hi,percentile(v,98)),`${kind} high ${hi} for ${percentile(v,98)}`);
      if(kind==='signed')assert.equal(lo,-hi);else assert.ok(near(lo,percentile(v,2)),`${kind} low ${lo} for ${percentile(v,2)}`);
    }
  }
});

test('phase strips count as seen: their fixed limits become final',()=>{
  const scales=new MovieScales(P);
  scales.add('a',strip('phase',8,()=>1));
  assert.equal(scales.strips,1);assert.ok(scales.has('a'));
  assert.deepEqual(scales.dynamic(0,'phase'),[-Math.PI,Math.PI]);assert.deepEqual(scales.spectrum(0,'phase',false),[-Math.PI,Math.PI]);
});

test('missing data and zeros leave usable limits; linear power counts negative values',()=>{
  const none=new MovieScales(P);none.add('a',strip('amp',8,()=>NaN));
  assert.deepEqual(none.dynamic(0,'amp'),[1,10]);assert.deepEqual(none.spectrum(0,'amp',true),[1,10]);
  const both=new MovieScales(P);both.add('a',strip('real',8,(p,ch,r)=>r<4?-10:20));
  const [lo,hi]=both.dynamic(0,'linear');assert.ok(Math.abs(lo+10)<.2&&Math.abs(hi-20)<.5,`${lo} ${hi}`);
});

test('an axis holds the extremes and widens for a line that passes them',()=>{
  const scales=new MovieScales(P);scales.add('a',strip('amp',8,(p,ch,r)=>r===3?200:10));
  const [lo,hi]=scales.spectrum(0,'amp',true);assert.ok(lo<10&&lo>8&&hi>200&&hi<225,`${lo} ${hi}`);
  const range=[1,10];
  assert.equal(widened(range,new Float32Array([2,NaN,9]),'amp',false),range);
  assert.ok(widened(range,new Float32Array([2,30]),'amp',true)[1]>30);assert.equal(widened(range,new Float32Array([2,30]),'amp',true)[0],1);
  assert.deepEqual(widened([-1,1],new Float32Array([-4,2]),'signed',false),[-4.2,4.2]);
  assert.equal(widened(range,new Float32Array([NaN]),'amp',false),range);
  assert.ok(widened(null,new Float32Array([5,6]),'amp',true)[0]>0);
});

test('a spectrum has every channel of its integration; no data stays a gap',()=>{
  const s=strip('real',8,(p,ch,r)=>ch===2?NaN:(ch+1)*(r%2?-1:1)*(p+1)),v=rowSpectrum({strip:s,row:3},1);
  assert.equal(v.length,C);assert.ok(Number.isNaN(v[2]));
  [0,1,3,4].forEach(ch=>assert.ok(Math.abs(v[ch]/(-2*(ch+1))-1)<.12));
  const phase=rowSpectrum({strip:strip('phase',8,(p,ch)=>ch===1?NaN:-3+ch),row:0},0);
  assert.ok(Number.isNaN(phase[1]));assert.ok(Math.abs(phase[4]-1)<=2*Math.PI/LEVELS);
  assert.equal(rowSpectrum(undefined,0),null);
});

test('drawn channels: every one when there is room, else evenly spaced',()=>{
  assert.deepEqual([...drawnChannels(5,5)],[0,1,2,3,4]);
  assert.deepEqual([...drawnChannels(5,10)],[0,0,1,1,2,2,3,3,4,4]);
  assert.deepEqual([...drawnChannels(3072,3)],[512,1536,2560]);
});

test('pixels have the colours of the live waterfall; a missing row is loading; a swapped pair is conjugate',()=>{
  const n=256,colours=Uint32Array.from({length:n+2},(_,i)=>i),channels=drawnChannels(C,C),paint=(rows,kind,limits,conjugate,words=colours)=>{
    const out=new Uint32Array(rows.length*C);rowPixels(rows,1,channels,kind,limits,words,conjugate,out);return out;};
  const s=strip('amp',8,(p,ch,r)=>ch===4?NaN:1+ch*3+r),bin=lib.valueBin('amp',[1,20],n);
  const out=paint([{strip:s,row:2},undefined],'amp',[1,20],false);
  for(let ch=0;ch<C;ch++){assert.equal(out[ch*2],ch===4?n:bin(s.tables[1].values[s.codes[(C+ch)*8+2]]));assert.equal(out[ch*2+1],n+1);}
  const im=strip('imag',8,(p,ch)=>ch-2),signed=lib.valueBin('signed',[-3,3],n);
  const plain=paint([{strip:im,row:0}],'signed',[-3,3],false),swapped=paint([{strip:im,row:0}],'signed',[-3,3],true);
  for(let ch=0;ch<C;ch++){const v=im.tables[1].values[im.codes[(C+ch)*8]];assert.equal(plain[ch],signed(v));assert.equal(swapped[ch],signed(v===0?0:-v));}
  const words=Uint32Array.from({length:512},(_,i)=>i),turn=strip('phase',8,(p,ch)=>ch===3?NaN:(ch-2)/2),a=paint([{strip:turn,row:0}],'phase',[-Math.PI,Math.PI],false,words),b=paint([{strip:turn,row:0}],'phase',[-Math.PI,Math.PI],true,words);
  for(let ch=0;ch<C;ch++)ch===3?assert.deepEqual([a[ch],b[ch]],[510,510]):assert.ok(Math.abs(a[ch]+b[ch]-510)<=1,`${a[ch]} ${b[ch]}`);
});

test('window averages follow the window, skip missing data and take full strips for sketched integrations',()=>{
  const value=(p,ch,i)=>ch===1&&i%3===0?NaN:(i%2?-1:1)*(1+i%7+ch+p),rows=new Map();
  for(let k=0;k<8;k++){const s=strip('real',8,(p,ch,r)=>value(p,ch,8*k+r));for(let r=0;r<8;r++)rows.set(8*k+r,{strip:s,row:r,full:true});}
  const mean=new WindowMean(P,C),check=(a,b,at=i=>rows.get(i))=>{
    mean.update(a,b,at);
    for(let p=0;p<P;p++)for(let ch=0;ch<C;ch++){
      let sum=0,n=0;for(let i=a;i<=b;i++){const r=at(i),x=r&&rowSpectrum(r,p)[ch];if(r&&x===x){sum+=x;n++;}}
      const got=mean.spectrum(p)[ch];n?assert.ok(Math.abs(got-sum/n)<1e-4,`${a}-${b} pair ${p} channel ${ch}: ${got} for ${sum/n}`):assert.ok(Number.isNaN(got));
    }
  };
  check(0,20);check(1,21);check(30,50);check(29,49);
  check(10,30,i=>i<16?undefined:rows.get(i));
  const quick=i=>rows.get(i-i%4);
  check(10,30,quick);check(10,30);
});
