export type SearchPanel={kind:'stream'|'beam'|'dm_time'|'width'|'dm_hist';bounds:number[];frame?:number[];xlim:number[];ylim:number[];xscale:string;yscale:string;tick_boxes?:number[][]};
export type SearchHover={title:string;lines:string[]};
type Data=Record<string,any>;
const count=(n:number)=>n.toLocaleString('en-US');
const number=(n:number)=>Number(n.toPrecision(6)).toString();

/** Half-open bins; the outer image/axis border is not a cell. */
export function binAt(edges:number[],value:number){
  if(!edges?.length||!Number.isFinite(value)||value<edges[0]||value>=edges[edges.length-1])return -1;
  let lo=0,hi=edges.length-1;
  while(lo+1<hi){const mid=(lo+hi)>>>1;if(value<edges[mid])hi=mid;else lo=mid;}
  return lo;
}
export function axisValue(fraction:number,limits:number[],scale:string){
  return scale==='log'?Math.exp(Math.log(limits[0])+fraction*Math.log(limits[1]/limits[0])):
    limits[0]+fraction*(limits[1]-limits[0]);
}
function timeRange(data:Data,index:number){
  const format=new Intl.DateTimeFormat('en-GB',{timeZone:data.time_tz??'America/Los_Angeles',
    month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false,timeZoneName:'short'});
  return `${format.format(new Date(data.time_edges_unix[index]*1000))} – ${format.format(new Date(data.time_edges_unix[index+1]*1000))}`;
}
function dmRange(edges:number[],index:number){return `DM: ${number(edges[index])}–${number(edges[index+1])} pc cm⁻³`;}

/** Values come from the pinned PNG's evidence, never from its palette colours. */
export function searchHover(data:Data,url:string,x:number,y:number):SearchHover|null {
  const metadata=data.plot_hover;
  if(metadata?.version!==1||metadata.plot_url!==url||!data.time_edges_unix)return null;
  const panel:SearchPanel|undefined=metadata.panels?.find((p:SearchPanel)=>{
    const [left,top,width,height]=p.bounds;
    return x>=left&&x<left+width&&y>=top&&y<top+height;
  });
  if(!panel)return null;
  const [left,top,width,height]=panel.bounds;
  const px=axisValue((x-left)/width,panel.xlim,panel.xscale);
  const py=axisValue(1-(y-top)/height,panel.ylim,panel.yscale);
  const lines:string[]=[];
  let title='',value:number|undefined,gulps:number|undefined;
  if(panel.kind==='width'||panel.kind==='dm_hist'){
    if(panel.kind==='width'){
      const index=Math.floor(px+.5);
      if(index<0||index>6)return null;
      title='Width distribution';lines.push(`Hella width index: ${index}`);
      value=data.width_counts?.[index];
    }else{
      const index=binAt(data.dm_edges,px);if(index<1)return null;
      title='DM distribution';lines.push(dmRange(data.dm_edges,index));value=data.dm_counts?.[index];
    }
    lines.push('Selected interval · all streams');
    gulps=data.ledger?.rows_in_window;
  }else{
    const t=binAt(data.time_edges_unix,px);if(t<0)return null;
    lines.push(timeRange(data,t));
    if(panel.kind==='stream'||panel.kind==='beam'){
      const index=Math.floor(py),stream=panel.kind==='stream'?index:Math.floor(index/64);
      if(stream<0||stream>=8||index<0||index>=(panel.kind==='stream'?8:512))return null;
      title=panel.kind==='stream'?`Stream ${stream} · ${stream<4?'local':'remote'}`:`Beam ${index} · Stream ${stream} · Local beam ${index%64}`;
      value=panel.kind==='stream'?data.activity?.cands?.[t]?.[stream]:data.beam_time_counts?.[t]?.[index];
      gulps=data.activity?.gulps?.[t]?.[stream];
      const caps=data.activity?.cap_hits?.[t]?.[stream];
      if(Number.isFinite(caps))lines.push(`Stream cap hits: ${count(caps)} (log clock)`);
    }else{
      const index=binAt(data.dm_edges,py);if(index<1)return null;
      title='DM over time';lines.push(dmRange(data.dm_edges,index));value=data.dm_time_counts?.[t]?.[index];
      const row:number[]|undefined=data.activity?.gulps?.[t];
      if(row?.length===8&&row.every(Number.isFinite)){
        gulps=row.reduce((a,b)=>a+b,0);
        lines.push(`Streams with recorded gulps: ${row.filter(n=>n>0).length}/8`);
      }
    }
  }
  const known=Number.isFinite(value),covered=Number.isFinite(gulps)&&(gulps??0)>0;
  lines.push(known&&((value??0)>0||covered)?`Candidates: ${count(value!)}`:'Candidates: no data');
  lines.push(covered?`Recorded gulps: ${count(gulps!)} (log clock)`:'No gulp recorded (log clock)');
  if(data.truncated||data.status==='partial')lines.push('Incomplete candidate coverage');
  return {title,lines};
}
