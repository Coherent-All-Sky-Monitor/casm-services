# Messages during history loading

SNAP and visibility history loading panels show **Fun facts** beneath progress.
The fixed list has 36 entries. It changes every ten seconds while visible, without
fading, sliding or a sweeping animation. Each fact has a source label. The facts
are outside the progress live-region, so progress updates do not repeatedly
announce the fact. They do not delay loading or make additional network requests.
The main and enlarged playback views share this panel. SNAP saved-read selection,
power-history inspection, saved comparison evidence and selected-input history
also show facts while loading. Empty data and errors keep their normal notices.

A shuffled deck is saved in browser session storage. All entries appear before
any repeats; the last fact of one deck cannot be the first of the next. Blocked
session storage uses the same behavior in memory. The text stays still while
hidden, independently of the history buffer, which keeps downloading.

Facts currently display **text only**. Figure display is disabled through
`SHOW_FACT_FIGURES=false` in `CasmLoadingFact.tsx`; all saved assets remain available.
Fact text and source labels use `text-wrap: pretty`. Their final two words stay
in one unbroken phrase, including hyphenated words. This also works without that CSS feature.

## Saved figures (display disabled)

All text and associated figures live inside `casm_monitor`. Nothing queries the
wiki, paper, raw data or an external image host when a fact appears.
`frontend/src/assets/fun-facts/figures.json` stores image captions, associated fact
IDs, source paths and SHA-256 hashes. The same folder keeps the larger PNG copies.
It also holds the three WebP thumbnails inline as data URLs, totaling 33,784 bytes.
When figure display is enabled, these thumbnails ship in the cached application
bundle. There is no image request at display time or plotting during buffering.

When enabled, a small figure appears beside its fact, or below it on narrow screens.
Clicking **View figure** opens the larger static copy in a separate browser tab.
Only that click downloads the larger image. Its content fingerprint permits a
one-year immutable cache. A thumbnail error leaves the fact text available.

| Figure | Associated facts | Provenance |
| --- | --- | --- |
| `solar-burst-20260820.png` | solar-burst | Unchanged historical IB mean-pool plot from `<volume>/solar0819/event0112/slack_pack/2_event_fullburst.png`; 2026-08-20 01:12 UTC |
| `paper-antenna.png` | printed-dipoles, pcb-size, dual-pol | June 2026 paper, Figure 5, page 10; antenna design |
| `paper-spectrum.png` | full-band, science-band, channel-spacing, processed-band | Same paper, Figure 8, page 12; historical example spectrum |

These are existing results, not live plots. The solar figure retains its historical
axes and band-mean strip. The paper figures retain their axes but omit surrounding
prose. Captions identify the date or draft and distinguish design from live state.
The figure manifest records exact PDF crop coordinates and hashes.

`scripts/prepare_fun_fact_figures.py` refreshes the assets offline using Pillow and
`pdftoppm`. It resizes existing images and extracts paper figures without reading
or reanalyzing science data. Normal builds use the committed assets directly.
Do not run this script on a page request. Tests verify provenance hashes, valid
fact associations and a combined thumbnail budget below 64 KiB.

## Source mapping

The curated list is `frontend/src/lib/casmFacts.ts`. The paper source is the local
June 10, 2026 draft, *The 256-antenna Coherent All-Sky Monitor*:
`<source_dir>/casm_docs/paper/CASM_paper.pdf`.
These are dated instrument-design facts, not assertions that 256 antennas,
all planned outriggers or a particular number of antennas are currently online.
Do not use the draft's clock-lock claim as present instrument status.

| Fact IDs | Evidence |
| --- | --- |
| name, site | Paper title and abstract |
| design-size, field-of-view | Paper §3, Table 1; planned core and field of view |
| railroad, rows, row-spacing, compact-core, totes | Paper §3; geometry, beam-count argument and radomes |
| fence-posts, modular, ground-screen | Paper §4.1; support structure and cable routing |
| printed-dipoles, pcb-size, dual-pol | Paper §4.2; antenna design |
| coax-power | Paper §4.3; bias tee |
| vault, snap-name, sample-rate, complex-voltage, fiber | Paper §5.1; digitization and transport |
| science-band | Paper Figure 8; 3072 contiguous transmitted channels |
| gpu-design, ram-design | Paper §5.3; explicitly labelled June 2026 specifications |
| halo-science, galactic-science, long-period | Paper §2; science goals, not detections |
| outriggers | Paper §6; localization principle |
| full-band, channel-spacing, processed-band, channel-order | `<wiki_dir>/conventions-data.md`, frequency ordering and band |
| voltage-clock, beam-clock, visibility-clock | Same wiki page, frequency and timestamp/sample conventions |
| solar-burst | `<wiki_dir>/solar-burst-2026-08-20.md`, measured 17-second event |

The channel-spacing and processed-band entries explicitly use the documented
125 MHz / 4096 channels and 3072 transmitted channels. They are arithmetic
conversions, not independent measurements. Tests check deck exhaustion,
reshuffling, source labels and fallback when session storage is unavailable.
The `voltage-clock` fact names channelized antenna voltages explicitly. Its
32.768-microsecond interval describes voltage samples, not integrated spectra.
