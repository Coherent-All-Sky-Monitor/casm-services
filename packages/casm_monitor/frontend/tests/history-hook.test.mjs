import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
import {mount} from './fake-react.mjs';

// useHistoryStrips with a fake React and a fake server; one module instance for this file.
const react=new URL('./fake-react.mjs',import.meta.url).href;
const {historyUrl,useHistoryStrips}=await import(tsModule(new URL('../src/components/vis/useHistoryStrips.ts',import.meta.url),{react}));
const {stripInternals}=await import(tsModule(new URL('../src/components/vis/useStripWaterfalls.ts',import.meta.url),{react}));
const {carried}=await import(tsModule(new URL('../src/components/vis/carriedHistory.ts',import.meta.url),{react}));

// A period of BUCKETS buckets of 32 integrations in strips of 8, 2 channels; the
// panel window is one bucket long and precedes the first playable integration.
const C=2,BUCKETS=5,STEP=100,T0=1_000_000;
const server={requests:[],aborted:0,hold:null,status:new Map()};
const timeOf=i=>T0+i*STEP;
function table(q){
  const inputs=q.get('inputs').split(',').map(Number),end=q.get('end'),times=Array.from({length:32*BUCKETS},(_,i)=>timeOf(i));
  const url=(b,row,extra)=>`/api/science/array/strip?bucket=${b}&row=${row}&inputs=${inputs.join(',')}&of=${end}&format=1${extra}`;
  const chunks=[],sketch={step:4,times:times.filter((_,i)=>i%4===0),chunks:[]};
  for(let b=0;b<BUCKETS;b++){
    for(let r=0;r<32;r+=8)chunks.push({first:32*b+r,count:8,url:url(b,r,`&v=f${b}.${r}`),v:`f${b}.${r}`,source:`f${b}.${r}`});
    sketch.chunks.push({first:8*b,count:8,url:url(b,0,`&step=4&v=s${b}`),v:`s${b}`,source:`s${b}`});
  }
  return {version:4,format:1,id:`t${end}-${inputs.join('.')}`,inputs,pairs:inputs.map(a=>[a,8]),mode:q.get('mode'),reference_input:8,reference:'raw',times,first:0,end:times.at(-1),
    window_start:T0,hours:1,integration_s:STEP,freq_mhz:[400,401],channel_width_mhz:1,chunks,sketch,strip_rows:8,palettes:{},scales:{},missing_rgb:[29,35,43],codes:{phase_missing:65535,phase_missing8:255},
    movie:{id:`t${end}`,inputs:[],lst:times.map(()=>null),first_frame:32,data_first_frame:0,start:T0,end:times.at(-1),window_s:31*STEP,availability:{start:0,end:times.at(-1)},selection:{}}};
}
function strip(q){
  const inputs=q.get('inputs').split(',').map(Number),b=+q.get('bucket'),step=+(q.get('step')??1),first=32*b+ +q.get('row'),pairs=inputs.length,n=pairs*C*8;
  const raw=new Uint8Array(Float32Array.from({length:n},(_,i)=>1+i%8).buffer),body=new Uint8Array(raw.length);
  for(let l=0;l<4;l++)for(let i=0;i<n;i++)body[l*n+i]=raw[4*i+l];
  const header=new TextEncoder().encode(JSON.stringify({version:1,v:q.get('v'),encoding:q.get('encoding'),code:'f32',layout:'pair,channel,time',shape:[pairs,C,8],
    times:Array.from({length:8},(_,i)=>timeOf(first+i*step)),pairs:inputs.map(a=>[a,8]),finite:inputs.map(()=>Array(8).fill(C))}));
  const padded=header.length+(4-header.length%4)%4,out=new Uint8Array(4+padded+body.length);
  new DataView(out.buffer).setUint32(0,padded,true);out.fill(32,4,4+padded);out.set(header,4);out.set(body,4+padded);return out;
}
globalThis.fetch=async(input,init)=>{
  const url=new URL(String(input),'http://monitor/'),q=url.searchParams,path=url.pathname+url.search;
  server.requests.push(path);
  while(server.hold?.(path)){await tick(5);if(init?.signal?.aborted&&++server.aborted)throw new DOMException('Cancelled','AbortError');}
  const failed=[...server.status].find(([k])=>path.includes(k));
  if(failed&&failed[1].times-->0)return new Response(JSON.stringify({detail:failed[1].detail}),{status:failed[1].status});
  if(url.pathname==='/api/science/array/history-strips')return new Response(JSON.stringify(table(q)),{status:200});
  if(url.pathname==='/api/science/array/strip')return new Response(strip(q),{status:200});
  return new Response('{}',{status:404});
};
const tick=ms=>new Promise(r=>setTimeout(r,ms));
async function until(check,what,ms=5000){const t=Date.now();while(!check()){if(Date.now()-t>ms)throw new Error(`timed out: ${what}`);await tick(5);}}
const urlOf=(end,inputs=[1,2],mode='cross')=>historyUrl({inputs,mode,referenceInput:8,reference:'raw',spanDays:1,windowHours:1,context:true,end,band:[390,490]});
const amp={mode:'cross',quantity:'amp',powerScale:'db',spectrum:false,mean:false},base={view:amp,at:undefined,log:true,speed:1,attempt:0};
const reset=()=>{server.requests=[];server.aborted=0;server.hold=null;server.status.clear();};
const asked=(what,enc='amp')=>server.requests.filter(u=>u.startsWith('/api/science/array/strip?')&&u.includes(`encoding=${enc}`)&&u.includes('step=')===(what==='sketch'));

test('a period opens on the sketch of its first window, then every seek draws at once',async()=>{
  const held=/bucket=[034]/;reset();server.hold=u=>u.includes('/strip?')&&(!u.includes('step=')||held.test(u));
  const h=mount(useHistoryStrips,{...base,url:urlOf(1)});
  try{
    assert.equal(h.result.frame,null);
    // With nothing on screen the newest part draws as it comes, the rest of the window loading.
    await until(()=>h.result.current,'first part');
    assert.equal(h.result.pictured,false);assert.ok(h.result.frame.rows.at(-1));assert.equal(h.result.frame.rows[0],undefined);
    server.hold=u=>u.includes('/strip?')&&(!u.includes('step=')||/bucket=[34]/.test(u));
    await until(()=>h.result.pictured,'first picture');
    const f=h.result.frame;
    assert.equal(f.index,32);assert.equal(f.first,1);assert.equal(f.rows.length,32);assert.ok(f.rows.every(r=>r&&!r.full));
    assert.deepEqual(asked('sketch').slice(0,2).map(u=>u.match(/bucket=(\d)/)[1]),['1','0'],'the window first, newest first');
    await until(()=>h.result.ahead===95,'the bucket after it');
    // A seek to a part that is not here draws at once, that part loading.
    h.update({...h.props,at:timeOf(100)});
    assert.equal(h.result.current,true);assert.equal(h.result.frame.index,100);
    assert.equal(h.result.frame.rows.at(-1),undefined);assert.ok(h.result.frame.rows[0]);
    assert.ok(h.result.full<h.result.total);
    server.hold=null;
    await until(()=>h.result.full===h.result.total,'every integration');
    assert.ok(h.result.frame.rows.every(r=>r.full));
    // The next quantity is read ahead; this server's phase strips are broken, which is no error of |V|.
    await until(()=>asked('sketch','phase').length,'phase ahead');await tick(30);assert.equal(h.result.error,'');
  }finally{h.unmount();}
});

test('the last picture stays, with its own times and quantity, until another period or quantity is here',async()=>{
  reset();
  const h=mount(useHistoryStrips,{...base,url:urlOf(2)});
  try{
    await until(()=>h.result.current,'first period');
    const before=h.result.frame;
    server.hold=u=>u.includes('end=3')||u.includes('of=3');
    h.update({...h.props,url:urlOf(3)});await tick(30);
    assert.equal(h.result.current,false);assert.equal(h.result.frame,before);
    server.hold=null;await until(()=>h.result.current,'second period');
    assert.notEqual(h.result.frame.m,before.m);
    const drawn=h.result.frame;server.hold=u=>u.includes('encoding=real');
    h.update({...h.props,url:urlOf(4),view:{...amp,quantity:'real'}});await tick(60);
    assert.equal(h.result.current,false);assert.equal(h.result.frame.view.quantity,'amp');assert.equal(h.result.frame.m,drawn.m);
    server.hold=null;await until(()=>h.result.current,'real part');
    assert.equal(h.result.frame.view.quantity,'real');assert.equal(h.result.frame.kind,'signed');
  }finally{h.unmount();}
});

test('a view that is not open reads its first picture and nothing else; opening it then draws at once',async()=>{
  reset();
  const props={...base,url:urlOf(5),aside:'picture',priority:2},ahead=mount(useHistoryStrips,props);
  let h=null;
  try{
    await until(()=>ahead.result.pictured,'read ahead');await tick(50);
    assert.equal(ahead.result.frame,null);assert.equal(ahead.result.current,false);
    assert.equal(asked('full').length,0);assert.deepEqual(asked('sketch').map(u=>u.match(/bucket=(\d)/)[1]).sort(),['0','1']);assert.equal(asked('sketch','phase').length,0);
    const reads=server.requests.length;server.hold=()=>true;
    h=mount(useHistoryStrips,{...props,aside:undefined,priority:0});
    assert.equal(h.result.current,true);assert.equal(h.result.frame.index,32);
    assert.ok(server.requests.slice(reads).every(u=>!u.includes('history-strips')&&!(u.includes('step=')&&/bucket=[01]&/.test(u)&&u.includes('encoding=amp'))),'nothing is read twice');
  }finally{server.hold=null;ahead.unmount();h?.unmount();}
});

const auto={...base,view:{...amp,mode:'auto',quantity:'power'}},whole=()=>new Set(asked('full','power').map(u=>u.match(/v=(f[^&]*)/)[1])).size;

test('a window that was left reads on until everything it would read is here, and nothing newer',async()=>{
  reset();const real=Date.now;
  const h=mount(useHistoryStrips,{...auto,url:urlOf(9,[1,2],'auto'),aside:'all',priority:2});
  try{
    await until(()=>whole()>=7,'the window and the strips after it');
    Date.now=()=>real()+11_000;h.update({...h.props});stripInternals.loader.pump();  // the idle wait before the rest
    await until(()=>h.result.idle,'all of it');
    assert.equal(h.result.frame,null,'nothing is drawn');
    assert.ok(whole()>=4&&new Set(asked('sketch','power').map(u=>u.match(/bucket=(\d)/)[1])).size===BUCKETS);
    const reads=server.requests.length;await tick(100);assert.equal(server.requests.length,reads);
    assert.equal(server.requests.filter(u=>u.includes('history-strips')).length,1);
  }finally{Date.now=real;h.unmount();}
});

test('closing the window cuts no download when what it read is carried on; dropping that ends them',async()=>{
  reset();server.hold=u=>u.includes('/strip?');
  const props={...auto,url:urlOf(11,[1,2],'auto')},h=mount(useHistoryStrips,props),aborted=()=>server.aborted;
  const request={url:props.url,view:props.view,at:undefined,speed:1,reads:'all'};
  let on=null;
  try{
    await until(()=>asked('sketch','power').length>=2,'downloads run');
    carried.set([request]);h.unmount();
    on=mount(useHistoryStrips,{...props,aside:'all',priority:2});await tick(20);
    assert.equal(aborted(),0);
    server.hold=null;await until(()=>on.result.full===on.result.total&&on.result.total>0,'the window');
    const urls=asked('sketch','power');assert.equal(new Set(urls).size,urls.length,'nothing is read twice');
    server.hold=u=>u.includes('/strip?');on.update({...on.props,at:timeOf(159)});await until(()=>stripInternals.loader.active>0,'more');
    carried.done(request);assert.deepEqual(carried.list,[]);on.unmount();on=null;
    await until(()=>stripInternals.loader.active===0,'every download ended');assert.ok(aborted()>0);
  }finally{server.hold=null;carried.set([]);on?.unmount();}
});

test('a hidden tab loads the open window by finished downloads alone, its timers asleep',async()=>{
  reset();const real=globalThis.setTimeout;
  globalThis.document={hidden:true};
  // Only this file's own waits run.
  globalThis.setTimeout=()=>0;
  const wait=ms=>new Promise(r=>real(r,ms)),h=mount(useHistoryStrips,{...auto,url:urlOf(10,[1,2],'auto')});
  try{
    for(let i=0;i<200&&!h.result.idle;i++)await wait(10);
    assert.equal(h.result.idle,true);assert.equal(h.result.full,h.result.total);assert.ok(whole()>=4);
  }finally{globalThis.setTimeout=real;delete globalThis.document;h.unmount();}
});

test('a parked board reads nothing',async()=>{
  reset();
  const h=mount(useHistoryStrips,{...base,url:urlOf(6),parked:true});
  try{await tick(40);assert.deepEqual(server.requests,[]);assert.equal(h.result.frame,null);}finally{h.unmount();}
});

test('strips the server no longer knows renew the table; a refused table shows its error until it is read again',async()=>{
  reset();server.status.set('of=7',{status:410,detail:'Sequence expired',get times(){return server.requests.filter(u=>u.includes('history-strips')).length<2?1:0;},set times(_){}});
  let h=mount(useHistoryStrips,{...base,url:urlOf(7)});
  try{
    await until(()=>h.result.current&&!h.result.error,'renewed').catch(e=>{{const {index,current,pictured,error,full,total}=h.result;console.log(JSON.stringify({index,current,pictured,error,full,total}),server.requests.slice(0,14).join("\n"));};throw e;});
    assert.equal(server.requests.filter(u=>u.includes('history-strips')).length,2);
  }finally{h.unmount();}
  reset();server.status.set('end=8&',{status:404,detail:'No saved visibility data',times:1});
  h=mount(useHistoryStrips,{...base,url:urlOf(8)});
  try{
    await until(()=>h.result.error,'error');assert.match(h.result.error,/No saved visibility data/);
    h.update({...h.props,attempt:1});await until(()=>h.result.current,'read again');assert.equal(h.result.error,'');
  }finally{h.unmount();}
});
// Failed tables are kept for 30 s on a timer, which would hold the run open.
test.after(()=>setImmediate(()=>process.exit()));
