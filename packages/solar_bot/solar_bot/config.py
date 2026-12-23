"""Detection settings. Defaults are for CASM 1 ms dumps: 3072 x 30.5 kHz, 1.048576 ms."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from casm_io.site import site_path


@dataclass
class Settings:
    # Reduction
    slow_t: int = 16              # native samples per slow row (16.8 ms)
    slow_f: int = 32              # native channels per slow sub-band (0.98 MHz)
    fast_f: int = 192             # native channels per 1 ms sub-band (5.9 MHz)
    mask_nmed: int = 101          # variability mask: running median length along frequency, channels
    mask_thresh: float = 4.0      # flag channels whose relative std exceeds this x that running median
    # Background
    block_s: float = 30.0         # block length for the running-median background, s
    blocks: int = 9               # blocks in the running median (4.5 min)
    # Slow branch (bursts, pulsations, continua)
    z_slow: float = 6.0           # per-pixel significance threshold
    min_rows: int = 3             # at least 3 x 16.8 ms
    min_subbands: int = 8         # at least 8 x 0.98 MHz
    # One connected slow event lasting this long is not a burst (known burst groups last <= ~65 s);
    # such events came from interference pulses chained across a whole part. Logged, never a candidate.
    max_event_s: float = 200.0
    # Fast branch (spikes, 1 ms)
    z_fast: float = 8.0
    min_fast_rows: int = 2        # at least 2 ms
    min_fast_subbands: int = 2    # at least 2 x 5.9 MHz
    max_fast_rows: int = 100      # at most 100 ms; longer events belong to the slow branch
    # Beam-pattern gate
    r_sun: float = 0.3            # a beam "holds the Sun" at this array-factor response
    r_far: float = 0.05           # a beam is "far from the Sun" below this response
    # Real bursts leak into far beams at about the IB level (far median ~0.2 of the Sun beam, single
    # beams up to ~0.6); interference reaching every beam alike sits near 1.
    far_frac: float = 0.5         # reject when the far beams' median score exceeds this x the top beam's
    far_hit_frac: float = 0.8     # ...or when 2 or more far beams reach this x the top beam's
    min_sun_alt: float = 5.0      # skip parts while the Sun is lower, deg
    skip_first_parts: int = 1     # an observation's first part (4.6 min) holds start-up transients
    # The radiolocation transmitter (pulses fill 421-450 MHz): frequency-hopping 1-2 ms trains every
    # ~12 s in every beam, S/N up to ~270 in a Sun beam, MHz. Every detection logs its top stream's
    # peak significance outside this band (peak_sigma_outside_radar_band).
    radar_band_mhz: tuple = (418.0, 452.0)
    # Bands left out of every decision (events, gate scores, S/N), (lo, hi) MHz; figures still show
    # them. Empty by default; start --exclude-radar-band sets it to the radar band, so radar alone
    # never makes a candidate.
    exclude_bands_mhz: tuple = ()
    # A CB block with more than this fraction of channels at a negative time mean holds CB minus IB
    # that was not restored (an unsubtracted beam has none); it is left out and logged.
    max_negative_channels: float = 0.05
    # IB-only events (no coherent beam on the Sun, e.g. after the CB windows). Off by default: only
    # bursts confirmed by the coherent-beam pattern are posted. When on, only obvious IB bursts pass.
    ib_only_posts: bool = False
    ib_min_sigma: float = 20.0    # slow-branch peak, sigma at 16.8 ms x 0.98 MHz
    ib_min_bw_mhz: float = 40.0   # spans at least this much band (480 MHz band, 420-450 MHz pulses fail)
    ib_min_dur_s: float = 0.1
    # Output
    # One resolution for every figure: 10 native samples (10.5 ms) x 30.5 kHz; finer bins look
    # grainy on weak bursts. The time range fits
    # the event: its length plus fig_pad_frac of it each side (at least fig_pad_min_s), between
    # fig_min_window_s and fig_max_window_s; longer events show the window around the peak.
    fig_pool: int = 10            # native samples per plotted time bin
    fig_pad_frac: float = 0.25
    fig_pad_min_s: float = 1.0
    fig_min_window_s: float = 4.0
    fig_max_window_s: float = 60.0
    group_gap_s: float = 10.0     # events closer than this merge into one candidate (one burst, one figure), s
    figure_spikes: bool = False   # 1 ms spike-only candidates also get a figure and a post
    max_figures_per_day: int = 100
    fig_vmin_db: float = -0.36    # one colour scale for every figure, so colours compare across posts;
    fig_vmax_db: float = 1.45     # bursts above it saturate
    max_posts_per_hour: int = 10  # extra candidates wait and post later, oldest first
    min_post_snr: float = 20.0    # peak S/N below this is logged with a figure but never posted
    post_channel: str | None = None   # Slack channel ID; None = never post
    roots: dict | None = None
    registry: Path | None = None
    out_root: Path | None = None

    def dump_roots(self) -> dict:
        if self.roots is not None:
            return self.roots
        return {"CB": site_path("beam_dir"), "IB": site_path("incoh_beam_dir")}
