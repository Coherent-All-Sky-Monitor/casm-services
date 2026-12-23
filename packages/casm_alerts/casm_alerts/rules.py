"""Which alerts are worth a post. Pure functions of the alert, its view and the config."""
from __future__ import annotations

from dataclasses import dataclass

from .parse import Alert
from .sky import View, match_magnetar

SEC_PER_YR = 365.25 * 86400


@dataclass
class Decision:
    post: bool
    reason: str
    magnetar: str | None = None


def p_ns(a: Alert) -> float:
    return a.p_class.get("BNS", 0.0) + a.p_class.get("NSBH", 0.0)


def decide(a: Alert, v: View, cfg: dict) -> Decision:
    """The rules alone. Test notices get a decision too; the caller never posts them."""
    if a.alert_type == "retraction":
        return Decision(False, "retraction")
    return _gw(a, v, cfg["gw"]) if a.kind == "gw" else _positional(a, v, cfg)


def _positional(a: Alert, v: View, cfg: dict) -> Decision:
    if v.alt_deg is None:
        return Decision(False, "no position" if a.ra_deg is None else "no event time")
    if v.alt_deg < cfg["min_alt_deg"]:
        return Decision(False, f"altitude {v.alt_deg:.0f} deg")
    m = cfg["magnetar"]
    mag = match_magnetar(a.ra_deg, a.dec_deg, a.err_deg, m["max_sep_deg"], m["max_err_deg"])
    if mag and a.kind == "frb" and not (
            a.dm is not None and a.dm_gal_max is not None and a.dm <= m["frb_max_dm_ratio"] * a.dm_gal_max):
        mag = None                       # extragalactic, or no Galactic DM to judge by
    if mag:
        return Decision(True, f"known magnetar {mag}", mag)
    if a.kind == "frb":
        lim = cfg["frb"]["min_snr_repeater" if a.known_source else "min_snr"]
        if a.snr is None:
            return Decision(False, "no S/N")
        return Decision(a.snr > lim, f"S/N {a.snr:.1f} {'>' if a.snr > lim else '<='} {lim:g}")
    if a.known_source:
        return Decision(False, f"catalogued X-ray source ({a.known_source})")
    return Decision(True, f"X-ray transient at altitude {v.alt_deg:.0f} deg")


def _gw(a: Alert, v: View, cfg: dict) -> Decision:
    if a.significant is not True:
        return Decision(False, "not significant")
    if a.far_hz is None or a.far_hz * SEC_PER_YR >= cfg["max_far_per_yr"]:
        return Decision(False, "false alarm rate too high")
    if p_ns(a) >= cfg["min_p_ns"]:
        return Decision(True, f"P(neutron star) {p_ns(a):.2f}")
    if v.sky_fraction is None:
        return Decision(False, "no sky map")
    ok = v.sky_fraction > cfg["min_sky_fraction"]
    return Decision(ok, f"{100 * v.sky_fraction:.0f}% of the sky map in view")
