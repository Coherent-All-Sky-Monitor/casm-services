/** Visibilities page waterfalls. 'strips': the browser colours them from
 * /api/science/array/strip. 'tiles': the server draws one image per panel
 * (previous path; set this to revert). */
export const PAGE_WATERFALLS:'strips'|'tiles'='strips';
/** Views drawn from strips (dynamic spectrum, All pairs) read the array snapshot
 * without spectra (spectra=none: about 20 kB on the wire instead of 0.1-0.3 MB);
 * false reads the full snapshot in every view. */
export const LIGHT_SNAPSHOT=true;
/** In a strip view (light snapshot), read the Spectrum view's snapshot
 * (statistic latest only) as prefetch work, at most once per
 * SPECTRUM_PREFETCH_MS, so a switch to Spectrum draws at once and then
 * refreshes; false disables it. 0.3 MB per read for 84 cross inputs. */
export const SPECTRUM_PREFETCH=true;
/** When it starts in Dynamic spectrum. 'frame': once the view's frame is drawn
 * (its strip table read), while no snapshot read and no strip download runs.
 * At 1.4 MB/s Spectrum 3 s after Cross then draws in 0.3-0.4 s instead of
 * 1.5-1.7 s, first colours are unchanged and the cross view completes 0.4-0.9 s
 * later. 'idle': under the strip prefetch rules (STRIP_PREFETCH_IDLE_MS without
 * foreground work, the byte cap). All pairs and the all-boards page (more than
 * PAGE_LIMIT inputs) always use the strip prefetch rules. */
export const SPECTRUM_PREFETCH_START:'idle'|'frame'='frame';
/** After a switch away from Dynamic spectrum, the waterfalls stay drawn while
 * the new view's snapshot loads, but their strip downloads stop (running ones
 * are cancelled) so the snapshot has the link; false lets them continue. */
export const PAUSE_HIDDEN_STRIPS=true;
export const SPECTRUM_PREFETCH_MS=15*60_000;
/** Idle download of the other correlation mode's strips; false disables it. */
export const STRIP_PREFETCH=true;
/** While no Visibilities page is shown, idle download of the strip views this
 * browser opened on that page lately (their snapshot, tables and strips), paced
 * as STRIP_PREFETCH; false disables it. */
export const STRIP_EARLY_PREFETCH=true;
/** The early download takes at most this many recorded views, most recent first. */
export const STRIP_EARLY_VIEWS=2;
/** It reads a snapshot again, and new strips, this long after the last read,
 * only if the tab had pointer or key input within STRIP_EARLY_INPUT_MS. */
export const STRIP_EARLY_REFRESH_MS=15*60_000;
export const STRIP_EARLY_INPUT_MS=30*60_000;
/** Recorded strip families (stripFamilies.ts): localStorage key, at most this
 * many views (about 0.5 kB each), followed while younger than the strips'
 * HTTP max-age. */
export const STRIP_FAMILY_KEY='casm-monitor.strip-families';
export const STRIP_FAMILY_LIMIT=16;
export const STRIP_FAMILY_MAX_AGE_MS=7*24*3600_000;
/** A view's first load fetches the panels on screen first (two antenna groups per part); false loads all antennas together. */
export const STRIP_SCREEN_FIRST=true;
/** A panel counts as on screen within this fraction of the viewport height above or below it. */
export const STRIP_FIRST_MARGIN=0.1;
/** Without a recorded family, a view's first load splits into groups only when
 * at least this many parts miss every antenna (a refresh misses one). */
export const STRIP_SPLIT_MIN_PARTS=4;
/** It also splits only on a slow link: the page link's rate (linkRate.ts,
 * bytes/s, one connection) under this. An unmeasured link counts as slow. The
 * estimate reads low on fast links (3.2 MB/s on a 4 MB/s link, 5.4-5.8 on 8),
 * so this keeps the split at 4 MB/s and drops it from 8 MB/s up, where it made
 * the whole view 20-120% later. */
export const STRIP_SPLIT_MAX_RATE=4e6;
/** A view first loads its sketch (every channel of every fourth integration, a
 * sixth of the bytes) when at least this many full strips are missing: a
 * refresh misses one or two. */
export const SKETCH_MIN_PARTS=8;
/** Downloads at once for views that are not open yet (sketches of the next
 * clicks, boards further down): few, because their bytes wait in the SSH tunnel
 * ahead of the reply to a click. */
export const STRIP_QUIET_CONCURRENCY=3;
/** Prefetch starts only after this long without foreground downloads or reads. */
export const STRIP_PREFETCH_IDLE_MS=10_000;
/** Prefetch wire bytes per rolling minute; one strip in flight can exceed it once. */
export const STRIP_PREFETCH_BYTES_PER_MINUTE=6*1024**2;
/** Decoded strips kept in this tab: 2 B per cell for codes (1 B phase), 4 B for float32 strips. */
export const STRIP_CACHE_BYTES=384*1024**2;
/** Strip cache limit while the all-boards page is shown (more than PAGE_LIMIT
 * inputs in Dynamic spectrum): every loaded board stays drawn and cached. */
export const BOARD_CACHE_BYTES=640*1024**2;
/** A board block loads once it is within this many viewport heights of the screen. */
export const BOARD_NEAR_SCREENS=1;
/** While the Visibilities page shows spectra, download the strips of its first
 * board (or of the whole selection, if it fits one page), and in Dynamic spectrum
 * the boards further down once those in range are drawn. false: only what is in range. */
export const STRIP_AHEAD=true;
/** Foreground strip downloads from the page's own origin; the browser allows
 * six connections per host name, so the sixth stays free for other reads. */
export const STRIP_CONCURRENCY=5;
/** Loopback names of the page's own port. The one the page was not opened at
 * takes STRIP_NAME_CONCURRENCY more downloads over the same SSH tunnel once it
 * answers as the same server; an empty list keeps every request on the page's
 * origin. */
export const STRIP_LOOPBACK_NAMES=['localhost','127.0.0.1'];
export const STRIP_NAME_CONCURRENCY=5;
/** Joined strip downloads (stripGroups.ts): one request holds strips of about
 * this many cells (0.4 MB of amplitude), at most STRIP_GROUP_MAX, so a slow
 * link waits fewer round trips; 0 asks for every strip by itself. The newest
 * PROVISIONAL_S, which set the first colours, always come one by one. */
export const STRIP_GROUP_CELLS=1_000_000;
export const STRIP_GROUP_MAX=16;
/** Strips the browser keeps across reloads (stripStore.ts): the Cache API name
 * and at most this many antenna strips (5-20 kB each; 84 antennas at 24 h are
 * 6,700). Joined downloads need this store. */
export const STRIP_STORE='casm-monitor.strips';
export const STRIP_STORE_ANTENNAS=24_000;
/** Extra local ports a page at 127.0.0.1 or localhost tries for strip downloads
 * (scripts/casm-monitor-tunnels forwards them to the server over separate SSH
 * connections). A port is used only when it reaches the page's own server. */
export const STRIP_EXTRA_PORTS=[18062,18063,18064,18065];
/** Off switch for the extra ports: false sends every request to the page's origin. */
export const STRIP_EXTRA_TUNNELS=true;
/** Foreground strip downloads per live extra port, and over all origins. */
export const STRIP_EXTRA_CONCURRENCY=3;
export const STRIP_TOTAL_CONCURRENCY=10;
/** Strip downloads at once by what the link carries (LinkFlow): at least 3, 4 until
 * it is measured, up to STRIP_TOTAL_CONCURRENCY. */
export const STRIP_FLOW={least:3,most:STRIP_TOTAL_CONCURRENCY,first:4,gain:2,windowMs:3000,keep:12};
/** How long the wants of a view that closed still count (ms): the view a click
 * opens often wants the same strips, a few renders later. */
export const STRIP_LINGER_MS=1000;
/** How long strip downloads go on once nobody looks: in a hidden tab, and for a
 * History window that was closed or left for another page. They end earlier when
 * all that was asked for is here. */
export const STRIP_AWAY_MS=10*60_000;
/** Extra-port probes: reply deadline (a busy tunnel holds a reply for seconds) and
 * first retry after none came, re-probe of a live port and first retry of
 * a closed one, longest retry wait (a probe of a closed port is one browser
 * console error), and the shortest gap between probes from online, shown-tab or
 * window-focus events, which probe only once some port has been live (ms). */
export const STRIP_PROBE_TIMEOUT_MS=15_000;
export const STRIP_PROBE_SILENT_MS=5_000;
export const STRIP_PROBE_INTERVAL_MS=60_000;
export const STRIP_PROBE_MAX_INTERVAL_MS=15*60_000;
export const STRIP_PROBE_EVENT_MS=30_000;
/** All pairs: 'strips' draws the upper triangle from cross strips, one strip
 * table per column (reference); 'tiles' fetches server tiles from
 * /api/science/array/pairs (previous path; set this to revert). */
export const MATRIX_WATERFALLS:'strips'|'tiles'='strips';
/** All pairs holds every strip of its window: at most this many decoded bytes
 * (2 B per cell, phase 1 B). 24 h of native channels (637 rows): 15 antennas
 * (120 pairs) need 470 MB, 17 antennas 599 MB, 24 antennas 1,174 MB. A larger
 * selection is drawn from server tiles with a line naming what would fit. */
export const MATRIX_STRIP_BYTES=576*1024**2;
/** All pairs strip downloads at once over all origins, on a link measured at
 * MATRIX_CAP_RATE or faster. There a cold matrix is bound by the server's 4
 * strip threads: during one load another browser's cross view took 12.7 s
 * with 4 downloads and 9.0 s with 2, against 6.0-6.8 s alone. */
export const MATRIX_CONCURRENCY=2;
/** Link rate (bytes/s, one connection, linkRate.ts) from which the cap above
 * applies. On a slower link the matrix keeps STRIP_CONCURRENCY: its server work
 * is small there (1.4 MB/s carries about 8 strips/s, 25 ms each), and 2
 * downloads leave the link idle between replies (156 s to 203 s at 1.4 MB/s). */
export const MATRIX_CAP_RATE=4e6;
/** All pairs download order after the newest PROVISIONAL_S of every cell:
 * 'columns' completes one column at a time (visible first), so cells get exact
 * limits and open on click column by column; 'newest' goes newest first over
 * every column, so every cell completes at the end. */
export const MATRIX_FILL:'columns'|'newest'='columns';
/** Strip cache limit while All pairs is shown (its strips plus room for the
 * page's other views); STRIP_CACHE_BYTES again once it closes. */
export const MATRIX_CACHE_BYTES=MATRIX_STRIP_BYTES+64*1024**2;
/** Newest span that sets provisional colour limits while older strips load. */
export const PROVISIONAL_S=2*3600;
/** Hover values kept (one pair per strip, 4 B per cell). */
export const HOVER_CACHE_BYTES=32*1024**2;
/** "Subtract night template (crosstalk)" on the Processing line: cross waterfalls
 * (Dynamic spectrum, All pairs) minus a per-channel template of a quiet night
 * window (server night_mean). false hides the controls; no request then asks the
 * server for a subtracted variant. */
export const NIGHT_TEMPLATE=true;
