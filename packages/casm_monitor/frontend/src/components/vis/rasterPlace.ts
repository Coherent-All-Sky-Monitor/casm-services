/** Where the full raster [T0, T1] x [F0, F1] sits in the plotted range
 * [t0, t1] x [f0, f1] (box zoom, pan), as fractions of the plot box: a time t
 * lands at left + (t - T0) / (T1 - T0) * width = (t - t0) / (t1 - t0). */
export function rasterPlace([T0,T1,F0,F1]:number[],[t0,t1,f0,f1]:number[]){
  return {left:(T0-t0)/(t1-t0),width:(T1-T0)/(t1-t0),top:(f1-F1)/(f1-f0),height:(F1-F0)/(f1-f0)};
}
