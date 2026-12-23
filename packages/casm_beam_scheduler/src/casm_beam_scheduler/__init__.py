"""
casm_beam_scheduler
===================

JSON-driven tracking-beam weight scheduler for the CASM real-time beamformer.

A tracking beam is realised as a *piecewise-stationary* sequence: at each cadence
step a full 512-beam stationary int8 weight snapshot is built (tracked beams pointed
at their source's current alt/az) and re-uploaded to the live beamformer with a
rolling ``UTC_START``. All weight math, the int8 format, and the DADA upload come
from ``bf_weights_generator``; this package only orchestrates.

Public API
----------
TrackingSpec / BeamSpec / FillSpec / OutputSpec -- parsed/validated JSON spec
load_spec           -- read a JSON file into a TrackingSpec
build_pointings     -- assemble the full 512-long pointing list for a given time
build_context       -- one-time setup (layout/freq/generator/cal) reused per step
assemble_snapshot   -- full Int8StationaryWeights snapshot for a given time
SnapshotResult      -- container returned by assemble_snapshot
schedule_times      -- compute the cadence step schedule for a spec
run_schedule        -- the cadence loop (assemble -> save/upload)
resolve_source      -- name -> (ra_deg, dec_deg)
radec_to_altaz      -- (ra, dec, unix_time) -> (alt_deg, az_deg)
tracked_beams_to_filterbank -- beam dump -> SIGPROC .fil per tracked beam
"""

__version__ = "0.1.0"

from .spec import TrackingSpec, BeamSpec, FillSpec, OutputSpec, load_spec
from .sources import resolve_source, radec_to_altaz
from .fill import build_pointings
from .snapshot import assemble_snapshot, SnapshotResult, build_context
from .scheduler import run_schedule, schedule_times
from .capture import tracked_beams_to_filterbank

__all__ = [
    "__version__",
    "TrackingSpec",
    "BeamSpec",
    "FillSpec",
    "OutputSpec",
    "load_spec",
    "resolve_source",
    "radec_to_altaz",
    "build_pointings",
    "assemble_snapshot",
    "SnapshotResult",
    "build_context",
    "run_schedule",
    "schedule_times",
    "tracked_beams_to_filterbank",
]
