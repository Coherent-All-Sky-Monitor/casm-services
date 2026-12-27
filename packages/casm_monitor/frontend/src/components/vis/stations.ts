/** Where inputs stand on the ground: station names, and the order of rows,
 * elements and polarizations on maps, station grids and pair matrices. */
type Input={packet_idx:number;station?:string|null;position_enu_m?:readonly number[]|null;provisional?:boolean;pol?:string|null;slot?:string|null;adc?:number|null};

/** Row and element of a station: `N21E2` is row 21, the centre row `C00E1` row 0, `S19E1` row -19. */
export function location(a:{station?:string|null}){
  const m=/([NSC])(\d+)E(\d+)/.exec(a.station??'');
  return {row:m?(m[1]==='S'?-Number(m[2]):Number(m[2])):0,col:m?Number(m[3]):1};
}

/** `N21`, `C00` or `S19`. */
export const rowName=(row:number)=>row===0?'C00':`${row<0?'S':'N'}${String(Math.abs(row)).padStart(2,'0')}`;

/** Whether the input has a place on the map. Numbered antennas always do; an
 * input of a provisional layout only with a position from the array layout. */
export const isPlaced=(a:Input)=>!a.provisional||!!a.position_enu_m;

/** Provisional layout without any position: no map, no station order, no fringe-stopping. */
export const noPositions=(inputs:readonly Input[])=>inputs.length>0&&!inputs.some(isPlaced);

/** Placed inputs by row north to south, element west to east, then pol; the
 * others last, by slot and ADC. */
export function byStation(a:Input,b:Input){
  const placed=Number(isPlaced(b))-Number(isPlaced(a));
  if(placed)return placed;
  if(!isPlaced(a))return (a.slot??'').localeCompare(b.slot??'')||(a.adc??Infinity)-(b.adc??Infinity)||a.packet_idx-b.packet_idx;
  const p=location(a),q=location(b);
  return q.row-p.row||p.col-q.col||(a.pol??'').localeCompare(b.pol??'')||a.packet_idx-b.packet_idx;
}

export type StationRow<T>={row:number;name:string;/** Inputs at E1 to E6, one per polarization. */cells:T[][]};

/** The station map: rows north to south with the inputs of each element, and
 * the inputs that have no station. */
export function stationRows<T extends Input>(inputs:readonly T[]):{rows:StationRow<T>[];unplaced:T[]}{
  const sorted=[...inputs].sort(byStation),placed=sorted.filter(isPlaced);
  return {rows:[...new Set(placed.map(a=>location(a).row))].map(row=>({row,name:rowName(row),
      cells:[1,2,3,4,5,6].map(col=>placed.filter(a=>location(a).row===row&&location(a).col===col))})),
    unplaced:sorted.filter(a=>!isPlaced(a))};
}
