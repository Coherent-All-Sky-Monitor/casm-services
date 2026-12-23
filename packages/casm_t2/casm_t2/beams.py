"""Mapping from global beam number to the machine and stream that own it.

The 512 search beams split into 8 streams of 64. Streams are numbered globally:
0-3 on the primary correlator, 4-7 on the secondary. Each has a casm_cand_dump
daemon whose control port is the site value ``intensity_control_base_port``
plus the stream number, writing to cand_beam_dumps/stream_<stream>/ on the
owning node.
"""

from __future__ import annotations

from dataclasses import dataclass

from casm_io.site import site_path, site_value

NBEAM_PER_STREAM = 64
NSTREAM = 8


def correlators() -> tuple[str, str]:
    return site_value("primary_host"), site_value("secondary_host")


def dump_control_port(base_key: str, stream: int) -> int:
    """A dump daemon's control port: the site base port plus the stream."""
    return int(site_value(base_key)) + stream


# Voltage dumps run on the antenna-side chain (medusa_antenna.cfg): separate
# casm_cand_dump daemons on the raw voltage ring, 3 streams per node, control
# port ``voltage_control_base_port`` + stream. Every antenna sees every source,
# so a voltage trigger fans out to all endpoints.
NVOLTAGE_STREAM = 6


def voltage_host(stream: int) -> str:
    """Correlator that runs an antenna-stream voltage dump daemon."""
    if not 0 <= stream < NVOLTAGE_STREAM:
        raise ValueError(f"voltage stream {stream} out of range 0-{NVOLTAGE_STREAM - 1}")
    return correlators()[stream // 3]


def voltage_endpoints() -> list[tuple[str, int]]:
    return [(voltage_host(i), dump_control_port("voltage_control_base_port", i))
            for i in range(NVOLTAGE_STREAM)]


def voltage_endpoint(stream: int) -> tuple[str, int]:
    """(host, control port) of an antenna-stream voltage dump daemon."""
    if not 0 <= stream < NVOLTAGE_STREAM:
        raise ValueError(f"voltage stream {stream} out of range 0-{NVOLTAGE_STREAM - 1}")
    return voltage_endpoints()[stream]


@dataclass(frozen=True, slots=True)
class StreamLocation:
    """Where a stream's dump daemon and output directory live."""

    stream: int
    host: str
    control_port: int
    dump_dir: str
    spool_dir: str


def stream_for_beam(beam: int) -> int:
    """Global stream index owning a global beam number."""
    if not 0 <= beam < NBEAM_PER_STREAM * NSTREAM:
        raise ValueError(f"beam {beam} out of range")
    return beam // NBEAM_PER_STREAM


def local_beam(beam: int) -> int:
    """Beam index within its stream's 64-beam dump (0-63)."""
    return beam % NBEAM_PER_STREAM


def stream_location(stream: int) -> StreamLocation:
    """Dump-control endpoint and directories for a global stream index."""
    if not 0 <= stream < NSTREAM:
        raise ValueError(f"stream {stream} out of range")
    return StreamLocation(
        stream=stream,
        host=correlators()[stream // 4],
        control_port=dump_control_port("intensity_control_base_port", stream),
        dump_dir=str(site_path("cand_beam_dump_dir") / f"stream_{stream}"),
        spool_dir=str(site_path("t2_spool")),
    )
