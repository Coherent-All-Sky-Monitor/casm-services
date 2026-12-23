import {useState} from 'react';
import {NIGHT_TEMPLATE} from './stripSettings';
import {NIGHT_ESTIMATORS,nightInfo,nightLine,ptFields,windowFromForm,windowText,type NightChoice,type NightTemplate} from './nightTemplate';

/** The night template controls and operator line, independent of the page that
 * hosts them: the subtract switch, Mean / Median (enabled while subtracting) and,
 * while subtracting, the window (Auto, or a requested PT window, with Back to auto).
 * `reason` disables the switch and says why; `template` is the drawn view's
 * window; `newest` (Unix s) bounds a requested window's end. `line` false
 * leaves the operator line to the host (NightLine). */
export function NightControls({choice,onChange,reason,template,newest,line=true}:{choice:NightChoice;onChange:(c:NightChoice)=>void;reason:string;
  template:NightTemplate|null;newest?:number;line?:boolean}){
  const [form,setForm]=useState<{date:string;start:string;end:string;error:string}|null>(null);
  if(!NIGHT_TEMPLATE)return null;
  const on=choice.night&&!reason;
  const open=()=>{
    const from=choice.window??(template?[template.start,template.end]:newest!==undefined?[newest-7200,newest]:null);
    const a=from?ptFields(from[0]):{date:'',time:''},b=from?ptFields(from[1]):{date:'',time:''};
    setForm({date:a.date,start:a.time,end:b.time,error:''});
  };
  const apply=()=>{
    if(!form)return;
    const r=windowFromForm(form.date,form.start,form.end,newest);
    if('error' in r)setForm({...form,error:r.error});
    else{onChange({...choice,window:r.window});setForm(null);}
  };
  return <div className="array-night-controls">
    <label className="array-night" title={reason||'Subtract each cross pair\'s per-channel night template, the static crosstalk term'}>
      <input type="checkbox" checked={on} disabled={!!reason} onChange={e=>onChange({...choice,night:e.target.checked})}/>
      Subtract night template (crosstalk){reason&&<small>{reason}</small>}
    </label>
    <span className="array-night-stat" role="group" aria-label="Night template statistic">
      {NIGHT_ESTIMATORS.map(e=><button key={e} className={choice.estimator===e?'active':''} aria-pressed={choice.estimator===e} disabled={!on}
        onClick={()=>onChange({...choice,estimator:e})}>{e==='mean'?'Mean':'Median'}</button>)}
    </span>
    {on&&<span className="array-night-window">Night window: {choice.window?windowText(...choice.window):'Auto'}
      {!form&&<button onClick={open}>{choice.window?'Change…':'Set…'}</button>}
      {choice.window&&<button onClick={()=>{setForm(null);onChange({...choice,window:null});}}>Back to auto</button>}</span>}
    {on&&form&&<form className="array-night-form" onSubmit={e=>{e.preventDefault();apply();}}>
      <label>Date (PT)<input type="date" value={form.date} onChange={e=>setForm({...form,date:e.target.value,error:''})}/></label>
      <label>Start<input type="time" value={form.start} onChange={e=>setForm({...form,start:e.target.value,error:''})}/></label>
      <label>End<input type="time" value={form.end} onChange={e=>setForm({...form,end:e.target.value,error:''})}/></label>
      <button type="submit">Apply</button><button type="button" onClick={()=>setForm(null)}>Cancel</button>
      {form.error&&<small role="alert">{form.error}</small>}
    </form>}
    {line&&on&&template&&<NightLine template={template}/>}
  </div>;
}
/** The operator line naming the window the drawn view subtracted. */
export const NightLine=({template}:{template:NightTemplate})=>
  <p className="array-night-line" role="note" title={nightInfo(template)}>{nightLine(template)}</p>;
