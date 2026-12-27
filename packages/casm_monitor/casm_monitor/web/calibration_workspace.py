"""Isolated calibration workspace; durable jobs, immutable recipes, no live defaults."""
from __future__ import annotations

import csv
import dataclasses
import hashlib
import io
import json
import math
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

from ..cal_defaults import cal_defaults, deployed_product, layout_info, sha256_file
from ..jobs.cal_build import build_dir, validate, _window
from ..jobs.deploy import DeployError
from ..observation import read_json
from .calibration_coverage import coverage, require_coverage, requested_night

KIND = 'calibration_workspace'
SOURCES = ('sun', 'cyg-a', 'cas-a')
MAX_ANALYSIS_WINDOW_S = 4 * 3600


def analysis_window(value, field):
    window, start, end = _window(value, field)
    if end - start > MAX_ANALYSIS_WINDOW_S:
        raise ValueError(f'{field} is limited to four hours')
    return window, start, end


def selected_windows(body):
    source, start, end = analysis_window(body.get('source_window'), 'Solve window')
    static = body.get('static_window')
    enabled = body.get('use_night_window', bool(static))
    if type(enabled) is not bool:
        raise ValueError('use_night_window must be true or false')
    if static and not enabled:
        raise ValueError('Static subtraction requires a night window')
    windows = {'Solve': source}
    if enabled:
        night, a, b = analysis_window(static or body.get('night_window'), 'Night window')
        if a < end and b > start:
            raise ValueError('Night and source windows overlap')
        windows['Night'] = night
    return windows


def workspace_defaults(settings, date: str = '') -> dict:
    """Initial form uses the ledger's uploaded calibration, never latest builds.

    An explicit different date gets computed defaults. An unavailable or unbound
    report gets a labelled fallback, not dates guessed from a product filename.
    Antennas still come from populated deployed slots, not the historical layout.
    """
    from .calibration_reference import LOCAL, recipe_for, utc

    recorded = None
    reason = None
    try:
        product = deployed_product(settings)
        if not product.get('cal_file') or not product.get('weights_file'):
            raise ValueError(product.get('reference_error') or
                             'No calibration file is linked to the current weights. Check the upload records.')
        calibration = Path(product['cal_file'])
        if not calibration.is_file():
            raise ValueError('The uploaded calibration file is unavailable')
        recipe, report = recipe_for(calibration, max_duration_s=MAX_ANALYSIS_WINDOW_S)
        params = recipe['params']
        if 'static_window' not in params:
            raise ValueError('The uploaded recipe does not record a static window or explicit no-static choice')
        static = params['static_window']
        if static is None and params.get('static_path'):
            raise ValueError('The uploaded recipe uses a static file without recording its time window')
        if static is not None:
            analysis_window(static, 'Recorded static window')
        recorded = dict(date=(recipe['t0'] + (recipe['t1'] - recipe['t0']) / 2).astimezone(LOCAL).date().isoformat(),
                        source_window=[recipe['t0'].isoformat(), recipe['t1'].isoformat()],
                        static_window=None if static is None else [utc(t).isoformat() for t in static],
                        report=str(report), report_sha256=sha256_file(report),
                        date_uploaded=product.get('date_deployed'), source=params.get('cal_source'),
                        product_id=product.get('product_id'), calibration_path=str(calibration),
                        antennas=recipe['antennas'])
    except (ValueError, OSError, TypeError) as exc:
        reason = str(exc)
    if not date:
        if recorded:
            date = recorded['date']
        else:
            days = sorted({path.name[:10] for path in Path(settings.vis_dir).glob('*.dat*') if re.match(r'\d{4}-\d{2}-\d{2}', path.name)})
            latest = datetime.strptime(days[-1], '%Y-%m-%d') if days else datetime.now(timezone.utc)
            date = (latest - timedelta(days=1)).strftime('%Y-%m-%d')
    defaults = cal_defaults(date, settings)
    if recorded and date == recorded['date']:
        defaults.update(source_window=recorded['source_window'], static_window=recorded['static_window'])
        t0, t1 = map(utc, recorded['source_window'])
        defaults.update(window_half_min=(t1 - t0).total_seconds() / 120,
                        window_offset_min=(t1 - t0).total_seconds() / 120,
                        window_center_offset_min=((t0 + (t1 - t0) / 2) - utc(defaults['alt_max_utc'])).total_seconds() / 60,
                        static_note='Recorded uploaded recipe; review data coverage and hardware compatibility before reuse.',
                        defaults_basis=dict(kind='uploaded_recipe', label='Windows from last uploaded weights', **recorded))
    else:
        defaults['defaults_basis'] = dict(kind='date_based' if recorded else 'fallback',
            label='Computed windows for selected date' if recorded else 'Uploaded recipe unavailable · date-based fallback',
            reason=reason)
    defaults['wired_antennas'] = layout_info(settings.layout_csv)['wired_antennas']
    defaults['current_calibration'] = recorded or dict(unavailable=True, reason=reason)
    return defaults


def workspace_settings(settings):
    if settings.observation_cache_root is None:
        raise ValueError('Calibration workspace requires an isolated observation root')
    base = Path(settings.observation_cache_root)
    root = base / 'calibration'
    if base.is_symlink() or root.is_symlink():
        raise ValueError('Calibration workspace root must not be a symlink')
    if Path(settings.store_root).resolve() in (root.resolve(), *root.resolve().parents):
        raise ValueError('Calibration workspace must be outside the production store')
    # Arming another surface is insufficient. Workspace upload needs its own
    # explicit server gate as well; both remain off during development/review.
    return dataclasses.replace(settings, store_root=root,
        allow_upload=settings.allow_upload and settings.cal_workspace_allow_upload)


def save_json(path, value):
    import numpy as np
    def encode(item):
        if isinstance(item, np.ndarray):
            return item.tolist()
        if isinstance(item, np.generic):
            return item.item()
        return str(item)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, default=encode))
    temporary.replace(path)


def request_record(settings, tag):
    record = read_json(build_dir(settings, tag) / 'request.json')
    if not record:
        raise ValueError('Unknown calibration candidate')
    return record


def artifact_entries(settings, tag):
    root = build_dir(settings, tag)
    result = []
    for path in sorted(root.rglob('*')):
        if path.suffix not in {'.png', '.json', '.npz', '.csv', '.ipynb', '.h5'} or not path.is_file():
            continue
        if path.is_symlink() or root.resolve() not in path.resolve().parents:
            continue
        relative = str(path.relative_to(root))
        token = hashlib.sha256(relative.encode()).hexdigest()[:24]
        result.append(dict(id=token, name=path.name, relative=relative,
                           created=path.stat().st_mtime,
                           kind='image' if path.suffix == '.png' else 'download',
                           url=f'/api/calibration/builds/{tag}/artifacts/{token}'))
    return result


def review_gate(settings, tag):
    from ..jobs.calibration_export import verify_review
    try:
        verify_review(settings, tag)
    except (ValueError, OSError, KeyError, DeployError) as exc:
        raise HTTPException(409, str(exc)) from exc


def export_stage_gate(settings, tag, body):
    from ..jobs.calibration_export import verify_export
    try:
        item = verify_export(settings, tag, body.get('export_id'))
        return dict(export_id=item['export_id'], export_manifest_sha256=item['manifest_sha256'])
    except (ValueError, OSError, KeyError, DeployError) as exc:
        raise HTTPException(409, str(exc)) from exc


def action_params(body, record):
    action = body.get('action')
    if action not in {'inspect', 'phase', 'transit', 'history', 'grid', 'export'}:
        raise ValueError('Unknown analysis action')
    params = dict(action=action)
    if action == 'export':
        if not re.fullmatch(r'[0-9a-f]{64}', str(body.get('summary_sha256', ''))):
            raise ValueError('Missing generated-product fingerprint')
        return dict(action=action, parent=str(body['parent']), summary_sha256=body['summary_sha256'])
    if action == 'grid':
        altitude = float(body.get('alt_min', 20))
        if not math.isfinite(altitude) or not 10 <= altitude <= 60:
            raise ValueError('Minimum elevation must be 10..60 degrees')
        if body.get('replace_custom_cells') is not True:
            raise ValueError('Confirm that this is a new plain 512-beam grid, not preservation of custom cells')
        return {**params, 'alt_min': altitude, 'replace_custom_cells': True}
    source = body.get('source', 'cyg-a' if action == 'transit' else 'sun')
    if source not in SOURCES:
        raise ValueError('Source must be Sun, Cyg A or Cas A')
    params['source'] = source
    if action == 'inspect':
        window, _, _ = analysis_window(body.get('window', record['params']['source_window']), 'Inspection window')
        solved_static = bool(record['params'].get('static_window'))
        if not record.get('imported') and bool(body.get('static', solved_static)) != solved_static:
            raise ValueError('Use a subtraction comparison solve to change the saved calibration choice')
        return {**params, 'window': window, 'static': bool(body.get('static', solved_static))}
    if action == 'phase':
        window, start, end = analysis_window(body.get('window', record['params']['source_window']), 'Phase window')
        targets = body.get('targets', [antenna for antenna in record['params']['antennas'] if antenna != record['params']['ref_ant']][:3])
        if not isinstance(targets, list) or not 1 <= len(targets) <= 3 or any(type(ant) is not int for ant in targets):
            raise ValueError('Select one to three integer target antenna IDs')
        if len(set(targets)) != len(targets) or not set(targets) <= set(record['params']['antennas']) - {record['params']['ref_ant']}:
            raise ValueError('Targets must be distinct selected antennas other than the reference')
        return {**params, 'window': window, 'targets': targets, 'static': bool(body.get('static', True))}
    day = str(body.get('date', record['params']['source_window'][0][:10]))
    parsed = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - parsed
    if not timedelta(0) < age < timedelta(days=30):
        raise ValueError('Choose a date within the last 30 days')
    params['date'] = day
    if action == 'history':
        reference = body.get('ref_ant', record['params']['ref_ant'])
        if type(reference) is not int or reference not in record['params']['antennas']:
            raise ValueError('History reference must be a selected antenna')
        days = int(body.get('days', 3))
        if not 1 <= days <= 3:
            raise ValueError('Choose one to three days')
        _, start, end = analysis_window(record['params']['source_window'], 'History source window')
        minutes = float(body.get('minutes', (end - start) / 60))
        if not math.isfinite(minutes) or not 1 <= minutes <= MAX_ANALYSIS_WINDOW_S / 60:
            raise ValueError('History windows must be between one minute and four hours')
        sampling = body.get('sampling', 'single')
        if sampling not in ('single', 'mean'):
            raise ValueError('Choose single-integration or window-mean sampling')
        return {**params, 'days': days, 'minutes': minutes, 'ref_ant': reference,
                'sampling': sampling, 'compare_subtraction': False}
    low, high = float(body.get('fmin', 384)), float(body.get('fmax', 512))
    off = float(body.get('off_minutes', 90))
    snr = float(body.get('minimum_snr', 5))
    if not all(math.isfinite(value) for value in (low, high, off, snr)) or not 0 < low < high < 1000 or not 50 <= off <= 120 or not 3 <= snr <= 30:
        raise ValueError('Use a valid MHz band, off-source boundary 50..120 minutes and S/N 3..30')
    return {**params, 'fmin': low, 'fmax': high, 'off_minutes': off, 'minimum_snr': snr,
            'compare_reference': bool(body.get('compare_reference', True)),
            'compare_subtraction': bool(body.get('compare_subtraction', False)),
            'compare_amplitudes': bool(body.get('compare_amplitudes', False))}


def job_list(jobs):
    """Jobs without their results: an export's file list alone is 70 kB, and the
    page reads results from ``actions``."""
    return [{k: v for k, v in job.items() if k != 'result'} for job in jobs]


def build_router(settings, store):
    router = APIRouter(prefix='/api/calibration')
    version_lock = threading.Lock()

    @router.get('/diagnostic-coverage')
    def diagnostic_preflight(selection: str, tag: str = ''):
        from .calibration_diagnostics import diagnostic_coverage
        try:
            body = json.loads(selection)
            if not isinstance(body, dict):
                raise ValueError('Expected a diagnostic selection')
            if tag:
                record = request_record(settings, tag)
            else:
                if body.get('action') != 'transit':
                    raise ValueError('Select a saved calibration for this diagnostic')
                record = {'params': {'source_window': [str(body.get('date', '')) + ' 00:00:00']}}
            params = action_params(body, record)
            if params['action'] not in ('inspect', 'phase', 'transit', 'history'):
                raise ValueError('Select a visibility diagnostic')
            return diagnostic_coverage(settings.vis_dir, params, record, settings=settings)
        except (ValueError, OSError, TypeError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('/coverage')
    def window_coverage(source_start: str, source_end: str, night_start: str = '', night_end: str = ''):
        try:
            windows = selected_windows(dict(source_window=[source_start, source_end],
                use_night_window=bool(night_start or night_end), night_window=[night_start, night_end]))
            return coverage(settings.vis_dir, windows)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('/sky-plan')
    def sky_plan(date: str):
        from .calibration_planning import sky_plan as plan
        try:
            return plan(date)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('')
    def overview(date: str = ''):
        try:
            defaults = workspace_defaults(settings, date)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        builds = []
        for path in sorted(settings.cal_builds_root.glob('*/request.json'), key=lambda item: item.stat().st_mtime, reverse=True)[:100]:
            if path.parent.is_symlink():
                continue
            record = read_json(path)
            summary = read_json(path.parent / 'summary.json') or {}
            if record:
                builds.append(dict(tag=record['params']['tag'], created=record['created'],
                    antennas=record['params']['antennas'], has_cal=bool(summary.get('paths', {}).get('cal_h5')),
                    has_weights=bool(summary.get('has_weights')), imported=bool(record.get('imported'))))
        return dict(defaults=defaults, builds=builds, jobs=job_list(store.list_jobs(limit=60)), array_note=array_note(settings),
                    export_roots=[str(root) for root in settings.cal_export_roots],
                    isolation=str(settings.store_root), upload_armed=bool(settings.allow_upload),
                    runtime_activation='Unverified: no consumer identity acknowledgement',
                    budget='One durable worker · 64 GiB process cap · 60-minute execution deadline (not data duration)')

    def array_note(settings):
        """Operator line while calibration cannot run on the rebuilt array; None otherwise."""
        from ..collectors import rowmap
        ts = rowmap.rebuild_ts(settings)
        if ts is None or not rowmap.after_rewire(settings, datetime.now(timezone.utc).timestamp()):
            return None
        return (f"{rowmap.rewire_refusal(settings)} Windows after the rebuild ({rowmap.stamp_pt_utc(ts)}) are "
                "refused. Antennas and calibrations here belong to the array before the rebuild.")

    def queue(tag, action, params):
        identity = uuid.uuid4().hex
        job_id, refusal = store.submit_job_atomic(KIND, dict(tag=tag, action=action, action_id=identity, selection=params,
            request_sha256=sha256_file(build_dir(settings, tag) / 'request.json')), refuse_if_pending=True)
        if refusal:
            raise HTTPException(409, f'An analysis is already queued/running: {refusal}')
        return dict(tag=tag, job_id=job_id, action_id=identity)

    @router.post('/builds')
    def create(body: dict):
        return create_revision(body)

    def create_revision(body, parent=None, comparison_root=None):
        if body.get('reviewed') is not True:
            raise HTTPException(400, 'Review the selected windows, antenna membership and hardware epoch first')
        tag = str(body.get('tag', ''))
        try:
            root = build_dir(settings, tag)
            if root.exists():
                raise HTTPException(409, 'Tag already exists; use a new immutable revision')
            antennas = body.get('antennas')
            layout = layout_info(parent['layout']['snapshot'] if parent else settings.layout_csv)
            if parent and sha256_file(layout['resolved']) != parent['layout']['sha256']:
                raise ValueError('The parent layout snapshot has changed')
            if parent and parent.get('reference') and sha256_file(parent['reference']) != parent['reference_sha256']:
                raise ValueError('The parent reference calibration has changed')
            if not isinstance(antennas, list) or not 2 <= len(antennas) <= 32 or any(type(ant) is not int for ant in antennas) or len(set(antennas)) != len(antennas) or not set(antennas) <= set(layout['wired_antennas']):
                raise ValueError('Select 2..32 distinct wired antenna IDs')
            windows = selected_windows(body)
            checked = require_coverage(settings.vis_dir, windows)
            root.mkdir(parents=True)
            original = Path(layout['resolved']).read_bytes()
            snapshot = root / 'layout_snapshot.csv'
            snapshot.write_bytes(original)
            layout.update(snapshot=str(snapshot), sha256=sha256_file(snapshot))
            reader = csv.DictReader(io.StringIO(original.decode()))
            rows, fields = list(reader), reader.fieldnames
            for row in rows:
                row['include_in_beamforming'] = '1' if int(row['antenna']) in antennas else '0'
            private = root / 'selected_layout.csv'
            with private.open('w') as stream:
                output = csv.DictWriter(stream, fields)
                output.writeheader()
                output.writerows(rows)
            reference = parent.get('reference') if parent else deployed_product(settings).get('cal_file')
            params = validate({**body, 'prev_cal_path': reference}, dataclasses.replace(settings, snap_layout_csv=private))
            for key in ('source_window', 'static_window'):
                if params[key]:
                    analysis_window(params[key], key)
            night = windows.get('Night')
            record = dict(params=params, layout=layout, selected_layout_sha256=sha256_file(private),
                          created=datetime.now(timezone.utc).isoformat(), reference=reference,
                          reference_sha256=sha256_file(reference) if reference else None,
                          hardware_epoch_note=str(body.get('hardware_epoch_note', ''))[:2000])
            record['night_window'] = night
            record['use_night_window'] = night is not None
            record['coverage'] = checked
            if comparison_root:
                record['comparison_root_tag'] = comparison_root
            if parent:
                record['parent_tag'] = parent['params']['tag']
            save_json(root / 'request.json', record)
            return queue(tag, 'solve', {})
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post('/builds/{tag}/trial')
    def trial(tag: str, body: dict):
        try:
            parent = request_record(settings, tag)
            if parent.get('imported'):
                raise ValueError('Prepare a new solve to change membership; an imported reference has no frozen solve recipe')
            values = {**parent['params'], 'tag': str(body.get('tag', '')),
                      'antennas': body.get('antennas'), 'ref_ant': body.get('ref_ant'),
                      'reviewed': body.get('reviewed') is True,
                      'night_window': requested_night(parent),
                      'use_night_window': requested_night(parent) is not None,
                      'hardware_epoch_note': parent.get('hardware_epoch_note', '')}
            return create_revision(values, parent)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('/builds/{tag}/subtraction')
    def subtraction(tag: str):
        from .calibration_variants import family
        try:
            result = family(settings, tag)
            for item in result['versions'].values():
                jobs = [j for j in store.list_jobs(limit=300) if j['params'].get('tag') == item['tag']]
                item['pending'] = any(j['state'] in ('queued', 'running') for j in jobs)
            return result
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post('/builds/{tag}/subtraction')
    def prepare_subtraction(tag: str, body: dict):
        with version_lock:
            return prepare_subtraction_locked(tag, body)

    def prepare_subtraction_locked(tag, body):
        from .calibration_variants import family
        try:
            if body.get('reviewed') is not True or type(body.get('static')) is not bool:
                raise ValueError('Confirm the shared recipe and choose with or without subtraction')
            comparison = family(settings, tag)
            if not comparison['can_prepare']:
                raise ValueError('Prepare a reviewed solve with a night window before comparing subtraction')
            key = 'static' if body['static'] else 'regular'
            existing = comparison['versions'].get(key)
            if existing:
                if existing['ready']:
                    return dict(tag=existing['tag'], reused=True)
                record = request_record(settings, existing['tag'])
                require_coverage(settings.vis_dir, selected_windows({**record['params'],
                    'night_window': requested_night(record), 'use_night_window': requested_night(record) is not None}))
                return queue(existing['tag'], 'solve', {})
            if any(job['state'] in ('queued', 'running') for job in store.list_jobs(limit=300)):
                raise HTTPException(409, 'Wait for the current analysis before preparing another solution')
            parent = request_record(settings, comparison['root_tag'])
            version_tag = f"{comparison['root_tag'][:40]}_{key}_{uuid.uuid4().hex[:8]}"
            values = {**parent['params'], 'tag': version_tag, 'reviewed': True,
                      'static_window': comparison['night_window'] if body['static'] else None,
                      'night_window': comparison['night_window'],
                      'use_night_window': True,
                      'hardware_epoch_note': parent.get('hardware_epoch_note', '')}
            return create_revision(values, parent, comparison['root_tag'])
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('/builds/{tag}/rank1')
    def rank1(tag: str):
        from .calibration_variants import rank1_comparison
        try:
            return rank1_comparison(settings, tag)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post('/import-reference')
    def import_reference(body: dict):
        from bf_weights_generator import load_calibration_weights
        date = str(body.get('date', datetime.now(timezone.utc).date().isoformat()))
        try:
            datetime.strptime(date, '%Y-%m-%d')
            defaults = cal_defaults(date, settings)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        deployed = deployed_product(settings)
        cal_path = deployed.get('cal_file')
        if not cal_path or not Path(cal_path).is_file():
            raise HTTPException(409, 'No readable ledger-recorded calibration')
        cal = load_calibration_weights(cal_path)
        tag = 'recorded-' + sha256_file(cal_path)[:12]
        root = build_dir(settings, tag)
        if not root.exists():
            root.mkdir(parents=True)
            antennas = list(map(int, cal.ant_ids))
            params = dict(tag=tag, source='sun', source_window=defaults['source_window'], static_window=None,
                          antennas=antennas, ref_ant=9 if 9 in antennas else antennas[0])
            record = dict(params=params, created=datetime.now(timezone.utc).isoformat(), imported=True,
                          reference=cal_path, reference_sha256=sha256_file(cal_path),
                          original_product=deployed, hardware_epoch_note='Imported reference: use dated layout for diagnostic reads; not a new solve or deployable build.')
            save_json(root / 'request.json', record)
            save_json(root / 'summary.json', dict(tag=tag, paths={'cal_h5': cal_path}, has_weights=False, imported=True))
        return dict(tag=tag)

    @router.get('/builds/{tag}')
    def detail(tag: str):
        from .calibration_history import reference_label
        try:
            record = request_record(settings, tag)
            root = build_dir(settings, tag)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        actions = []
        for path in sorted(root.glob('actions/*/result.json')):
            actions.append(read_json(path))
        actions.sort(key=lambda item: item.get('finished', ''))
        jobs = job_list(job for job in store.list_jobs(limit=300)
                        if job['params'].get('tag', job['params'].get('build_tag')) == tag)
        return dict(request=record, summary=read_json(root / 'summary.json'), actions=actions,
                    export=next((a['result'] for a in reversed(actions) if a.get('action') == 'export'), None),
                    review=read_json(root / 'review.json'), artifacts=artifact_entries(settings, tag), jobs=jobs,
                    reference_label=reference_label(settings, dict(path=record.get('reference'), sha256=record.get('reference_sha256'))))

    @router.get('/builds/{tag}/sky')
    def sky(tag: str, date: str):
        from .calibration_sky import sky_view
        try:
            return sky_view(settings, tag, date)
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('/builds/{tag}/inspection')
    def inspection(tag: str, reference: int | None = None, stage: str = 'svd',
                   quantity: str = 'phase', scheme: str = 'uniform', target: int | None = None):
        from .calibration_inspection import snapshot
        from .calibration_history import reference_label
        try:
            record = request_record(settings, tag)
            result = snapshot(build_dir(settings, tag), reference, stage, quantity, scheme, target,
                            expected_static=None if record.get('imported') else bool(record['params'].get('static_window')))
            result['reference_label'] = reference_label(settings, dict(path=record.get('reference'), sha256=record.get('reference_sha256')))
            return result
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('/builds/{tag}/history/{identity}/{reference}/{target}.png')
    def history_image(tag: str, identity: str, reference: int, target: int):
        from .calibration_history import history_png
        try:
            return Response(history_png(settings, tag, identity, reference, target), media_type='image/png',
                            headers={'Cache-Control': 'private, max-age=10'})
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.get('/builds/{tag}/transit/{identity}')
    def transit_review(tag: str, identity: str, scale: str = 'mean'):
        from .calibration_transit import transit_review
        try:
            return transit_review(settings, tag, identity, scale)
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('/builds/{tag}/transit/{identity}/{kind}.png')
    def transit_image(tag: str, identity: str, kind: str, series: str = '', scale: str = 'mean'):
        from .calibration_transit import transit_png
        try:
            return Response(transit_png(settings, tag, identity, kind, series, scale), media_type='image/png',
                            headers={'Cache-Control': 'private, max-age=10'})
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('/sky/{filename}')
    def sky_image(filename: str):
        if not re.fullmatch(r'[0-9a-f]{24}\.png', filename):
            raise HTTPException(404, 'Unknown sky view')
        path = Path(settings.store_root) / 'sky_views' / filename
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404, 'Unknown sky view')
        return FileResponse(path, media_type='image/png', headers={'Cache-Control': 'private, max-age=86400'})

    @router.post('/builds/{tag}/actions')
    def action(tag: str, body: dict):
        from .calibration_diagnostics import diagnostic_coverage
        try:
            record = request_record(settings, tag)
            params = action_params(body, record)
            summary = read_json(build_dir(settings, tag) / 'summary.json') or {}
            if not summary.get('paths', {}).get('cal_h5'):
                raise ValueError('A completed calibration is required first')
            if params['action'] == 'grid' and (record.get('imported') or summary.get('has_weights')):
                raise ValueError('Generate a new grid only once per newly solved revision')
            if params['action'] in ('inspect', 'phase', 'transit', 'history'):
                diagnostic_coverage(settings.vis_dir, params, record, require=True, settings=settings)
            return queue(tag, params['action'], params)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post('/builds/{tag}/export')
    def export(tag: str, body: dict):
        from ..jobs.calibration_export import export_parent
        try:
            root = build_dir(settings, tag)
            record = request_record(settings, tag)
            summary = read_json(root/'summary.json') or {}
            if record.get('imported') or not summary.get('has_weights'):
                raise ValueError('Generate the paired CB and IB product first')
            parent = export_parent(settings, str(body.get('parent', '')))
            return queue(tag, 'export', dict(action='export', parent=str(parent), summary_sha256=sha256_file(root/'summary.json')))
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post('/builds/{tag}/review')
    def review(tag: str, body: dict):
        root = build_dir(settings, tag)
        summary = read_json(root / 'summary.json') or {}
        actions = [read_json(path) or {} for path in root.glob('actions/*/result.json')]
        if body.get('accepted') is not True or not str(body.get('note', '')).strip():
            raise HTTPException(400, 'Explicit review acceptance and a note are required')
        independent = [action for action in actions if action.get('action') == 'transit' and action.get('selection', {}).get('source') != 'sun']
        if not summary.get('has_weights') or not independent or not summary.get('notebook_executed'):
            raise HTTPException(409, 'Need completed diagnostics, independent-source transit and matched CB/IB product before review')
        failures = summary.get('numbers', {}).get('diagnostic_failures') or summary.get('numbers', {}).get('diagnostics_error')
        if failures:
            raise HTTPException(409, f'Required diagnostics reported failures: {failures}')
        from ..jobs.deploy import load_stage, stage_digest
        stage = load_stage(settings, tag)
        binding = export_stage_gate(settings, tag, body)
        if not stage or not stage.get('checks_ok') or stage.get('export_id') != binding['export_id'] or stage.get('export_manifest_sha256') != binding['export_manifest_sha256']:
            raise HTTPException(409, 'Run a successful dry run for this export before saving your review')
        digest = stage_digest(stage)
        if body.get('stage_digest') != digest:
            raise HTTPException(409, 'Dry run changed while reviewing; reload and review the current product')
        record = dict(accepted=True, note=str(body['note'])[:4000], at=datetime.now(timezone.utc).isoformat(),
                      summary_sha256=sha256_file(root / 'summary.json'), stage_digest=digest, **binding)
        save_json(root / 'review.json', record)
        return record

    def prepare():
        """Compute what the page opens with: the deployed antennas and the plan of the default date."""
        from .calibration_planning import sky_plan as plan
        plan(workspace_defaults(settings)['date'])

    @router.get('/builds/{tag}/artifacts/{token}')
    def artifact(tag: str, token: str):
        for item in artifact_entries(settings, tag):
            if item['id'] == token:
                return FileResponse(build_dir(settings, tag) / item['relative'], filename=item['name'],
                    content_disposition_type='inline' if item['kind'] == 'image' else 'attachment')
        raise HTTPException(404, 'Unknown artifact')

    @router.get('/jobs/{identity}/log')
    def log(identity: int):
        job = store.get_job(identity)
        if not job:
            raise HTTPException(404, 'Unknown job')
        path = settings.jobs_root / str(identity) / 'log.txt'
        if not path.is_file():
            return {'text': 'Waiting for worker…'}
        with path.open('rb') as stream:
            stream.seek(max(0, path.stat().st_size - 48000))
            return {'text': stream.read().decode(errors='replace')}

    @router.post('/jobs/{identity}/cancel')
    def cancel(identity: int, body: dict):
        if not store.get_job(identity):
            raise HTTPException(404, 'Unknown job')
        return dict(state=store.cancel_job(identity))

    router.prepare = prepare
    return router
