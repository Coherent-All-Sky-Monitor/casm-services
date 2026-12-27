/** Plots of a grid that are on screen when its page opens. */
export const FIRST_PLOTS=2;
/** Plots to download now: the first ones alone, then all. Six at once would share
 * the link, and the two on screen would finish last. `settled`: loaded or failed. */
export function plotsToLoad(names:string[],settled:ReadonlySet<string>){
  return new Set(names.slice(0,FIRST_PLOTS).every(name=>settled.has(name))?names:[...names.slice(0,FIRST_PLOTS),...names.filter(name=>settled.has(name))]);
}
/** The plot a candidate's card opens with. */
export const firstPlot=(name:string,plots:string[])=>plots.find(f=>f===`${name}.png`)??plots[0];
