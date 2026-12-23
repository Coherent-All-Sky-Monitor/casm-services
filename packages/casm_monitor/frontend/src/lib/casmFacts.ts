/** Curated facts, not live instrument status. Evidence: docs/loading-facts.md. */
const paper=(section:string)=>`CASM instrument paper · ${section}`;
export const CASM_FACTS = [
  {id:'name',text:'CASM stands for Coherent All-Sky Monitor.',source:paper('June 2026 draft')},
  {id:'site',text:'CASM observes from Owens Valley Radio Observatory near Big Pine, California.',source:paper('Abstract')},
  {id:'design-size',text:'The CASM-256 design calls for 256 antennas in its compact core, with separate outriggers for localization.',source:paper('§3')},
  {id:'field-of-view',text:'The CASM-256 design aims to search roughly 7,500 square degrees of sky at once.',source:paper('Table 1')},
  {id:'railroad',text:'CASM’s core sits along a railroad track previously used to move antennas for OVRO interferometers.',source:paper('§3')},
  {id:'rows',text:'The full core design has 43 antenna rows: 42 rows of six antennas and one row of four.',source:paper('§3')},
  {id:'row-spacing',text:'In the core design, neighboring antenna rows are only half a metre apart.',source:paper('§3')},
  {id:'compact-core',text:'Keeping the antennas close together reduces the number of digital beams needed to cover the sky.',source:paper('§3')},
  {id:'totes',text:'The core design shelters each pair of antennas under a plastic storage-tote radome.',source:paper('§3')},
  {id:'fence-posts',text:'CASM’s antenna supports are hollow vinyl fence posts. They also provide a route for the signal cables.',source:paper('§4.1')},
  {id:'modular',text:'The antenna planks can be removed for servicing without walking on the array’s ground screen.',source:paper('§4.1')},
  {id:'ground-screen',text:'CASM’s ground screen was built from three 100-foot rolls of metal hardware cloth.',source:paper('§4.1')},
  {id:'printed-dipoles',text:'CASM’s antennas use dipoles printed on circuit boards, rather than dishes.',source:paper('§4.2')},
  {id:'pcb-size',text:'The antenna design fits on a circuit board 35 centimetres on each side and just 1.6 millimetres thick.',source:paper('§4.2')},
  {id:'dual-pol',text:'Each CASM antenna is designed to measure two polarizations of incoming radio waves.',source:paper('§4.2')},
  {id:'coax-power',text:'A bias tee sends DC power to the antenna amplifier over the same coaxial cable that carries the radio signal.',source:paper('§4.3')},
  {id:'vault',text:'CASM’s digitizers live in an underground vault beside the array.',source:paper('§5.1')},
  {id:'snap-name',text:'SNAP means Smart Network ADC Processor. These boards digitize the antenna signals and split them into frequency channels.',source:paper('§5.1')},
  {id:'sample-rate',text:'The F-engine design samples each input 250 million times per second.',source:paper('§5.1')},
  {id:'full-band',text:'A SNAP spectrum contains 4,096 channels across 125 MHz of bandwidth.',source:'CASM wiki · data conventions'},
  {id:'science-band',text:'CASM sends 3,072 contiguous frequency channels from each SNAP into the science pipeline.',source:paper('Figure 8')},
  {id:'channel-spacing',text:'Dividing 125 MHz into 4,096 channels gives a native spacing of about 30.52 kHz.',source:'CASM wiki · data conventions'},
  {id:'processed-band',text:'Those 3,072 native science channels span 93.75 MHz.',source:'CASM wiki · data conventions'},
  {id:'channel-order',text:'CASM’s stored science channels run from high frequency to low frequency.',source:'CASM wiki · data conventions'},
  {id:'complex-voltage',text:'The F-engine packs each complex voltage sample into four real bits and four imaginary bits.',source:paper('§5.1')},
  {id:'fiber',text:'The instrument paper places the GPU processing room roughly 300 metres from the array vault, connected by optical fibre.',source:paper('§5.1')},
  {id:'gpu-design',text:'The June 2026 design uses 20 GPUs across two processing servers.',source:paper('§5.3')},
  {id:'ram-design',text:'The June 2026 instrument paper specifies 2 TB of memory per processing server.',source:paper('§5.3')},
  {id:'voltage-clock',text:'Channelized antenna voltages have a time resolution of 32.768 microseconds.',source:'CASM wiki · data conventions'},
  {id:'beam-clock',text:'A native 1.048576-millisecond beam sample spans 32 channelized antenna samples.',source:'CASM wiki · data conventions'},
  {id:'visibility-clock',text:'One native visibility integration spans about 137.44 seconds, much longer than a millisecond beam sample.',source:'CASM wiki · data conventions'},
  {id:'halo-science',text:'One CASM science goal is to use nearby fast radio bursts to probe diffuse gas around galaxies.',source:paper('§2')},
  {id:'galactic-science',text:'CASM’s science program includes pulsar giant pulses and radio transients within the Milky Way.',source:paper('§2')},
  {id:'long-period',text:'CASM also targets long-period radio transients, extending the search beyond millisecond bursts.',source:paper('§2')},
  {id:'outriggers',text:'Outriggers provide longer baselines, helping locate a burst much more precisely than the compact core alone.',source:paper('§6')},
  {id:'solar-burst',text:'CASM recorded a solar radio burst lasting about 17 seconds on 20 August 2026.',source:'CASM wiki · August 20 solar burst'},
] as const;

type Deck={remaining:string[];previous:string|null};
const ids=CASM_FACTS.map(f=>f.id as string);
/** Exhaust the shuffled list before repeating; never repeat across a reshuffle. */
export function advanceFactDeck(saved:unknown,random=Math.random):{state:Deck;fact:typeof CASM_FACTS[number]} {
  const candidate=saved as Partial<Deck>|null;
  const valid=Array.isArray(candidate?.remaining)&&candidate.remaining.every(id=>ids.includes(id))&&new Set(candidate.remaining).size===candidate.remaining.length;
  const remaining=valid?[...candidate!.remaining!]:[];
  const previous=typeof candidate?.previous==='string'&&ids.includes(candidate.previous)?candidate.previous:null;
  if(!remaining.length){
    remaining.push(...ids);
    for(let i=remaining.length-1;i>0;i--){const j=Math.floor(random()*(i+1));[remaining[i],remaining[j]]=[remaining[j],remaining[i]];}
    if(remaining[0]===previous)[remaining[0],remaining[1]]=[remaining[1],remaining[0]];
  }
  const id=remaining.shift()!;
  return {state:{remaining,previous:id},fact:CASM_FACTS.find(f=>f.id===id)!};
}
let memory:Deck|null=null;
export function nextCasmFact(){
  try{memory=JSON.parse(sessionStorage.getItem('casm.loadingFacts.v1')??'null')??memory;}catch{/* Private browsing may block session storage. */}
  const next=advanceFactDeck(memory);memory=next.state;
  try{sessionStorage.setItem('casm.loadingFacts.v1',JSON.stringify(memory));}catch{/* The in-memory deck still avoids repeats. */}
  return next.fact;
}
