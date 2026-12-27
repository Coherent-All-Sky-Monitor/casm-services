import {useEffect,useState} from 'react';
import {nextCasmFact} from '../lib/casmFacts';
import '../fun-facts.css';

type Figures=typeof import('../lib/casmFactFigures');
// Keep saved assets available, but show text-only facts for now. The figures are
// a separate download, larger than any page, made only when they are shown.
const SHOW_FACT_FIGURES=false;
// Keep the final pair intact, including hyphenated words such as All-Sky.
const keepLastWordsTogether=(text:string)=>{
  const parts=/^(.*?)(\S+\s+\S+)$/.exec(text);
  return parts?<>{parts[1]}<span className="casm-fact-ending">{parts[2]}</span></>:text;
};

function FactFigure({figure}:{figure:NonNullable<ReturnType<Figures['factFigure']>>}){
  const [failed,setFailed]=useState(false);
  if(failed)return null;
  return <figure className="casm-fact-figure">
    <a href={figure.href} target="_blank" rel="noopener noreferrer" aria-label={`Open figure: ${figure.caption}`}>
      <img src={figure.thumbnail} alt={figure.alt} width={figure.width} height={figure.height} decoding="async" onError={()=>setFailed(true)}/>
    </a>
    <figcaption>{figure.caption} · <a href={figure.href} target="_blank" rel="noopener noreferrer">View figure ↗</a></figcaption>
  </figure>;
}

export function CasmLoadingFact(){
  const [fact,setFact]=useState(nextCasmFact);
  const [figures,setFigures]=useState<Figures|null>(null);
  useEffect(()=>{if(SHOW_FACT_FIGURES)void import('../lib/casmFactFigures').then(setFigures,()=>undefined);},[]);
  useEffect(()=>{
    const timer=window.setInterval(()=>{if(!document.hidden)setFact(nextCasmFact());},10000);
    return()=>window.clearInterval(timer);
  },[]);
  const figure=figures?.factFigure(fact.id);
  return <aside className={`casm-loading-fact${figure?' has-figure':''}`} aria-label="Fun facts">
    <div className="casm-fact-copy"><span>Fun facts</span><p>{keepLastWordsTogether(fact.text)}</p><small>{keepLastWordsTogether(fact.source)}</small></div>
    {figure&&<FactFigure key={figure.original} figure={figure}/>}
  </aside>;
}
