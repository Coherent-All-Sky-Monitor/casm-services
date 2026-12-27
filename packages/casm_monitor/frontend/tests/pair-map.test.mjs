import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const map=await import(tsModule(new URL('../src/lib/pairMap.ts',import.meta.url)));
const {PairMapStore,JOB_SAMPLES,JOBS_AT_ONCE,meanStep,MEAN_INTEGRATIONS}=await import(tsModule(new URL('../src/lib/pairMapStore.ts',import.meta.url)));
const draw=await import(tsModule(new URL('../src/components/vis/pairMapDraw.ts',import.meta.url)));
// Written by the server's coder (scripts/make_pair_map_fixtures.py); tests/test_pair_map.py checks that it still writes the same.
const fixtures=JSON.parse(readFileSync(new URL('./pair-map-fixtures.json',import.meta.url),'utf8'));
const DT=137.438953472;

test('server blocks decode to the saved values within half a step, zero and missing exactly',()=>{
  const ids=fixtures.pairs.map(([i,j])=>map.pairId(i,j)),starts=new Map(fixtures.at.map(([obs],k)=>[obs,1000+k*50000]));
  for(const {quantity,format,body} of fixtures.blocks){
    const buffer=Uint8Array.from(Buffer.from(body,'base64')).buffer,s=map.decodeBlock(buffer,ids,starts,DT,1),name=`${quantity} ${format}`;
    assert.deepEqual([...s.channels],fixtures.channels);assert.deepEqual([...s.times],[1000+64*DT,1000+128*DT,51000]);
    const size=new DataView(buffer).getUint32(0,true),head=JSON.parse(Buffer.from(buffer,4,size));
    fixtures.values[quantity].forEach((v,k)=>{
      const got=map.valueOf(quantity,s.data[k],false),pair=Math.floor(k/s.stride);
      if(v===null){assert.equal(got,null,`${name} ${k}`);return;}
      if(quantity==='phase'){assert.ok(Math.abs(got-v)<=Math.PI/head.levels+2*Math.PI/map.PHASE_BINS+1e-6,`${name} ${k}: ${got} for ${v}`);return;}
      if(!v){assert.equal(Math.abs(got),0,`${name} ${k}`);return;}
      assert.equal(Math.sign(got),Math.sign(v),`${name} ${k}`);
      assert.ok(Math.abs(20*Math.log10(got/v))<=head.steps[pair?0:1]/2+1e-4,`${name} ${k}: ${got} for ${v}`);
      assert.equal(map.valueOf(quantity,s.data[k],true),quantity==='imag'?-got:got);
    });
    assert.throws(()=>map.decodeBlock(buffer.slice(0,buffer.byteLength-1),ids,starts,DT,1),/do not match/);
    assert.throws(()=>map.decodeBlock(buffer,ids.slice(1),starts,DT,1),/do not match/);
  }
});

test('pairs are named by short ranges, lower packet input first',()=>{
  assert.equal(map.pairsText([[0,0],[0,1],[0,2],[0,7],[2,5]].map(([i,j])=>map.pairId(i,j))),'0:0-2.7;2:5');
  assert.equal(map.pairId(9,4),map.pairId(4,9));assert.deepEqual(map.pairOf(map.pairId(9,4)),[4,9]);
});

test('every integration is on one grid only',()=>{
  const seen=new Map();
  for(let b=0;b<=map.TOP_LEVEL;b++){const {first,step}=map.gridStart(1000,b);assert.ok(first>=1000);for(let n=first;n<1400;n+=step)seen.set(n,(seen.get(n)??0)+1);}
  assert.equal(seen.size,400);assert.ok([...seen.values()].every(k=>k===1));
});

test('what is missing and what is here add up, in any order of downloads',()=>{
  let seed=7;const random=n=>(seed=seed*16807%2147483647)%n;
  for(let run=0;run<200;run++){
    let have;const truth=Array(60).fill(null);
    for(let k=0;k<8;k++){
      const from=random(60),to=Math.min(59,from+random(25)),a=random(4);
      const parts=map.missingParts(have,from,to,a),want=[];
      for(let n=from;n<=to;n++)if(truth[n]===null||truth[n]>a)want.push([n,truth[n]]);
      assert.deepEqual(parts.flatMap(p=>Array.from({length:p.to-p.from+1},(_,i)=>[p.from+i,p.have])),want);
      for(const p of parts){have=map.covered(have,{from:p.from,to:p.to,a});for(let n=p.from;n<=p.to;n++)truth[n]=a;}
      for(let i=1;i<(have?.length??0);i++)assert.ok(have[i-1].to<have[i].from);
    }
  }
});

// -- downloads -----------------------------------------------------------------
const OBS=['a','b'],STARTS=[1e6,1e6+300*DT];
/** Observation a: 0 to 249 without 100 to 104; b: 0 to 99. */
const table=(last=99,inputs=[0,1,2,3])=>({version:1,inputs,segments:[{obs:'a',start:STARTS[0],n:Array.from({length:250},(_,n)=>n).filter(n=>n<100||n>104)},
  {obs:'b',start:STARTS[1],n:Array.from({length:last+1},(_,n)=>n)}],end:STARTS[1]+last*DT,window_start:STARTS[0],hours:24,integration_s:DT,channels:3072,freq_top_mhz:484.375,channel_width_mhz:.030517578125});
const idsOf=inputs=>inputs.flatMap((i,k)=>inputs.slice(k).map(j=>map.pairId(i,j)));
const codeAt=(id,c,o,n)=>2+(id*31+c*7+o*1009+n*13)%9000;
/** The server: refuses what the real one refuses, and answers with `codeAt`. */
function answer(t,text){
  const q=new URL(text,'http://page').searchParams,num=k=>Number(q.get(k)??0),channels=[],at=[];
  if(!q.getAll('at').length)throw new Error('HTTP 400: Name 1 to 16 ranges of integrations');
  for(let c=num('first');c<num('stop');c++)if(c%num('step')===num('offset')%num('step')&&!(num('skip')&&c%num('skip')===num('offset')%num('skip')))channels.push(c);
  if(!channels.length)throw new Error('HTTP 400: No channel in this range');
  for(const part of q.getAll('at')){
    const [obs,...f]=part.split('~'),[first,stop,step]=f.map(Number);if(!(first<stop&&step>=1))throw new Error('HTTP 400: Name the integrations as obs~first~stop~step');
    const saved=new Set(t.segments.find(s=>s.obs===obs).n),n=[];for(let k=first;k<stop;k+=step)if(saved.has(k))n.push(k);
    if(n.length)at.push([obs,n]);
  }
  if(!at.length)throw new Error('HTTP 410: gone');
  const pairs=q.get('pairs').split(';').flatMap(row=>{const [i,cols]=row.split(':');return cols.split('.').flatMap(s=>{const [a,b=a]=s.split('-').map(Number);return Array.from({length:b-a+1},(_,k)=>map.pairId(+i,a+k));});});
  const mean=q.get('statistic')==='mean',times=at.flatMap(([obs,n])=>n.map(k=>[OBS.indexOf(obs),k])),T=mean?1:times.length,count=pairs.length*channels.length*T,raw=new Uint8Array(2*count);
  pairs.forEach((id,p)=>{let above=0;channels.forEach((c,m)=>{let before=above;for(let k=0;k<T;k++){
    const v=codeAt(id,c,...times[mean?times.length-1:k]);let d=v-before&0xffff;if(d>0x7fff)d-=0x10000;const z=(d<<1^d>>31)&0xffff,i=(p*channels.length+m)*T+k;
    raw[i]=z>>8;raw[count+i]=z&255;before=v;if(!k)above=v;
  }});});
  let head=JSON.stringify({version:1,code:'log16',layout:'pair,channel,time',shape:[pairs.length,channels.length,T],channels,at,steps:[.025,.025],signed:false,...(mean?{integrations:times.length}:{})});
  head+=' '.repeat((4-head.length%4)%4);const out=new Uint8Array(4+head.length+raw.length);new DataView(out.buffer).setUint32(0,head.length,true);out.set(Buffer.from(head),4);out.set(raw,4+head.length);
  return {buffer:out.buffer,samples:count};
}
/** A store whose downloads finish one by one, oldest first. */
function open(family={}){
  const log=[],waiting=[];let failing=0;
  const store=new PairMapStore('/block',{quantity:'amp',reference:'raw',first:0,stop:3072,mean:false,...family},(url,signal)=>new Promise((ok,no)=>{log.push(url);waiting.push({url,ok,no});signal.addEventListener('abort',()=>no(new Error('aborted')));}));
  const step=async t=>{const j=waiting.shift();if(!j)return false;
    if(failing){failing--;j.no(new Error('HTTP 502'));}else{let a;try{a=answer(t,j.url);}catch(e){assert.fail(`${e.message}: ${j.url}`);}assert.ok(a.samples<=JOB_SAMPLES*1.05,`${a.samples} samples`);j.ok(a.buffer);}
    await new Promise(r=>setImmediate(r));return true;};
  return {store,log,waiting,step,fail:n=>{failing=n;},finish:async t=>{while(await step(t))assert.ok(waiting.length<=JOBS_AT_ONCE);}};
}
/** Each sample a pair has, once. */
function samplesOf(store,id){
  const seen=new Map();
  for(const s of store.sheetsOf(id)){const base=s.slots.get(id)*s.stride,T=s.times.length;
    s.channels.forEach((c,m)=>s.times.forEach((t,k)=>{const key=`${c} ${Math.round((t-1e6)/DT)}`;assert.ok(!seen.has(key),`${key} twice`);seen.set(key,s.data[base+m*T+k]);}));}
  return seen;
}
const expected=(t,id,a,b)=>new Map(t.segments.flatMap((s,o)=>s.n.filter(n=>n%2**b===0).flatMap(n=>{const out=[];for(let c=85%2**a;c<3072;c+=2**a)out.push([`${c} ${o*300+n}`,codeAt(id,c,o,n)]);return out;})));

test('a view downloads each wanted sample once, and zooming in adds only the finer ones',async()=>{
  const t=table(),ids=idsOf(t.inputs),{store,log,finish}=open(),view={table:t,from:STARTS[0],to:t.end,ids,newest:false};
  for(const [a,b] of [[9,4],[8,2],[6,0]]){
    store.ask({...view,a,b});await finish(t);
    for(const id of ids)assert.deepEqual(new Map([...samplesOf(store,id)].sort()),new Map([...expected(t,id,a,b)].sort()));
    assert.equal(store.busy,false);assert.equal(store.error,'');
  }
  assert.equal(new Set(log).size,log.length);
  const before=log.length;store.ask({...view,a:8,b:1});await finish(t);assert.equal(log.length,before,'a coarser view has everything');
});

test('a period that moves a little asks only for samples that exist',async()=>{
  const t=table(),ids=idsOf(t.inputs),{store,finish}=open();
  // A piece between two integrations of a coarse grid holds none: no request may name it.
  for(let k=0;k<60;k++){store.ask({table:t,from:STARTS[0]+k*DT,to:STARTS[0]+(140+k)*DT,ids,a:8,b:3,newest:false});await finish(t);}
  assert.equal(store.error,'');
  const have=samplesOf(store,ids[0]);
  for(let n=0;n<200;n+=8)assert.equal(have.has(`85 ${n}`),n<100||n>104,`integration ${n}`);
});

test('the first picture has the link for itself and is ready once every pair has it',async()=>{
  const t=table(),ids=idsOf(t.inputs),{store,log,waiting,step,finish}=open();
  store.ask({table:t,from:STARTS[0],to:t.end,ids,a:5,b:0,newest:false});
  assert.equal(log.length,1);assert.equal(store.ready,false);
  await step(t);assert.equal(store.ready,true);assert.equal(waiting.length,JOBS_AT_ONCE);
  assert.ok(ids.every(id=>samplesOf(store,id).size>0));await finish(t);
});

test('a new integration is the only new download, and joins what is here',async()=>{
  let t=table(98);const ids=idsOf(t.inputs),{store,log,finish}=open(),ask=()=>store.ask({table:t,from:STARTS[0],to:t.end,ids,a:7,b:0,newest:false});
  ask();await finish(t);const sheets=store.sheetsOf(ids[0]).length,before=log.length;
  t=table(99);ask();await finish(t);
  assert.deepEqual(new URL(log.at(-1),'http://page').searchParams.getAll('at'),['b~99~100~2']);assert.equal(log.length,before+1);
  assert.equal(store.sheetsOf(ids[0]).length,sheets);assert.equal(samplesOf(store,ids[0]).size,expected(t,ids[0],7,0).size);
});

test('the latest spectrum comes from what the waterfalls have',async()=>{
  const t=table(),ids=idsOf(t.inputs),{store,log,finish}=open(),view={table:t,from:STARTS[0],to:t.end,ids,a:6};
  store.ask({...view,b:0,newest:false});await finish(t);const before=log.length;
  store.ask({...view,b:0,newest:true});await finish(t);assert.equal(log.length,before);
  const s=map.spectrumSource(store.sheetsOf(ids[1]),false,t.end);assert.equal(s.time,t.end);assert.equal(s.channels.length,48);
  store.ask({...view,a:4,b:0,newest:true});await finish(t);
  assert.equal(map.spectrumSource(store.sheetsOf(ids[1]),false,t.end).channels.length,192);
  assert.equal(map.spectrumSource(store.sheetsOf(ids[1]),false,t.end,64).channels.length,48,'other cells still have the coarser grid only');
});

test('a window mean is one request of at most 40 integrations',async()=>{
  const t=table(),ids=idsOf(t.inputs),{store,log,finish}=open({mean:true}),recorded=t.segments.reduce((k,s)=>k+s.n.length,0),b=meanStep(recorded);
  assert.ok(recorded/2**b<=MEAN_INTEGRATIONS);
  store.ask({table:t,from:STARTS[0],to:t.end,ids,a:4,b,newest:false});await finish(t);
  assert.equal(log.length,1);const s=map.spectrumSource(store.sheetsOf(ids[0]),true,t.end);
  assert.ok(s.integrations>0&&s.integrations<=MEAN_INTEGRATIONS);assert.equal(s.channels.length,192);
});

test('a failed download is asked for again, and what it would have brought stays missing',async ctx=>{
  const later=[],real=globalThis.setTimeout;globalThis.setTimeout=(f,ms)=>later.push([ms,f]);ctx.after(()=>{globalThis.setTimeout=real;});
  const t=table(),ids=idsOf(t.inputs),{store,log,fail,step,finish}=open();
  fail(1);store.ask({table:t,from:STARTS[0],to:t.end,ids,a:6,b:0,newest:false});await step(t);
  assert.equal(store.error,'HTTP 502');assert.equal(store.ready,false);assert.equal(log.length,1);
  assert.equal(later.length,1);assert.equal(later[0][0],2000);later[0][1]();assert.equal(log.length,2);assert.equal(log[1],log[0]);
  await step(t);fail(3);for(let k=0;k<3;k++)await step(t);
  assert.equal(later.length,2,'three requests that fail together wait once');later[1][1]();
  await finish(t);assert.equal(store.error,'');assert.equal(samplesOf(store,ids[0]).size,expected(t,ids[0],6,0).size);
});

// -- pixels ----------------------------------------------------------------------
const sheet=(id,channels,times,mean=false)=>({id,data:new Uint16Array(channels.length*times.length).fill(5),channels:Int32Array.from(channels),times:Float64Array.from(times),slots:new Map([[1,0]]),stride:channels.length*times.length,used:0,mean});

test('a pixel shows the nearest saved sample; a gap and a part still loading are told apart',()=>{
  const saved=Array.from({length:200},(_,n)=>n*10).filter(t=>t<500||t>=600),s=sheet(1,[21,85,149,213],[0,320,640]);
  const look=map.cellLookup([s],{t0:0,t1:2000,c0:0,c1:256,integration:10},saved,200,4),at=(x,y)=>[look.sheet[y*200+x],look.offset[y*200+x]];
  assert.deepEqual(at(0,0),[1,0]);assert.deepEqual(at(33,1),[1,3+1]);assert.deepEqual(at(70,3),[1,3*3+2]);
  assert.equal(look.sheet[55],255,'nothing was saved then');
  assert.equal(look.sheet[199],0,'the nearest sample here is of another part of the period');
  const part=map.cellLookup([s],{t0:0,t1:2000,c0:0,c1:256,integration:10},saved,200,4,30,40,1,3);
  for(let y=0;y<2;y++)for(let x=0;x<10;x++)assert.deepEqual([part.sheet[y*10+x],part.offset[y*10+x]],at(30+x,1+y));
});

test('the step of a cell keeps most of a sample per pixel',()=>{
  assert.equal(map.stepFor(3072,3072,9),0);assert.equal(map.stepFor(3072,8,9),9);
  for(const pixels of [10,33,100,700])assert.ok(3072/2**map.stepFor(3072,pixels,9)>=.7*pixels);
});

test('a zoomed view always has pairs, and zooming holds the point under the pointer',()=>{
  for(const [x,y] of [[0,1e5],[1e5,0],[0,0],[3000,5000]]){
    const f=draw.frameOf(84,1000,700,{zoom:12,x,y});assert.ok(draw.cellsOn(f,1).length>0);assert.ok(f.x>=0&&f.x<=f.cw*84-1000+1e-6&&f.y>=0&&f.y<=f.ch*84-700+1e-6);
    assert.ok(draw.cellsOn(f,1).every(c=>c.col>=c.row));
  }
  const place={zoom:4,x:2000,y:300},f=draw.frameOf(84,1000,700,place),next=draw.zoomAt(f,place,2,600,200,100),g=draw.frameOf(84,1000,700,next);
  assert.ok(Math.abs((f.x+600)/f.cw-(g.x+600)/g.cw)<1e-9&&Math.abs((f.y+200)/f.ch-(g.y+200)/g.ch)<1e-9);
  assert.equal(draw.cellAt(draw.frameOf(84,840,840,{zoom:1,x:0,y:0}),5,835),null,'the lower half is empty');
  assert.deepEqual(draw.cellAt(draw.frameOf(84,840,840,{zoom:1,x:0,y:0}),835,5),{row:0,col:83});
});

test('axis values are round and as many as fit',()=>{
  assert.deepEqual(draw.roundTicks(-7.4,13.2,5),[-5,0,5,10]);assert.deepEqual(draw.roundTicks(390.6,484.4,3),[400,450]);
  assert.deepEqual(draw.roundTicks(0,1,0),[]);assert.deepEqual(draw.roundTicks(1,1,4),[]);
});
