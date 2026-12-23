import type {ReactNode} from 'react';
import {SOURCE_LABELS} from '../../lib/sourceLabels';
import {SKY_SOURCES,type SkySource} from './skyEvents';
import {NightControls} from './NightControls';
import {BAR_GROUPS,FRINGE_CHOICES} from './processingBar';
import type {NightChoice,NightTemplate} from './nightTemplate';
import {DELAY_CHOICES,type DelayChoice} from './delayModel';

/** The processing bar directly above the plots: Night template, Fringe-stop
 * and, apart from them, the Source elevation display toggle; `notes` (the operator
 * lines, in the same order) go directly under it. A control that does not
 * apply to the view is disabled with its reason. */
export function ProcessingBar({night,fringe,sky,notes}:{
  night:{choice:NightChoice;onChange:(c:NightChoice)=>void;reason:string;template:NightTemplate|null;newest?:number};
  fringe:{value:string;onChange:(v:string)=>void;extra?:ReactNode;reason?:string};
  sky:{on:boolean;onChange:(on:boolean)=>void;reason:string;sources:SkySource[];onSourcesChange:(sources:SkySource[])=>void};notes:ReactNode}){
  return <>
    <div className="array-processing-bar" role="group" aria-label="Processing">
      <div className="processing-group" role="group" aria-label={BAR_GROUPS[0]}>
        <span className="processing-group-label" aria-hidden="true">{BAR_GROUPS[0]}</span>
        <NightControls choice={night.choice} onChange={night.onChange} reason={night.reason} template={night.template} newest={night.newest} line={false}/>
      </div>
      <div className="processing-group" role="group" aria-label={BAR_GROUPS[1]}>
        <label className="processing-group-label processing-fringe">{BAR_GROUPS[1]}
          <select aria-label="Fringe-stop source" value={fringe.value} title={fringe.reason} onChange={e=>fringe.onChange(e.target.value)}>
            {FRINGE_CHOICES.map(([v,l])=><option value={v} key={v} disabled={!!fringe.reason&&v!=='raw'}>{l}</option>)}</select></label>
        {fringe.extra}
      </div>
      <div className="processing-group processing-display" role="group" aria-label={BAR_GROUPS[2]}>
        <label className="array-sky-toggle" title={sky.reason||'Sun, Cyg A, Cas A and Tau A elevation in a strip under each dynamic spectrum'}>
          <input type="checkbox" checked={sky.on&&!sky.reason} disabled={!!sky.reason} onChange={e=>sky.onChange(e.target.checked)}/>
          {BAR_GROUPS[2]}{sky.reason&&<small>{sky.reason}</small>}</label>
        <div className="elevation-source-choices" role="group" aria-label="Elevation sources">
          {SKY_SOURCES.map(source=><label key={source}>
            <input type="checkbox" checked={sky.sources.includes(source)} disabled={!sky.on||!!sky.reason}
              aria-label={`Show ${SOURCE_LABELS[source]} elevation`}
              onChange={e=>sky.onSourcesChange(SKY_SOURCES.filter(s=>s===source?e.target.checked:sky.sources.includes(s)))}/>
            {SOURCE_LABELS[source]}</label>)}
        </div>
      </div>
    </div>
    <div className="array-processing-notes">{notes}</div>
  </>;
}

/** The delay model choice, inside the Fringe-stop group: after fringe-stopping
 * only, so disabled with its reason while the source is Off. */
export function DelayControl({choice,onChange,reason}:{choice:DelayChoice;onChange:(c:DelayChoice)=>void;reason:string}){
  return <label className="processing-delay" title={reason||'Fitted around the fringe-stop source transit; shown in Phase, Real and Imag'}>Subtract delay model
    <select aria-label="Subtract delay model" value={reason?'off':choice} disabled={!!reason} onChange={e=>onChange(e.target.value as DelayChoice)}>
      {DELAY_CHOICES.map(([v,l])=><option value={v} key={v}>{l}</option>)}</select>{reason&&<small>{reason}</small>}</label>;
}
