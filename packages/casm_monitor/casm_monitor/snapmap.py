"""SNAP board inventory read from map CSVs, never duplicated in config.

Two CSVs, only ever read:

* the board map (``settings.snap_boards_csv``): ``chassis,slot,feng_id,snap_ip``
  plus optional ``plank,serial,state,note``. ``up`` (the default when
  ``state`` is absent), ``tx_off`` and ``spectra_only`` boards are read, the
  same way. An ``up`` board is graded on PPS timing and streaming and its
  inputs are correlated. A ``tx_off`` board (TX off, in the common
  telescope-time frame) is graded on PPS timing only. A ``spectra_only``
  board (read outside that frame) is graded on neither. ``standby`` boards
  are listed with their inputs and saved history but never contacted; any
  other state (``not_up``) lists the board as not up. Without
  ``snap.provisional_map`` this is ``antenna_layouts/casm_snap_map.csv``.
* the per-input map (``settings.snap_inputs_csv``):
  ``snap,adc,packet_idx,antenna,functional,...``, which gives every board
  input its correlator input index. Without ``snap.provisional_map`` this is
  the ``current`` layout symlink, the same file every other consumer reads
  (``settings.layout_csv``). :func:`read_layout_inputs` is built on
  :func:`casm_monitor.collectors.rowmap.read_layout`, the one CSV-parsing
  routine shared with :func:`casm_monitor.web.snaps.board_table`. When the
  file cannot be read we fall back to ``packet_idx = feng_id * 12 + adc``
  (the correlator's own indexing) and say so through ``mapping``.

Relay boards come from the config; an IP the board map lists is never a
relay. The outrigger is read only when ``snap.outrigger.poll`` is true.

A configured provisional board map fails closed. It must have the exact
header columns ``slot,feng_id,snap_ip,state``; every row's ``state`` is
exactly ``up``, ``tx_off``, ``spectra_only``, ``standby`` or ``not_up``; ``snap_ip`` is a plain IPv4
address; IPs and feng_ids are unique; the outrigger is not in it; at least
one board is up. Any violation makes every board list raise
:class:`BoardMapError`, so a read contacts nothing. Independently, every IP is
checked again right before it goes on an ssh command line
(:func:`ssh_ips`).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any

from .config import Settings

N_INPUTS = 12


UP = "up"
TX_OFF = "tx_off"  # read; common telescope-time frame: PPS timed; TX off: not streaming or correlated
SPECTRA_ONLY = "spectra_only"  # read; outside the common telescope-time frame: not timed, streaming or correlated
STANDBY = "standby"  # listed with its inputs, never read
NOT_UP = "not_up"
# States a read contacts.
READ_STATES = (UP, TX_OFF, SPECTRA_ONLY)
# States in the PPS timing comparison and its baseline.
TIMED_STATES = (UP, TX_OFF)
# The one state graded on streaming and correlated.
STREAMING_STATES = (UP,)


def timed(state: str | None) -> bool:
    """True for a board state compared for PPS timing; unknown states are not."""
    return state in TIMED_STATES


def streaming(state: str | None) -> bool:
    """True for a board state graded on streaming (its TX is on); unknown states are not."""
    return state in STREAMING_STATES


@dataclass(frozen=True)
class Board:
    """Core/standalone receiver with a feng_id, or a PPS-only relay."""

    ip: str
    role: str  # "antenna" | "relay" | "outrigger" | "not_up"
    feng_id: int | None = None
    slot: str | None = None
    chassis: str | None = None
    plank: str | None = None
    serial: str | None = None
    note: str | None = None
    polled: bool = True  # False: listed for its saved data, never contacted
    state: str = UP


class BoardMapError(RuntimeError):
    """The configured board list cannot be used: nothing is read."""


STATES = (UP, TX_OFF, SPECTRA_ONLY, STANDBY, NOT_UP)
MAP_COLUMNS = ("slot", "feng_id", "snap_ip", "state")
MAX_FENG_ID = 10


def plain_ipv4(text: Any) -> bool:
    """True for a dotted IPv4 address written exactly as Python writes it
    (no spaces, leading zeros or anything after it)."""
    if not isinstance(text, str):
        return False
    try:
        return str(IPv4Address(text)) == text
    except ValueError:
        return False


def ssh_ips(ips: Any) -> list[str]:
    """Board IPs checked right before they become ssh arguments: ssh joins
    its argv into one remote shell line, so only plain IPv4 text may pass."""
    out = list(ips)
    bad = [ip for ip in out if not plain_ipv4(ip)]
    if bad:
        raise BoardMapError(f"Board address(es) {bad!r} are not plain IPv4 addresses: no board is read.")
    return out


def _text(row: dict[str, str], key: str) -> str | None:
    return (row.get(key) or "").strip() or None


def board_state(row: dict[str, str]) -> str:
    """``up`` unless the map's optional ``state`` column says otherwise."""
    return (_text(row, "state") or UP).lower()


def read_snap_map(csv_path: str | Path, *, include_unread: bool = False) -> list[Board]:
    """Boards from a board map CSV (empty list if the file is absent).

    Only ``up``, ``tx_off`` and ``spectra_only`` boards by default: those are
    the ones a read may contact. ``include_unread`` adds standby boards (role
    ``antenna``, not polled) and not-up boards (role ``not_up``).
    """
    path = Path(csv_path)
    if not path.is_file():
        return []
    boards: list[Board] = []
    with path.open(newline="") as fh:
        for row in csv.DictReader(fh):
            ip = (row.get("snap_ip") or "").strip()
            if not ip:
                continue
            state = board_state(row)
            if state not in READ_STATES and not include_unread:
                continue
            if state not in (*READ_STATES, STANDBY):
                state = NOT_UP
            try:
                feng_id: int | None = int(row["feng_id"])
            except (KeyError, TypeError, ValueError):
                feng_id = None
            boards.append(
                Board(
                    ip=ip,
                    role="not_up" if state == NOT_UP else "antenna",
                    feng_id=feng_id,
                    slot=_text(row, "slot"),
                    chassis=_text(row, "chassis"),
                    plank=_text(row, "plank"),
                    serial=_text(row, "serial"),
                    note=_text(row, "note"),
                    polled=state in READ_STATES,
                    state=state,
                )
            )
    boards.sort(key=lambda b: (b.feng_id is None, b.feng_id if b.feng_id is not None else 0))
    return boards


def read_provisional_map(path: Path, *, outrigger_ip: str | None = None) -> list[Board]:
    """Every board of a provisional map, strictly checked (see the module
    docstring); any problem raises :class:`BoardMapError`."""
    def fail(why: str) -> BoardMapError:
        return BoardMapError(f"Provisional board map {path} {why}: no board is read.")

    if not path.is_file():
        raise fail("is missing")
    try:
        with path.open(newline="") as fh:
            reader = csv.DictReader(fh)
            header = reader.fieldnames or []
            rows = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise fail(f"is unreadable ({exc})") from exc
    missing = [c for c in MAP_COLUMNS if c not in header]
    if missing:
        raise fail(f"has no column {', '.join(missing)} (header {header})")
    boards: list[Board] = []
    ips: set[str] = set()
    fengs: set[int] = set()
    for line, row in enumerate(rows, start=2):
        if None in row or any(row[c] is None for c in MAP_COLUMNS):
            raise fail(f"line {line} does not have one cell per column")
        state, ip, feng = row["state"], row["snap_ip"], row["feng_id"]
        if state not in STATES:
            raise fail(f"line {line} has state {state!r}; allowed: {', '.join(STATES)}")
        if not plain_ipv4(ip):
            raise fail(f"line {line} has snap_ip {ip!r}, not a plain IPv4 address")
        if ip in ips:
            raise fail(f"lists {ip} twice")
        if outrigger_ip is not None and ip == outrigger_ip:
            raise fail(f"lists the outrigger {ip}")
        if feng == "" and state == NOT_UP:
            feng_id = None
        elif feng.isdigit() and feng.isascii() and int(feng) <= MAX_FENG_ID and str(int(feng)) == feng:
            feng_id = int(feng)
        else:
            raise fail(f"line {line} has feng_id {feng!r}; need 0 to {MAX_FENG_ID} (blank only when not_up)")
        if feng_id is not None and feng_id in fengs:
            raise fail(f"lists feng_id {feng_id} twice")
        ips.add(ip)
        if feng_id is not None:
            fengs.add(feng_id)
        boards.append(Board(
            ip=ip, role="not_up" if state == NOT_UP else "antenna", feng_id=feng_id,
            slot=_text(row, "slot"), chassis=_text(row, "chassis"), plank=_text(row, "plank"),
            serial=_text(row, "serial"), note=_text(row, "note"), polled=state in READ_STATES, state=state))
    if not any(b.state == UP for b in boards):
        raise fail("lists no board in state up")
    boards.sort(key=lambda b: (b.feng_id is None, b.feng_id if b.feng_id is not None else 0))
    return boards


def provisional_boards(settings: Settings) -> list[Board]:
    """Every board of the configured provisional map, in any state.

    Raises :class:`BoardMapError` when the file is missing, unreadable or
    breaks any rule of :func:`read_provisional_map`.
    """
    return read_provisional_map(Path(settings.snap_boards_csv),
                                outrigger_ip=settings.snap_outrigger_ip)


def antenna_boards(settings: Settings) -> list[Board]:
    """Antenna boards that are read (``up``, ``tx_off`` and ``spectra_only``):
    the provisional map if configured, else the config override if given,
    else the map."""
    if settings.snap_map_provisional:
        return [b for b in provisional_boards(settings) if b.polled]
    if settings.snap_antenna_boards:
        return [Board(ip=str(ip), role="antenna") for ip in settings.snap_antenna_boards]
    return read_snap_map(settings.snap_boards_csv)


def unread_map_boards(settings: Settings) -> list[Board]:
    """Boards the map lists as standby or not up: shown, never read."""
    if settings.snap_map_provisional:
        return [b for b in provisional_boards(settings) if not b.polled]
    if settings.snap_antenna_boards:
        return []
    return [b for b in read_snap_map(settings.snap_boards_csv, include_unread=True)
            if not b.polled]


def relay_boards(settings: Settings) -> list[Board]:
    """Configured relays, minus any IP the board map lists in any state."""
    mapped = {b.ip for b in antenna_boards(settings) + unread_map_boards(settings)}
    return [Board(ip=str(ip), role="relay") for ip in settings.snap_relay_boards
            if str(ip) not in mapped]


def all_boards(settings: Settings) -> list[Board]:
    """Every board a read contacts: core antennas (``up``, ``tx_off`` and
    ``spectra_only``), a polled outrigger, then relays; one contact per IP.
    Standby and not-up boards and an unpolled outrigger are never in this
    list."""
    antennas = antenna_boards(settings)
    boards = antennas + relay_boards(settings)
    extra = outrigger_board(settings)
    if extra and extra.polled:
        boards.insert(len(antennas), extra)
    return boards


def outrigger_board(settings: Settings) -> Board | None:
    """The outrigger card. Its IP must differ from every mapped board. A polled
    outrigger's feng_id must too (:class:`BoardMapError` otherwise); an
    unpolled one whose feng_id a mapped board uses keeps its card and saved
    reads with no feng_id, so its inputs take no other board's packet index."""
    if not settings.snap_outrigger_ip:
        return None
    core = antenna_boards(settings) + relay_boards(settings) + unread_map_boards(settings)
    polled = bool(settings.snap_outrigger_poll)
    feng_id: int | None = settings.snap_outrigger_feng_id
    if settings.snap_outrigger_ip in {b.ip for b in core}:
        raise BoardMapError(f"Outrigger {settings.snap_outrigger_ip} is also a core board: no board is read.")
    if feng_id in {b.feng_id for b in core}:
        if polled:
            raise BoardMapError(f"Outrigger {settings.snap_outrigger_ip} feng_id {feng_id} is also a core "
                                "board's: no board is read. Set snap.outrigger.feng_id to a free id.")
        feng_id = None
    return Board(settings.snap_outrigger_ip, 'outrigger', feng_id,
                 note=settings.snap_outrigger_note, polled=polled,
                 state=UP if polled else "not_polled")


def unread_boards(settings: Settings) -> list[Board]:
    """Listed on the SNAPs page but never contacted: standby and not-up
    boards and an unpolled outrigger."""
    extra = outrigger_board(settings)
    return unread_map_boards(settings) + ([extra] if extra and not extra.polled else [])


def board_ips(settings: Settings) -> list[str]:
    return [b.ip for b in all_boards(settings)]


def board_for_ip(settings: Settings, ip: str) -> Board | None:
    for board in all_boards(settings):
        if board.ip == ip:
            return board
    return None


def _read_layout_rows(csv_path: str | Path) -> list[dict[str, str]]:
    """The layout CSV as plain dicts, via the one CSV-parsing routine shared
    with :func:`casm_monitor.web.snaps.board_table`
    (:func:`casm_monitor.collectors.rowmap.read_layout`). Imported lazily to
    avoid a module-import cycle (``collectors`` imports ``collectors.snapread``
    imports this module at package-init time)."""
    from .collectors import rowmap

    path = Path(csv_path)
    if not path.is_file():
        return []
    return rowmap.read_layout(path)


def read_layout_inputs(csv_path: str | Path) -> dict[tuple[int, int], dict[str, Any]]:
    """``(feng_id, adc) -> {packet_idx, antenna, functional}`` from the layout.

    Reads the same file (and the same raw rows) as ``board_table()``'s layout
    grouping; only the indexing (by ``(snap, adc)`` rather than by board ip)
    differs, because the snap_read job addresses inputs by feng_id/adc.
    """
    out: dict[tuple[int, int], dict[str, Any]] = {}
    for row in _read_layout_rows(csv_path):
        try:
            snap_id = int(row.get("snap", row.get("snap_id", "")))
            adc = int(row["adc"])
        except (KeyError, TypeError, ValueError):
            continue
        try:
            packet_idx = int(row.get("packet_idx", row.get("packet_index", "")))
        except (TypeError, ValueError):
            packet_idx = snap_id * N_INPUTS + adc
        try:
            antenna: int | None = int(row.get("antenna", row.get("antenna_id", "")))
        except (TypeError, ValueError):
            antenna = None
        functional = str(row.get("functional", "")).strip() in ("1", "true", "True")
        out[(snap_id, adc)] = {
            "packet_idx": packet_idx,
            "antenna": antenna,
            "functional": functional,
        }
    return out


def input_tags(
    layout: dict[tuple[int, int], dict[str, Any]], feng_id: int | None, adc: int
) -> dict[str, Any]:
    """Tags for one board input: packet_idx (mapped or derived) and antenna."""
    if feng_id is None:
        return {"adc": adc, "packet_idx": None, "antenna": None, "mapping": "unmapped"}
    entry = layout.get((feng_id, adc))
    if entry is None:
        # Not in the layout (unwired channel): the correlator input index is
        # still defined by the board and the ADC, so report it as derived.
        return {
            "adc": adc,
            "packet_idx": feng_id * N_INPUTS + adc,
            "antenna": None,
            "mapping": "derived",
        }
    return {
        "adc": adc,
        "packet_idx": entry["packet_idx"],
        "antenna": entry["antenna"],
        "mapping": "layout",
    }
