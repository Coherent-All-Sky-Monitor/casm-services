import {useMemo,useState,type CSSProperties} from 'react';
import {useCachedResource,useTabState} from '../CachedResource';
import {boardOf,boards} from './provisionalInputs';
import {antennaMap,levelText,place,polNumber,signalChecks,signalState,type MapAntenna,type SignalLevels} from './antennaMap';
import {clock} from './clockFormat';
import '../../array-map.css';

export type MapInput={packet_idx:number;station:string;provisional?:boolean;position_enu_m?:number[]|null;pol?:string|null;
  snap?:number|null;slot?:string|null;adc?:number|null;corr_input?:number|null};
type Mark=MapAntenna<MapInput>;
/** Pixels per metre of the core; radius of a mark; room for the names at the left and at the top. */
const SCALE=94,RADIUS=14,LEFT=66,TOP=48;
/** Signal levels older than this say nothing about now (s). */
const STALE_S=900;
const px=(m:number)=>Math.round(m*SCALE*10)/10;

/** The antennas on the ground, north up: one mark per antenna, and everything
 * known about the one pointed at or picked in the card beside them.
 * `shown`: inputs the page draws, null for all; `picked`: the antennas singled
 * out, two of them a pair; `live`: colour the marks by signal level now. */
export function ArrayMap({inputs,shown=null,picked,hint,live=true,zone,onPick,onShow}:{inputs:MapInput[];shown?:number[]|null;picked:string[];hint:string;live?:boolean;zone:string;
  onPick:(name:string)=>void;/** Show these inputs; null: all of them. */onShow?:(ids:number[]|null)=>void}) {
  const map=useMemo(()=>antennaMap(inputs),[inputs]);
  const [pointed,setPointed]=useState<string|null>(null),[stored,setColour]=useTabState<'signal'|'snap'>('arrayMap.colour','signal');
  // A failed read keeps the last levels until they are too old.
  const read=useCachedResource<SignalLevels>(live?'/api/science/array/levels':null,60000);
  if(!map)return null;
  const colour=live?stored:'none',newest=read.data,signal=newest&&Date.now()/1000-newest.t<STALE_S?newest:null;
  const find=(name:string|null|undefined)=>map.antennas.find(a=>a.name===name);
  const at=(a:Mark)=>[LEFT+px(a.x),TOP+px(a.y)],slot=(a:Mark)=>a.inputs[0].slot??'?';
  const drawn=(a:Mark)=>!shown||a.inputs.some(i=>shown.includes(i.packet_idx))||picked.includes(a.name);
  const pair=picked.length===2?picked.map(find).filter((a):a is Mark=>!!a):[],one=find(pointed)??(picked.length===1?find(picked[0]):undefined);
  const checks=signalChecks(map.antennas,signal),same=(ids:number[])=>!!shown&&shown.length===ids.length&&ids.every(i=>shown.includes(i));
  const pick=(name:string)=>{setPointed(null);onPick(name);},show=(ids:number[])=>onShow?.(same(ids)?null:ids);
  // Several antennas shown, none of them singled out: name the SNAP or count the inputs.
  const several=!!shown&&!picked.length,snap=boards(inputs).find(([,members])=>same(members.map(a=>a.packet_idx)))?.[0];
  const far=map.rows.filter(r=>r.far),width=LEFT+px(map.width)+RADIUS+30,height=TOP+px(map.height)+RADIUS+4;
  return <div className="array-plan" onKeyDown={e=>{if(e.key==='Escape')setPointed(null);}}>
    <div className="plan-map" role="group" aria-label="Antenna layout, north up" style={{width,height}}>
      <svg width={width} height={height} aria-hidden="true">
        <g className="plan-north" transform={`translate(${width-12} 12)`}><path d="M0 -9 L5 4 L0 1 L-5 4 Z"/><text y="17" textAnchor="middle">N</text></g>
        {far.map(r=>{const a=map.antennas.find(a=>a.inputs.some(i=>i.packet_idx===r.ids[0]))!,[x,y]=at(a),up=r.far!.side==='south'?-1:1;
          return <line key={r.name} className="plan-gap" x1={x} x2={x} y1={y+up*(RADIUS+5)} y2={y+up*(px(.53)-RADIUS-5)}/>;})}
        {pair.length===2&&<line className="plan-pair" x1={at(pair[0])[0]} y1={at(pair[0])[1]} x2={at(pair[1])[0]} y2={at(pair[1])[1]}/>}
      </svg>
      {map.columns.map(c=><span key={c.name} className="plan-column" style={{left:LEFT+px(c.x)}}>{c.name}</span>)}
      {map.rows.map(r=>{const style={top:TOP+px(r.y)};
        return onShow?<button type="button" key={r.name} className="plan-row" style={style} aria-pressed={same(r.ids)} title={`Show ${r.name} · SNAP ${r.slots.join(', ')}`} onClick={()=>show(r.ids)}>{r.name}</button>
          :<span key={r.name} className="plan-row" style={style}>{r.name}</span>;})}
      {far.map(r=>{const last=Math.max(...map.antennas.filter(a=>a.inputs.some(i=>r.ids.includes(i.packet_idx))).map(a=>a.x));
        return <span key={r.name} className="plan-far" style={{left:LEFT+px(last)+RADIUS+12,top:TOP+px(r.y)}}>{r.far!.metres.toFixed(1)} m {r.far!.side} of {r.far!.from}</span>;})}
      {map.antennas.map(a=>{const [x,y]=at(a),on=picked.includes(a.name),state=colour==='signal'?signalState(a.inputs,signal):'plain';
        return <button type="button" key={a.name} aria-pressed={on} aria-label={`${a.name}${state==='check'?', check its signal':''}`}
          className={`plan-mark ${colour==='snap'?`snap-${slot(a)}`:state} ${on?'picked':''} ${drawn(a)?'':'dim'}`} style={{left:x,top:y} as CSSProperties}
          onMouseEnter={()=>setPointed(a.name)} onMouseLeave={()=>setPointed(null)} onFocus={e=>{if(e.currentTarget.matches(':focus-visible'))setPointed(a.name);}} onBlur={()=>setPointed(null)} onClick={()=>pick(a.name)}/>;})}
    </div>
    <div className="plan-side">
      <div className="plan-card" aria-live="polite">
        {one?<AntennaCard antenna={one} signal={live?signal:undefined}/>:pair.length===2?<PairCard pair={pair}/>
          :several?<><strong>{snap?`SNAP ${snap}`:`${shown!.length} inputs`}</strong><p>{snap?`${shown!.length} inputs, `:''}{map.antennas.filter(drawn).length} antennas</p></>
          :<>{picked.length>2?<strong>{picked.length} antennas</strong>:live&&<strong>{!signal?'Signal level unknown':checks.length?`${checks.length} antenna${checks.length>1?'s':''} to check`:'All antennas normal'}</strong>}
            {live&&picked.length<3&&checks.map(c=><button type="button" className="plan-check" key={c.name} onClick={()=>pick(c.name)}><i/>{c.text}</button>)}
            </>}
        {!pointed&&(pair.length<2)&&<p className="plan-hint">{hint}</p>}
        {!pointed&&shown&&onShow&&<button type="button" className="plan-all" onClick={()=>onShow(null)}>Show all antennas</button>}
      </div>
      {live&&<div className="plan-foot"><div className="plan-colour" role="group" aria-label="Colour of the marks"><span>Color</span>{([['signal','Signal'],['snap','SNAP']] as const).map(([v,l])=><button type="button" key={v} aria-pressed={stored===v} onClick={()=>setColour(v)}>{l}</button>)}</div>
        <div className="plan-key">{colour==='snap'?boards(inputs).map(([name,members])=>{const ids=members.map(a=>a.packet_idx);
          return onShow?<button type="button" key={name} className={`snap-${name}`} aria-pressed={same(ids)} title={`Show the ${ids.length} inputs of SNAP ${name}`} onClick={()=>show(ids)}><i/>{name}</button>:<span key={name} className={`snap-${name}`}><i/>{name}</span>;})
          :signal?<><span className="ok"><i/>Normal</span><span className="check"><i/>More than {signal.limit_db} dB off</span><span>{clock(signal.t,zone)}</span></>
          :<span className="unknown"><i/>{newest?`No new data since ${clock(newest.t,zone)}`:read.error?'Signal levels unavailable':'Reading the signal levels…'}</span>}</div></div>}
    </div>
  </div>;
}

function AntennaCard({antenna:a,signal}:{antenna:Mark;/** Left out: no signal row. */signal?:SignalLevels|null}) {
  const pols=['P1','P2'].map(p=>a.inputs.find(i=>i.pol===p)),known=pols.some(Boolean)?pols:a.inputs;
  const row=(name:string,value:(i:MapInput)=>string|number)=><tr><th scope="row">{name}</th>{known.map((i,k)=><td key={k}>{i?value(i):'–'}</td>)}</tr>;
  return <><strong>{a.name}</strong><p>SNAP {[...new Set(a.inputs.map(boardOf))].join(', ')}</p>
    <table><thead><tr><td/>{known.map((i,k)=><th scope="col" key={k}>Pol {i?polNumber(i)||'?':k+1}</th>)}</tr></thead>
      <tbody>{row('ADC',i=>i.adc??'?')}{row('Vis input',i=>i.corr_input??i.packet_idx)}{signal!==undefined&&row('Signal',i=>levelText(signal?.levels[String(i.packet_idx)]))}</tbody></table>
    <p>{place(a.east,a.north)||'Origin of the positions'}</p></>;
}

function PairCard({pair:[a,b]}:{pair:Mark[]}) {
  const east=b.east-a.east,north=b.north-a.north;
  return <><strong>{a.name} × {b.name}</strong><p className="plan-baseline">{Math.hypot(east,north).toFixed(2)} m baseline</p>
    <p>{place(east,north)}</p><p>SNAP {boardOf(a.inputs[0])} and SNAP {boardOf(b.inputs[0])}</p></>;
}
