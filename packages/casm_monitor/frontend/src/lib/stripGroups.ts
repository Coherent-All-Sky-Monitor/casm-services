/** Joined strip downloads: several strips of one table in one reply of
 * `/api/science/array/strip-group`, so a slow link waits one round trip for all
 * of them. Each strip comes as its gzip size (uint32, little endian) and its
 * gzip bytes, in the order asked. */

/** Largest gzip size of one strip; a larger one means the reply is not a strip group. */
const FRAME_LIMIT=64*1024**2;

/** Address of `urls` (strips of one table and quantity) as one request. */
export function groupUrl(urls:string[]){
  const first=new URL(urls[0],'http://strip'),q=first.searchParams;
  const part=(u:string)=>{const p=new URL(u,'http://strip').searchParams;return ['bucket','t0','t1','v'].map(k=>p.get(k)).join(',');};
  for(const k of ['bucket','t0','t1','v'])q.delete(k);
  for(const u of urls)q.append('part',part(u));
  return `${first.pathname}-group?${q}`;
}

/** Splits the bytes of a joined reply into strips as they arrive. */
export class StripFrames {
  private head:number[]=[];private frame:Uint8Array|null=null;private filled=0;
  constructor(private strip:(gzip:Uint8Array)=>void){}
  push(bytes:Uint8Array){
    for(let at=0;at<bytes.length;){
      if(!this.frame){
        this.head.push(bytes[at++]);
        if(this.head.length<4)continue;
        const size=this.head.reduce((n,b,k)=>n+b*256**k,0);
        if(!size||size>FRAME_LIMIT)throw new Error('Invalid joined waterfall reply');
        this.frame=new Uint8Array(size);this.filled=0;this.head=[];
      }
      const n=Math.min(this.frame.length-this.filled,bytes.length-at);
      this.frame.set(bytes.subarray(at,at+n),this.filled);this.filled+=n;at+=n;
      if(this.filled===this.frame.length){const done=this.frame;this.frame=null;this.strip(done);}
    }
  }
}

export const canGunzip=()=>typeof DecompressionStream!=='undefined';
export function gunzip(bytes:Uint8Array):Promise<ArrayBuffer>{
  return new Response(new Blob([bytes as BlobPart]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer();
}
