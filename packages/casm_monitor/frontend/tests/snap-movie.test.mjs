import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const load=name=>import(tsModule(new URL(`../src/${name}.ts`,import.meta.url)));
const {decodeSteps,CHANNELS}=await load('lib/snapSteps');
const {snapMovie,moviePlan,readHere,readsAhead,BLOCK_S,BLOCK_READS}=await load('components/snapMovie');
const {traceSpans,drawTrace}=await load('components/snapTrace');
const {PlaybackCache,PlaybackLoader}=await load('lib/playbackBuffer');
const tick=()=>new Promise(r=>setTimeout(r,0));

// Written by the server's encoder; tests/test_spectrum_codes.py checks that it still writes the same.
const {reply}=JSON.parse(readFileSync(new URL('./snap-steps.json',import.meta.url)));
const saved=()=>new Uint8Array(Buffer.from(reply,'base64')).buffer,INPUTS=['a/6','b/0'];

test('played spectra keep every channel within half a step, missing values and board times',()=>{
  const reads=decodeSteps(saved(),INPUTS),shift=[[0,null],[1,-7]];
  assert.deepEqual(reads.frames.map(f=>f.ids),[[0],[1]]);assert.equal(reads.frames[1].boards[1].ts,3);
  for(const frame of [0,1])for(const input of [0,1]){
    const out=reads.spectrum(frame,input);
    if(shift[frame][input]===null){assert.equal(out,null,'no read, no spectrum');continue;}
    assert.equal(out.length,CHANNELS);
    for(let i=0;i<CHANNELS;i++){
      const db=-60+20*Math.sin(i/300)+(i%500?0:30)+shift[frame][input];
      if(i>=10&&i<13)assert.ok(Number.isNaN(out[i]));else assert.ok(Math.abs(out[i]-db)<=.0256,`${frame} ${input} ${i}: ${out[i]} for ${db}`);
    }
  }
});
test('a cut, damaged or foreign reply is refused',()=>{
  const whole=saved();
  for(const n of [0,3,100,whole.byteLength-1])assert.throws(()=>decodeSteps(whole.slice(0,n),INPUTS));
  assert.throws(()=>decodeSteps(whole,['b/0','a/6']),/do not match/);
  const damaged=saved();new Uint8Array(damaged)[damaged.byteLength-1]=255;
  assert.throws(()=>decodeSteps(damaged,INPUTS),/Damaged/);
});

const at=(start,id)=>({ids:[id],at:start+20,start,end:start+30});
const DAY=20*86400,reads=[0,900,1800,2700,3600,5400,5500,5600,5700,5800].map((t,i)=>at(DAY+t,i+1));
test('periods of one selection ask for the same blocks of saved reads',()=>{
  const m=snapMovie(reads,INPUTS),later=snapMovie(reads.slice(2),INPUTS);
  assert.deepEqual(m.blocks.map(b=>b.count),[2,2,1,4,1]);assert.equal(BLOCK_S,1800);assert.equal(BLOCK_READS,4);
  assert.deepEqual(later.blocks.map(b=>b.url),m.blocks.slice(1).map(b=>b.url));
  const asked=new URL(m.blocks[1].url,'http://page').searchParams;
  assert.deepEqual([asked.get('frames'),asked.get('inputs'),asked.get('steps')],['3;4','a/6,b/0','true']);
  assert.equal(new URL(m.single(4),'http://page').searchParams.get('frames'),'5');
});
test('a place that is not here gets its read alone, then what comes next, then what was before',()=>{
  const m=snapMovie(reads,INPUTS),held=new Set(),here=url=>held.has(url),all=1e9;
  assert.deepEqual(moviePlan(m,5,here,all),[m.single(5)]);
  held.add(m.single(5));
  assert.deepEqual(moviePlan(m,5,here,all),[3,4,2,1,0].map(i=>m.blocks[i].url));
  assert.equal(readsAhead(m,5,here),0);
  held.add(m.blocks[3].url);assert.equal(readsAhead(m,5,here),3);assert.ok(readHere(m,8,here));assert.ok(!readHere(m,9,here));
  // Room for six reads: the block at the picture and the next ones go first.
  assert.deepEqual(moviePlan(m,5,here,6*2*CHANNELS),[3,4,2].map(i=>m.blocks[i].url));
  assert.deepEqual(moviePlan(snapMovie([],INPUTS),0,here,all),[]);
});
test('a loader asks for its limit before each download: a page in the way holds it back',async()=>{
  const cache=new PlaybackCache(100),calls=[],open=[];let limit=0;
  const loader=new PlaybackLoader(cache,key=>{calls.push(key);return new Promise(done=>open.push(()=>done({value:key,bytes:1})));},()=>{},()=>limit);
  loader.plan(['0','1','2','3']);assert.deepEqual(calls,[]);
  limit=1;loader.pump();assert.deepEqual(calls,['0']);
  open.shift()();await tick();assert.deepEqual(calls,['0','1']);
  limit=3;loader.pump();assert.deepEqual(calls,['0','1','2','3']);loader.stop();
});

test('bars cover the line in every pixel column: peaks stay, gaps stay open',()=>{
  const n=4096,x=Float64Array.from({length:n},(_,i)=>i*100/n),y=Float64Array.from({length:n},(_,i)=>50+Math.sin(i/90)*5);
  y[1000]=3;y[3000]=97;for(let i=2000;i<2200;i++)y[i]=NaN;
  const bars=traceSpans(x,y),of=c=>bars.filter(b=>b.x===c);
  assert.equal(Math.min(...bars.map(b=>b.top)),3);assert.equal(Math.max(...bars.map(b=>b.bottom)),97);
  for(let i=0;i<n;i++)if(y[i]===y[i])assert.ok(of(Math.floor(x[i])).some(b=>b.top<=y[i]&&y[i]<=b.bottom),`channel ${i}`);
  assert.equal(of(50).length,0,'no bar where every channel is missing');
  // Neighbouring bars touch where the line goes on.
  for(let k=1;k<bars.length;k++)if(bars[k].x===bars[k-1].x+1)assert.ok(bars[k].top<=bars[k-1].bottom+1e-9&&bars[k-1].top<=bars[k].bottom+1e-9);
  const back=traceSpans(Float64Array.from(x).reverse(),Float64Array.from(y).reverse()),box=b=>[b.x,b.top.toFixed(6),b.bottom.toFixed(6)].join();
  assert.deepEqual(new Set(back.map(box)),new Set(bars.map(box)),'falling frequency gives the same picture');
});
test('narrow plots draw bars, wide ones the line through every channel',()=>{
  const g=()=>{const log={bars:0,points:0,starts:0};return {log,save(){},restore(){},beginPath(){},rect(){},clip(){},stroke(){},fillRect(){log.bars++;},lineTo(){log.points++;},moveTo(){log.points++;log.starts++;}};};
  const n=4096,line=w=>Float64Array.from({length:n},(_,i)=>i*w/n),y=new Float64Array(n).fill(10);y[7]=NaN;
  const narrow=g(),wide=g(),box=w=>({left:0,right:w,top:0,bottom:20});
  drawTrace(narrow,line(180),y,box(180),1,'#000');assert.ok(narrow.log.bars>=180&&narrow.log.bars<=181);assert.equal(narrow.log.points,0);
  drawTrace(wide,line(3000),y,box(3000),1,'#000');assert.equal(wide.log.points,n-1);assert.equal(wide.log.starts,2);
});
