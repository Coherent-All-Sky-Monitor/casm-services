"""Turn one GCN notice (JSON or VOEvent XML) into an ``Alert``.

Everything here comes from outside CASM, so nothing is trusted: a field that is
missing or malformed becomes None, and a notice that cannot be read raises
``ParseError`` (the caller stores it and moves on).
"""
from __future__ import annotations

import base64
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from xml.etree import ElementTree


class ParseError(ValueError):
    pass


@dataclass
class Alert:
    topic: str
    source: str                          # "CHIME/FRB", "Einstein Probe WXT", ...
    kind: str                            # "frb" | "xray" | "gw"
    event_id: str                        # the same for every notice about one event
    alert_type: str = "initial"          # "initial" | "update" | "retraction"
    stage: str | None = None              # the observatory's own word for this notice
    test: bool = False                   # drill, mock or commissioning notice: never posted
    event_utc: datetime | None = None
    ra_deg: float | None = None
    dec_deg: float | None = None
    err_deg: float | None = None         # position error as given (confidence level differs by source)
    snr: float | None = None
    dm: float | None = None              # pc/cm^3
    dm_gal_max: float | None = None      # NE2001 maximum along the line of sight
    known_source: str | None = None      # catalogue name, when the observatory gives one
    message: str | None = None           # free text of an update or retraction
    url: str | None = None
    far_hz: float | None = None          # gravitational waves only, from here on
    significant: bool | None = None
    p_class: dict = field(default_factory=dict)
    has_ns: float | None = None
    skymap: bytes | None = field(default=None, repr=False)

    @property
    def key(self) -> str:
        """One key per astrophysical event and observatory; the Slack thread follows it.
        SVOM's instruments share a burst id, so they share a thread."""
        return f"{'SVOM' if self.source.startswith('SVOM') else self.source}:{self.event_id}"


def parse_utc(text) -> datetime | None:
    """ISO 8601 to aware UTC. Accepts a space separator and nanoseconds; a time
    without a zone is UTC, as GCN states."""
    if not isinstance(text, str):
        return None
    t = re.sub(r"(\.\d{6})\d+", r"\1", text.strip()).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        return None
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def _num(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _first(v):
    return v[0] if isinstance(v, list) and v else (None if isinstance(v, list) else v)


def _text(v) -> str | None:
    v = _first(v)
    return str(v).strip() or None if v is not None else None


def _position(ra, dec) -> tuple[float | None, float | None]:
    ra, dec = _num(ra), _num(dec)
    if ra is None or dec is None or not -90 <= dec <= 90:
        return None, None
    return ra % 360.0, dec


def _error(v) -> float | None:
    """A GCN error is a radius, or [semi-axis, semi-axis, angle]; take the larger axis."""
    if isinstance(v, list):
        ax = [x for x in map(_num, v[:2]) if x is not None]
        return max(ax) if ax else None
    return _num(v)


_JSON_SOURCES = {
    "gcn.notices.chime.frb": ("CHIME/FRB", "frb"),
    "gcn.notices.dsa110.frb": ("DSA-110", "frb"),
    "gcn.notices.einstein_probe.wxt.alert": ("Einstein Probe WXT", "xray"),
    "gcn.notices.maxi.gsc.unknown": ("MAXI GSC", "xray"),
    "gcn.notices.maxi.gsc.known": ("MAXI GSC", "xray"),
}
_SVOM = {"eclairs": "ECLAIRs", "mxt": "MXT", "grm": "GRM"}


def parse(topic: str, value: bytes) -> Alert:
    try:
        if topic == "igwn.gwalert":
            return _gw(topic, _json(value))
        if topic.startswith("gcn.notices.svom.voevent."):
            return _svom(topic, value)
        if topic in _JSON_SOURCES:
            return _gcn_json(topic, _json(value))
    except ParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - any surprise in outside data is a parse error
        raise ParseError(f"{type(exc).__name__}: {exc}") from exc
    raise ParseError(f"no parser for topic {topic}")


def _json(value: bytes) -> dict:
    d = json.loads(value)
    if not isinstance(d, dict):
        raise ParseError("notice is not a JSON object")
    return d


def _gcn_json(topic: str, d: dict) -> Alert:
    source, kind = _JSON_SOURCES[topic]
    eid = _text(d.get("id"))
    if eid is None:
        raise ParseError("notice has no id")
    stage = (_text(d.get("alert_type")) or "initial").lower()
    ra, dec = _position(d.get("ra"), d.get("dec"))
    known = _text(d.get("known_source"))
    if topic.endswith("maxi.gsc.known"):
        known = _text(d.get("event_name")) or "catalogued source"
    snr = _num(d.get("snr"))
    return Alert(
        topic=topic, source=source, kind=kind, event_id=eid, stage=stage,
        # CHIME's "subsequent" is a new burst of a known repeater with its own id.
        alert_type=stage if stage in ("update", "retraction") else "initial",
        test=(_text(d.get("alert_tense")) or "").lower() in ("test", "injection"),
        event_utc=parse_utc(d.get("trigger_time")), ra_deg=ra, dec_deg=dec,
        err_deg=_error(d.get("ra_dec_error")),
        snr=snr if snr is not None else _num(d.get("image_snr")),
        dm=_num(d.get("dm")), dm_gal_max=_num(d.get("dm_gal_ne_2001_max")),
        known_source=known, message=_text(d.get("update_message")))


def _svom(topic: str, value: bytes) -> Alert:
    if b"<!DOCTYPE" in value or b"<!ENTITY" in value:
        raise ParseError("VOEvent carries a DTD")
    root = ElementTree.fromstring(value)
    par = {p.get("name"): p.get("value") for p in root.iter("Param")}
    ivorn, role = root.get("ivorn", ""), root.get("role", "")
    eid = par.get("Burst_Id")
    if not eid:
        raise ParseError("no Burst_Id")
    m = re.search(r"#[^_]+_(.+)$", ivorn)
    stage = m.group(1) if m else None
    val = lambda tag: next((e.text for e in root.iter(tag) if e.text), None)  # noqa: E731
    ra, dec = _position(val("C1"), val("C2"))
    cat = "catalog" in (stage or "")
    return Alert(
        topic=topic, source="SVOM " + _SVOM.get(topic.rsplit(".", 1)[-1], "?"), kind="xray",
        event_id=eid, stage=stage,
        alert_type="retraction" if role == "retraction" or "retract" in (stage or "") else "initial",
        test=role not in ("observation", "prediction", "retraction"),
        event_utc=parse_utc(par.get("Alert_Seq_T0")) or parse_utc(val("ISOTime")),
        ra_deg=ra, dec_deg=dec, err_deg=_num(val("Error2Radius")), snr=_num(par.get("SNR")),
        known_source=(par.get("Source_Name") or par.get("Catalog_Name") or "catalogued source") if cat else None)


def _gw(topic: str, d: dict) -> Alert:
    sid = _text(d.get("superevent_id"))
    if sid is None:
        raise ParseError("no superevent_id")
    stage = (_text(d.get("alert_type")) or "").upper()
    ev = d.get("event") if isinstance(d.get("event"), dict) else {}
    sky = ev.get("skymap")
    return Alert(
        topic=topic, source="LIGO/Virgo/KAGRA", kind="gw", event_id=sid, stage=stage,
        alert_type={"RETRACTION": "retraction", "UPDATE": "update"}.get(stage, "initial"),
        # Real superevents are S<date>; MS is a mock and TS a test. Anything else is not real either.
        test=not re.fullmatch(r"S\d{6}[a-z]+", sid) or str(ev.get("search", "")).upper() == "MDC",
        event_utc=parse_utc(ev.get("time")), far_hz=_num(ev.get("far")),
        significant=ev.get("significant") if isinstance(ev.get("significant"), bool) else None,
        p_class={str(k): _num(v) or 0.0 for k, v in (ev.get("classification") or {}).items()},
        has_ns=_num((ev.get("properties") or {}).get("HasNS")),
        message=_text(ev.get("group")),
        url=f"https://gracedb.ligo.org/superevents/{sid}/view/" if re.fullmatch(r"\w+", sid) else None,
        skymap=base64.b64decode(sky) if isinstance(sky, str) and sky else None)


def strip_for_storage(topic: str, value: bytes) -> str:
    """The notice as text for the database, without embedded sky maps (about 1 MB each;
    LIGO sends its own and, with an external coincidence, a combined one)."""
    def strip(v):
        if isinstance(v, dict):
            return {k: strip(x) for k, x in v.items()}
        if isinstance(v, list):
            return [strip(x) for x in v]
        return f"<{len(v)} characters removed>" if isinstance(v, str) and len(v) > 20_000 else v
    if len(value) > 20_000:
        try:
            return json.dumps(strip(json.loads(value)))[:200_000]
        except ValueError:
            pass
    return value[:200_000].decode("utf-8", "replace")
