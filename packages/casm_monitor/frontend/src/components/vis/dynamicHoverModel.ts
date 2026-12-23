export type HoverGrid={times:number[];columns:number[];channels:number;values:Float32Array};
export function decodeHover(buffer:ArrayBuffer):HoverGrid {
  if(buffer.byteLength<4)throw new Error('Incomplete hover data');
  const size=new DataView(buffer).getUint32(0,true),offset=4+size;
  if(offset>buffer.byteLength||offset%4)throw new Error('Invalid hover header');
  const m=JSON.parse(new TextDecoder().decode(new Uint8Array(buffer,4,size)));
  if(m.version!==1||m.shape?.length!==2||m.shape[0]!==m.times?.length||m.shape[1]<1||!m.columns?.length
    ||m.columns.some((i:number)=>!Number.isInteger(i)||i< -1||i>=m.times.length)
    ||buffer.byteLength-offset!==m.shape[0]*m.shape[1]*4)throw new Error('Invalid hover dimensions');
  return {times:m.times,columns:m.columns,channels:m.shape[1],values:new Float32Array(buffer,offset)};
}
/** Same ragged-tail frequency averaging as vis_ops.block_mean(..., 128). */
export function previewFrequencies(freq:number[],maxChannels=128){
  const step=Math.max(1,Math.ceil(freq.length/maxChannels)),out:number[]=[];
  for(let i=0;i<freq.length;i+=step){const block=freq.slice(i,i+step);out.push(block.reduce((a,b)=>a+b,0)/block.length);}return out;
}
export function rasterCell(x:number,y:number,width:number,height:number){
  return x<0||x>=1||y<0||y>=1?null:{column:Math.floor(x*width),channel:Math.floor(y*height)};
}
/** Gaps are not nearest-neighbour extrapolation. Only a recorded cell counts. */
export function integrationAt(times:number[],time:number,duration:number,last=times.length-1){
  let lo=0,hi=last+1;while(lo<hi){const mid=(lo+hi)>>>1;if(times[mid]<time)lo=mid+1;else hi=mid;}
  const right=Math.min(last,lo),left=Math.max(0,right-1);
  const i=Math.abs(times[left]-time)<=Math.abs(times[right]-time)?left:right;
  return Math.abs(times[i]-time)<=duration/2+1e-6?i:-1;
}
export function dynamicBounds(width:number,height:number,mini:boolean){
  const large=width>=600&&height>=260;
  const left=mini?0:large?76:50,right=mini?0:large?20:12,top=mini?0:12,bottom=mini?0:large?93:64;
  return {left,top,width:width-left-right,height:Math.max(1,height-top-bottom),large};
}
