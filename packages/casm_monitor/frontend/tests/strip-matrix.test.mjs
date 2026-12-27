import assert from 'node:assert/strict';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const matrix=await import(tsModule(new URL('../src/components/vis/stripMatrixModel.ts',import.meta.url)));
const lib=await import(tsModule(new URL('../src/lib/visibilityStrips.ts',import.meta.url)));
const selection=await import(tsModule(new URL('../src/components/vis/visSelection.ts',import.meta.url)));

test('All pairs columns are cross tables: reference order[j], rows order[0..j]',()=>{
  assert.deepEqual(matrix.matrixColumns([31,8,9]),[{reference:31,rows:[31]},{reference:8,rows:[31,8]},{reference:9,rows:[31,8,9]}]);
  // n(n+1)/2 cells, every unordered pair once.
  const order=[...Array(15).keys()],cells=matrix.matrixColumns(order).flatMap(c=>c.rows.map(r=>`${r}:${c.reference}`));
  assert.equal(cells.length,120);assert.equal(new Set(cells).size,120);
});

test('All pairs memory bound: 15 antennas fit at 24 h; a larger matrix names only choices the controls offer',()=>{
  const limit=576*1024**2,bytes=matrix.cellBytes('amp',2);
  assert.equal(bytes,2);assert.equal(matrix.cellBytes('phase',2),1);assert.equal(matrix.cellBytes('amp',1),4);
  // 24 h at 137.4 s integrations (629) plus one strip before the window: 637 rows.
  assert.equal(matrix.matrixRows(629),637);
  const fit15=matrix.matrixFit(15,3072,637,bytes,limit);
  assert.equal(fit15.fits,true);assert.equal(Math.round(fit15.need/1e6),470);
  const fit24=matrix.matrixFit(24,3072,637,bytes,limit);
  assert.equal(fit24.fits,false);assert.equal(fit24.antennas,17);
  assert.ok(matrix.matrixBytes(17,3072,637,bytes)<=limit&&matrix.matrixBytes(18,3072,637,bytes)>limit);
  // The page decides from the snapshot alone (samples), as the hook does.
  const snapshot=(quantity,hours,samples=629)=>({data:{reference:'raw',t1:0,freq_mhz:new Array(3072).fill(400),samples},quantity,hours,band:[390,490]});
  assert.equal(matrix.matrixFitOf(snapshot('amp','24'),15,2,limit).fits,true);
  const over=matrix.matrixFitOf(snapshot('amp','24'),24,2,limit);
  assert.equal(over.fits,false);assert.deepEqual(over.choices,['17 antennas or fewer','a 6 h window','Phase']);
  assert.equal(matrix.matrixTileNote(24,24,over.choices),
    '24 antennas over 24 h is drawn from full pictures, which is slow on a tunnel. 17 antennas or fewer, a 6 h window, or Phase loads strip by strip.');
  assert.equal(matrix.matrixFitOf(snapshot('phase','24'),24,2,limit).fits,true);
  // 48 antennas: 2 h is the longest offered window that fits; Phase does not fit.
  assert.deepEqual(matrix.matrixFitOf(snapshot('amp','24'),48,2,limit).choices,['17 antennas or fewer','a 2 h window']);
  assert.deepEqual(matrix.matrixFitOf(snapshot('real','6',158),48,2,limit).choices,['33 antennas or fewer','a 2 h window','Phase']);
  assert.match(matrix.matrixTileNote(30,0.5,[]),/^30 antennas over 30 min is drawn from full pictures, which is slow on a tunnel\.$/);
  for(const n of [18,24,30,40,48])for(const hours of ['24','6','2']){
    for(const c of matrix.matrixFitOf(snapshot('amp',hours,Math.round(629*Number(hours)/24)),n,2,limit).choices){
      const w=c.match(/^a (.+) window$/)?.[1];
      if(w)assert.ok(['30 min','2 h','6 h'].includes(w),`${n} antennas at ${hours} h: ${c}`);
    }
  }
  assert.equal(matrix.matrixLimitMessage(24,24,over.need,limit,over.choices),
    'All pairs of 24 antennas over 24 h needs 1,174 MB of waterfall data in this tab, over the 604 MB limit. 17 antennas or fewer, a 6 h window, or Phase fits.');
});

test('All pairs commit rule: columns show as tables arrive, another matrix once every table is read, a refresh once ready',()=>{
  const c=matrix.matrixCommit,none=[false,false,false];
  const target=(identity,mks,complete=false,failed=none)=>({identity,mks,failed,complete});
  assert.equal(c(null,target('A',[undefined,undefined,undefined]),false),false,'nothing read');
  assert.equal(c(null,target('A',['a1',undefined,undefined]),false),true,'first load: the first table');
  assert.equal(c({identity:'A',mks:['a1',undefined,undefined]},target('A',['a1','a2',undefined]),false),true,'more tables of the drawn window');
  assert.equal(c({identity:'A',mks:['a1','a2','a3']},target('A',['b1','b2','b3']),false),false,'a refresh waits');
  assert.equal(c({identity:'A',mks:['a1','a2','a3']},target('A',['b1','b2','b3'],true),true),true,'until ready');
  assert.equal(c({identity:'A',mks:['a1','a2','a3']},target('A',['a1',undefined,'a3']),false),false,'a drawn column is not dropped');
  assert.equal(c({identity:'A',mks:['a1','a2','a3']},target('B',['b1',undefined,'b3']),false),false,'another matrix waits for its tables');
  assert.equal(c({identity:'A',mks:['a1','a2','a3']},target('B',['b1',undefined,'b3'],false,[false,true,false]),false),true,'or their failure');
  assert.equal(c({identity:'A',mks:['a1','a2','a3']},target('B',['b1','b2','b3'],true),false),false,'fully held: waits for limits');
});

test('visible columns: header in view horizontally and some row at or above the column in view',()=>{
  const box=(left,top,w,h)=>({getBoundingClientRect:()=>({left,top,right:left+w,bottom:top+h})});
  // Three columns 100 px wide from x 100, rows 50 px tall from y 100; the scroll area shows x 0-250, y 0-180.
  const heads=[box(0,50,100,50),...[0,1,2].map(j=>box(100+100*j,50,100,50))],rows=[0,1,2].map(i=>box(0,100+50*i,400,50));
  const root={getBoundingClientRect:()=>({left:0,top:0,right:250,bottom:180}),
    querySelectorAll:q=>q==='thead th'?heads:q==='tbody tr'?rows:[]};
  assert.deepEqual([...matrix.visibleColumns(root,{width:1000,height:1000})],[0,1]);
  // Scrolled down past row 0: column 0 (row 0 only) is out of view.
  rows.forEach((r,i)=>{r.getBoundingClientRect=()=>({left:0,top:-20+50*i,right:400,bottom:30+50*i});});
  rows[0].getBoundingClientRect=()=>({left:0,top:-60,right:400,bottom:-10});
  assert.deepEqual([...matrix.visibleColumns(root,{width:1000,height:1000})],[1]);
  assert.deepEqual([...matrix.visibleColumns(null)],[]);
});

test('visible columns load first, then the rest in matrix order',()=>{
  assert.deepEqual(matrix.columnOrder(5,new Set([3,1])),[1,3,0,2,4]);
  assert.deepEqual(matrix.columnOrder(3,new Set()),[0,1,2]);
});

// A column revision: `n` chunks of 2 rows, 600 s apart, window over all of them.
function rev(column,n,missing=()=>[1],inputs=[1]){
  const times=[...Array(2*n).keys()].map(i=>1000+300*i);
  const chunks=[...Array(n).keys()].map(k=>({first:2*k,count:2,url:`/strip?c=${column}&k=${k}&inputs=${inputs}`}));
  return {m:{chunks,times,first:0,end:times[times.length-1]},missing:chunks.map((_,k)=>missing(k)),encoding:'amp',inputs};
}
const keys=urls=>urls.map(u=>{const q=new URLSearchParams(u.split('?')[1]);return `${q.get('c')}.${q.get('k')}`;});

test('matrix plan: newest span of every column first, then one column at a time',()=>{
  // Chunks 3 and 4 (ending in the last 900 s) are the provisional span.
  const revs=[rev(0,5),rev(1,5),rev(2,5)];
  const plan=matrix.matrixPlan(revs,[2,0,1],900);
  assert.deepEqual(keys(plan.urls),['2.4','0.4','1.4','2.3','0.3','1.3','2.2','2.1','2.0','0.2','0.1','0.0','1.2','1.1','1.0']);
  assert.equal(plan.urls[0],'/strip?c=2&k=4&inputs=1&encoding=amp');
  assert.deepEqual(plan.contexts.get(plan.urls[0]),{m:revs[2].m,k:4,encoding:'amp'});
  // 'newest' fills every column newest first.
  assert.deepEqual(keys(matrix.matrixPlan(revs,[0,1,2],900,'newest').urls).slice(0,6),['0.4','1.4','2.4','0.3','1.3','2.3']);
  // Held chunks and unread tables are skipped.
  const partial=[rev(0,3,k=>k===2?[]:[1]),undefined,rev(2,3,k=>k===0?[]:[1])];
  assert.deepEqual(keys(matrix.matrixPlan(partial,[0,1,2],600).urls),['2.2','0.1','2.1','0.0']);
});

test('matrix plan: rows added to a held column load as its subset strips, once that table is read',()=>{
  // Column 1 holds rows 1, 2 and misses row 7 in every chunk; column 0 misses everything.
  const held=rev(1,2,()=>[7],[1,2,7]),fresh=rev(0,2,()=>[1,7],[1,7]),subset=rev(1,2,()=>[7],[7]).m;
  const urls=p=>p.urls.map(u=>new URLSearchParams(u.split('?')[1]).get('inputs')+'.'+new URLSearchParams(u.split('?')[1]).get('k'));
  assert.deepEqual(urls(matrix.matrixPlan([fresh,held],[0,1],1e9)),['1,7.1','1,7.0'],'no subset table yet: the held column waits');
  const plan=matrix.matrixPlan([fresh,held],[0,1],1e9,'columns',[undefined,subset]);
  assert.deepEqual(urls(plan),['1,7.1','7.1','1,7.0','7.0']);
  assert.equal(plan.contexts.get(plan.urls[1]).m,subset);
});

test('strip cache resize evicts least recently used strips outside the keep set',()=>{
  const cache=new lib.StripCache(1000),strip=bytes=>({bytes});
  for(const k of [1,2,3,4])cache.put(`/s?bucket=${k}`,strip(200),new Set());
  assert.equal(cache.bytes,800);
  cache.resize(400,new Set(['/s?bucket=1']));
  assert.equal(cache.limit,400);
  assert.deepEqual([...cache.entries.keys()],['/s?bucket=1','/s?bucket=4']);
  cache.resize(2000,new Set());assert.equal(cache.bytes,400);
});

test('views drawn from strips read the snapshot without spectra; the spectrum view reads the drawn quantity',()=>{
  const D=selection.VIS_DEFAULTS;
  assert.match(selection.arraySnapshotUrl(D),/&images=none&spectra=real&matrix=none$/);
  assert.match(selection.arraySnapshotUrl({...D,view:'dynamic'}),/&images=none&spectra=none&matrix=none$/);
  assert.match(selection.arraySnapshotUrl({...D,mode:'cross',view:'matrix'}),/statistic=latest&mode=cross.*&images=none&spectra=none&matrix=none$/);
  assert.match(selection.arraySnapshotUrl({...D,statistic:'mean'}),/statistic=mean.*&images=none&spectra=real&matrix=none$/);
});

test('colour bins of code strips reuse a bounded table per scale and equal the float path',()=>{
  const C=6,T=3,table=lib.codeTable(20,false,.05,-40);
  const codes=new Uint16Array(C*T),floats=new Float32Array(C*T);
  for(let i=0;i<codes.length;i++){codes[i]=[0,1,2,900,1500,2400,4000][i%7];floats[i]=table.values[codes[i]];}
  const r={columns:new Int32Array([0,1,2]),first:0,chunkOf:new Int32Array([0,0,0]),spans:new Int32Array([0,3]),start:0,end:3,signature:'s'};
  const m={freq_mhz:new Array(C).fill(400),chunks:[{first:0,count:T}]};
  const coded={codes,tables:[table],count:T,cells:C*T},plain={floats,count:T,cells:C*T};
  const bins=(s,lo,hi)=>lib.colourBins(r,m,[{strip:s,pair:0}],'amp',[lo,hi],255,0,3);
  for(let k=0;k<lib.LUT_LIMIT+40;k++){
    const lo=.01*(1+k),hi=50+k;
    assert.deepEqual(bins(coded,lo,hi),bins(plain,lo,hi));
    assert.ok(lib.lutCount()<=lib.LUT_LIMIT);
  }
  assert.equal(lib.lutCount(),lib.LUT_LIMIT);
  // A repeated scale is a hit: the count stays and the bins are the same.
  assert.deepEqual(bins(coded,.01*(lib.LUT_LIMIT+40),50+lib.LUT_LIMIT+39),bins(plain,.01*(lib.LUT_LIMIT+40),50+lib.LUT_LIMIT+39));
  assert.equal(lib.lutCount(),lib.LUT_LIMIT);
});

test('the spectrum prefetch waits for the page and, in All pairs, for the matrix',async()=>{
  const prefetch=await import(tsModule(new URL('../src/components/vis/useSpectrumPrefetch.ts',import.meta.url)));
  const gate=x=>prefetch.spectrumPrefetchUrl({enabled:true,view:'matrix',statistic:'latest',playback:false,busy:false,matrixBusy:false,url:'/s',...x});
  assert.equal(gate({}),'/s');
  assert.equal(gate({matrixBusy:true}),null,'All pairs still loading');
  assert.equal(gate({view:'dynamic',matrixBusy:true}),'/s','a stale matrix flag outside All pairs');
  assert.equal(gate({busy:true}),null);
  for(const x of [{view:'spectrum'},{statistic:'mean'},{playback:true},{enabled:false}])assert.equal(gate(x),null,JSON.stringify(x));
});

test('a held snapshot copy read long ago shows as updating, not as stale, while its fresh read runs',()=>{
  const now=2e12,t1=now/1000-16*60;
  assert.deepEqual(selection.snapshotFreshness(t1,now-16*60_000,true,now,60_000),{age:16,stale:false,updating:true,copyMinutes:16});
  assert.equal(selection.snapshotFreshness(t1,now-16*60_000,false,now,60_000).stale,true,'the fresh read brought old data');
  assert.equal(selection.snapshotFreshness(t1,now-10_000,true,now,60_000).stale,true,'a fresh copy of old data');
  assert.equal(selection.snapshotFreshness(now/1000-60,undefined,true,now,60_000).stale,false);
});

test('a failed read of another view is shown while the previous view stays drawn',()=>{
  assert.equal(selection.readErrorShown('Array snapshot (503)',null),'Array snapshot (503)');
  assert.equal(selection.readErrorShown('Array snapshot (503)',{t1:1}),'','a failed refresh of the drawn reply stays quiet');
});

test('a strip view draws from the held full snapshot until its own light one arrives',()=>{
  const own={t1:2},full={data:{t1:1},at:1000};
  assert.equal(selection.viewSnapshot(own,full,1500,60_000),own);
  assert.equal(selection.viewSnapshot(null,full,1500,60_000),full.data);
  assert.equal(selection.viewSnapshot(null,full,61_000,60_000),null,'older than the read cache age');
  assert.equal(selection.viewSnapshot(null,undefined,1500,60_000),null);
});
