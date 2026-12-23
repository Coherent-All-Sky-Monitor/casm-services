export interface SearchBand {nchan:number;low_mhz:number;high_mhz:number}
export interface StaticMask {enabled:boolean|null;first?:number;last?:number;ranges?:{first:number;last:number}[]}
export interface MaskSegment {
  masked:boolean;first:number;last:number;count:number;
  low:number;high:number;fraction:number;
}

/** Display native descending channels left-to-right in increasing frequency. */
export function maskSegments(band:SearchBand|undefined,mask:StaticMask|undefined):MaskSegment[]|null {
  if(!band||!mask||typeof mask.enabled!=='boolean'||!Number.isInteger(band.nchan)||band.nchan<2
    ||!Number.isFinite(band.low_mhz)||!Number.isFinite(band.high_mhz)||band.high_mhz<=band.low_mhz)return null;
  const n=band.nchan;
  const segment=(first:number,last:number,masked:boolean):MaskSegment=>{
    const step=(band.high_mhz-band.low_mhz)/(n-1),count=last-first+1;
    return {first,last,masked,count,low:band.high_mhz-last*step,high:band.high_mhz-first*step,fraction:count/n};
  };
  if(!mask.enabled)return [segment(0,n-1,false)];
  const ranges=mask.ranges??[{first:mask.first,last:mask.last}];
  if(!Array.isArray(ranges)||!ranges.length||ranges.some(r=>!r||r.first==null||r.last==null
    ||!Number.isInteger(r.first)||!Number.isInteger(r.last)||r.first<0||r.last<r.first||r.last>=n))return null;
  const sorted=[...ranges].sort((a,b)=>a.first!-b.first!);
  const parts:MaskSegment[]=[];
  let next=0;
  for(const r of sorted){
    const first=r.first!,last=r.last!;
    if(first<next)return null;
    if(first>next)parts.push(segment(next,first-1,false));
    parts.push(segment(first,last,true));next=last+1;
  }
  if(next<n)parts.push(segment(next,n-1,false));
  return parts.reverse();
}
