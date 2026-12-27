import type { CSSProperties, ReactNode } from "react";
import { Antenna } from "./ArrayPlots";
import { polsOf, snapGroupName } from "./provisionalInputs";
import { stationRows } from "./stations";

/** Pack occupied panels; keep the physical six-slot row visible as a small key.
 * Inputs without a station follow the rows. */
export function StationPanels({ inputs, selected, draw }: {
  inputs: Antenna[];
  selected: number[];
  draw: (antenna: Antenna) => ReactNode;
}) {
  const { rows, unplaced } = stationRows(inputs);
  const shown = (a: Antenna) => selected.includes(a.packet_idx);
  const columns = (n: number) => ({ "--station-columns": Math.min(3, n), "--station-columns-medium": Math.min(2, n) } as CSSProperties);
  const others = unplaced.filter(shown), twoPols = polsOf(inputs).length > 0;
  return <div className="compact-station-grid">
    {rows.map(({ name, cells }) => {
      const visible = cells.flat().filter(shown);
      if (!visible.length) return null;
      const style = columns(visible.length);
      return <section className="station-group" key={name} style={style} aria-label={`${name} plots`}>
        <header className="station-group-heading">
          <h4>{name}</h4>
          <div className="station-slot-key" aria-label={`${name} station positions, west to east`}>
            {cells.map((members, i) => {
              const col = i + 1, antenna = members[0];
              // Layout with two polarizations: a mark for each wired one, P1 first.
              if (twoPols && antenna) {
                const description = members.map(a => `${a.pol ?? "?"} ${shown(a) ? "shown" : "hidden"}`).join(", ");
                return <span key={col} className={`station-slot ${members.some(shown) ? "selected" : "hidden"} ${members.some(a => a.beamforming) ? "beamforming" : ""}`}
                  title={`${name}E${col}: ${description}`} aria-label={`${name}E${col}: ${description}`}>E{col}<small>{members.map(a => shown(a) ? "●" : "○").join("")}</small></span>;
              }
              const state = !antenna ? "empty" : shown(antenna) ? "selected" : "hidden";
              const description = state === "empty" ? "no wired antenna" : state === "hidden" ? "antenna hidden" : "antenna shown";
              return <span key={col} className={`station-slot ${state} ${antenna?.beamforming?'beamforming':''}`} title={`${name}E${col}: ${description}${antenna?.beamforming?' · beamforming':''}`} aria-label={`${name}E${col}: ${description}`}>
                E{col}<small>{state === "empty" ? "×" : state === "hidden" ? "off" : "●"}</small>
              </span>;
            })}
          </div>
        </header>
        <div className="station-panels">{visible.map(a => draw(a))}</div>
      </section>;
    })}
    {others.length > 0 && <section className="station-group" style={columns(others.length)} aria-label="Inputs without an antenna">
      <header className="station-group-heading"><h4>No antenna in the layout</h4></header>
      <div className="station-panels">{others.map(a => draw(a))}</div>
    </section>}
  </div>;
}

/** Electronics order comes from the dated layout, never packet-index arithmetic. */
export function SnapPanels({ inputs, selected, draw }: {
  inputs: Antenna[];
  selected: number[];
  draw: (antenna: Antenna) => ReactNode;
}) {
  // A provisional layout orders boards by chassis slot.
  const visible = inputs.filter(a => selected.includes(a.packet_idx)).sort((a, b) =>
    (a.provisional ? 0 : (a.snap ?? Infinity) - (b.snap ?? Infinity)) ||
    (a.slot ?? '').localeCompare(b.slot ?? '') ||
    (a.adc ?? Infinity) - (b.adc ?? Infinity) || a.packet_idx - b.packet_idx);
  const groups = new Map<string, Antenna[]>();
  for (const a of visible) {
    const key = snapGroupName(a);
    groups.set(key, [...(groups.get(key) ?? []), a]);
  }
  return <div className="compact-station-grid compact-snap-grid">
    {[...groups].map(([name, antennas]) => <section key={name} className="station-group snap-group"
      aria-label={`${name} plots`} style={{'--station-columns': Math.min(3, antennas.length),
        '--station-columns-medium': Math.min(2, antennas.length)} as CSSProperties}>
      <header className="station-group-heading"><h4>{name}</h4><span className="snap-order-note">ADC order →</span></header>
      <div className="station-panels">{antennas.map(a => draw(a))}</div>
    </section>)}
  </div>;
}
