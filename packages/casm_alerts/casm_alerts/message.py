"""Slack text (mrkdwn). Every string that came from outside goes through ``esc``."""
from __future__ import annotations

from .parse import Alert
from .rules import SEC_PER_YR, Decision
from .sky import View


def esc(s) -> str:
    """Escape Slack control characters, so outside text cannot ping or link."""
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")[:300]


def _view_line(v: View, min_alt: float) -> str | None:
    if v.alt_deg is not None:
        s = f"CASM: altitude {v.alt_deg:.0f}°, azimuth {v.az_deg:.0f}° at the event"
        if v.beam is not None and v.alt_deg >= min_alt:
            s += f"; nearest beam {v.beam} ({v.beam_sep_deg:.1f}° away)"
        return s
    if v.sky_fraction is not None:
        return (f"CASM: {100 * v.sky_fraction:.0f}% of the sky map above {min_alt:.0f}° at the event; "
                f"90% area {v.area90_deg2:,.0f} deg²")
    return None


def _facts(a: Alert, v: View, min_alt: float, delay_s: float | None) -> list[str]:
    out = []
    if a.event_utc:
        s = f"Event {a.event_utc:%Y-%m-%d %H:%M:%S} UTC"
        if delay_s is not None and delay_s >= 0:
            s += f" (alert {delay_s / 60:.0f} min later)" if delay_s >= 90 else f" (alert {delay_s:.0f} s later)"
        out.append(s)
    if a.ra_deg is not None:
        s = f"RA {a.ra_deg:.3f}, Dec {a.dec_deg:+.3f}" + (f" ± {a.err_deg:.2g}°" if a.err_deg else "")
        fov = min(max(4 * (a.err_deg or 0.1), 0.2), 20)
        out.append(f"{s}  <https://aladin.cds.unistra.fr/AladinLite/?target={a.ra_deg:.5f}%20{a.dec_deg:.5f}"
                   f"&amp;fov={fov:.2f}|sky view>")
    line = _view_line(v, min_alt)
    if line:
        out.append(line)
    if a.url:
        out.append(f"<{a.url}|GraceDB>")
    return out


def headline(a: Alert, d: Decision) -> str:
    if a.kind == "gw":
        best = sorted(((p, k) for k, p in a.p_class.items() if p >= 0.01), reverse=True)[:3]
        cls = ", ".join(f"{esc(k)} {100 * p:.0f}%" for p, k in best) or esc(a.message or "unclassified")
        far = f"1 per {1 / (a.far_hz * SEC_PER_YR):,.3g} yr" if a.far_hz else "unknown"
        return f"*Gravitational wave {esc(a.event_id)}*: {cls}; false alarm rate {far}"
    bits = []
    if a.known_source:
        bits.append(esc(a.known_source))
    if a.snr is not None:
        bits.append(f"S/N {a.snr:.1f}")
    if a.dm is not None:
        bits.append(f"DM {a.dm:.1f}" + (f" (Galactic max {a.dm_gal_max:.0f})" if a.dm_gal_max is not None else ""))
    what = "FRB" if a.kind == "frb" else "X-ray transient"
    if d.magnetar:
        what = f"MAGNETAR {d.magnetar}"
    return f"*{a.source} {what}* {esc(a.event_id)}" + (": " + ", ".join(bits) if bits else "")


def main_text(a: Alert, v: View, d: Decision, min_alt: float, delay_s: float | None) -> str:
    ping = "<!channel> " if d.magnetar else ""
    return "\n".join([ping + headline(a, d), *_facts(a, v, min_alt, delay_s)])


def reply_text(a: Alert, v: View, d: Decision, min_alt: float) -> str:
    if a.alert_type == "retraction":
        return f"*RETRACTED* by {a.source}: {esc(a.event_id)}" + (
            f"\n{esc(a.message)}" if a.message and a.kind != "gw" else "")
    lines = [f"Update from {a.source} ({esc(a.stage or a.alert_type)})", headline(a, d)]
    if a.message and a.kind != "gw":
        lines.append(esc(a.message))
    return "\n".join(lines + _facts(a, v, min_alt, None))
