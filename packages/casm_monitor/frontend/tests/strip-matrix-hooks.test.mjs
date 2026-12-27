import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
import {mount} from './fake-react.mjs';

// The strip hooks with a fake React and a fake server; one module instance for this file.
const react=new URL('./fake-react.mjs',import.meta.url).href;
const hooks=await import(tsModule(new URL('../src/components/vis/useStripWaterfalls.ts',import.meta.url),{react}));
const settings=await import(tsModule(new URL('../src/components/vis/stripSettings.ts',import.meta.url),{react}));
const rates=await import(tsModule(new URL('../src/lib/linkRate.ts',import.meta.url),{react}));
const titles=await import(tsModule(new URL('../src/components/vis/processingTitles.ts',import.meta.url)));

// Fake server: strip tables and format 1 strips. Row i is stamped i*STEP; a
// window is CHUNKS whole buckets of 8 rows, 2 channels. A strip's position is
// (reference, bucket), so only tables of one reference share strips (the
// server's `source`) and a window one bucket later shares all but its newest.
const C=2,ROWS=8,CHUNKS=3,STEP=137.438953472;
const server={requests:[],fail:new Set(),refuse:new Set(),delay:new Map(),cellBytes:0,inflight:0,most:0,night:(ref,estimator)=>({start:0,end:7200,
  integrations:52,expected:52.39,minimum:42,estimator,rule:'table',minutes:120,target_minutes:120,short_night:false,dark_minutes:600,score_jy:420,
  sun_limit_deg:-10,altitude_range_deg:{},warnings:[],inputs:[]})};
const firstRow=end=>Math.round(end/STEP)-(ROWS*CHUNKS-1);
const timesOf=end=>Array.from({length:ROWS*CHUNKS},(_,i)=>(firstRow(end)+i)*STEP);
function table(q){
  const inputs=q.get('inputs').split(',').map(Number),ref=Number(q.get('reference_input')),end=Number(q.get('end')),times=timesOf(end);
  // A subtracted table's id and strips name the window and statistic, as the server's.
  const e=q.get('night_estimator'),w=q.get('night')?server.night(ref,e):null,night=w?`&night=${w.start},${w.end}&night_estimator=${e}`:'';
  const chunks=Array.from({length:CHUNKS},(_,k)=>{const b=firstRow(end)/ROWS+k;return {first:ROWS*k,count:ROWS,v:`v${ref}-${b}${night?'n':''}`,source:`s${ref}-${b}${night}`,
    url:`/api/science/array/strip?bucket=${b}&ref=${ref}&inputs=${inputs.join(',')}${night}&v=v${ref}-${b}${night?'n':''}&format=1`};});
  return {version:4,format:1,id:`t${ref}-${inputs.join('.')}-${end}${night}`,inputs,pairs:inputs.map(a=>[a,ref]),mode:'cross',reference_input:ref,reference:'raw',
    times,first:0,end:times[times.length-1],window_start:times[0],hours:24,integration_s:STEP,freq_mhz:[400,401],channel_width_mhz:1,chunks,strip_rows:ROWS,
    palettes:{magma:Array.from({length:256},(_,i)=>[i,i,i]),RdBu_r:Array.from({length:256},(_,i)=>[i,0,0]),twilight_shifted:Array.from({length:510},()=>[0,0,0])},
    scales:{magma:'',RdBu_r:'',twilight_shifted:''},missing_rgb:[29,35,43],codes:{phase_missing:65535,phase_missing8:255},
    ...(w?{night:w}:{})};
}
function strip(q){
  const inputs=q.get('inputs').split(',').map(Number),ref=Number(q.get('ref')),b=Number(q.get('bucket'));
  const times=Array.from({length:ROWS},(_,i)=>(b*ROWS+i)*STEP),pairs=inputs.length,n=pairs*C*ROWS;
  const values=Float32Array.from({length:n},(_,i)=>1+(i%97)+ref);
  const raw=new Uint8Array(values.buffer),body=new Uint8Array(raw.length);
  for(let b=0;b<4;b++)for(let i=0;i<n;i++)body[b*n+i]=raw[4*i+b];
  const meta={version:1,v:q.get('v'),encoding:q.get('encoding'),code:'f32',layout:'pair,channel,time',shape:[pairs,C,ROWS],times,
    pairs:inputs.map(a=>[a,ref]),finite:inputs.map(()=>Array(ROWS).fill(C))};
  const header=new TextEncoder().encode(JSON.stringify(meta)),padded=header.length+(4-header.length%4)%4;
  const out=new Uint8Array(4+padded+body.length);new DataView(out.buffer).setUint32(0,padded,true);
  out.fill(32,4,4+padded);out.set(header,4);out.set(body,4+padded);
  server.cellBytes+=n*4;
  return out;
}
globalThis.fetch=async(input,init)=>{
  const url=new URL(String(input),'http://monitor/'),q=url.searchParams;
  server.requests.push(url.pathname+url.search);
  const wait=[...server.delay].find(([k])=>url.search.includes(k))?.[1];
  // Strip requests in flight at once.
  const counted=url.pathname==='/api/science/array/strip';
  if(counted){server.inflight++;server.most=Math.max(server.most,server.inflight);}
  try{if(wait)await new Promise(r=>setTimeout(r,wait));}finally{if(counted)server.inflight--;}
  if(init?.signal?.aborted)throw new DOMException('Cancelled','AbortError');
  // 404: not retried, so the failure shows at once.
  if([...server.fail].some(k=>url.search.includes(k)))return new Response(JSON.stringify({detail:'Table unavailable'}),{status:404});
  // 422: the server's per-chunk refusal of the night template (night_mean.LAYOUT_CHANGED).
  if([...server.refuse].some(k=>url.search.includes(k)))return new Response(JSON.stringify({detail:REFUSED}),{status:422});
  if(url.pathname==='/api/science/array/strips')return new Response(JSON.stringify(table(q)),{status:200});
  if(url.pathname==='/api/science/array/strip')return new Response(strip(q),{status:200});
  return new Response('{}',{status:404});
};
const REFUSED='Night template unavailable: antenna layout changed after the template night, set a window after the change';
const tick=ms=>new Promise(r=>setTimeout(r,ms));
async function until(check,what,ms=5000){
  const t=Date.now();
  while(!check()){if(Date.now()-t>ms)throw new Error(`timed out: ${what}`);await tick(10);}
}
const tables=()=>server.requests.filter(u=>u.startsWith('/api/science/array/strips'));
const strips=()=>server.requests.filter(u=>u.startsWith('/api/science/array/strip?'));
// Pair-chunks downloaded: one per row of each strip request.
const pairChunks=list=>list.reduce((n,u)=>n+new URLSearchParams(u.split('?')[1]).get('inputs').split(',').length,0);
// Window ends at whole buckets, 1,000 buckets apart per test.
let bucket=1_000;
const nextEnd=()=>{bucket+=1000;return (bucket*ROWS+ROWS*CHUNKS-1)*STEP;};
const candidateAt=(end,samples=ROWS*CHUNKS)=>({data:{reference:'raw',t1:end,freq_mhz:[400,401],samples},quantity:'amp',hours:'24',band:[390,490]});
const matrixOf=props=>hooks.useStripMatrix(props.candidate,props.order,props.visible);
const all=n=>new Set([...Array(n).keys()]);
const defaultNight=server.night;
const reset=()=>{server.requests=[];server.fail.clear();server.refuse.clear();server.delay.clear();server.cellBytes=0;server.most=0;server.night=defaultNight;};

test('All pairs commits column by column: a slow table does not hold the others, a failed one shows its error',async()=>{
  reset();
  const end=nextEnd(),candidate=candidateAt(end);
  server.delay.set('reference_input=3',400);server.fail.add('reference_input=3');
  const h=mount(matrixOf,{candidate,order:[1,2,3],visible:all(3)});
  try{
    await until(()=>h.result.shown?.cells.has('1:2'),'columns 1 and 2 drawn before column 3 answers',300);
    assert.equal(h.result.shown.cells.has('1:3'),false);
    await until(()=>h.result.error,'the failed column reported');
    assert.match(h.result.error,/Table unavailable/);
    assert.deepEqual(h.result.failed,[3]);
    await until(()=>h.result.shown.ready===3,'held columns final');
    assert.equal(h.result.busy,false);
  }finally{h.unmount();}
});

test('All pairs with the night template: every column names the whole matrix; differing windows are an error',async()=>{
  reset();
  let end=nextEnd();
  const plain=mount(matrixOf,{candidate:candidateAt(end),order:[1,2,3],visible:all(3)});
  try{
    await until(()=>plain.result.shown?.complete&&!plain.result.busy,'plain matrix complete');
    assert.ok(tables().every(u=>!u.includes('night')),'no night query without the option');
    assert.equal(plain.result.night,null);
  }finally{plain.unmount();}
  reset();end=nextEnd();
  const h=mount(matrixOf,{candidate:{...candidateAt(end),night:true},order:[1,2,3],visible:all(3)});
  try{
    await until(()=>h.result.shown?.complete&&!h.result.busy,'subtracted matrix complete');
    assert.equal(tables().length,3);
    assert.ok(tables().every(u=>u.endsWith('&night=auto&night_estimator=mean&night_inputs=1%2C2%2C3')),tables().join(' '));
    assert.equal(h.result.night.end,7200);assert.equal(h.result.error,'');
  }finally{h.unmount();}
  reset();end=nextEnd();server.night=(ref,e)=>({...defaultNight(ref,e),start:ref===3?60:0});
  const mixed=mount(matrixOf,{candidate:{...candidateAt(end),night:true},order:[1,2,3],visible:all(3)});
  try{
    await until(()=>mixed.result.error,'differing windows reported');
    assert.match(mixed.result.error,/Night template windows differ between columns/);
  }finally{mixed.unmount();}
});

test('page waterfalls: a subtracted view loads its own strips and fills in; switching back and forth reuses each family',async()=>{
  reset();
  const end=nextEnd(),at=night=>({data:{mode:'cross',reference:'raw',reference_input:3,t1:end},quantity:'amp',view:'dynamic',powerScale:'db',hours:'24',band:[390,490],night});
  const plain=at(false),sub=at(true);
  const h=mount(props=>hooks.useStripWaterfalls(props.candidate,[1,2,3],false),{candidate:plain});
  try{
    await until(()=>h.result.shown?.strips.rev.complete&&!h.result.busy,'plain view complete');
    assert.equal(h.result.shown.strips.rev.m.night,undefined);
    const plainStrips=strips().length;
    server.requests=[];server.delay.set('night=',60);
    h.update({candidate:sub});
    // The shown view is the drawn candidate with its strips. Another identity fills in as its strips arrive: drawn before it is complete.
    const seen=new Set();
    await until(()=>{const s=h.result.shown;seen.add(s.night?(s.strips.rev.complete?'sub complete':'sub partial'):'plain');
      return s.night&&s.strips.rev.complete&&!h.result.busy;},'subtracted view complete');
    assert.ok(seen.has('sub partial'),[...seen].join());
    assert.ok(tables().every(u=>u.includes('&night=auto&night_estimator=mean&night_inputs=1%2C2%2C3')));
    assert.equal(strips().length,plainStrips,'no plain strip stands in for a subtracted one');
    assert.ok(strips().every(u=>u.includes('night=0,7200&night_estimator=mean')));
    assert.equal(h.result.shown.strips.rev.m.night.end,7200);
    server.requests=[];server.delay.clear();
    h.update({candidate:plain});
    await until(()=>h.result.shown?.night===false&&h.result.shown.strips.rev.complete&&!h.result.busy,'plain view again');
    assert.equal(strips().length,0,'the plain strips are still held');
    h.update({candidate:sub});
    await until(()=>h.result.shown?.night===true&&h.result.shown.strips.rev.complete&&!h.result.busy,'subtracted view again');
    assert.equal(strips().length,0,'the subtracted strips are still held');
  }finally{h.unmount();}
});

test('page waterfalls: a statistic switch keeps the drawn picture until the new one is final, then reuses each statistic',async()=>{
  reset();
  const end=nextEnd(),at=nightEstimator=>({data:{mode:'cross',reference:'raw',reference_input:3,t1:end},quantity:'amp',view:'dynamic',powerScale:'db',
    hours:'24',band:[390,490],night:true,nightEstimator});
  const mean=at('mean'),median=at('median');
  const h=mount(props=>hooks.useStripWaterfalls(props.candidate,[1,2,3],false),{candidate:mean});
  try{
    await until(()=>h.result.shown?.strips.rev.complete&&!h.result.busy,'mean view complete');
    const meanStrips=strips().length;
    server.requests=[];server.delay.set('night_estimator=median',60);
    h.update({candidate:median});
    const seen=new Set();
    await until(()=>{const s=h.result.shown;seen.add(s.nightEstimator==='median'?(s.strips.rev.complete?'median complete':'median partial'):'mean');
      return s.nightEstimator==='median'&&s.strips.rev.complete&&!h.result.busy;},'median view complete');
    assert.deepEqual([...seen].sort(),['mean','median complete'],'no partial median picture replaces the mean one');
    assert.ok(tables().every(u=>u.includes('&night=auto&night_estimator=median&night_inputs=1%2C2%2C3')));
    assert.equal(strips().length,meanStrips,'no mean strip stands in for a median one');
    assert.ok(strips().every(u=>u.includes('night_estimator=median')));
    assert.equal(h.result.shown.strips.rev.m.night.estimator,'median');
    server.requests=[];server.delay.clear();
    h.update({candidate:mean});
    await until(()=>h.result.shown?.nightEstimator==='mean'&&h.result.shown.strips.rev.complete&&!h.result.busy,'mean view again');
    assert.equal(strips().length,0,'the mean strips are still held');
  }finally{h.unmount();}
});

test('All pairs: a statistic switch keeps the drawn matrix until the new one is final',async()=>{
  reset();
  const end=nextEnd(),mean={...candidateAt(end),night:true,nightEstimator:'mean'},median={...mean,nightEstimator:'median'};
  const h=mount(matrixOf,{candidate:mean,order:[1,2,3],visible:all(3)});
  try{
    await until(()=>h.result.shown?.complete&&!h.result.busy,'mean matrix complete');
    server.requests=[];server.delay.set('night_estimator=median',60);
    h.update({candidate:median,order:[1,2,3],visible:all(3)});
    const seen=new Set(),headings=new Set();
    // The page heading as ArrayVisibilityPage builds it: the page asks for median, the matrix reports what it drew.
    const asked=titles.processingOf('raw',true,'median');
    const heading=()=>titles.resultsHeading({view:'matrix',mode:'cross',station:'',label:'',q:'amp',dates:'',
      p:titles.titleProcessing('matrix',asked,titles.drawnProcessing(h.result.shown.candidate))}).subject;
    await until(()=>{const s=h.result.shown;seen.add(s.candidate.nightEstimator==='median'?(s.complete&&s.ready===s.total?'median final':'median partial'):'mean');
      headings.add(`${s.candidate.nightEstimator}: ${heading()}`);
      return s.candidate.nightEstimator==='median'&&s.complete&&!h.result.busy;},'median matrix complete');
    assert.deepEqual([...seen].sort(),['mean','median final']);
    // While the mean matrix is held its heading says mean, then median once the median matrix is drawn.
    assert.deepEqual([...headings].sort(),['mean: All baselines · Night mean subtracted · Raw','median: All baselines · Night median subtracted · Raw']);
    assert.ok(tables().every(u=>u.endsWith('&night=auto&night_estimator=median&night_inputs=1%2C2%2C3')),tables().join(' '));
    assert.equal(h.result.night.estimator,'median');
  }finally{h.unmount();}
});

test('All pairs over the memory bound requests no strip table',async()=>{
  reset();
  // 6 cells x 2 channels x 10^8 rows x 2 B: 2.4 GB.
  const end=nextEnd(),candidate=candidateAt(end,100_000_000);
  const h=mount(matrixOf,{candidate,order:[1,2,3],visible:all(3)});
  try{
    await tick(100);h.update({...h.props});await tick(100);
    assert.deepEqual(tables(),[]);assert.deepEqual(strips(),[]);
    assert.ok(h.result.limit);
    // No strip wanted, and the cache keeps its page bound.
    assert.equal(hooks.stripInternals.keep().size,0);
    assert.equal(hooks.stripInternals.cache.limit,settings.STRIP_CACHE_BYTES);
    assert.equal(h.result.busy,false);
  }finally{h.unmount();}
});

test('a refresh keeps the drawn matrix until the new window is complete; the keep set holds both',async()=>{
  reset();
  const end=nextEnd(),old=candidateAt(end);
  const h=mount(matrixOf,{candidate:old,order:[1,2,3],visible:all(3)});
  try{
    await until(()=>h.result.shown?.complete&&!h.result.busy,'first window complete');
    const held=strips();
    assert.equal(held.length,3*CHUNKS);
    assert.ok(held.every(u=>hooks.stripInternals.keep().has(u)),'drawn strips are kept');
    const next=candidateAt(end+STEP*ROWS),newest=`bucket=${firstRow(end)/ROWS+CHUNKS}&`;
    server.requests=[];server.delay.set(`end=${end+STEP*ROWS}&`,150);server.delay.set(newest,150);
    h.update({candidate:next,order:[1,2,3],visible:all(3)});
    const seen=new Set();
    await until(()=>{seen.add(h.result.shown.candidate===old?'old':h.result.shown.complete&&h.result.shown.ready===6?'new complete':'new partial');
      return h.result.shown.candidate===next&&!h.result.busy;},'refresh drawn');
    assert.deepEqual([...seen],['old','new complete'],'never a partial new window');
    // Only the newest chunk of each column is new.
    assert.deepEqual(strips().map(u=>u.includes(newest)),[true,true,true]);
    assert.equal(pairChunks(strips()),6);
  }finally{h.unmount();}
});

test('an antenna added to a held matrix downloads only its own pairs',async()=>{
  reset();
  const end=nextEnd(),candidate=candidateAt(end);
  const h=mount(matrixOf,{candidate,order:[1,2,3],visible:all(3)});
  try{
    await until(()=>h.result.shown?.complete&&h.result.shown.ready===6&&!h.result.busy,'first matrix complete');
    assert.equal(pairChunks(strips()),6*CHUNKS);
    // Middle, first and last in matrix order.
    for(const [order,added] of [[[1,4,2,3],4],[[5,1,4,2,3],5],[[5,1,4,2,3,6],6]]){
      server.requests=[];
      h.update({candidate,order,visible:all(order.length)});
      const cells=order.length*(order.length+1)/2;
      await until(()=>h.result.shown?.complete&&h.result.shown.ready===cells&&!h.result.busy,`matrix with ${added} complete`);
      // The new antenna's pairs: n of them, one strip row per chunk each.
      assert.equal(pairChunks(strips()),order.length*CHUNKS,`antenna ${added}: ${strips().join(' ')}`);
    }
  }finally{h.unmount();}
});

test('leaving All pairs returns the strip cache to its page bound whichever hook unmounts first',async()=>{
  for(const first of ['page','matrix']){
    reset();
    const end=nextEnd(),candidate=candidateAt(end);
    const page=mount(()=>hooks.useStripWaterfalls(null,[],false),{});
    const h=mount(matrixOf,{candidate,order:[1,2,3],visible:all(3)});
    try{await until(()=>h.result.shown?.complete&&!h.result.busy,'matrix complete');}catch(e){h.unmount();page.unmount();throw e;}
    const {cache}=hooks.stripInternals;
    assert.equal(cache.limit,settings.MATRIX_CACHE_BYTES);
    // Two held strips stand for a matrix over the page bound.
    const held=[...cache.entries.keys()].slice(-2);
    for(const url of held)cache.entries.get(url).bytes+=300*1024**2;
    cache.bytes+=600*1024**2;
    if(first==='page'){page.unmount();h.unmount();}else{h.unmount();page.unmount();}
    assert.equal(cache.limit,settings.STRIP_CACHE_BYTES,first);
    assert.ok(cache.bytes<=settings.STRIP_CACHE_BYTES,`${first} first: ${Math.round(cache.bytes/2**20)} MiB held`);
    assert.equal(hooks.stripInternals.keep().size,0);
  }
});

// A board block of the all-boards page (StripBoardBlock): `on` once it came near.
const blockOf=props=>hooks.useStripWaterfalls(props.on?props.candidate:null,props.inputs,false,undefined,false,{parked:props.parked,priority:props.priority});
const crossAt=(end,reference_input=3)=>({data:{mode:'cross',reference:'raw',reference_input,t1:end},quantity:'amp',view:'dynamic',powerScale:'db',hours:'24',band:[390,490]});
const reads=(ids,list=server.requests)=>list.filter(u=>decodeURIComponent(u).includes(`inputs=${ids.join(',')}&`));

test('board blocks: none reads before it comes near; parked it reads nothing and keeps its view; near again it reads the new table and newest strip',async()=>{
  reset();
  let end=nextEnd();
  const a=mount(blockOf,{candidate:crossAt(end),inputs:[1,2],on:true,parked:false,priority:0});
  const far=mount(blockOf,{candidate:crossAt(end),inputs:[4,5],on:false,parked:false,priority:2});
  try{
    await until(()=>a.result.shown?.strips.rev.complete&&!a.result.busy,'near block drawn');
    assert.equal(tables().length,1);assert.equal(strips().length,CHUNKS);
    assert.equal(reads([4,5]).length,0,'the far block read nothing');
    assert.equal(far.result.shown,null);assert.equal(far.result.busy,false);
    // Parked: the next window end (one part later) reads nothing; the drawn view stays.
    const drawn=a.result.shown.strips;
    server.requests=[];end+=ROWS*STEP;
    a.update({candidate:crossAt(end),inputs:[1,2],on:true,parked:true,priority:2});
    await tick(120);
    assert.equal(server.requests.length,0,server.requests.join(' '));
    assert.equal(a.result.shown.strips,drawn);assert.equal(a.result.busy,false);assert.equal(a.result.status,'');
    // Near again: its new table, then only the newest strip.
    a.update({candidate:crossAt(end),inputs:[1,2],on:true,parked:false,priority:0});
    await until(()=>a.result.shown?.data.t1===end&&a.result.shown.strips.rev.complete&&!a.result.busy,'next window drawn');
    assert.equal(tables().length,1);assert.equal(strips().length,1);
    // Another view while parked (another reference): nothing read, the old view not shown.
    server.requests=[];
    a.update({candidate:crossAt(end,7),inputs:[1,2],on:true,parked:true,priority:2});
    await tick(120);
    assert.equal(server.requests.length,0);assert.equal(a.result.shown,null);assert.equal(a.result.busy,false);
  }finally{a.unmount();far.unmount();}
});

test('board blocks share the downloads the link carries; a block on screen goes before blocks near it',async()=>{
  reset();server.delay.set('bucket=',80);
  const end=nextEnd(),running=Math.min(settings.STRIP_CONCURRENCY,hooks.stripInternals.flow.limit());
  const n1=mount(blockOf,{candidate:crossAt(end),inputs:[1],on:true,parked:false,priority:1});
  const n2=mount(blockOf,{candidate:crossAt(end),inputs:[2],on:true,parked:false,priority:1});
  let v;
  try{
    await until(()=>strips().length===running,'the near blocks fill the connections');
    v=mount(blockOf,{candidate:crossAt(end),inputs:[4],on:true,parked:false,priority:0});
    await until(()=>[n1,n2,v].every(h=>h.result.shown?.strips.rev.complete&&!h.result.busy),'all three drawn');
    assert.ok(server.most<=settings.STRIP_CONCURRENCY);
    const order=strips().map(u=>reads([4],[u]).length?'v':reads([1],[u]).length?'n1':'n2');
    const near=['n1','n1','n1','n2','n2','n2'];
    assert.deepEqual(order,[...near.slice(0,running),'v','v','v',...near.slice(running)]);
  }finally{n1.unmount();n2.unmount();v?.unmount();}
});

test('strips on their way for the next view go on when that view opens a few renders later',async()=>{
  reset();server.delay.set('bucket=',150);
  const end=nextEnd(),candidate=crossAt(end);
  const page=mount(()=>hooks.useStripWaterfalls(null,[],false),{});
  let ahead=mount(()=>hooks.useStripWaterfalls(candidate,[1,2],false,undefined,false,{aside:true,priority:2}),{}),board;
  try{
    await until(()=>strips().length===CHUNKS,'the strips are asked for');
    ahead.unmount();ahead=null;await tick(40);
    board=mount(blockOf,{candidate:crossAt(end),inputs:[1,2],on:true,parked:false,priority:0});
    await until(()=>board.result.shown?.strips.rev.complete&&!board.result.busy,'the board drawn');
    assert.equal(tables().length,1);assert.equal(strips().length,CHUNKS,'no strip twice');
  }finally{ahead?.unmount();board?.unmount();page.unmount();}
});

// Last in this file: it records a fast link for the tab.
test('All pairs keeps STRIP_CONCURRENCY on a slow or unmeasured link, MATRIX_CONCURRENCY on a fast one; the cap goes with the matrix',async()=>{
  // What the link carries is link-flow.test.mjs; here it carries everything.
  hooks.stripInternals.flow.limit=()=>Infinity;
  const loadOnce=async()=>{
    reset();server.delay.set('bucket=',30);
    const h=mount(matrixOf,{candidate:candidateAt(nextEnd()),order:[1,2,3,4],visible:all(4)});
    try{await until(()=>h.result.shown?.complete&&!h.result.busy,'matrix complete');assert.equal(strips().length,4*CHUNKS);}
    finally{h.unmount();}
    return server.most;
  };
  assert.equal(await loadOnce(),settings.STRIP_CONCURRENCY,'unmeasured link');
  // A 1 MB snapshot body in 50 ms: 20 MB/s.
  rates.linkRate.record({name:'/api/science/array?mode=auto',encodedBodySize:1e6,transferSize:1e6,responseStart:0,responseEnd:50});
  assert.ok(rates.linkRate.rate()>=settings.MATRIX_CAP_RATE);
  assert.equal(await loadOnce(),settings.MATRIX_CONCURRENCY,'fast link');
  // With no strip user left a page view downloads STRIP_CONCURRENCY at once (requests start in plan()).
  const loader=hooks.stripInternals.loader,urls=Array.from({length:6},(_,k)=>`/api/science/array/strip?bucket=${k}&ref=9&inputs=9&v=x&format=1&encoding=amp`);
  loader.plan(urls,[]);
  assert.equal(loader.active,settings.STRIP_CONCURRENCY);
  loader.plan([],[]);
});

// Strips refused with 422: every one has no timed retry (next attempt never).
const refusedFinal=()=>{const f=[...hooks.stripInternals.loader.failed.values()].filter(f=>f.error.status===422);return f.length>0&&f.every(f=>f.at===Infinity);};
const settled=async(ms=300)=>{let n=-1;while(n!==server.requests.length){n=server.requests.length;await tick(ms);}};

test('page waterfalls: a 422 refusal shows at once and is never retried on a timer; Refresh and another request ask again',async()=>{
  reset();
  const end=nextEnd(),at=nightEstimator=>({data:{mode:'cross',reference:'raw',reference_input:3,t1:end},quantity:'amp',view:'dynamic',powerScale:'db',
    hours:'24',band:[390,490],night:true,nightEstimator});
  server.refuse.add('night=0,7200');
  const h=mount(props=>hooks.useStripWaterfalls(props.candidate,[1,2,3],false),{candidate:at('mean')});
  try{
    await until(()=>h.result.error,'the refusal reported');
    assert.equal(h.result.error,REFUSED,'the server text, at once');
    assert.equal(h.result.busy,false);
    await settled();
    const once=strips();
    assert.ok(once.length>0);assert.equal(new Set(once).size,once.length,'each refused strip asked once');
    assert.ok(refusedFinal(),'no timed retry');
    // A shown tab, a new connection or a new table makes retryable failures due; a refusal stays.
    hooks.stripInternals.loader.retryFailures();await settled();
    assert.equal(strips().length,once.length);
    // Refresh asks again, once.
    h.result.retry();await settled();
    assert.equal(strips().length,2*once.length);assert.equal(h.result.error,REFUSED);
    // Another request (the statistic) asks for its own strips; back to the first asks again.
    server.requests=[];
    h.update({candidate:at('median')});await settled();
    assert.ok(strips().length>0&&strips().every(u=>u.includes('night_estimator=median')));
    server.requests=[];
    h.update({candidate:at('mean')});await settled();
    assert.equal(strips().length,once.length,'the first request again: its refused strips asked once more');
    assert.ok(refusedFinal());
  }finally{h.unmount();}
});

test('All pairs: a 422 refusal shows at once and is never retried on a timer; another matrix asks again',async()=>{
  reset();
  const end=nextEnd(),mean={...candidateAt(end),night:true,nightEstimator:'mean'};
  server.refuse.add('night=0,7200');
  const h=mount(matrixOf,{candidate:mean,order:[1,2,3],visible:all(3)});
  try{
    await until(()=>h.result.error,'the refusal reported');
    assert.equal(h.result.error,REFUSED);assert.equal(h.result.busy,false);
    await settled();
    const once=strips().length;
    assert.ok(once>0);assert.ok(refusedFinal());
    hooks.stripInternals.loader.retryFailures();await settled();
    assert.equal(strips().length,once,'no new request without Refresh or a new matrix');
    h.result.retry();await settled();
    assert.equal(strips().length,2*once,'Retry asks again, once');
    server.requests=[];
    h.update({candidate:{...mean,nightEstimator:'median'},order:[1,2,3],visible:all(3)});await settled();
    assert.ok(strips().length>0&&strips().every(u=>u.includes('night_estimator=median')));
  }finally{h.unmount();}
});

test('a plot set aside on another page: no other mode, no recorded view, and the early download goes on beside it',async()=>{
  const now=Date.now,asideOf=props=>hooks.useStripWaterfalls(props.candidate,[1],false,undefined,false,{aside:true});
  const snapshots=()=>server.requests.filter(u=>u.startsWith('/api/science/array?'));
  const later=async h=>{Date.now=()=>now()+settings.STRIP_PREFETCH_IDLE_MS+1000;h.result.retry();await tick(120);};
  // A view opened on the Visibilities page is the one the early download repeats.
  reset();
  const opened=mount(props=>hooks.useStripWaterfalls(props.candidate,[1,2],false),{candidate:crossAt(nextEnd())});
  await until(()=>opened.result.shown?.strips.rev.complete&&!opened.result.busy,'the opened view drawn');
  opened.unmount();
  const early=mount(()=>hooks.useEarlyStripPrefetch(),{});
  let h;
  try{
    // On the Visibilities page the early download waits.
    h=mount(props=>hooks.useStripWaterfalls(props.candidate,[1],false),{candidate:null});
    await later(h);assert.equal(snapshots().length,0);
    h.unmount();Date.now=now;
    reset();
    h=mount(asideOf,{candidate:crossAt(nextEnd(),5)});
    await until(()=>h.result.shown?.strips.rev.complete&&!h.result.busy,'the aside plot drawn');
    assert.equal(tables().length,1);assert.equal(strips().length,CHUNKS);
    await later(h);
    assert.equal(snapshots().length,1,'the snapshot of the opened view');
    assert.ok(snapshots()[0].includes('reference_input=3'),'not the aside plot\'s reference');
    assert.ok(tables().every(u=>u.includes('mode=cross')),'the aside plot asks for no other mode');
    assert.ok(h.result.shown.strips.rev.complete);
  }finally{Date.now=now;h?.unmount();early.unmount();}
});
