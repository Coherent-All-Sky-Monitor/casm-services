import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const lib=await import(tsModule(new URL('../src/lib/visibilityStrips.ts',import.meta.url)));
const tun=await import(tsModule(new URL('../src/lib/stripTunnels.ts',import.meta.url)));
const {PlaybackRequestError,transportRetryable}=await import(tsModule(new URL('../src/lib/playbackBuffer.ts',import.meta.url)));

const settle=async()=>{for(let i=0;i<8;i++)await new Promise(r=>setTimeout(r,0));};
function clock(){
  const c={now:0,timers:[]};
  c.schedule=(run,ms)=>{const t={at:c.now+ms,run};c.timers.push(t);return ()=>{const i=c.timers.indexOf(t);if(i>=0)c.timers.splice(i,1);};};
  c.advance=async to=>{
    for(;;){
      const due=c.timers.filter(t=>t.at<=to).sort((a,b)=>a.at-b.at)[0];
      if(!due)break;
      c.timers.splice(c.timers.indexOf(due),1);c.now=Math.max(c.now,due.at);due.run();await settle();
    }
    c.now=to;await settle();
  };
  return c;
}
const PAGE='http://127.0.0.1:8061',O=p=>`http://127.0.0.1:${p}`;
/** Loopback ports: an id string (the identity route answers it), 'refused', 'hang' (no reply), or {status, body}. */
function net(routes){
  const calls=[];
  const fetch=(url,init)=>{
    calls.push(url);
    const port=url.startsWith('http')?new URL(url).port:'8061',r=routes[port]??'refused';
    if(r==='refused')return Promise.reject(new TypeError('Failed to fetch'));
    if(r==='hang')return new Promise((_,reject)=>init.signal.addEventListener('abort',()=>reject(new DOMException('aborted','AbortError'))));
    const reply=typeof r==='object'?r:{status:200,body:{instance:r}};
    return Promise.resolve({ok:reply.status<300,status:reply.status,json:async()=>{if(typeof reply.body==='string')throw new SyntaxError('not JSON');return reply.body;}});
  };
  return {calls,fetch,routes};
}
function tunnels(n,c,ports=[18062,18063,18064,18065]){
  return new tun.StripTunnels({page:{protocol:'http:',hostname:'127.0.0.1',port:'8061'},ports,fetch:n.fetch,timeoutMs:1500,silentMs:5000,intervalMs:60_000,
    maxIntervalMs:900_000,eventMs:30_000,now:()=>c.now,schedule:c.schedule});
}
const probes=(n,from=0)=>n.calls.slice(from).filter(u=>u.endsWith('/api/instance'));

test('an extra port is used only when its identity equals the page origin\'s: wrong id, refused, foreign and silent ports stay unused',async()=>{
  const c=clock(),n=net({8061:'A',18062:'A',18063:'B',18064:{status:200,body:'<html>'},18065:'hang',18066:{status:404,body:{detail:'not found'}}});
  const t=tunnels(n,c,[18062,18063,18064,18065,18066,8061]);
  assert.deepEqual(t.ports.map(p=>p.port),[18062,18063,18064,18065,18066],'the page\'s own port is not an extra port');
  const heard=[];t.subscribe(r=>heard.push(r));
  t.start();await settle();
  assert.deepEqual(t.live(),[O(18062)],'a silent port does not hold the others');
  await c.advance(1_500);
  assert.deepEqual(t.live(),[O(18062)]);assert.deepEqual(heard,[[]]);
  assert.deepEqual(n.calls,[...[18062,18063,18064,18065,18066].map(p=>`${O(p)}/api/instance`),'/api/instance']);
  // No port answering: the page's own id is not read.
  const c2=clock(),n2=net({8061:'A',18063:'B'}),t2=tunnels(n2,c2);
  n2.routes[18063]='refused';t2.start();await settle();
  assert.deepEqual(n2.calls,[18062,18063,18064,18065].map(p=>`${O(p)}/api/instance`));
  assert.deepEqual(t2.live(),[]);
  t.stop();t2.stop();
});

test('the other loopback name of the page\'s own port adds an origin once it answers as the same server',async()=>{
  // The fake network answers by port, so both names of port 8061 reach server A.
  const c=clock(),n=net({8061:'A'}),names=['localhost','127.0.0.1'];
  const at=(hostname,port='8061')=>new tun.StripTunnels({page:{protocol:'http:',hostname,port},ports:[18062],names,fetch:n.fetch,timeoutMs:1500,silentMs:5000,intervalMs:60_000,
    maxIntervalMs:900_000,eventMs:30_000,now:()=>c.now,schedule:c.schedule});
  for(const [page,other] of [['localhost','127.0.0.1'],['127.0.0.1','localhost']]){
    const t=at(page),origin=`http://${other}:8061`;
    assert.deepEqual(t.ports.map(p=>p.origin),[origin,`http://${page}:18062`]);
    assert.equal(t.originFor('/a'),'','not before its probe');
    t.start();await settle();assert.deepEqual(t.live(),[origin]);
    assert.equal(t.named(origin),true);assert.equal(t.named(`http://${page}:18062`),false);
    const taken=Array.from({length:400},(_,k)=>t.originFor(`/strip?bucket=${k}`)).filter(o=>o===origin).length;
    assert.ok(taken>150&&taken<250,`half of the strips: ${taken}`);
    t.stop();
  }
  // Another service under the other name stays unused.
  const foreign=at('localhost');const fetchBy=n.fetch;
  n.fetch=(url,init)=>url.startsWith('http://127.0.0.1:8061')?Promise.resolve({ok:true,status:200,json:async()=>({instance:'B'})}):fetchBy(url,init);
  const t=new tun.StripTunnels({...foreign.o,fetch:n.fetch});t.start();await settle();assert.deepEqual(t.live(),[]);t.stop();
  // A page on the default port has no port to repeat.
  assert.deepEqual(at('localhost','').ports.map(p=>p.port),[18062]);
});

test('only a page at 127.0.0.1 or localhost uses extra ports',()=>{
  for(const host of ['127.0.0.1','localhost'])assert.equal(tun.loopbackPage({hostname:host}),true);
  for(const host of ['local.example','[::1]','127.0.0.2','localhost.example','198.51.100.11'])assert.equal(tun.loopbackPage({hostname:host}),false);
});

test('a tunnel opened later is picked up on the schedule or at once on an event; closed ports back off to 15 min',async()=>{
  const c=clock(),n=net({8061:'A'}),t=tunnels(n,c);
  t.start();await settle();
  const at=[];let seen=probes(n).length;
  for(let s=1;s<=3600;s++){await c.advance(s*1000);const k=probes(n).length;if(k>seen){at.push(s);seen=k;}}
  // One probe per closed port per round (each a browser console error): 60 s, doubling, capped at 900 s.
  assert.deepEqual(at,[60,180,420,900,1800,2700,3600]);
  assert.equal(probes(n).length,4*8);
  // Opened now, found at the next round...
  n.routes[18063]='A';
  await c.advance(4499_000);assert.deepEqual(t.live(),[]);
  await c.advance(4500_000);assert.deepEqual(t.live(),[O(18063)]);
  // ...or at once when the window regains focus, at most once per 30 s.
  n.routes[18064]='A';const before=n.calls.length;
  t.trigger();await settle();assert.deepEqual(t.live(),[O(18063),O(18064)]);
  const after=n.calls.length;assert.ok(after>before);
  await c.advance(4510_000);t.trigger();await settle();assert.equal(n.calls.length,after,'second event within 30 s: no probe');
  // An event while stopped makes every port due; the next start probes them.
  t.stop();n.routes[18065]='A';await c.advance(4600_000);t.trigger();await settle();assert.equal(n.calls.length,after);
  t.start();await settle();assert.deepEqual(t.live(),[O(18063),O(18064),O(18065)]);
  t.stop();
});

test('a live port that stops answering, or answers for another server, is retired and listeners hear which',async()=>{
  const c=clock(),n=net({8061:'A',18062:'A',18063:'A'}),t=tunnels(n,c),heard=[];
  t.subscribe(r=>heard.push(r));t.start();await settle();
  assert.deepEqual(t.live(),[O(18062),O(18063)]);
  n.routes[18062]='refused';n.routes[18063]='B';
  await c.advance(59_999);assert.equal(t.live().length,2);
  await c.advance(60_000);assert.deepEqual(t.live(),[]);
  assert.deepEqual(heard,[[],[],[O(18062)],[O(18063)]]);
  // Retired until a probe succeeds.
  n.routes[18062]='A';await c.advance(119_999);assert.deepEqual(t.live(),[]);
  await c.advance(120_000);assert.deepEqual(t.live(),[O(18062)]);
  t.stop();
});

test('on a busy tunnel, where a probe gets no reply in time, the other name stays in use and is found soon',async()=>{
  const c=clock(),n=net({8061:'hang'}),other='http://127.0.0.1:8061';
  const t=new tun.StripTunnels({page:{protocol:'http:',hostname:'localhost',port:'8061'},ports:[],names:['localhost','127.0.0.1'],fetch:n.fetch,timeoutMs:1500,silentMs:5000,
    intervalMs:60_000,maxIntervalMs:900_000,eventMs:30_000,now:()=>c.now,schedule:c.schedule});
  t.start();await settle();await c.advance(1_500);assert.deepEqual(t.live(),[]);
  n.routes[8061]='A';await c.advance(6_499);assert.deepEqual(t.live(),[]);
  await c.advance(6_500);assert.deepEqual(t.live(),[other],'asked again after 5 s, not a minute');
  // In use: silence at the next probe changes nothing, and strips that arrive put the probe off.
  n.routes[8061]='hang';let before=probes(n).length;
  await c.advance(66_500);assert.equal(probes(n).length,before+1);await c.advance(68_000);assert.deepEqual(t.live(),[other]);
  before=probes(n).length;await c.advance(120_000);t.ok(other);await c.advance(179_000);assert.equal(probes(n).length,before);
  // Leaving and opening the page again: used at once, and probed.
  t.stop();assert.equal(t.originFor('/a'),'');
  t.start();assert.deepEqual(t.live(),[other]);assert.equal(probes(n).length,before+1);
  // A server that answers as another one, or refuses, is still dropped.
  n.routes[8061]='refused';await c.advance(181_000);t.fault(other);await settle();assert.deepEqual(t.live(),[]);
  t.stop();
});

test('one transport fault makes a port suspect and probes it; two before a success retire it; a strip or probe success clears the count',async()=>{
  const c=clock(),n=net({8061:'A',18062:'A'}),t=tunnels(n,c),heard=[];
  t.subscribe(r=>heard.push(r));t.start();await settle();
  const before=probes(n).length;
  assert.equal(t.fault(O(18062)),true);await settle();
  assert.deepEqual(probes(n,0).slice(before),[`${O(18062)}/api/instance`,'/api/instance'],'probed at once');
  assert.deepEqual(t.live(),[O(18062)],'the probe answered: still live');
  t.fault(O(18062));await settle();assert.deepEqual(t.live(),[O(18062)],'the answered probe had cleared the count');
  t.ok(O(18062));t.fault(O(18062));await settle();assert.deepEqual(t.live(),[O(18062)],'the success reset the count');
  // Two faults while the probe is still out retire the port; the probe then times out.
  n.routes[18062]='hang';t.fault(O(18062));t.fault(O(18062));assert.deepEqual(t.live(),[]);assert.deepEqual(heard.at(-1),[O(18062)]);
  await c.advance(c.now+1_500);assert.deepEqual(t.live(),[]);
  assert.equal(t.fault('http://127.0.0.1:9999'),false,'not an extra port');
  // A suspect port whose probe fails is retired by the probe.
  const c2=clock(),n2=net({8061:'A',18062:'A'}),t2=tunnels(n2,c2);t2.start();await settle();
  n2.routes[18062]='refused';t2.fault(O(18062));await settle();assert.deepEqual(t2.live(),[]);
  t.stop();t2.stop();
});

test('strips are spread by rendezvous over the page and the live ports; a strip keeps its origin while they hold',async()=>{
  const keys=Array.from({length:2000},(_,k)=>`/api/science/array/strip?bucket=${k>>2}&t0=${k}&inputs=1,2,3&v=${k.toString(16)}&format=2&encoding=amp`);
  const live=async ports=>{const c=clock(),n=net({8061:'A'});for(const p of ports)n.routes[p]='A';const t=tunnels(n,c);t.start();await settle();return t;};
  const all=await live([18062,18063,18064,18065]),again=await live([18062,18063,18064,18065]);
  const map=keys.map(k=>all.originFor(k));
  assert.deepEqual(keys.map(k=>again.originFor(k)),map,'another session with the same ports: the same origins (HTTP cache hits)');
  const counts=new Map();map.forEach(o=>counts.set(o,(counts.get(o)??0)+1));
  assert.equal(counts.size,5);for(const n of counts.values())assert.ok(n>320&&n<480,`even spread: ${[...counts.values()]}`);
  // A port that is not live is never chosen: its strips go elsewhere, the others stay put.
  const three=await live([18062,18063,18064]),moved=keys.filter((k,i)=>three.originFor(k)!==map[i]);
  assert.ok(moved.every(k=>all.originFor(k)===O(18065)));
  assert.ok(keys.every(k=>three.originFor(k)!==O(18065)));
  // A new port takes strips only to itself.
  assert.ok(keys.filter((k,i)=>three.originFor(k)!==map[i]).every(k=>all.originFor(k)===O(18065)));
  const none=await live([]);assert.ok(keys.every(k=>none.originFor(k)===''),'no live port: the page origin');
  all.stop();assert.ok(keys.every(k=>all.originFor(k)===''),'stopped: the page origin only');
  for(const t of [again,three,none])t.stop();
});

function cancellable(signal,onStart){
  onStart?.();
  return new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError'))));
}
const strip=url=>({url,v:'v',encoding:'amp',code:'f32',times:[],targets:[1],pairs:1,channels:1,count:1,cells:1,finite:new Uint16Array(1),bytes:10});

/** A loader with origins from a fixed map ('' page origin), and controllable downloads. */
function rig(assign,{extra=2,total=Infinity,fault,ok}={}){
  const started=[],pending=new Map(),faults=[],oks=[];
  const loader=new lib.StripLoader(new lib.StripCache(1e9),(url,signal,background,origin)=>new Promise((resolve,reject)=>{
    started.push([url,origin]);pending.set(url,{resolve,reject,signal,origin});
    signal.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')));}),()=>{},
    {concurrency:4,prefetch:true,paused:()=>false,estimate:()=>1,keep:()=>new Set(),
      origins:{of:url=>assign(url),limit:()=>extra,total,fault:(o,e)=>{faults.push(o);return fault?fault(o,e):transportRetryable(e);},ok:o=>{oks.push(o);ok?.(o);}}});
  const finish=async(url,error)=>{const p=pending.get(url);pending.delete(url);if(error)p.reject(error);else p.resolve(strip(url));await settle();};
  return {loader,started,pending,faults,oks,finish};
}

test('each origin has its own foreground limit in priority order; the background connection stays global',async()=>{
  const where={};for(let k=0;k<12;k++)where[`f${k}`]=k%3===0?'':k%3===1?'X':'Y';
  const r=rig(u=>where[u]??'Z');
  r.loader.plan(Array.from({length:12},(_,k)=>`f${k}`),['b1','b2']);
  assert.deepEqual(r.started,[['f0',''],['f1','X'],['f2','Y'],['f3',''],['f4','X'],['f5','Y'],['f6',''],['f9','']]);
  assert.equal(r.loader.activeOn('X'),2);assert.equal(r.loader.activeOn(''),4);
  // A finished X strip starts the next X strip, not a page-origin one.
  await r.finish('f1');assert.deepEqual(r.started.slice(8),[['f7','X']]);
  for(const u of ['f0','f2','f3','f4','f5','f6','f7','f9'])await r.finish(u);
  for(const u of r.started.slice(9).map(x=>x[0]))await r.finish(u);
  assert.equal(r.started.filter(x=>x[0].startsWith('f')).length,12);
  // Foreground done: one prefetch at a time, whatever its origin.
  assert.deepEqual(r.started.filter(x=>x[0].startsWith('b')),[['b1','Z']]);
  await r.finish('b1');assert.deepEqual(r.started.filter(x=>x[0].startsWith('b')),[['b1','Z'],['b2','Z']]);
  r.loader.stop();
});

test('the foreground total caps strips over all origins, in priority order',async()=>{
  const where={};for(let k=0;k<20;k++)where[`f${k}`]=['','X','Y','Z'][k%4];
  const r=rig(u=>where[u],{extra:3,total:8});
  r.loader.plan(Array.from({length:20},(_,k)=>`f${k}`),[]);
  assert.deepEqual(r.started.map(x=>x[0]),['f0','f1','f2','f3','f4','f5','f6','f7']);
  assert.equal(r.loader.active,8);
  await r.finish('f2');assert.deepEqual(r.started.slice(8).map(x=>x[0]),['f8'],'one finished, one starts: the first open strip');
  r.loader.stop();
});

test('an extra port: a readable server error goes to the page origin without blaming the port; a transport failure is a fault',async()=>{
  const c=clock(),n=net({8061:'A',18062:'A'}),t=tunnels(n,c);t.start();await settle();
  const r=rig(()=>O(18062),{fault:(o,e)=>t.failed(o,e)});
  r.loader.plan(['f1','f2'],[]);
  const before=probes(n).length;
  await r.finish('f1',new PlaybackRequestError('Waterfall strip unavailable (500)',500));
  assert.deepEqual(r.started.slice(2),[['f1','']],'tried on the page origin at once');
  assert.equal(probes(n).length,before,'no probe: the port answered');
  await r.finish('f2',new PlaybackRequestError('Waterfall strip unavailable (503)',503));
  assert.deepEqual(t.live(),[O(18062)],'two server errors: the port stays live');
  // A 500 without the CORS header (an unhandled server exception) reaches the page as a transport failure.
  assert.equal(t.failed(O(18062),new PlaybackRequestError('Connection to the monitor was interrupted')),true);
  await settle();assert.deepEqual(t.live(),[O(18062)],'one fault: probed, answered, still live');
  assert.equal(t.failed(O(18062),new PlaybackRequestError('Saved timestamps changed',409)),false,'409: renewal, not a retry elsewhere');
  t.stop();r.loader.stop();
});

test('with only the page forward, focus, shown-tab and online events do not probe: the timer\'s backoff holds',async()=>{
  const c=clock(),n=net({8061:'A'}),t=tunnels(n,c);
  t.start();await settle();assert.equal(probes(n).length,4);
  for(let s=31;s<3600;s+=31){await c.advance(s*1000);t.trigger();await settle();}
  await c.advance(3_599_000);
  assert.equal(probes(n).length,4*7,'7 rounds in the first hour (0, 60, 180, 420, 900, 1800, 2700 s), each 4 refused probes');
  t.stop();
});

test('stopping drops the live ports: a returning page probes before sending strips there',async()=>{
  const c=clock(),n=net({8061:'A',18062:'A'}),t=tunnels(n,c);
  t.start();await settle();assert.deepEqual(t.live(),[O(18062)]);
  t.stop();assert.deepEqual(t.live(),[]);
  n.routes[18062]='refused';await c.advance(10_000);
  t.start();assert.equal(t.originFor('/api/science/array/strip?bucket=1'),'','nothing goes to the port before its probe');
  await settle();assert.deepEqual(t.live(),[],'the tunnel had closed');
  n.routes[18062]='A';t.trigger();await settle();assert.deepEqual(t.live(),[O(18062)],'it had been live: events probe');
  t.stop();
});

test('a view left and opened again while closed ports are asked does not ask them over and over',async()=>{
  const c=clock(),n=net({8061:'A'}),refused=n.fetch;
  const t=tunnels({fetch:async(...a)=>{await new Promise(r=>setTimeout(r,0));return refused(...a);}},c);
  t.start();t.stop();t.start();for(let i=0;i<10;i++)await settle();
  assert.ok(probes(n).length<=8,`${probes(n).length} probes of 4 ports`);
  await c.advance(59_000);assert.ok(probes(n).length<=8);
  t.stop();
});

test('a transport failure on an extra port is tried on the page origin at once; a server refusal there is an ordinary failure',async()=>{
  const r=rig(()=> 'X');
  r.loader.plan(['f1','f2','f3'],[]);
  assert.deepEqual(r.started,[['f1','X'],['f2','X']]);
  await r.finish('f1',new PlaybackRequestError('Connection to the monitor was interrupted'));
  assert.deepEqual(r.faults,['X']);
  assert.deepEqual(r.started.slice(2),[['f1',''],['f3','X']],'f1 again at once on the page origin');
  await r.finish('f1');assert.equal(r.loader.failure(['f1']),undefined);
  // 409 from the extra port: same server; the strip fails as on the page origin (renewal), not retried there.
  await r.finish('f2',new PlaybackRequestError('Saved timestamps changed',409));
  assert.equal(r.loader.failure(['f2']).status,409);
  assert.ok(!r.started.some(([u,o])=>u==='f2'&&o===''));
  await r.finish('f3');assert.deepEqual(r.oks,['X']);
  r.loader.stop();
});

test('a retired port\'s running strips are aborted and finish on the page origin; leaving the page aborts every origin',async()=>{
  const c=clock(),n=net({8061:'A',18062:'A'}),t=tunnels(n,c);
  t.start();await settle();
  const r=rig(u=>t.originFor(u),{extra:2,fault:(o,e)=>transportRetryable(e)&&t.fault(o),ok:o=>t.ok(o)});
  t.subscribe(retired=>{for(const o of retired)r.loader.leave(o);r.loader.pump();});
  const urls=Array.from({length:40},(_,k)=>`/api/science/array/strip?bucket=${k}&encoding=amp`);
  r.loader.plan(urls,[]);
  const onPort=r.started.filter(([,o])=>o===O(18062)).map(([u])=>u);
  assert.equal(onPort.length,2);assert.equal(r.loader.activeOn(''),4);
  const signals=onPort.map(u=>r.pending.get(u).signal);
  // The tunnel dies: one strip fails, the probe is refused, the port retires.
  n.routes[18062]='refused';
  await r.finish(onPort[0],new PlaybackRequestError('Connection to the monitor was interrupted'));
  assert.deepEqual(t.live(),[]);
  // While the port was suspect (its probe running) it took one more strip; all were aborted.
  const sent=r.started.filter(([,o])=>o===O(18062)).map(([u])=>u),mark=r.started.length;
  assert.equal(sent.length,3);
  assert.ok(signals[1].aborted,'the other running strip on the dead port was aborted');
  assert.equal(r.loader.activeOn(O(18062)),0);
  assert.equal(r.loader.activeOn(''),4,'they wait for a page-origin slot, in priority order');
  // Every strip completes on the page origin, those from the dead port included.
  while(r.pending.size)for(const u of [...r.pending.keys()])await r.finish(u);
  assert.equal(new Set(r.started.map(([u])=>u)).size,40);
  for(const u of sent)assert.ok(r.started.some(([v,o])=>v===u&&o===''),`${u} finished on the page origin`);
  assert.ok(r.started.slice(mark).every(([,o])=>o===''),'nothing more goes to the retired port');
  // Leaving the page: requests on every origin are aborted.
  n.routes[18062]='A';await c.advance(60_000);assert.deepEqual(t.live(),[O(18062)]);
  const more=Array.from({length:12},(_,k)=>`/api/science/array/strip?bucket=${100+k}&encoding=amp`);
  r.loader.plan(more,[]);
  const running=[...r.pending.values()];
  assert.ok(running.some(p=>p.origin==='')&&running.some(p=>p.origin===O(18062)));
  r.loader.plan([],[]);t.stop();await settle();
  assert.ok(running.every(p=>p.signal.aborted));assert.equal(r.loader.active,0);
  r.loader.stop();
});

test('without extra origins the loader keeps one limit for the page origin, as before',async()=>{
  const started=[];
  const loader=new lib.StripLoader(new lib.StripCache(1e9),(url,signal,background,origin)=>cancellable(signal,()=>started.push([url,origin])),()=>{},
    {concurrency:4,prefetch:true,paused:()=>false,estimate:()=>1,keep:()=>new Set()});
  loader.plan(['a','b','c','d','e','f'],['g']);
  assert.deepEqual(started,[['a',''],['b',''],['c',''],['d','']]);
  loader.stop();
});
