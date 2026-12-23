/** Formatters by zone and options: building an Intl.DateTimeFormat costs far
 * more than formatting with one. At most CLOCK_FORMATS entries (cleared when full). */
const CLOCK_FORMATS=64;
const formats=new Map<string,Intl.DateTimeFormat>();

/** 24-hour clock text of Unix time `t` in `zone`: with the date when `dated`,
 * seconds when `span` (s) is under 120 and milliseconds under 2. */
export function clock(t:number,zone:string,dated=false,span=Infinity){
  const seconds=span<120,millis=span<2,key=`${zone}|${dated}|${seconds}|${millis}`;
  let f=formats.get(key);
  if(!f){
    f=new Intl.DateTimeFormat("en-US",{...(dated?{month:"short",day:"numeric"} as const:{}),timeZone:zone,hour:"2-digit",minute:"2-digit",
      ...(seconds?{second:'2-digit' as const}:{}),...(millis?{fractionalSecondDigits:3 as const}:{}),hour12:false});
    if(formats.size>=CLOCK_FORMATS)formats.clear();
    formats.set(key,f);
  }
  return f.format(new Date(t*1000));
}
/** Formatters held (tests). */
export const clockFormats=()=>formats.size;
