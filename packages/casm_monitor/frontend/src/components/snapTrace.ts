/** The line through every channel of a spectrum on a canvas. Panels narrower than
 * their channels get one bar per pixel column, from the lowest to the highest point
 * the line has there: the same picture as the line itself, in a tenth of the time. */
export type Frame={left:number;right:number;top:number;bottom:number};
export type Span={x:number;top:number;bottom:number};

/** Bars of a line through (x, y) points in rising or falling x, NaN breaking it. */
export function traceSpans(x:ArrayLike<number>,y:ArrayLike<number>):Span[]{
  const out:Span[]=[];let bar:Span|null=null,lastX=NaN,lastY=NaN;
  for(let i=0;i<x.length;i++){
    const v=y[i],px=x[i];
    if(v!==v){lastY=NaN;continue;}
    const column=Math.floor(px);
    if(bar&&bar.x===column){if(v<bar.top)bar.top=v;if(v>bar.bottom)bar.bottom=v;}
    else{
      const next:Span={x:column,top:v,bottom:v};
      if(lastY===lastY&&bar){
        // The line crosses the edge between the two columns: both bars reach there.
        const edge=px>lastX?column:column+1,at=lastY+(v-lastY)*(edge-lastX)/(px-lastX);
        bar.top=Math.min(bar.top,at);bar.bottom=Math.max(bar.bottom,at);next.top=Math.min(v,at);next.bottom=Math.max(v,at);
      }
      out.push(bar=next);
    }
    lastX=px;lastY=v;
  }
  return out;
}

export function drawTrace(g:CanvasRenderingContext2D,x:Float64Array,y:Float64Array,box:Frame,scale:number,colour:string){
  const line=1.1*scale;
  g.save();g.beginPath();g.rect(box.left,box.top,box.right-box.left,box.bottom-box.top);g.clip();
  if(x.length>2*(box.right-box.left)){
    g.fillStyle=colour;
    for(const s of traceSpans(x,y))g.fillRect(s.x,s.top-line/2,1,s.bottom-s.top+line);
  }else{
    g.strokeStyle=colour;g.lineWidth=line;g.lineJoin='round';g.beginPath();let joined=false;
    for(let i=0;i<x.length;i++){if(y[i]!==y[i]){joined=false;continue;}if(joined)g.lineTo(x[i],y[i]);else g.moveTo(x[i],y[i]);joined=true;}
    g.stroke();
  }
  g.restore();
}
