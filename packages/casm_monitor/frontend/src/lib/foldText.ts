export type Fold = {snr:string; minutes:number|null; beam:'fixed'|'tracking'; antennas:number|null};

export const foldTime = (minutes?:number|null) => minutes == null ? '' : minutes < 120 ? `${minutes} min` : `${(minutes/60).toFixed(1)} h`;

/** "S/N 302.5 in 6.8 h · beam followed the pulsar · 36 antennas": what a fold figure shows, for a new reader. */
export function foldText(fold?:Fold|null) {
  if (!fold) return '';
  const time = foldTime(fold.minutes);
  return [`S/N ${fold.snr}${time && ` in ${time}`}`, fold.beam === 'tracking' ? 'beam followed the pulsar' : 'fixed beam, the pulsar drifts through it',
    fold.antennas && `${fold.antennas} antennas`].filter(Boolean).join(' · ');
}
