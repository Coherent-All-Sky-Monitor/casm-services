export type Fold = {snr:string; minutes:number|null; beam:'fixed'|'tracking'; antennas:number|null};

/** "S/N 302.5 in 6.8 h · beam followed the pulsar · 36 antennas": what a fold figure shows, for a new reader. */
export function foldText(fold?:Fold|null) {
  if (!fold) return '';
  const time = fold.minutes == null ? '' : fold.minutes < 120 ? ` in ${fold.minutes} min` : ` in ${(fold.minutes/60).toFixed(1)} h`;
  return [`S/N ${fold.snr}${time}`, fold.beam === 'tracking' ? 'beam followed the pulsar' : 'fixed beam, the pulsar drifts through it',
    fold.antennas && `${fold.antennas} antennas`].filter(Boolean).join(' · ');
}
