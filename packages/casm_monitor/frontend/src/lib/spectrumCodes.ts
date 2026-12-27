/** Spectra sent as fixed steps (casm_monitor/web/spectrum_codes.py): one 16-bit
 * code per channel, as zigzag differences from the previous channel, all high
 * bytes before all low bytes, in base64. Decoded when a plot first asks. */
export type CodeScale={kind:'linear';step:number}|{kind:'log';step:number;factor:number;signed:boolean;origin_db:number};

/** Missing channels are NaN. */
export function decodeSpectrum(text:string,scale:CodeScale):Float32Array{
  const bytes=atob(text),n=bytes.length/2;
  if(!Number.isInteger(n))throw new Error('Incomplete spectrum');
  const out=new Float32Array(n);
  let code=0;
  for(let i=0;i<n;i++){
    const d=bytes.charCodeAt(i)<<8|bytes.charCodeAt(n+i);
    code=(code+((d>>>1)^-(d&1)))&0xffff;
    if(code===0)out[i]=NaN;
    else if(scale.kind==='linear')out[i]=(code-0x8000)*scale.step;
    else{
      const magnitude=scale.signed?code&0x7fff:code;
      out[i]=magnitude===1?0:(scale.signed&&code>=0x8000?-1:1)*10**((scale.origin_db+(magnitude-2)*scale.step)/scale.factor);
    }
  }
  return out;
}

const decoded=new WeakMap<object,Map<string,Float32Array>>();
/** Decoded once per `owner` (the reply's panel or board) and `key`, so a plot keeps the same array. */
function once(owner:object,key:string,text:string,scale:CodeScale){
  let held=decoded.get(owner);if(!held){held=new Map();decoded.set(owner,held);}
  let values=held.get(key);if(!values){values=decodeSpectrum(text,scale);held.set(key,values);}
  return values;
}

/** One panel's spectrum of a `spectra=<quantity>` snapshot; empty when the reply does not hold it. */
export function panelSpectrum(data:{spectrum_codes?:CodeScale},panel:{spectra:Partial<Record<string,{latest?:string;mean?:string}>>},
  quantity:string,statistic:'latest'|'mean'):Float32Array{
  const text=panel.spectra[quantity]?.[statistic];
  return text&&data.spectrum_codes?once(panel,`${quantity}/${statistic}`,text,data.spectrum_codes):new Float32Array(0);
}

/** One ADC's dB spectrum of a `codes=true` SNAP reply, or null without a saved one. */
export function boardSpectrum(frame:{spectrum_step_db?:number}|null|undefined,board:{spectra_codes?:string[]|null}|null|undefined,adc:number):Float32Array|null{
  const text=board?.spectra_codes?.[adc];
  return text&&frame?.spectrum_step_db?once(board!,String(adc),text,{kind:'linear',step:frame.spectrum_step_db}):null;
}
