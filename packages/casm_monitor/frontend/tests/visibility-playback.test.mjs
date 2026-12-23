import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
let source=readFileSync(new URL('../src/components/vis/visibilityPlaybackModel.ts',import.meta.url),'utf8');
const floatsSource=readFileSync(new URL('../src/lib/movieFloats.ts',import.meta.url),'utf8');
const floatsJS=ts.transpileModule(floatsSource,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}}).outputText;
source=source.replace(/from '[^']*lib\/movieFloats'/,"from 'data:text/javascript;base64,"+Buffer.from(floatsJS).toString('base64')+"'");
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}}).outputText;
const {lowerBound,windowFirst,component,chunkValue,RollingSpectra,decodeVisibilityChunk,movieOrder,VISIBILITY_SPEEDS,visibilityCompactColumns,visibilityDuration,framePlan,MOVIE_BUFFER_BYTES,sharedSpectrumRange,containingMovie,chunkAt,chunkBytes,RenewalBudget,manifestSource,RENEWAL_DELAYS,CHUNK_CONCURRENCY}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
/** Chunk table with the given integration counts, in time order. */
const table=counts=>{let first=0;return counts.map((count,k)=>{const c={first,count,url:`/c?bucket=${k}`,v:`v${k}`};first+=count;return c;});};
/** Uniform 32-integration chunks, as a full-bucket history would have. */
const uniform=n=>table(Array.from({length:Math.ceil(n/32)},(_,k)=>Math.min(32,n-32*k)));
/** First frames of planned chunk indices. */
const firsts=(m,list)=>list.map(k=>m.chunks[k].first);

test('shared auto-power limits contain all antenna levels without normalizing them',()=>{
  const ranges=[[10,100],[1000,10000],[2,20]];
  assert.deepEqual(sharedSpectrumRange(ranges),[2,10000]);
  assert.deepEqual(ranges,[[10,100],[1000,10000],[2,20]]);
  assert.deepEqual(sharedSpectrumRange([[-8,2],[0,15]]),[-8,15]);
  assert.deepEqual(sharedSpectrumRange([[NaN,1],[0,Infinity],[3,2]]),[1,10]);
});

const planManifest=(pairs=16)=>({times:Array.from({length:5000},(_,i)=>137*i),window_s:86400,first_frame:631,chunks:uniform(5000),pairs:Array(pairs).fill([0,1]),freq_mhz:Array(384).fill(0),preview_freq_mhz:Array(128).fill(0)});
test('ordinary week-long dynamic movies preload beyond the old two-chunk horizon',()=>{
  const m=planManifest(),p=framePlan(m,631,'preview',true,false,32);
  assert.equal(p.tooLarge,false);assert.equal(firsts(m,p.wanted).at(-1),4992);
  assert(firsts(m,p.launch).includes(Math.floor((631+160)/32)*32));
  assert(p.wanted.length*32*16*128*3*4<=MOVIE_BUFFER_BYTES);
});
test('large all-pair movies keep a speed-aware runway and respect memory bounds',()=>{
  const m=planManifest(276),slow=framePlan(m,700,'preview',true,true,1),fast=framePlan(m,700,'preview',true,true,32);
  assert.equal(fast.tooLarge,false);assert(firsts(m,fast.wanted).includes(736));
  assert(fast.wanted.length*32*276*128*3*4<=MOVIE_BUFFER_BYTES);
  assert.equal(new Set(fast.wanted).size,fast.wanted.length);
  assert(fast.wanted.length>=slow.needed.length);
  assert(framePlan(m,700,'complex',true,false,32,384*1024**2).tooLarge);
});
test('seek/loop buffer plans prioritize the requested window, then forward reads',()=>{
  const m=planManifest();const p=framePlan(m,4999,'preview',true,true,32);
  assert.deepEqual(p.wanted.slice(0,p.needed.length),p.needed);
  assert(p.wanted.includes(0));
  const single=framePlan(m,1200,'complex',false,false,4);
  assert.deepEqual(firsts(m,single.needed),[1184]);
});

test('compact visibility movies keep four readable columns, regardless of screen height',()=>{
  for(const width of [1244,1464,1884,2524])assert.equal(visibilityCompactColumns(16,width),4);
  assert.equal(visibilityCompactColumns(16,1000),3);
  assert.equal(visibilityCompactColumns(16,720),2);
  assert.equal(visibilityCompactColumns(16,390),1);
  assert.equal(visibilityCompactColumns(2,1900),2);
  assert.equal(visibilityCompactColumns(0,0),1);
  for(const width of [300,720,1000,1244,1900]){
    const cols=visibilityCompactColumns(16,width);
    assert((width-(cols-1)*8)/cols>=300);
  }
});

test('visibility speed choices and duration estimates count saved frames, not look-back context',()=>{
  assert.deepEqual(VISIBILITY_SPEEDS,[.5,1,2,4,8,16,32]);
  assert.equal(visibilityDuration(1258,4),'5m 15s');
  assert.equal(visibilityDuration(1258,8),'2m 38s');
  assert.equal(visibilityDuration(1258,16),'1m 19s');
  assert.equal(visibilityDuration(1258,32),'40s');
  assert.equal(visibilityDuration(1,.5),'2s');assert.equal(visibilityDuration(0,32),'0s');
});

test('time seek and rolling window use actual timestamps, including gaps',()=>{
  const m={times:[0,137,411,548],window_s:275};
  assert.equal(lowerBound(m.times,138),2);assert.equal(windowFirst(m,3),2);
});
test('phase is atan2, wraps correctly, zero is undefined; amplitude is not normalized',()=>{
  assert.equal(component(3,4,'amp'),5);assert.equal(component(3,4,'phase'),Math.atan2(4,3));
  assert.equal(component(0,0,'phase'),null);assert.equal(component(NaN,1,'real'),null);
  assert(component(-1,.01,'phase')>3);assert(component(-1,-.01,'phase')<-3);
});
test('window mean preserves scalar amplitude and circular phase, including rolling and seeking',()=>{
  const c={base:0,count:4,pairs:1,channels:2,components:2,values:new Float32Array([1,2,0,0,-1,-2,NaN,NaN,3,4,1,0,1,0,-1,0])};
  const r=new RollingSpectra(1,2);
  r.update(0,1,()=>c);assert.deepEqual(r.spectrum(0,'real'),[0,0]);assert.deepEqual(r.spectrum(0,'phase'),[null,null]);
  assert.deepEqual(r.spectrum(0,'amp'),[Math.sqrt(5),0]);
  r.update(1,2,()=>c);assert.deepEqual(r.spectrum(0,'real'),[1,1]);assert.equal(r.spectrum(0,'amp')[0],(Math.sqrt(5)+5)/2);
  r.update(0,3,()=>c);assert.deepEqual(r.spectrum(0,'real'),[1,0]);assert.equal(r.spectrum(0,'phase')[1],null);
});
test('preview amplitude survives complex cancellation',()=>{
  const c={base:0,count:1,pairs:1,channels:1,components:3,values:new Float32Array([0,0,5])};
  assert.equal(chunkValue(c,0,0,0,'amp'),5);assert.equal(chunkValue(c,0,0,0,'phase'),null);
});
/** Version 2 chunk body: JSON header padded to four bytes, then float32 values. */
function chunkBody(meta,values){
  let json=JSON.stringify(meta);json+=' '.repeat((4-json.length%4)%4);
  const buffer=new ArrayBuffer(4+json.length+values.length*4);new DataView(buffer).setUint32(0,json.length,true);new Uint8Array(buffer,4,json.length).set(new TextEncoder().encode(json));
  new Float32Array(buffer,4+json.length).set(values);return buffer;
}
test('binary validator, pair direction, timestamps and lengths are checked',()=>{
  const m={id:'abc',pairs:[[18,8]],times:[100,237],freq_mhz:[450,440],preview_freq_mhz:[445],chunks:table([2])};
  const buffer=chunkBody({version:2,v:'v0',bucket:0,encoding:'complex',dtype:'f32le',shape:[2,1,2,2],times:m.times,pairs:m.pairs},[3,4,1,2,0,0,NaN,NaN]);
  const c=decodeVisibilityChunk(buffer,m,0,'complex');assert.equal(chunkValue(c,0,0,0,'amp'),5);assert.equal(c.v,'v0');
  assert.throws(()=>decodeVisibilityChunk(buffer,{...m,chunks:[{...m.chunks[0],v:'other'}]},0,'complex'));
  assert.throws(()=>decodeVisibilityChunk(buffer,{...m,pairs:[[8,18]]},0,'complex'));
  assert.throws(()=>decodeVisibilityChunk(buffer.slice(0,-4),m,0,'complex'));
  const old=chunkBody({version:1,id:'abc',base:0,encoding:'complex',dtype:'f32le',shape:[2,1,2,2],times:m.times,pairs:m.pairs},[3,4,1,2,0,0,NaN,NaN]);
  assert.throws(()=>decodeVisibilityChunk(old,m,0,'complex'));
});
test('chunks decode against the table: a short chunk sits at its own first frame',()=>{
  const m={id:'abc',pairs:[[0,1]],times:[100,237,374,511],freq_mhz:[450],preview_freq_mhz:[450],chunks:table([1,3])};
  const buffer=chunkBody({version:2,v:'v1',bucket:7,encoding:'power',dtype:'f32le',shape:[3,1,1,1],times:[237,374,511],pairs:m.pairs},[5,6,7]);
  const c=decodeVisibilityChunk(buffer,m,1,'power');
  assert.equal(c.base,1);assert.equal(c.count,3);assert.equal(chunkValue(c,3,0,0,'real'),7);
  assert.throws(()=>decodeVisibilityChunk(buffer,m,0,'power'));
  // The same body at a later frame of a longer movie still decodes against that movie's table.
  const longer={...m,times:[-37,...m.times],chunks:[{first:0,count:2,url:'/c?bucket=0',v:'v0'},{...m.chunks[1],first:2}]};
  assert.equal(decodeVisibilityChunk(buffer,longer,1,'power').base,2);
});
test('frame index maps to its chunk by binary search over variable counts',()=>{
  const m={chunks:table([4,32,31,5])};
  for(const [i,k] of [[0,0],[3,0],[4,1],[35,1],[36,2],[66,2],[67,3],[71,3]])assert.equal(chunkAt(m,i),k);
  assert.equal(chunkAt({chunks:table([7])},6),0);
});
test('byte budget counts each chunk by its real integration count',()=>{
  const counts=[4,32,31,5],m={times:Array.from({length:72},(_,i)=>137*i),window_s:86400,first_frame:0,chunks:table(counts),pairs:[[0,1]],freq_mhz:Array(1000).fill(0),preview_freq_mhz:Array(10).fill(0)};
  assert.deepEqual(counts.map((_,k)=>chunkBytes(m,k,'power')),counts.map(n=>n*1000*4));
  const exact=72*1000*4;
  // A count of 32 per chunk would need 128 frames and wrongly refuse this budget.
  const fits=framePlan(m,0,'power',false,false,1,exact);
  assert(fits.complete);assert.deepEqual(fits.wanted.slice().sort((a,b)=>a-b),[0,1,2,3]);
  const tight=framePlan(m,40,'power',false,false,1,exact-1);
  assert.equal(tight.complete,false);assert.deepEqual(tight.needed,[2]);
  assert(tight.wanted.reduce((s,k)=>s+chunkBytes(m,k,'power'),0)<=exact-1);
  assert(framePlan(m,40,'power',false,false,1,31*4000-1).tooLarge);
  assert.equal(framePlan(m,40,'power',false,false,1,31*4000).tooLarge,false);
});
test('SNAP order follows wiring metadata and compact follows position',()=>{
  const a=[{packet_idx:18,snap:1,adc:6,position_enu_m:[0,-5,0]},{packet_idx:8,snap:0,adc:8,position_enu_m:[0,0,0]},{packet_idx:2,snap:0,adc:2,position_enu_m:[1,0,0]}];
  assert.deepEqual(movieOrder(a,[2,8,18],'snap').map(a=>a.packet_idx),[2,8,18]);
  assert.deepEqual(movieOrder(a,[2,8,18],'compact').map(a=>a.packet_idx),[8,2,18]);
});

 test('small movies buffer the full sequence before play, including replay after a seek',()=>{
 const m=planManifest();const p=framePlan(m,4999,'preview',true,false,32);
 assert(p.complete);assert.equal(p.wanted.length,m.chunks.length);
 assert(p.wanted.includes(0));assert.deepEqual(p.launch,p.wanted);
 });

test('native all-wired latest spectra preload only the requested period',()=>{
 const m={times:Array.from({length:1800},(_,i)=>i*137.44),first_frame:600,
   window_s:86400,chunks:uniform(1800),pairs:Array.from({length:24},(_,i)=>[i,i]),
   freq_mhz:Array(3072).fill(420),preview_freq_mhz:Array(3072).fill(420)};
 const plan=framePlan(m,600,'complex',false,false,4);
 assert.equal(plan.complete,true);assert.equal(Math.min(...firsts(m,plan.wanted)),576);
 assert.equal(plan.wanted.length,39);
 assert.equal(framePlan(m,600,'complex',true,false,4).complete,false);
});

test('native all-wired power retains three days within the existing browser budget',()=>{
 const m={times:Array.from({length:1900},(_,i)=>i*137.44),first_frame:0,
   window_s:86400,chunks:uniform(1900),pairs:Array.from({length:32},(_,i)=>[i,i]),
   freq_mhz:Array(3072).fill(420),preview_freq_mhz:Array(3072).fill(420)};
 for(const speed of VISIBILITY_SPEEDS){
  const p=framePlan(m,0,'power',false,false,speed);
  assert(p.complete);assert.equal(p.wanted.length,60);
  assert.deepEqual(framePlan(m,1000,'power',false,false,speed).wanted.slice().sort((a,b)=>a-b),p.wanted);
 }
 const c={base:0,count:2,pairs:1,channels:2,components:1,values:new Float32Array([-4,2,8,6])};
 assert.equal(chunkValue(c,0,0,0,'real'),-4);
 const r=new RollingSpectra(1,2);r.update(0,1,()=>c);
 assert.deepEqual(r.spectrum(0,'real'),[2,4]);
});

test('lossless shuffled floats preserve signed zero, infinities and NaN payload bytes',async()=>{
  const {movieFloats}=await import('data:text/javascript;base64,'+Buffer.from(floatsJS).toString('base64'));
  const words=new Uint32Array([0x7fc01234,0x80000000,0,0x7f800000,0xff800000,0x80000001,0x40812345]);
  const bytes=new Uint8Array(words.buffer),shuffled=new Uint8Array(bytes.length);
  for(let b=0;b<4;b++)for(let i=0;i<words.length;i++)shuffled[b*words.length+i]=bytes[4*i+b];
  assert.deepEqual(new Uint8Array(movieFloats(shuffled.buffer,0,4).buffer),bytes);
  assert.throws(()=>movieFloats(shuffled.buffer,0,2),/Unsupported/);
});


test('contained periods retain parent chunk indices and omit unneeded earlier context',()=>{
 const root=planManifest(2),view={...root,first_frame:2000,data_first_frame:1369};
 const plan=framePlan(view,view.first_frame,'complex',true,false,4);
 assert.equal(Math.min(...firsts(view,plan.wanted)),1344);
 assert.equal(Math.max(...firsts(view,plan.wanted)),4992);
 assert.equal(plan.wanted.length,115);
 assert(plan.complete);
});

test('subset hint only matches the same end, reference, band, context and inputs',()=>{
 const query='inputs=2%2C8&mode=cross&reference_input=8&reference=raw&end=10000&span_days=2&fmin=390&fmax=484&include_context=true';
 const root={id:'root',selection:{span_days:2}},cache=new Map([[query,root]]);
 assert.equal(containingMovie(query.replace('span_days=2','span_days=1'),cache),root);
 for(const [a,b] of [['end=10000','end=10001'],['reference=raw','reference=sun'],['reference_input=8','reference_input=2'],['inputs=2%2C8','inputs=2'],['fmin=390','fmin=400'],['include_context=true','include_context=false']]){
  assert.equal(containingMovie(query.replace('span_days=2','span_days=1').replace(a,b),cache),undefined);
 }
 assert.equal(containingMovie(query.replace('span_days=2','span_days=3'),cache),undefined);
});

test('renewals are bounded per query and reset once the movie is ready',()=>{
  const budget=new RenewalBudget();
  assert.deepEqual([0,1,2,3,4].map(()=>budget.next('q')),[...RENEWAL_DELAYS,null]);
  assert.equal(budget.next('other'),RENEWAL_DELAYS[0]);
  budget.settle('q');assert.equal(budget.next('q'),RENEWAL_DELAYS[0]);
});
test('a failure renews once, even when the renewed description keeps the same id',()=>{
  const budget=new RenewalBudget(),failure=new Error('Saved integrations for this chunk changed');
  const renew=f=>budget.claim(f)?budget.next('q'):undefined;
  assert.equal(renew(failure),0);
  // The same-id manifest arrives while the old chunk failure is still shown.
  assert.equal(renew(failure),undefined);
  assert.equal(renew(new Error('a later failure')),RENEWAL_DELAYS[1]);
});
test('renewal and reload drop a cached longer parent and send no subset hint',()=>{
  const base='inputs=2%2C8&mode=cross&reference_input=8&reference=raw&end=10000&fmin=390&fmax=484&include_context=true';
  const q72=base+'&span_days=3',q48=base+'&span_days=2',q24=base+'&span_days=1',other='inputs=2&span_days=1';
  const parent={id:'P',selection:{span_days:3,end:10000}},view={...parent,selection:{span_days:2,end:10000}},unrelated={id:'U',selection:{span_days:1}};
  const cache=()=>new Map([[q72,parent],[q48,view],[other,unrelated]]);
  // Ordinary selection change: a contained period hints the parent (or its view, same id).
  assert.equal(manifestSource(q24,cache(),false,()=>false).parent.id,'P');
  const c=cache();assert.equal(manifestSource(q48,c,false,()=>false).cached,view);
  // Renewal of the 48 h view (its own entry already deleted) or a reload.
  const renewing=cache();renewing.delete(q48);
  assert.deepEqual(manifestSource(q48,renewing,true,()=>true),{});
  assert.deepEqual([...renewing.keys()],[other]);
  const reload=cache();
  assert.deepEqual(manifestSource(q24,reload,true,()=>true),{});assert.deepEqual([...reload.keys()],[other]);
});
test('chunks leave one of six browser connections free',()=>{
  assert.equal(CHUNK_CONCURRENCY,5);
});
