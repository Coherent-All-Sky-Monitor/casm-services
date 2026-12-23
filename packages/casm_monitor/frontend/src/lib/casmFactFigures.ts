import figures from '../assets/fun-facts/figures.json';
import solar from '../assets/fun-facts/solar-burst-20260820.png';
import antenna from '../assets/fun-facts/paper-antenna.png';
import spectrum from '../assets/fun-facts/paper-spectrum.png';

// Thumbnails are inline in the cached application bundle: no request or plotting
// work when a fact appears. Larger, fingerprinted copies load only on click.
const originals={solar,antenna,spectrum};
const entries=Object.entries(figures).map(([key,figure])=>({...figure,href:originals[key as keyof typeof originals]}));
export const factFigure=(id:string)=>entries.find(figure=>figure.facts.includes(id));
