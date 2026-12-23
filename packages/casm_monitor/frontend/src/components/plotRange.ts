/** Limits are ascending, in axis space (log axes use log10 coordinates). */
export type PlotRange = [number, number, number, number];
export type Point = [number, number];
export const clamp01 = (v:number) => Math.max(0,Math.min(1,v));
export function boxRange(range:PlotRange,a:Point,b:Point):PlotRange|null {
  const [left,right]=[clamp01(a[0]),clamp01(b[0])].sort((x,y)=>x-y);
  const [top,bottom]=[clamp01(a[1]),clamp01(b[1])].sort((x,y)=>x-y);
  const dx=range[1]-range[0],dy=range[3]-range[2];
  const out:PlotRange=[range[0]+left*dx,range[0]+right*dx,range[3]-bottom*dy,range[3]-top*dy];
  return out.every(Number.isFinite)&&out[1]>out[0]&&out[3]>out[2]?out:null;
}
export function panRange(range:PlotRange,full:PlotRange,a:Point,b:Point):PlotRange {
  const dx=Math.max(full[0]-range[0],Math.min(full[1]-range[1],(a[0]-b[0])*(range[1]-range[0])));
  const dy=Math.max(full[2]-range[2],Math.min(full[3]-range[3],(b[1]-a[1])*(range[3]-range[2])));
  return [range[0]+dx,range[1]+dx,range[2]+dy,range[3]+dy];
}
