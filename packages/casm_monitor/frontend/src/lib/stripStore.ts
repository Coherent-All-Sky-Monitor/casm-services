/** Downloaded strips kept by the browser across reloads (Cache API), as gzip
 * bytes by strip URL. A strip never changes for its URL, so a held one is never
 * asked for again, whichever request or host name brought it. Browsers offer
 * the Cache API at localhost and 127.0.0.1; without it `usable` stays false. */

/** Antennas of a strip URL: its size counts in antennas. */
const weight=(url:string)=>(new URL(url,'http://strip').searchParams.get('inputs')??'').split(',').length;

export class StripStore {
  private cache:Cache|null=null;private held=new Map<string,number>();private total=0;
  /** Settles once the strips already held are known. */
  readonly ready:Promise<void>;
  /** At most `limit` antenna strips; the ones stored first go first. */
  constructor(open:()=>Promise<Cache>,private limit:number){
    this.ready=(async()=>{
      const cache=await open();
      for(const r of await cache.keys()){const u=new URL(r.url),url=u.pathname+u.search,w=weight(url);this.held.set(url,w);this.total+=w;}
      this.cache=cache;this.trim();
    })().catch(()=>{});
  }
  get usable(){return !!this.cache;}
  has(url:string){return this.held.has(url);}
  async get(url:string):Promise<Uint8Array|undefined>{
    if(!this.cache||!this.has(url))return undefined;
    try{
      const r=await this.cache.match(url);
      if(r)return new Uint8Array(await r.arrayBuffer());
    }catch{/* as evicted */}
    this.forget(url);return undefined;
  }
  /** A full disk or a blocked store loses the strip, never the picture. */
  async put(url:string,gzip:Uint8Array){
    if(!this.cache||this.has(url))return;
    const w=weight(url);this.held.set(url,w);this.total+=w;this.trim();
    try{await this.cache.put(url,new Response(gzip as BodyInit));}catch{this.forget(url);}
  }
  /** Drop one strip: evicted by another tab or the browser, or not readable. */
  forget(url:string){
    const w=this.held.get(url);if(w===undefined)return;
    this.held.delete(url);this.total-=w;void this.cache?.delete(url).catch(()=>{});
  }
  private trim(){for(const url of this.held.keys()){if(this.total<=this.limit)break;this.forget(url);}}
}
