#!/usr/bin/env node
/* Colour one page view from /array/strip with the browser code (frontend/src/lib/visibilityStrips.ts)
 * and write each antenna's colour bins, for check_strip_pixels.py. Read-only GETs against --base.
 *
 *   node scripts/strip_pixels.mjs --base http://127.0.0.1:8074 --mode cross --quantity amp \
 *     --inputs 8,9,31 --end 1796233297.8691673 --hours 24 --out DIR [--limits limits.json] [--reference-input 8] [--reference raw|sun] [--format 1|2]
 *     [--width PX]   (a page panel drawn PX device pixels wide: its sampled raster)
 *     [--order keep] (inputs as given, as an All pairs column table lists them; default ascending)
 */
import {mkdirSync,readFileSync,writeFileSync} from 'node:fs';
import {tsModule} from '../frontend/tests/import-ts.mjs';

const lib=await import(tsModule(new URL('../frontend/src/lib/visibilityStrips.ts',import.meta.url)));
const model=await import(tsModule(new URL('../frontend/src/components/vis/stripWaterfallModel.ts',import.meta.url)));
const args=Object.fromEntries(process.argv.slice(2).reduce((out,a,i,all)=>a.startsWith('--')?[...out,[a.slice(2),all[i+1]]]:out,[]));
const base=args.base??'http://127.0.0.1:8074',mode=args.mode??'cross',quantity=args.quantity??'amp';
const given=args.inputs.split(',').map(Number),inputs=args.order==='keep'?given:given.sort((a,b)=>a-b);
const query=new URLSearchParams({inputs:inputs.join(','),mode,reference_input:args['reference-input']??'8',reference:args.reference??'raw',
  hours:args.hours??'24',...(args.end?{end:args.end}:{}),fmin:args.fmin??'390.625',fmax:args.fmax??'484.375'});
const t0=performance.now();
const reply=await fetch(`${base}/api/science/array/strips?${query}`);
if(!reply.ok)throw new Error(`manifest ${reply.status}: ${await reply.text()}`);
const m=lib.fullTable(await reply.json());
const encoding=lib.stripEncoding(mode,quantity),kind=lib.scaleKind(encoding,args['power-scale']??'db');
const cache=new lib.StripCache(4*1024**3);
let wire=0,raw=0;
// --format 1 asks for the exact float32 strips of the same chunks.
if(args.format)m.chunks=m.chunks.map(c=>({...c,url:c.url.replace(/([?&]format=)\d+/,`$1${args.format}`)}));
const queue=m.chunks.map((c,k)=>({url:`${c.url}&encoding=${encoding}`,k}));
async function worker(){
  for(let job=queue.shift();job;job=queue.shift()){
    const r=await fetch(base+job.url);
    if(!r.ok)throw new Error(`strip ${r.status}: ${await r.text()}`);
    wire+=Number(r.headers.get('content-length')??0);
    const buffer=await r.arrayBuffer();raw+=buffer.byteLength;
    cache.put(job.url,lib.decodeStrip(buffer,m,job.k,encoding,job.url),new Set());
  }
}
await Promise.all([1,2,3,4].map(worker));
const fetched=performance.now()-t0;
const rev=model.revision({identity:'check',encoding,kind,inputs},m,cache);
if(!rev.complete)throw new Error('strips do not cover the manifest');
const injected=args.limits?JSON.parse(readFileSync(args.limits,'utf8')):{};
const palette=lib.paletteName(kind),n=m.palettes[palette].length,out=args.out;
const raster=args.width?lib.sampledRaster(rev.raster,Number(args.width)):rev.raster;
mkdirSync(out,{recursive:true});
const meta={encoding,kind,palette,n,width:raster.columns.length,full_width:rev.raster.columns.length,height:m.freq_mhz.length,window_samples:m.times.length-m.first,
  window_first:m.times[m.first],window_last:m.times[m.times.length-1],start:rev.raster.start,end:rev.raster.end,
  strips:m.chunks.length,wire_bytes:wire,raw_bytes:raw,fetch_ms:fetched,antennas:{}};
for(const a of inputs){
  const sources=rev.sources.get(a),c0=performance.now();
  const own=lib.windowLimits(kind,lib.segmentsOf(m,sources)),limits=injected[a]??own;
  const c1=performance.now();
  const bins=lib.colourBins(raster,m,sources,kind,limits,n,0,raster.columns.length);
  const c2=performance.now();
  writeFileSync(`${out}/${a}.bins`,Buffer.from(bins.buffer,bins.byteOffset,bins.byteLength));
  meta.antennas[a]={limits,own,limits_ms:c1-c0,colour_ms:c2-c1};
}
writeFileSync(`${out}/meta.json`,JSON.stringify(meta));
console.log(JSON.stringify({strips:meta.strips,wire_bytes:wire,raw_bytes:raw,fetch_ms:Math.round(fetched),width:meta.width}));
