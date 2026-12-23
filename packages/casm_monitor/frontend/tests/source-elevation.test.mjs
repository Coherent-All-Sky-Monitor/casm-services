import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';
import {mount} from './fake-react.mjs';

const react=new URL('./fake-react.mjs',import.meta.url).href;
const sky=await import(tsModule(new URL('../src/components/vis/skyEvents.ts',import.meta.url),{react}));
const {rasterPlace}=await import(tsModule(new URL('../src/components/vis/rasterPlace.ts',import.meta.url)));
const selection=await import(tsModule(new URL('../src/components/vis/visSelection.ts',import.meta.url)));
const tick=()=>new Promise(r=>setTimeout(r,0));

// Server replies (sky_events.events) for the UTC days 2026-12-21 and 2027-06-21.
const fixtures=JSON.parse(readFileSync(new URL('./sky-fixtures.json',import.meta.url),'utf8'));
const DEC=fixtures['2026-12-21'],JUN=fixtures['2027-06-21'];
const D=86400;
const transit=(r,source)=>r.events.find(e=>e.source===source&&e.kind==='transit').time;
/** Vertices [x, y] of an SVG path of M and L commands, with the piece they start. */
const vertices=d=>[...d.matchAll(/([ML])(-?[\d.]+) (-?[\d.]+)/g)].map(m=>({move:m[1]==='M',x:+m[2],y:+m[3]}));

test('requests whole UTC days, so a rolling view asks again only on a new day',()=>{
  const DAY0=1796601600,t1=DAY0+20*3600,url=sky.skyEventsUrl(t1-D,t1);
  assert.equal(url,`/api/science/sky-events?start=${DAY0-D}&end=${DAY0+D}&v=3`);
  // The 137 s refresh keeps the URL until the window end enters the next day.
  for(let k=1;k<20;k++)assert.equal(sky.skyEventsUrl(t1-D+k*137.44,t1+k*137.44),url);
  assert.notEqual(sky.skyEventsUrl(DAY0+D+700-D,DAY0+D+700),url);
  const [a,b]=sky.skySpan(t1-D,t1);
  assert.ok(b-a<=3*D&&(b-a)%D===0&&a%D===0);
});

test('curve vertices land where the raster draws the same time, under box zoom and pan',()=>{
  const W=412,h=29;
  for(const r of [DEC,JUN]){
  const e=r.elevation;
  // The raster spans its cell edges [T0, T1]; the plotted range is the full raster, a zoom, a pan, or a rolling edge.
  const full=[r.start+300,r.end-200,390.6,484.4],sun=transit(r,'sun');
  const ranges=[[full[0],full[1],full[2],full[3]],[sun-5400,sun+5400,400,450],[sun-3600,sun+7200,400,450],[full[0]+5000,full[1],390.6,484.4]];
  for(const range of ranges){
    const place=rasterPlace(full,range),[t0,t1]=range;
    // The raster's own mapping of a time to a CSS px of the plot box.
    const rasterX=t=>(place.left+(t-full[0])/(full[1]-full[0])*place.width)*W;
    for(const source of sky.SKY_SOURCES){
      const points=vertices(sky.elevationPath(e,source,t0,t1,W,h));
      let checked=0;
      e.deg[source].forEach((deg,k)=>{
        const t=e.start+k*e.step_s;
        if(!(t>t0&&t<t1)||deg<0)return;
        const x=rasterX(t),y=sky.elevationY(deg,h);
        assert.ok(points.some(p=>Math.abs(p.x-x)<=.05&&Math.abs(p.y-y)<=.05),`${source} sample at ${t} not at x ${x.toFixed(2)}`);
        checked++;
      });
      assert.ok(checked>0||source!=='sun',`${source}: no samples checked`);
      // The path ends at the plotted range's edges, never beyond.
      for(const p of points)assert.ok(p.x>=-.05&&p.x<=W+.05);
    }
  }
  // Pan by 30 min: the same sample moves by 30 min of the span in px.
  const k=Math.round((sun-e.start)/e.step_s),t=e.start+k*e.step_s;
  const at=(t0,t1)=>vertices(sky.elevationPath(e,'sun',t0,t1,W,h)).find(p=>Math.abs(p.y-sky.elevationY(e.deg.sun[k],h))<=.05&&Math.abs(p.x-(t-t0)/(t1-t0)*W)<=.05);
  const a=at(sun-5400,sun+5400),b=at(sun-3600,sun+7200);
  assert.ok(a&&b&&Math.abs((a.x-b.x)-1800/10800*W)<=.1);
  }
});

test('nothing is drawn below the horizon; each piece ends on it at the crossing',()=>{
  const e={start:0,step_s:300,deg:{sun:[-10,10,20,-20,-5,5,15],'cyg-a':[-1,-2,-3,-4,-5,-6,-7],'cas-a':[6,8,10,12,10,8,6]}};
  const W=600,h=29,t1=1800,x=t=>t/t1*W,y0=sky.elevationY(0,h);
  const p=vertices(sky.elevationPath(e,'sun',0,t1,W,h));
  // Up from 150 s (-10 -> 10) to 750 s (20 -> -20), and again from 1350 s (-5 -> 5) to the end.
  assert.deepEqual(p.map(v=>v.move),[true,false,false,false,true,false,false]);
  assert.ok(Math.abs(p[0].x-x(150))<=.05&&Math.abs(p[0].y-y0)<=.05);
  assert.ok(Math.abs(p[3].x-x(750))<=.05&&Math.abs(p[3].y-y0)<=.05);
  assert.ok(Math.abs(p[4].x-x(1350))<=.05&&Math.abs(p[4].y-y0)<=.05);
  assert.ok(p.every(v=>v.y<=y0+.05),'no vertex below the horizon line');
  assert.equal(sky.elevationPath(e,'cyg-a',0,t1,W,h),'','a source below the horizon throughout draws nothing');
  // A zoom that starts below the horizon starts the curve at the crossing.
  const z=vertices(sky.elevationPath(e,'sun',100,700,W,h));
  assert.ok(z[0].move&&Math.abs(z[0].x-(150-100)/600*W)<=.05);
  // 0 to 90 deg over the drawing height, with its top and bottom space.
  assert.equal(sky.elevationY(90,h),sky.STRIP_PAD.top);
  assert.equal(sky.elevationY(0,h),h-sky.STRIP_PAD.bottom);
  assert.deepEqual([sky.stripHeight(false,412),sky.stripHeight(false,149),sky.stripHeight(true,149)],[60,60,90]);
  // Before the panel's width is measured (passed as Infinity): the normal height, so normal panels never draw 24 px first.
  assert.equal(sky.stripHeight(false,Infinity),60);
});

test('hover: elevations interpolated between the 5 min samples, whole degrees',()=>{
  const e={start:1000,step_s:300,deg:{sun:[10,20,-4,-6],'cyg-a':[40,41,42,43],'cas-a':[30.4,30.6,30.8,31]}};
  assert.equal(sky.elevationAt(e,'sun',1000),10);
  assert.equal(sky.elevationAt(e,'sun',1150),15);
  assert.equal(sky.elevationAt(e,'sun',1300+75),20-24/4);
  assert.equal(sky.elevationAt(e,'sun',1900),-6);
  assert.equal(sky.elevationAt(e,'sun',999),undefined);
  assert.equal(sky.elevationAt(e,'sun',1901),undefined);
  const r={elevation:e,events:[]};
  assert.equal(sky.elevationText(r,1150),'Sun 15 deg, Cyg A 41 deg, Cas A 31 deg');
  assert.equal(sky.elevationText(r,1600),'Sun down, Cyg A 42 deg, Cas A 31 deg');
  assert.equal(sky.elevationText(r,500),'');
  assert.equal(sky.elevationText(null,1150),'');
  // The real samples: the December Sun transit near 29 deg.
  assert.match(sky.elevationText(DEC,transit(DEC,'sun')),/^Sun 29 deg, Cyg A \d+ deg, Cas A \d+ deg, Tau A (?:\d+ deg|down)$/);
});

test('a plotted range past the held samples: nothing drawn there, a gap note in the hover lines',()=>{
  const e={start:1000,step_s:300,deg:{sun:[10,20,30,40],'cyg-a':[-5,-4,-3,-2],'cas-a':[30,31,32,33]}},r={elevation:e,events:[]};
  // Samples cover 1000 to 1900 s.
  assert.deepEqual(sky.elevationCover(e,1000,1900),[0,1]);
  assert.deepEqual(sky.elevationCover(e,700,1900),[.25,1]);
  assert.deepEqual(sky.elevationCover(e,1300,2500),[0,.5]);
  assert.equal(sky.elevationCover(e,2000,2600),null);
  // Covered: the elevations only.
  assert.deepEqual(sky.elevationLines(r,1000,1900,1150),['Sun 15 deg, Cyg A down','Cas A 31 deg']);
  // Partly covered: the note, in every hover of that panel; over the gap the note alone.
  assert.deepEqual(sky.elevationLines(r,700,1900,1150),['Sun 15 deg, Cyg A down','Cas A 31 deg',sky.ELEVATION_GAP]);
  assert.deepEqual(sky.elevationLines(r,700,1900,800),[sky.ELEVATION_GAP]);
  assert.deepEqual(sky.elevationLines(r,2000,2600,2100),[sky.ELEVATION_GAP]);
  assert.deepEqual(sky.elevationLines(null,700,1900,800),[]);
  // The path stays inside the covered part: x from 25% of the width.
  const W=400,p=vertices(sky.elevationPath(e,'sun',700,1900,W,29));
  assert.ok(Math.abs(p[0].x-.25*W)<=.05&&p.every(v=>v.x>=.25*W-.05));
  assert.equal(sky.elevationPath(e,'sun',2000,2600,W,29),'');
});

test('toggle off, or the Spectrum view, asks nothing; one request per day; a failure is tried once per renewal',async()=>{
  sky.clearSkyEvents();
  const reply=DEC,asked=[];let fail=false;
  const fetcher=url=>{asked.push(url);return fail?Promise.reject(new Error('HTTP 500')):Promise.resolve(reply);};
  const Hook=p=>sky.useSkyEvents(p.on&&!sky.skyBlocked(p.view),p.t0,p.t1,p.renewal,fetcher);
  const t1=DEC.start+20*3600;
  const h=mount(Hook,{on:false,view:'dynamic',t0:t1-D,t1,renewal:1});
  await tick();
  assert.deepEqual(asked,[]);assert.equal(h.result.events,undefined);
  h.update({on:true,view:'spectrum',t0:t1-D,t1,renewal:1});await tick();
  assert.deepEqual(asked,[]);
  assert.equal(sky.skyShown(false,h.result),undefined);
  h.update({on:true,view:'dynamic',t0:t1-D,t1,renewal:1});
  assert.equal(h.result.events,null,'loading');
  await tick();await tick();
  assert.equal(asked.length,1);assert.equal(h.result.events,reply);
  // Refreshes within the day: no request.
  h.update({on:true,view:'matrix',t0:t1-D+137,t1:t1+137,renewal:2});await tick();
  assert.equal(asked.length,1);
  // Off again, then on: the held reply, no request.
  h.update({on:false,view:'matrix',t0:t1-D+137,t1:t1+137,renewal:2});await tick();
  h.update({on:true,view:'matrix',t0:t1-D+137,t1:t1+137,renewal:2});await tick();
  assert.equal(asked.length,1);assert.equal(h.result.events,reply);
  h.unmount();
  // A failing read: a notice, an empty strip, no retry until the next renewal, then exactly one.
  sky.clearSkyEvents();fail=true;asked.length=0;
  const g=mount(Hook,{on:true,view:'dynamic',t0:t1-D,t1,renewal:1});
  await tick();await tick();await tick();
  assert.equal(asked.length,1);assert.match(g.result.error,/500/);assert.equal(sky.skyShown(true,g.result),null,'the strip keeps its height, nothing drawn');
  assert.equal(sky.skyShown(false,g.result),undefined,'off: no strip');
  g.update({on:true,view:'dynamic',t0:t1-D,t1,renewal:1});await tick();await tick();
  assert.equal(asked.length,1,'no retry storm');
  g.update({on:true,view:'dynamic',t0:t1-D,t1,renewal:2});await tick();await tick();
  assert.equal(asked.length,2,'one retry on the next renewal');
  fail=false;
  g.update({on:true,view:'dynamic',t0:t1-D,t1,renewal:3});await tick();await tick();
  assert.equal(asked.length,3);assert.equal(g.result.events,reply);assert.equal(g.result.error,'');
  g.unmount();
});

test('Source elevation is on by default, remembered as vis.elevation',()=>{
  assert.equal(selection.VIS_DEFAULTS.elevation,true);
  assert.ok(!('skyMarkers' in selection.VIS_DEFAULTS));
  assert.equal(selection.visStateKey('elevation'),'vis.elevation');
});
