/** Undo an optional lossless byte shuffle; never round or resample float values. */
export function movieFloats(buffer:ArrayBuffer,offset:number,shuffle?:number):Float32Array{
  if(shuffle===undefined)return new Float32Array(buffer,offset);
  if(shuffle!==4)throw new Error('Unsupported movie byte encoding');
  const source=new Uint8Array(buffer,offset),count=source.length/4;
  if(!Number.isInteger(count))throw new Error('Incomplete movie floats');
  const out=new Uint8Array(source.length);
  for(let byte=0;byte<4;byte++)for(let i=0;i<count;i++)out[4*i+byte]=source[byte*count+i];
  return new Float32Array(out.buffer);
}
