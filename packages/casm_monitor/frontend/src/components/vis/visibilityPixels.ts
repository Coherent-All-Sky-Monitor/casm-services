import type {Quantity} from './ArrayPlots';
import type {MovieChunk} from './visibilityPlaybackModel';
import type {PowerScale} from '../powerScale';

/** Colour native cells without allocating objects or calling helpers per pixel.
 * This only makes RGBA display pixels. Numeric arrays and hover stay unchanged.
 */
export function visibilityPixels(c:MovieChunk,pair:number,q:Quantity,conjugate:boolean,powerScale:PowerScale|undefined,
  [lo,hi]:[number,number],palette:number[][]):Uint8ClampedArray {
  const rgba=new Uint8ClampedArray(257*4);
  [...palette,[29,35,43]].forEach((rgb,i)=>{rgba.set(rgb,4*i);rgba[4*i+3]=255;});
  const colours=new Uint32Array(rgba.buffer),out=new Uint8ClampedArray(c.count*c.channels*4),pixels=new Uint32Array(out.buffer);
  const log=q==='amp'&&!powerScale,a=log?Math.log10(lo):lo,b=log?Math.log10(hi):hi;
  const scale=255/(b-a),sign=conjugate?-1:1;
  for(let t=0;t<c.count;t++){
    let k=(t*c.pairs+pair)*c.channels*c.components;
    for(let ch=0;ch<c.channels;ch++,k+=c.components){
      const re=c.values[k],im=c.components===1?0:c.values[k+1];
      let value=NaN;
      if(Number.isFinite(re)&&Number.isFinite(im)){
        if(powerScale)value=powerScale==='db'?(re>0?10*Math.log10(re):NaN):re;
        else if(q==='real')value=re;
        else if(q==='imag')value=sign*im;
        else if(q==='phase')value=re===0&&im===0?NaN:sign*Math.atan2(im,re);
        // Float32 inputs squared in float64 cannot overflow/underflow. Work
        // directly in log amplitude, avoiding hypot then log for every cell.
        else value=c.components===3?Math.log10(Math.max(c.values[k+2],lo)):Math.max(a,.5*Math.log10(re*re+im*im));
      }
      const colour=Number.isFinite(value)?Math.round(Math.max(0,Math.min(255,(value-a)*scale))):256;
      pixels[ch*c.count+t]=colours[colour];
    }
  }
  return out;
}
