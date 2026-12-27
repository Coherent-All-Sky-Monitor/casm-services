/** Played SNAP spectra (casm_monitor/web/spectrum_codes.py, step_bytes): saved
 * reads of many inputs in fixed dB steps, one byte per channel and every channel
 * kept. They stay that small in memory; a spectrum is decoded when it is drawn. */
export type StepBoard={ip:string;feng_id:number;ts:number|null;shard_id:number|null;lst:string|null;eq_epoch:string|null;fft_shift:number|null;
  integration_s:number|null;error:string|null;before_rewire?:boolean;zero_channels:Record<string,number>;invalid_channels:Record<string,number>};
export type StepReads={frames:{ids:number[];boards:StepBoard[]}[];inputs:string[];bytes:number;
  /** dB of one input (its place in `inputs`), NaN where missing; null without a saved read. */
  spectrum:(frame:number,input:number)=>Float32Array|null};

export const CHANNELS=4096;
// The next 16-bit value of the escape list stands in this place.
const ESCAPE=255,ZERO=0x8000;

export function decodeSteps(buffer:ArrayBuffer,inputs:string[]):StepReads{
  if(buffer.byteLength<4)throw new Error('Incomplete saved reads');
  const size=new DataView(buffer).getUint32(0,true),start=4+size;
  if(start>buffer.byteLength||start%4)throw new Error('Invalid header of saved reads');
  const meta=JSON.parse(new TextDecoder().decode(new Uint8Array(buffer,4,size)));
  const rows=meta.frames?.length*inputs.length,body=start+2*meta.escapes;
  if(meta.version!==2||meta.encoding!=='steps8'||!(meta.step_db>0)||JSON.stringify(meta.inputs)!==JSON.stringify(inputs)
      ||JSON.stringify(meta.shape)!==JSON.stringify([meta.frames?.length,inputs.length,CHANNELS])||buffer.byteLength-body!==rows*CHANNELS)
    throw new Error('Saved reads do not match the request');
  const escapes=new DataView(buffer,start,2*meta.escapes),steps=new Uint8Array(buffer,body);
  // Where the escapes of each spectrum begin.
  const from=new Uint32Array(rows+1);
  for(let row=0,k=0,n=0;row<rows;row++){for(const end=k+CHANNELS;k<end;k++)if(steps[k]===ESCAPE)n++;from[row+1]=n;}
  if(from[rows]!==meta.escapes)throw new Error('Damaged saved reads');
  const frames:StepReads['frames']=meta.frames,step:number=meta.step_db;
  return {frames,inputs,bytes:buffer.byteLength,spectrum:(frame,input)=>{
    const ip=inputs[input].split('/')[0],board=frames[frame].boards.find(b=>b.ip===ip);
    if(!board||board.ts===null||board.error)return null;
    const row=frame*inputs.length+input,out=new Float32Array(CHANNELS);
    for(let i=0,k=row*CHANNELS,n=from[row],code=0;i<CHANNELS;i++,k++){
      const d=steps[k]===ESCAPE?escapes.getUint16(2*n++,true):steps[k];
      code=(code+((d>>>1)^-(d&1)))&0xffff;
      out[i]=code?(code-ZERO)*step:NaN;
    }
    return out;
  }};
}
