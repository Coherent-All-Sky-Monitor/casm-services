import {CasmLoadingFact} from './CasmLoadingFact';
/** Keep the movie hidden until the selected interval is fully resident. */
export function PlaybackPreparation({preparing,loaded,total,error,ready,finalizing=false,label='spectra',unit='batches'}:{preparing:boolean;loaded:number;total:number;error?:string;ready:boolean;finalizing?:boolean;label?:string;unit?:string}){
  if(ready||error)return null;
  const percent=total?Math.min(100,Math.floor(loaded/total*100)):0;
  return <section className="playback-preparation" aria-label="Preparing history playback">
    <div className="playback-preparation-status" role="status">
    <strong>{preparing?'Preparing the selected history…':finalizing?'Finishing plot scales…':`Loading all ${label} · ${percent}%`}</strong>
    <progress aria-label="History buffering progress" aria-valuetext={preparing?'Preparing saved spectra':`${percent}% loaded`} max={Math.max(1,total)} value={preparing?0:loaded}/>
    <span>{preparing?'Reading saved data and preparing fixed plot scales.':`${loaded} of ${total} ${unit} loaded.`}</span>
    </div>
    <p>The plots and Play button become available when the whole interval is ready.</p>
    <CasmLoadingFact/>
  </section>;
}
