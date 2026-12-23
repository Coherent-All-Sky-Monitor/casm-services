"""Shared window planning and file preflight for offline diagnostic actions."""
from datetime import datetime, timedelta, timezone
import time

from ..collectors import rowmap
from .calibration_coverage import coverage, reject_unavailable, requested_night


def refuse_after_rewire(settings, windows):
    """Diagnostics read raw files by antenna number: refused after the rebuild
    until a layout exists and the readers apply the correlator input rule."""
    for name, window in windows.items():
        end = datetime.fromisoformat(str(window[-1]).replace('Z', '+00:00'))
        end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        if rowmap.after_rewire(settings, end.timestamp()):
            raise ValueError(f'{rowmap.rewire_refusal(settings)} {name} is after the rebuild.')


def diagnostic_windows(selection, record):
    action = selection['action']
    values = record['params']
    if action in ('inspect', 'phase'):
        windows = {'Inspection' if action == 'inspect' else 'Phase': selection['window']}
        night = requested_night(record) if action == 'inspect' else values.get('static_window') if selection['static'] else None
        if night:
            windows['Night'] = night
        return windows
    if action == 'transit':
        from casm_vis_analysis.calibration_checks import transit_center
        center = transit_center(selection['source'], selection['date'])
        if center + 9000 > time.time():
            raise ValueError('The full five-hour transit must be in the past')
        return {f"{selection['source']} transit": [datetime.fromtimestamp(center + offset, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
                for offset in (-9000, 9000)]}
    if action == 'history':
        from bf_weights_generator.sawtooth_compare import sun_peak_window
        windows = {}
        for offset in range(selection['days']):
            day = (datetime.fromisoformat(selection['date']) - timedelta(days=offset)).strftime('%Y-%m-%d')
            # Read a bounded neighbourhood, then select one real integration.
            minutes = 10 if selection.get('sampling', 'single') == 'single' else selection['minutes']
            start, end, _ = sun_peak_window(day, minutes)
            if end.timestamp() > time.time():
                raise ValueError('Solar comparison windows must be in the past')
            windows[day] = [value.strftime('%Y-%m-%d %H:%M:%S') for value in (start, end)]
        return windows
    return {}


def diagnostic_coverage(data_dir, selection, record, *, require=False, settings=None):
    windows = diagnostic_windows(selection, record)
    if settings is not None:
        refuse_after_rewire(settings, windows)
    result = coverage(data_dir, windows)
    # A missing day is explicitly skipped, never replaced or treated as a pass.
    partial = selection['action'] == 'history'
    result['can_run'] = any(row['available'] for row in result['windows']) if partial else result['available']
    result['partial_allowed'] = partial
    if require and not result['can_run']:
        reject_unavailable(result)
    return result
