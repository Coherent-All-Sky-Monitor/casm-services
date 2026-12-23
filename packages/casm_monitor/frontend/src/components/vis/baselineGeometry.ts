/** ENU positions from the displayed snapshot or playback manifest, in metres. */
type PositionedAntenna={packet_idx:number;station:string;position_enu_m?:readonly number[]|null};

/** Signed horizontal components from reference to antenna, not the stored-pair ordering. */
export function baselineComponents(antenna:PositionedAntenna|undefined,reference:PositionedAntenna|undefined){
  if(!antenna||!reference)return null;
  if(antenna.packet_idx===reference.packet_idx)return {ns:0,ew:0};
  const a=antenna.position_enu_m,b=reference.position_enu_m;
  if(!a||!b||![a[0],a[1],b[0],b[1]].every(Number.isFinite))return null;
  return {ns:a[1]-b[1],ew:a[0]-b[0]};
}

export function baselineMetres(value:number|undefined){
  if(value===undefined||!Number.isFinite(value))return '?';
  const rounded=Number(value.toFixed(2));
  return rounded===0?'0':`${rounded>0?'+':'−'}${Math.abs(rounded).toFixed(2)}`;
}

export function baselineLabel(antenna:PositionedAntenna|undefined,reference:PositionedAntenna|undefined){
  const b=baselineComponents(antenna,reference);
  return `NS ${baselineMetres(b?.ns)} m · EW ${baselineMetres(b?.ew)} m`;
}

export function baselineDescription(antenna:PositionedAntenna|undefined,reference:PositionedAntenna|undefined){
  if(antenna&&antenna.packet_idx===reference?.packet_idx)return `${antenna.station}: autocorrelation.`;
  return `${antenna?.station??'Antenna'} relative to ${reference?.station??'unavailable reference'}: ${baselineLabel(antenna,reference)}. Positive NS is north; positive EW is east. Positions from the displayed data.`;
}
