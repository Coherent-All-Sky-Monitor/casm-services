"""SNAP display epoch and the monitor origin; older SNAP data stay stored."""
import json
import math


def _epoch_file(settings):
    if settings.observation_cache_root is None:
        return None
    try:
        path = settings.observation_cache_root / 'snap_history_epoch.json'
        if path.stat().st_size > 4096:
            return None
        record = json.loads(path.read_text())
        start = record.get('start')
        if record.get('version') == 1 and isinstance(start,(float,int)) and math.isfinite(start) and start > 0:
            return float(start)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def origin(settings):
    """Start of all monitor data (unix s): the input index boundary, the later
    of ``snap.rewired`` and ``snap.reindexed``; None without either. No SNAP
    read before it is listed, browsed or compared."""
    from ..collectors.rowmap import index_ts
    return index_ts(settings)


def history_start(settings):
    """Default start of live and history views: the later of the display
    epoch file and :func:`origin`."""
    starts = [t for t in (_epoch_file(settings), origin(settings)) if t is not None]
    return max(starts) if starts else None


def rewired(settings):
    """``{ts, note}`` of the configured wiring change, or None."""
    ts = getattr(settings, 'snap_rewired_ts', None)
    if ts is None:
        return None
    return dict(ts=ts, note=settings.snap_rewired_note or 'Wiring changed. Earlier inputs are different antennas.')


def reindexed(settings):
    """``{ts, note}`` of a configured F-engine ID change, or None. Monitor
    data start there (:func:`origin`). ``note`` is None unless configured."""
    ts = getattr(settings, 'snap_reindexed_ts', None)
    if ts is None:
        return None
    return dict(ts=ts, note=getattr(settings, 'snap_reindexed_note', None))


def before_rewire(settings, ts):
    """A read before :func:`origin`: board and ADC labels only."""
    boundary = origin(settings)
    return boundary is not None and ts is not None and ts < boundary
