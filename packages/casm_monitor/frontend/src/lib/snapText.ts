// Every string the SNAPs page says, in one place: panel titles, the one
// muted section line per board, and the short alert sentences that replace
// the old badges, chips and coloured strips.

import { formatAge } from "./snapConstants";
import { formatUnixUtc, formatUtcStamp } from "./statusSentence";
import type {
  SnapBoardInfo,
  SnapBoardReadResponse,
  SnapFigureManifest,
  SnapInputInfo,
  SnapLiveResponse,
} from "./types";

/** `ant 26  N16E1  (S2 A1, pkt 25)`: antenna, station, then the board's
 * feng_id + ADC index and the packet index, so the tile always names its
 * hardware identity as well as its beamforming identity (operator,
 * 2026-09-08). Inputs with no antenna (unwired, or a gated/dead feed that
 * kept its layout row) fall back to `S2 A7  unwired`. */
export function panelTitle(board: SnapBoardInfo, input: SnapInputInfo, rms?: number | null): string {
  const suffix = rms === null || rms === undefined ? "" : `  rms ${rms.toFixed(1)}`;
  const boardAdc = `S${board.feng_id ?? "?"} A${input.adc}`;
  if (input.antenna !== null) {
    const station = input.station ? `  ${input.station}` : "";
    return `ant ${input.antenna}${station}  (${boardAdc}, pkt ${input.packet_idx})${suffix}`;
  }
  return `${boardAdc}  unwired${suffix}`;
}

/** The "input set" control's two choices (operator, 2026-09-08): the default
 * beamforming set, or every ADC of the board regardless of wiring. */
export type SnapInputSetMode = "beamforming" | "all";

/** `beamforming`: only inputs included in the live beamforming set,
 * ordered by antenna number. `all`: every ADC 0..11 of the board, wired or
 * not, in ADC order (the unwired ones get the `S2 A7  unwired` title from
 * `panelTitle` above and an empty panel because they have no spectrum). */
export function orderInputs(inputs: SnapInputInfo[], mode: SnapInputSetMode): SnapInputInfo[] {
  if (mode === "all") {
    return [...inputs].sort((a, b) => a.adc - b.adc);
  }
  return inputs
    .filter((i) => i.in_bf)
    .sort((a, b) => (a.antenna as number) - (b.antenna as number));
}

function median(values: number[]): number {
  const s = [...values].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

export interface AdcSummary {
  /** "0.5-1.5", the bulk range in LSB. */
  range: string | null;
  /** "ant 26 at 14.8" for each value well outside the bulk. */
  outliers: string[];
}

/** The board's ADC RMS as one phrase: the bulk range, plus any input sitting
 * far above it named individually (the ant-26 excess case). */
export function summariseAdcRms(
  adcRms: (number | null)[] | null,
  inputs: SnapInputInfo[],
): AdcSummary {
  if (!adcRms) return { range: null, outliers: [] };
  const present = adcRms
    .map((v, adc) => ({ v, adc }))
    .filter((e): e is { v: number; adc: number } => e.v !== null && !Number.isNaN(e.v));
  if (present.length === 0) return { range: null, outliers: [] };
  const cut = Math.max(3 * median(present.map((e) => e.v)), 1);
  const bulk = present.filter((e) => e.v <= cut);
  const outliers = present.filter((e) => e.v > cut);
  const base = bulk.length ? bulk : present;
  const lo = Math.min(...base.map((e) => e.v));
  const hi = Math.max(...base.map((e) => e.v));
  return {
    range: `${lo.toFixed(1)}-${hi.toFixed(1)}`,
    outliers: outliers.map((e) => {
      const input = inputs.find((i) => i.adc === e.adc);
      const who = input?.antenna !== null && input?.antenna !== undefined ? `ant ${input.antenna}` : `adc ${e.adc}`;
      return `${who} at ${e.v.toFixed(1)}`;
    }),
  };
}

/** The one muted line above a board's panels. */
export function boardLine(
  board: SnapBoardInfo,
  read: SnapBoardReadResponse | null,
  inputs: SnapInputInfo[],
): string {
  const parts: string[] = [`SNAP ${board.feng_id ?? "?"}`, board.ip];
  if (board.slot && board.slot !== "?") parts.push(`slot ${board.slot}`);
  parts.push(read?.age_s != null ? `read ${formatAge(read.age_s)}` : "never read");
  const adc = summariseAdcRms(read?.adc_rms ?? null, inputs);
  if (adc.range) parts.push(`ADC ${adc.range} LSB`);
  parts.push(...adc.outliers);
  if (read?.pps?.ok === true) parts.push("PPS ok");
  const epoch = read?.eq_epoch;
  if (epoch) parts.push(`EQ epoch ${epoch}`);
  return `${parts.join(", ")}.`;
}

/** The muted line for an antenna-less relay board. */
export function relayLine(board: SnapBoardInfo, read: SnapBoardReadResponse | null): string {
  const parts: string[] = [`SNAP relay ${board.ip}`];
  parts.push(read?.age_s != null ? `read ${formatAge(read.age_s)}` : "never read");
  if (read?.pps?.ok === true) parts.push("PPS ok");
  if (read?.programmed === true) parts.push("programmed");
  return `${parts.join(", ")}.`;
}

function listSubbands(indices: number[]): string {
  if (indices.length === 1) return `subband ${indices[0]} is dark.`;
  const head = indices.slice(0, -1).join(", ");
  return `subbands ${head} and ${indices[indices.length - 1]} are dark.`;
}

/** Subband indices the correlator is not delivering for this board. */
export function darkSubbands(live: SnapLiveResponse | null): number[] {
  if (!live?.subbands_ok) return [];
  return live.subbands_ok.map((ok, i) => (ok ? -1 : i)).filter((i) => i >= 0);
}

/** Everything wrong with this board, one short sentence each. */
export function boardProblems(
  board: SnapBoardInfo,
  read: SnapBoardReadResponse | null,
  live: SnapLiveResponse | null,
  correlatorStaleS: number,
): string[] {
  const out: string[] = [];
  if (!read) {
    out.push("This board has never been read.");
  } else {
    if (read.feng_id_hw !== null && read.feng_id_cfg !== null && read.feng_id_hw !== read.feng_id_cfg) {
      out.push(`feng id ${read.feng_id_hw} disagrees with config ${read.feng_id_cfg}.`);
    }
    if (read.pps?.ok === false) out.push("PPS is not locked.");
    if (read.programmed === false) out.push("The board is not programmed.");
  }
  const dark = darkSubbands(live);
  if (dark.length) out.push(listSubbands(dark));
  if (live && (live.age_s === null || live.age_s > correlatorStaleS)) {
    out.push(
      live.age_s === null
        ? "No correlator frame has ever arrived for this board."
        : `No correlator frame for ${Math.round(live.age_s / 60)} minutes.`,
    );
  }
  for (const li of live?.inputs ?? []) {
    if (li.mapping !== "mismatch") continue;
    const input = board.inputs?.find((i) => i.adc === li.adc);
    const who = input?.antenna != null ? `ant ${input.antenna}` : `adc ${li.adc}`;
    out.push(`The row mapping for ${who} disagrees with the formula.`);
  }
  return out;
}

/** The one muted sentence under a server-rendered SNAPs figure: the window,
 * when it was rendered, and how long ago the boards were last read, e.g.
 * "last 24 h to 2026-09-09 02:10 UTC, rendered 02:12 UTC, boards read 43 min
 * ago." (same phrasing convention as the Vis tab's ``figureSentence``). */
export function snapFigureSentence(manifest: SnapFigureManifest | null): string {
  if (!manifest) return "No figures rendered yet for this view.";
  const rendered = formatUtcStamp(manifest.rendered_utc).replace(/^\d{4}-\d{2}-\d{2} /, "");
  const parts: string[] = [];
  if (manifest.t1 !== null) {
    parts.push(`last 24 h to ${formatUnixUtc(manifest.t1)}`);
  }
  parts.push(`rendered ${rendered}`);
  if (manifest.board_read_ts !== null) {
    const ageS = Date.now() / 1000 - manifest.board_read_ts;
    parts.push(`boards read ${formatAge(ageS)}`);
  } else {
    parts.push("boards never read");
  }
  return `${parts.join(", ")}.`;
}
