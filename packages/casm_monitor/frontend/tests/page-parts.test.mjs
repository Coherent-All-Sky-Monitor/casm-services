import assert from 'node:assert/strict';
import {readFileSync,readdirSync} from 'node:fs';
import test from 'node:test';
import {tsModule} from './import-ts.mjs';

const root=new URL('../',import.meta.url),read=path=>readFileSync(new URL(path,root),'utf8');
const routes=JSON.parse(read('src/pages/routes.json')),opening=JSON.parse(read('src/pages/opening.json'));
const parts=await import(tsModule(new URL('src/pages/parts.ts',root)));
const build=await import(tsModule(new URL('firstDownload.ts',root)));

test('every address opens a page that has its own file, and every such page has an address',()=>{
  assert.deepEqual([...new Set(Object.values(routes))].sort(),[...parts.PAGE_NAMES].sort());
  const source=read('src/pages/parts.ts');
  for(const name of parts.PAGE_NAMES)assert.ok(source.includes(`${name}:()=>import('./${name}')`),name);
});

test('no page is part of the main script',()=>{
  for(const file of ['src/App.tsx','src/main.tsx','src/pages/parts.ts'])
    assert.doesNotMatch(read(file),/^import (?!type).*(Page|useStripWaterfalls|SnapPrefetch)['"]/m,file);
});

test('the build lists each page with the files it imports, not the main script',()=>{
  const chunk=(fileName,name,imports=[],isDynamicEntry=false)=>[fileName,{type:'chunk',fileName,name,imports,isDynamicEntry}];
  const bundle=Object.fromEntries([chunk('assets/index-1.js','index'),chunk('assets/BeamsPage-2.js','BeamsPage',['assets/index-1.js','assets/plots-3.js'],true),
    chunk('assets/plots-3.js','plots',['assets/ticks-4.js','assets/index-1.js']),chunk('assets/ticks-4.js','ticks'),['a.css',{type:'asset'}]]);
  assert.deepEqual(build.pageFiles(bundle,{'/beams':'BeamsPage'}),{'/beams':['/assets/BeamsPage-2.js','/assets/plots-3.js','/assets/ticks-4.js']});
  assert.throws(()=>build.pageFiles(bundle,{'/vis':'ArrayVisibilityPage'}),/No separate file for ArrayVisibilityPage/);
});

test('shared code goes into two files, and a page without plots needs only one of them',()=>{
  const graph={
    'index.html':{isEntry:true,importedIds:['main'],dynamicallyImportedIds:[]},
    main:{importedIds:['react'],dynamicallyImportedIds:['Vis','Overview','Beams','Review']},react:{},
    Vis:{importedIds:['react','Waterfall','ticks','only-vis']},Overview:{importedIds:['Waterfall','times']},
    Beams:{importedIds:['ticks']},Review:{importedIds:['react']},
    Waterfall:{importedIds:['times','ticks']},times:{},ticks:{importedIds:['react']},'only-vis':{},
  };
  const info=id=>({importedIds:[],dynamicallyImportedIds:[],isEntry:false,...graph[id]});
  assert.deepEqual(Object.fromEntries(build.sharedFiles({ids:Object.keys(graph),info},/^Waterfall$/)),
    {main:'main',react:'main',Waterfall:'plots',times:'plots',ticks:'common'});
});

test('the opened address asks for its own files and first replies',()=>{
  const files=Object.fromEntries(Object.entries(routes).map(([path,name])=>[path,[path+' '+name]]));
  const asked=(pathname,search='')=>{const got=[],reads=[];build.openPage(files,opening,{pathname,search},h=>got.push(h),u=>reads.push(u));return [...got[0].split(' '),reads];};
  assert.deepEqual(asked('/cal'),['/cal','CalibrationWorkspacePage',opening['/cal']]);
  assert.deepEqual(asked('/cal/compare'),['/cal/compare','CalibrationComparisonPage',[]]);
  assert.deepEqual(asked('/cal/2026_solar'),['/cal/:tag','CalibrationWorkspacePage',[]]);
  assert.deepEqual(asked('/cands/261226abcd'),['/cands/:name','CandEventPage',[]]);
  for(const path of ['/','/nothing/here'])assert.deepEqual(asked(path),['/observation','OperationsPage',opening['/observation']]);
  // A link with a selection opens another view, with other replies.
  assert.deepEqual(asked('/search','?t0=1&t1=2'),['/search','T1Page',[]]);
});

test('the early replies are those the pages read',async()=>{
  const selection=await import(tsModule(new URL('src/components/vis/visSelection.ts',root)));
  const live=await import(tsModule(new URL('src/lib/snapLiveSpectra.ts',root)));
  const search=await import(tsModule(new URL('src/lib/rollingSearch.ts',root)));
  assert.deepEqual(opening['/vis'],[selection.arraySnapshotUrl(selection.VIS_DEFAULTS)]);
  assert.ok(opening['/snaps'].includes(live.LIVE_SPECTRA_URL));
  const zone=selection.VIS_DEFAULTS.zone;
  assert.ok(opening['/search'].includes('/api/t1?'+search.rollingQuery(zone)));
  assert.ok(opening['/observation'].includes('/api/t1?compact=true&activity_only=true&'+search.rollingQuery(zone)));
  // The others appear in the application's source; some pages join the path from parts.
  const files=dir=>readdirSync(new URL(dir,root),{withFileTypes:true}).flatMap(f=>f.isDirectory()?files(`${dir}${f.name}/`):/\.tsx?$/.test(f.name)?[read(dir+f.name)]:[]);
  const source=files('src/').join('\n');
  for(const [path,urls] of Object.entries(opening)){
    assert.ok(routes[path],path);
    for(const url of urls)assert.ok(source.includes(url.split('?')[0].split('/').slice(-2).join('/')),`${path} ${url}`);
  }
});

test('both request helpers take the early reply',()=>{
  for(const file of ['src/lib/api.ts','src/lib/monitorApi.ts'])assert.match(read(file),/takeOpeningRead\(\w+, ?init\) ?\?\? ?fetch\(/,file);
});

test('an early reply serves one read of the same address; a lost one is asked again',async()=>{
  const {takeOpeningRead,installOpeningReads}=await import(tsModule(new URL('src/lib/openingReads.ts',root)));
  const saved=[globalThis.window,globalThis.fetch];
  try{
    globalThis.fetch=async url=>'again '+url;
    globalThis.window={casmOpening:{'/a':Promise.resolve('early'),'/b':Promise.reject(new TypeError('lost')),'/c':Promise.resolve('unused')}};
    assert.equal(takeOpeningRead('/a',{method:'POST'}),undefined);
    assert.equal(takeOpeningRead('/a',{headers:{Range:'bytes=0-1'}}),undefined);
    assert.equal(await takeOpeningRead('/a'),'early');assert.equal(takeOpeningRead('/a'),undefined);
    assert.equal(await takeOpeningRead('/b',{headers:{}}),'again /b');
    installOpeningReads(run=>run());assert.equal(takeOpeningRead('/c'),undefined);
  }finally{[globalThis.window,globalThis.fetch]=saved;}
});

test('the plots on screen download before the rest of the grid',async()=>{
  const {plotsToLoad}=await import(tsModule(new URL('src/lib/plotOrder.ts',root)));
  const now=(names,...settled)=>[...plotsToLoad(names,new Set(settled))];
  assert.deepEqual(now(['a','b','c','d']),['a','b']);
  assert.deepEqual(now(['a','b','c','d'],'b'),['a','b']);
  assert.deepEqual(now(['a','b','c','d'],'a','b'),['a','b','c','d']);
  // A new event at the top does not blank a plot that is already there.
  assert.deepEqual(now(['new','a','b','c'],'a','b'),['new','a','b']);
  assert.deepEqual(now(['a']),['a']);assert.deepEqual(now([]),[]);
});

test('one list fixes the order of every style sheet',()=>{
  const listed=[...read('src/allStyles.ts').matchAll(/^import '\.\/(.+\.css)';$/gm)].map(m=>m[1]);
  assert.equal(new Set(listed).size,listed.length);
  const imported=new Set();
  const walk=dir=>{for(const entry of readdirSync(new URL(dir,root),{withFileTypes:true})){
    if(entry.isDirectory())walk(`${dir}${entry.name}/`);
    else if(/\.tsx?$/.test(entry.name))for(const m of read(dir+entry.name).matchAll(/import ['"]([^'"]+\.css)['"]/g))imported.add(m[1].split('/').pop());
  }};
  walk('src/');
  assert.deepEqual([...imported].filter(name=>!listed.includes(name)),[]);
  // Page rules override the general ones by position.
  assert.deepEqual(listed.slice(-2),['styles.css','workspace.css']);
  assert.match(read('src/main.tsx'),/^import "\.\/allStyles";/);
});

test('the other pages load one after another; a failure skips only that page',async()=>{
  let open=0,most=0;const got=[];
  await parts.loadOtherPages(async name=>{open++;most=Math.max(most,open);await null;open--;got.push(name);if(name==='BeamsPage')throw new Error('gone');});
  assert.equal(most,1);assert.deepEqual(got,parts.PAGE_NAMES);
});

test('a missing page file reloads the page once the server answers, at most once a minute',async()=>{
  const kept=new Map(),storage={getItem:k=>kept.get(k)??null,setItem:(k,v)=>kept.set(k,v)};
  let clock=1e6,tries=0,reloads=0,waits=0;
  const how={storage,now:()=>clock,reload:()=>reloads++,wait:async()=>{waits++;},
    answers:async()=>{tries++;if(tries===1)throw new TypeError('tunnel down');return tries>2;}};
  assert.equal(await parts.reloadWhenServed(how),true);
  assert.deepEqual([reloads,tries,waits],[1,3,2]);
  clock+=30000;assert.equal(await parts.reloadWhenServed(how),false);assert.equal(reloads,1);
  clock+=31000;assert.equal(await parts.reloadWhenServed(how),true);assert.equal(reloads,2);
});
