/** How many downloads to run at once. All of a tunnel's replies wait in one TCP
 * stream, so bytes asked for beyond what keeps the link full only delay the reply
 * to the next click. The limit is `gain` round trips of the measured rate plus one
 * download, from `least` to `most`; a link faster than the last measurement shows
 * a higher rate with that margin, and the limit follows. */
export type LinkFlowOptions={least:number;most:number;first:number;gain:number;windowMs:number;keep:number};
export class LinkFlow {
  private bytes:{at:number;bytes:number}[]=[];
  /** Since when downloads run without a pause; null while none does. */
  private since:number|null=null;
  /** The shortest wait for a first part: a round trip without a queue. */
  private trip=Infinity;private sizes:number[]=[];private measured:number|null=null;
  constructor(private o:LinkFlowOptions){}
  /** A download was asked for. */
  asked(now:number){this.since??=now;}
  /** Part of a download asked for at `askedAt` arrived: `first` for its first part. */
  arrived(now:number,bytes:number,askedAt:number,first:boolean){
    if(!(bytes>0))return;
    if(first)this.trip=Math.min(this.trip,Math.max(1,now-askedAt));
    this.bytes.push({at:now,bytes});
    const from=Math.max(this.since??now,now-this.o.windowMs);
    this.bytes=this.bytes.filter(b=>b.at>from);
    // Over at least two round trips: the first one brings nothing.
    if(now-from>=2*this.trip)this.measured=this.bytes.reduce((n,b)=>n+b.bytes,0)/(now-from);
  }
  /** A download of `bytes` ended; `running` others still run. */
  ended(bytes:number,running:number){
    if(bytes>0){this.sizes.push(bytes);if(this.sizes.length>this.o.keep)this.sizes.shift();}
    if(!running){this.since=null;this.bytes=[];}
  }
  /** Bytes per second; null before a measurement. */
  rate(){return this.measured===null?null:this.measured*1000;}
  limit(){
    const {least,most,first,gain}=this.o;
    if(this.measured===null||!this.sizes.length)return first;
    const size=this.sizes.reduce((a,b)=>a+b,0)/this.sizes.length;
    return Math.min(most,Math.max(least,1+Math.ceil(gain*this.measured*this.trip/size)));
  }
}
