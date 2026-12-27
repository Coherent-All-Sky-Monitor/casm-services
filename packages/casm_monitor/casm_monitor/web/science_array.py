"""Bounded live array overview, reusing the visibility cache and reference transform.

Full cached-channel spectra and lazy, selected-quantity raster previews share one
bounded numerical cache. No observing, acquisition or persistent writes.

Per-antenna spectra, image tiles and response compression run on the shared
bounded ``array`` pool (:mod:`.work_pools`); outputs equal the serial loop's.
``_LOCK`` serializes large display-cube reads (overview, pair batches, source
transits). Tile rendering runs outside it, single-flighted per key and view.
"""
from __future__ import annotations

import base64
import gzip
import io
import json
import secrets
import threading
import warnings
import zlib
from collections import OrderedDict
from concurrent.futures import Future
from types import SimpleNamespace

import numpy as np
from fastapi import HTTPException, Response

from .. import vis_ops
from ..collectors import rowmap
from ..collectors.vis import DT_S, STREAM_AVG8, STREAM_FULL
from ..observation import inspected_deployment
from .calibration_planning import reference_altitude
from .vis import VisStore
from .visibility_hover import hover_store
from .visibility_metrics import count, profiled, stage
from .visibility_cache import manifest_identity
from .work_pools import ordered_map, submit_ordered

# Legacy explicit inspection preset for the detailed inspector, not the default.
INSPECTION_ANTENNAS = (9, 10, 15, 18, 19, 22, 23, 24, 26, 30, 32, 36, 38, 40, 42, 44, 45)
_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_LOCK = threading.Lock()
_LATEST_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_FLIGHTS: dict[tuple, Future] = {}
# At most two different views render at once; each holds its own cube.
_RENDERS = threading.BoundedSemaphore(2)
_PAIR_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
PAIR_BATCH_SIZE = 16
# Inputs one array snapshot may hold: every correlated input; SNAPSHOT_CELLS bounds the read.
MAX_ARRAY_INPUTS = 128
SNAPSHOT_CELLS = 64_000_000  # complex cells one snapshot reads (512 MB)
# An input further than this from the median antenna input is marked on the array map.
LEVEL_LIMIT_DB = 3.0
_LEVELS: dict[tuple, dict] = {}
MISSING_RGB = (29, 35, 43)
# Time rows per colour-index block: bounds float64 temporaries to ~3 MB each.
COLOUR_BLOCK_ROWS = 128
_COLOUR_TABLES: dict[str, tuple[int, np.ndarray]] = {}
_SCALES: dict[str, str] = {}
_WEBP: list[bool] = []


def beamforming_membership(settings, reader, inputs):
    """Match the current recorded CB payload to the snapshot's antenna/packet IDs.

    Reads only the small existing inspection cache; never opens weights or
    contacts hardware. An incomplete mapping has no inferred default members.
    """
    deployment = inspected_deployment(settings, reader.latest_scalars())
    known = deployment.get('inspection_state') == 'complete'
    positions = {p['slot']: p['antenna'] for p in deployment.get('positions', [])} if known else {}
    mapped = {a['packet_idx'] for a in inputs if positions.get(a['packet_idx']) == a['antenna']}
    unresolved = sorted(set(positions) - mapped)
    known = known and bool(positions) and not unresolved
    return dict(status='complete' if known else 'unknown',
                inputs=sorted(mapped) if known else [],
                product_id=deployment.get('product_id'), path=deployment.get('path'),
                inspected_at=deployment.get('inspected_at'), unresolved_slots=unresolved,
                note='Current recorded nonzero coherent-beam payload union, with matching antenna/packet identities; '
                     'not historical membership, hardware readback or an antenna-health verdict.')


def phase(values):
    values = np.asarray(values)
    return np.where(np.isfinite(values) & (np.abs(values) > 0), np.angle(values), np.nan)


def components(values, axis=None):
    """Magnitude means are scalar; phase is always the angle of a complex mean."""
    z = np.asarray(values)
    mean = z if axis is None else vis_ops._nanmean(z, axis=axis, dtype=np.complex128)
    amp = np.abs(z) if axis is None else vis_ops._nanmean(np.abs(z), axis=axis, dtype=np.float64)
    return dict(real=mean.real, imag=mean.imag, amp=amp, phase=phase(mean))


def finite_list(values):
    a = np.asarray(values)
    return np.where(np.isfinite(a), a, None).tolist()


def preview_values(z, max_channels=128):
    """Frequency-only preview reduction; preserve every recorded integration."""
    mean = vis_ops.block_mean(z, max_channels)
    return dict(real=mean.real, imag=mean.imag,
                amp=vis_ops.block_mean(np.abs(z), max_channels), phase=phase(mean))


def preview_value(z, max_channels, quantity):
    """``preview_values(z, max_channels)[quantity]`` without the unused quantities."""
    if quantity == 'amp':
        return vis_ops.block_mean(np.abs(z), max_channels)
    mean = vis_ops.block_mean(z, max_channels)
    return phase(mean) if quantity == 'phase' else getattr(mean, quantity)


def time_raster(stamps, integration_s=DT_S):
    """Map bounded raster columns to actual integration times; -1 means no data.

    A restart can establish a new cadence origin. Each sample occupies at most
    one nominal integration centred on its timestamp, independently of earlier
    runs. A duration array supports already-averaged diagnostic cells of
    different lengths. No new time averaging or gap filling is performed.
    """
    stamps = np.asarray(stamps, dtype=float)
    if (stamps.ndim != 1 or not len(stamps) or not np.all(np.isfinite(stamps))
            or np.any(np.diff(stamps) <= 0)):
        raise HTTPException(409, 'Visibility timestamps must be finite and increasing')
    durations = np.broadcast_to(np.asarray(integration_s, dtype=float), stamps.shape)
    if not np.all(np.isfinite(durations)) or np.any(durations <= 0):
        raise HTTPException(409, 'Integration durations must be positive and finite')
    step = float(np.min(durations))
    start, end = float(stamps[0] - durations[0] / 2), float(stamps[-1] + durations[-1] / 2)
    relative = (stamps - stamps[0]) / step
    aligned = np.all(durations == step) and np.all(np.abs(relative - np.rint(relative)) < 1e-6)
    nominal_width = int(round(relative[-1])) + 1
    # Regular data retain their one-column-per-integration raster. Across
    # restarts use sub-integration pixels, with a hard bound on allocation.
    width = min(8192, nominal_width if aligned else int(np.ceil((end - start) / step * 8)))
    centres = start + (np.arange(width) + .5) * (end - start) / width
    right = np.searchsorted(stamps, centres).clip(0, len(stamps) - 1)
    left = (right - 1).clip(0)
    dl, dr = np.abs(centres - stamps[left]), np.abs(stamps[right] - centres)
    covers_left, covers_right = dl <= durations[left]/2+1e-6, dr <= durations[right]/2+1e-6
    nearest = np.where(covers_left & (~covers_right | (dl <= dr)), left, right)
    nearest[~covers_left & ~covers_right] = -1
    return nearest, start, end


def colour_table(name):
    """``(N, table)``: the colormap's N byte colours, then the missing-cell colour."""
    entry = _COLOUR_TABLES.get(name)
    if entry is None:
        from matplotlib import colormaps
        cmap = colormaps[name]
        # Integer input indexes the colormap's own byte table (no rescaling).
        colours = cmap(np.arange(cmap.N), bytes=True)[:, :3]
        entry = (cmap.N, np.vstack([colours, np.asarray([MISSING_RGB], dtype=np.uint8)]))
        _COLOUR_TABLES[name] = entry
    return entry


def colour_indices(values, lo, hi, logarithmic, n):
    """Colormap bin per value; ``n`` marks a non-finite value (missing colour).

    Same arithmetic as ``Colormap.__call__`` on ``clip(nan_to_num(scaled), 0, 1)``:
    bin = floor(x * n), with x == 1 in the top bin. Float64 scaling as before;
    row blocks bound the temporaries.
    """
    out = np.empty(values.shape, dtype=np.uint16)
    for start in range(0, values.shape[0], COLOUR_BLOCK_ROWS):
        a = np.asarray(values[start:start+COLOUR_BLOCK_ROWS], dtype=float)
        if logarithmic:
            scaled = (np.log10(np.maximum(a, lo)) - np.log10(lo)) / (np.log10(hi) - np.log10(lo))
        else:
            scaled = (a - lo) / (hi - lo)
        # fmax/fmin map NaN to 0, +inf to 1 and -inf to 0: clip(nan_to_num(x), 0, 1).
        np.fmax(scaled, 0, out=scaled)
        np.fmin(scaled, 1, out=scaled)
        scaled *= n
        index = out[start:start+COLOUR_BLOCK_ROWS]
        np.copyto(index, scaled, casting='unsafe')  # truncation, as astype(int)
        np.minimum(index, n - 1, out=index)
        index[~np.isfinite(a)] = n
    return out


def scale_image(cmap):
    """Colour-bar PNG data URI, encoded once per colormap."""
    uri = _SCALES.get(cmap)
    if uri is None:
        from matplotlib import colormaps
        from PIL import Image
        scale = io.BytesIO()
        Image.fromarray(colormaps[cmap](np.linspace(0, 1, 256), bytes=True)[None, :, :3]).save(scale, format='PNG')
        uri = _SCALES[cmap] = 'data:image/png;base64,'+base64.b64encode(scale.getvalue()).decode()
    return uri


def webp_available():
    if not _WEBP:
        from PIL import features
        _WEBP.append(bool(features.check('webp')))
    return _WEBP[0]


def image_tile(values, stamps, quantity, *, power_scale=None):
    from PIL import Image
    # Float32 previews stay float32 until scaling; every limit and colour is
    # computed from their exact float64 values, as a float64 copy would give.
    a = np.asarray(values)
    if a.dtype != np.float32:
        a = np.asarray(a, dtype=float)
    rows, time_start, time_end = time_raster(stamps)
    if a.ndim != 2 or a.shape[0] != len(stamps) or not a.shape[1]:
        raise HTTPException(409, 'Visibility image dimensions do not match timestamps')
    if power_scale == 'db':
        # Autocorrelation power, relative to one native count. Never abs/floor
        # signed or zero power merely to make its logarithm drawable.
        a = np.asarray(a, dtype=float)
        with np.errstate(invalid='ignore', divide='ignore'):
            a = np.where(a > 0, 10 * np.log10(a), np.nan)
    if power_scale is not None:
        if power_scale not in ('db', 'linear'):
            raise ValueError('Unknown power scale')
        finite = a[np.isfinite(a)].astype(float, copy=False)
        lo, hi = np.percentile(finite, [2, 98], overwrite_input=True) if len(finite) else (0., 1.)
        hi = max(float(hi), float(lo) + max(abs(float(lo)) * .01, 1e-12))
        cmap, logarithmic = 'magma', False
    elif quantity == 'phase':
        lo, hi, cmap, logarithmic = -np.pi, np.pi, 'twilight_shifted', False
    elif quantity == 'amp':
        with np.errstate(invalid='ignore'):
            positive = a[np.isfinite(a) & (a > 0)].astype(float, copy=False)
        lo, hi = np.percentile(positive, [2, 98], overwrite_input=True) if len(positive) else (1., 10.)
        hi = max(float(hi), float(lo) * 1.01)
        cmap, logarithmic = 'magma', True
    else:
        magnitude = np.abs(a[np.isfinite(a)]).astype(float, copy=False)
        limit = float(np.percentile(magnitude, 98, overwrite_input=True)) if len(magnitude) else 1.
        limit = max(limit, 1e-12)
        lo, hi, cmap, logarithmic = -limit, limit, 'RdBu_r', False
    n, table = colour_table(cmap)
    index = colour_indices(a, lo, hi, logarithmic, n)
    present = rows >= 0
    columns = index[np.where(present, rows, 0)]
    columns[~present] = n
    # Frequency rows by raster columns, as the swapped (time, frequency) raster.
    image = Image.fromarray(table[columns.T])
    buf = io.BytesIO()
    # Native tiles have millions of pixels. Lossless WebP retains the exact RGB
    # raster while encoding/transferring much less than full-band RGB PNGs.
    # Keep PNG compatibility for smaller tiles and Pillow builds without WebP.
    webp = a.shape[1] > 512 and webp_available()
    if webp:
        image.save(buf, format='WEBP', lossless=True, method=0, quality=30)
    else:
        image.save(buf, format='PNG', compress_level=1)
    return dict(src=f'data:image/{"webp" if webp else "png"};base64,'+base64.b64encode(buf.getvalue()).decode(),
                scale=scale_image(cmap),
                min=float(lo), max=float(hi), log=logarithmic,
                width=image.width, height=image.height,
                time_start=time_start, time_end=time_end,
                hover_url=hover_store.put(a, stamps, rows))


QUANTITIES = ('real', 'imag', 'amp', 'phase')
IMAGE_VIEWS = ('all', 'none', 'real', 'imag', 'amp', 'phase', 'power_db', 'power_linear')


def antenna_tiles(z, stamps, k, conjugate, mode, images, max_channels):
    """Selected tiles for one antenna; transient copies cover this baseline only."""
    zk = z[:, k:k+1]
    tiles = {}
    for q in ('real', 'imag', 'amp', 'phase'):
        if images in ('all', q):
            values = preview_value(zk, max_channels, q)[:, 0]
            if conjugate and q in ('imag', 'phase'):
                values = -values
            tiles[q] = image_tile(values, stamps, q)
    power = {scale: image_tile(preview_value(zk, max_channels, 'real')[:, 0], stamps, 'amp', power_scale=scale)
             for scale in ('db', 'linear') if mode == 'auto' and images in ('all', 'power_'+scale)}
    return dict(images=tiles, power_images=power)


@profiled('array_tiles')
def panel_images(z, stamps, inputs, reference_input, mode, images='all', native=False):
    if images not in IMAGE_VIEWS:
        raise HTTPException(400, 'Unknown array image view')
    if images == 'none':
        return [dict(images={}, power_images={}) for _ in inputs]
    max_channels = None if native else 128
    conjugate = [mode == 'cross' and entry['packet_idx'] > reference_input for entry in inputs]
    return ordered_map('array', lambda k: antenna_tiles(z, stamps, k, conjugate[k], mode, images, max_channels),
                       range(len(inputs)))


def antenna_spectra(z, k, conjugate):
    """Latest and window-mean spectra plus valid fraction for one baseline column."""
    zk = z[:, k]
    # Per-element reductions over time only: equal to the whole-cube result.
    latest, averaged = components(zk[-1]), components(zk, axis=0)
    spectra = {}
    for q in QUANTITIES:
        sign = -1 if conjugate and q in ('imag', 'phase') else 1
        spectra[q] = dict(latest=finite_list(sign*latest[q]), mean=finite_list(sign*averaged[q]))
    return spectra, float(np.mean(np.isfinite(zk)))


def make_panels(z, stamps, freq, inputs, pairs, reference_input, mode, images='all'):
    tiles = panel_images(z, stamps, inputs, reference_input, mode, images)
    # All cross tiles represent V(target, reference), regardless of packet order.
    conjugate = [mode == 'cross' and entry['packet_idx'] > reference_input for entry in inputs]
    summaries = ordered_map('array', lambda k: antenna_spectra(z, k, conjugate[k]), range(len(inputs)))
    panels = []
    for k, entry in enumerate(inputs):
        spectra, valid_fraction = summaries[k]
        panels.append(dict(input=entry['packet_idx'], pair=list(pairs[k]), is_auto=pairs[k][0]==pairs[k][1],
                           **tiles[k], spectra=spectra, valid_fraction=valid_fraction))
    return panels


def matrix_values(z, pairs, inputs):
    """Latest integration, selected-band summary; lower triangle is conjugate."""
    rank = {entry['packet_idx']:k for k,entry in enumerate(inputs)}
    values = components(z, axis=-1)
    result = {}
    for q, data in values.items():
        matrix = np.full((len(inputs),len(inputs)), np.nan)
        for value, (i,j) in zip(data, pairs):
            a,b = rank[i],rank[j]
            matrix[a,b] = value
            matrix[b,a] = -value if q in ('imag','phase') and a != b else value
        result[q] = finite_list(matrix)
    return result


# Placeholder strings while the rest of a body is JSON-encoded: tile images
# (``_BLOB``) and per-panel image sets still rendering (``_SLOT``).
_NONCE = secrets.token_hex(16)
_BLOB = 'casm-blob-' + _NONCE
_SLOT = 'casm-slot-' + _NONCE
# Bytes json.dumps(ensure_ascii=True) emits unescaped: printable ASCII but quote/backslash.
_JSON_VERBATIM = bytes(c for c in range(0x20, 0x7f) if c not in b'"\\')
GZIP_BLOCK = 1 << 20
GZIP_WINDOW = 1 << 15
GZIP_HEADER = b'\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff'  # deflate, no name, mtime 0


def _json(value):
    return json.dumps(value, allow_nan=False, separators=(',', ':'))


def _json_chunks(value, out=None):
    """``_json(value)`` as consecutive strings, split at every dict member and nested container.

    A json.dumps call holds the GIL throughout; the largest leaf here is one
    native spectrum (~1 ms), so pool workers are never held off for long.
    """
    out = [] if out is None else out
    if isinstance(value, dict) and value and all(isinstance(key, str) for key in value):
        out.append('{')
        for n, (key, item) in enumerate(value.items()):
            out.append((',' if n else '') + _json(key) + ':')
            _json_chunks(item, out)
        out.append('}')
    elif isinstance(value, list) and value and all(isinstance(item, (dict, list)) for item in value):
        out.append('[')
        for n, item in enumerate(value):
            if n:
                out.append(',')
            _json_chunks(item, out)
        out.append(']')
    else:
        out.append(_json(value))
    return out


def _deflate(data, history=b'', blob=False, last=False):
    """Raw deflate segment: ends byte-aligned (sync flush) unless it is the final block.

    Blobs (base64 of compressed images) only gain from Huffman coding, so they
    skip LZ77 matching. Text uses level 3, optionally primed with the 32 KiB
    that precede it in the body, as pigz does.
    """
    if blob:
        compressor = zlib.compressobj(1, zlib.DEFLATED, -15, 8, zlib.Z_HUFFMAN_ONLY)
    elif history:
        compressor = zlib.compressobj(3, zlib.DEFLATED, -15, 8, zlib.Z_DEFAULT_STRATEGY, history)
    else:
        compressor = zlib.compressobj(3, zlib.DEFLATED, -15)
    return compressor.compress(data) + compressor.flush(zlib.Z_FINISH if last else zlib.Z_SYNC_FLUSH)


def gzip_member(segments):
    """One standard gzip member from ordered ``(raw, deflated)`` segments."""
    crc = size = 0
    for raw, _ in segments:
        crc = zlib.crc32(raw, crc)
        size += len(raw)
    return b''.join([GZIP_HEADER, *(deflated for _, deflated in segments),
                     crc.to_bytes(4, 'little'), (size & 0xffffffff).to_bytes(4, 'little')])


def _text_segments(data, last=False):
    """Level-3 segments of one text run, in 1 MiB blocks primed by the run itself."""
    starts = list(range(0, len(data), GZIP_BLOCK)) or [0]
    return [(data[start:start+GZIP_BLOCK],
             _deflate(data[start:start+GZIP_BLOCK], data[max(0, start-GZIP_WINDOW):start],
                      last=last and n == len(starts)-1))
            for n, start in enumerate(starts)]


def gzip_parts(parts):
    """Gzip of the concatenated ``(data, is_blob)`` parts, deflated in parallel.

    Text blocks are primed with the 32 KiB before them, so matches can still
    reach back across block and blob edges.
    """
    jobs, history = [], b''
    for data, blob in parts:
        blocks = [data] if blob else [data[i:i+GZIP_BLOCK] for i in range(0, len(data), GZIP_BLOCK)]
        for block in blocks or [b'']:
            jobs.append((block, None if blob else history))
            history = block[-GZIP_WINDOW:] if len(block) >= GZIP_WINDOW else (history + block)[-GZIP_WINDOW:]
    last = len(jobs) - 1
    deflated = ordered_map('array', lambda n: _deflate(jobs[n][0], jobs[n][1] or b'', jobs[n][1] is None,
                                                       n == last), range(len(jobs)))
    return gzip_member([(block, segment) for (block, _), segment in zip(jobs, deflated)])


def _swap_tiles(tiles, blobs):
    """Copy of a ``{name: tile}`` dict with its ``src`` strings moved to ``blobs``."""
    tiles = dict(tiles)
    for name, tile in tiles.items():
        src = tile.get('src') if isinstance(tile, dict) else None
        if not isinstance(src, str) or not src.isascii():
            continue
        raw = src.encode('ascii')
        if not raw.translate(None, _JSON_VERBATIM):  # JSON writes it unescaped
            tiles[name] = dict(tile, src=f'{_BLOB}{len(blobs):06d}')
            blobs.append(raw)
    return tiles


def _swap_sources(result):
    """Copy of ``result`` with tile ``src`` strings replaced by numbered placeholders."""
    blobs = []
    if not isinstance(result.get('panels'), list):
        return result, blobs
    panels = []
    for panel in result['panels']:
        panel = dict(panel)
        for key in ('images', 'power_images'):
            if isinstance(panel.get(key), dict):
                panel[key] = _swap_tiles(panel[key], blobs)
        if isinstance(panel.get('tile'), dict):  # Pair-batch panels carry one tile.
            panel['tile'] = _swap_tiles({'tile': panel['tile']}, blobs)['tile']
        panels.append(panel)
    return dict(result, panels=panels), blobs


def _split_blobs(text, blobs):
    """``(bytes, is_blob)`` parts of ``text`` with the blobs spliced back, or None."""
    pieces = text.split(_BLOB)
    try:
        order = [int(piece[:6]) for piece in pieces[1:]]
    except ValueError:
        return None
    if order != list(range(len(blobs))):  # Placeholder text occurs in the data.
        return None
    parts = [(pieces[0].encode('ascii'), False)]
    for blob, piece in zip(blobs, pieces[1:]):
        parts += [(blob, True), (piece[6:].encode('ascii'), False)]
    return parts


def gzip_json(result):
    """``gzip(json.dumps(result, allow_nan=False, separators=(',', ':')))``.

    The decompressed bytes are identical to that call. Tile image strings are
    spliced in after encoding the rest, then compressed by :func:`gzip_parts`.
    """
    skeleton, blobs = _swap_sources(result)
    with stage('array_json'):
        parts = _split_blobs(''.join(_json_chunks(skeleton)), blobs)
    if parts is None:
        return gzip.compress(_json(result).encode(), compresslevel=3)
    with stage('array_gzip'):
        return gzip_parts(parts)


def tile_segments(tiles):
    """Deflated (non-final) segments of the JSON for one ``{name: tile}`` dict."""
    blobs = []
    parts = _split_blobs(_json(_swap_tiles(tiles, blobs)), blobs) or [(_json(tiles).encode('ascii'), False)]
    return [(data, _deflate(data, blob=blob)) for data, blob in parts]


def _render_body(entry, images):
    """Gzip body of a view with tiles; equals gzip_json of the rendered result.

    Tiles render and compress on the pool while this thread encodes and
    compresses the rest of the body, so neither waits for the other.
    """
    result = entry['result']
    mode, reference_input = result['mode'], result['reference_input']
    conjugate = [mode == 'cross' and e['packet_idx'] > reference_input for e in result['inputs']]
    max_channels = None if result.get('native_resolution', False) else 128

    def render(k):
        tiles = antenna_tiles(entry['z'], entry['t'], k, conjugate[k], mode, images, max_channels)
        return tiles, {key: tile_segments(value) for key, value in tiles.items()}

    panels, slots, skeleton = result['panels'], [], []
    for k, panel in enumerate(panels):
        names = {}
        for key in ('images', 'power_images'):
            names[key] = f'{_SLOT}{len(slots):06d}'
            slots.append((k, key))
        skeleton.append(dict(panel, **names))
    with stage('array_tiles'):  # render wall time; JSON and gzip below overlap it
        pending = submit_ordered('array', render, range(len(panels)))
        try:
            with stage('array_json'):
                pieces = ''.join(_json_chunks(dict(result, panels=skeleton))).split('"' + _SLOT)
            texts = None
            if (len(pieces) == len(slots) + 1
                    and all(piece[:7] == f'{n:06d}"' for n, piece in enumerate(pieces[1:]))):
                texts = [pieces[0]] + [piece[7:] for piece in pieces[1:]]
                with stage('array_gzip'):
                    head = [_text_segments(text.encode('ascii'), last=n == len(texts)-1)
                            for n, text in enumerate(texts)]
            rendered = pending.results()
        except BaseException:
            pending.cancel()
            raise
    if texts is None:  # Placeholder text occurs in the data.
        return gzip_json(dict(result, panels=[dict(p, **tiles) for p, (tiles, _) in zip(panels, rendered)]))
    segments = list(head[0])
    for n, (k, key) in enumerate(slots):
        segments += rendered[k][1][key] + head[n+1]
    return gzip_member(segments)


def body_name(images, spectra, matrix='all'):
    """Cache name of an encoded body: the image view, then what it leaves out."""
    return images if spectra == matrix == 'all' else f'{images}:{spectra}:{matrix}'


def without_spectra(result):
    """The snapshot with every panel's spectra left out (strip views draw none)."""
    return dict(result, panels=[dict(p, spectra={}) for p in result['panels']])


def coded_spectra(result, quantity):
    """The snapshot with one quantity's spectra, every channel, as fixed steps
    (spectrum_codes); ``spectrum_codes`` holds the scale all panels share."""
    from .spectrum_codes import quantity_text
    panels = result['panels']
    kinds = [kind for kind in ('latest', 'mean') if panels[0]['spectra'][quantity][kind]]
    rows = [p['spectra'][quantity][kind] for p in panels for kind in kinds]
    # In cross mode the reference panel is an auto; it shares the crosses' scale.
    scale, texts = quantity_text(rows, quantity, result['mode'] == 'auto')
    coded = iter(texts)
    return dict(result, spectrum_codes=scale,
                panels=[dict(p, spectra={quantity: {kind: next(coded) for kind in kinds}}) for p in panels])


@profiled('array_encode')
def snapshot_body(entry, images, spectra='all', matrix='all'):
    """Render one selected view without rereading or changing the numerical data."""
    if images not in IMAGE_VIEWS:
        raise HTTPException(400, 'Unknown array image view')
    name = body_name(images, spectra, matrix)
    bodies = entry['bodies']
    with _CACHE_LOCK:
        if name in bodies:
            bodies.move_to_end(name)
            return bodies[name]
    if images == 'none':
        result = entry['result']
        if matrix == 'none':
            result = {k: v for k, v in result.items() if k != 'matrix'}
        if spectra != 'all':
            result = without_spectra(result) if spectra == 'none' else coded_spectra(result, spectra)
        body = gzip_json(result)
    else:
        body = _render_body(entry, images)
    with _CACHE_LOCK:
        bodies[name] = body
        # Bound encoded variants as well as numerical cubes. The requested body
        # survives eviction even if it alone exceeds the normal variant budget.
        while len(bodies) > 1 and sum(map(len, bodies.values())) > 32_000_000:
            bodies.popitem(last=False)
    return body


def single_flight(key, compute):
    """``compute()`` once per key at a time; concurrent callers share its result or error.

    The owner publishes any cache entry inside ``compute`` before the flight
    ends, so a later caller finds either the flight or the cached value.
    """
    with _CACHE_LOCK:
        flight = _FLIGHTS.get(key)
        owner = flight is None
        if owner:
            flight = _FLIGHTS[key] = Future()
    if not owner:
        count('coalesced_snapshots')
        return flight.result()
    try:
        value = compute()
    except BaseException as exc:
        with _CACHE_LOCK:
            _FLIGHTS.pop(key, None)
        flight.set_exception(exc)
        raise
    with _CACHE_LOCK:
        _FLIGHTS.pop(key, None)
    flight.set_result(value)
    return value


def load_window(vstore, req, t0, t1, layout, rows, previous=None, identities=None):
    """Reuse an unchanged published prefix; reread only its changed/new suffix.

    ``identities`` optionally gives ``manifest_identity`` of each row, in order.
    """
    from .science import load_selection
    from .vis import _shard_meta_times
    times = np.array(sorted(t for r in rows for t in _shard_meta_times(r) if t0 <= t <= t1))
    if previous is not None and len(times) >= 2 and times[0] >= previous['t'][0]:
        old_ids = previous['row_ids']
        if identities is None:
            identities = [manifest_identity(r) for r in rows]
        changed = [t for r, identity in zip(rows, identities) if identity not in old_ids
                   for t in _shard_meta_times(r) if t0 <= t <= t1]
        cutoff = min(min(changed), times[-2]) if changed else t1+1
        keep = (previous['t'] >= t0) & (previous['t'] < cutoff) & np.isin(previous['t'], times)
        if keep.any():
            index = np.flatnonzero(keep)
            if changed and index[-1] - index[0] + 1 == len(index):
                # A contiguous prefix stays a view; the concatenation is its only copy.
                z = previous['z'][index[0]:index[-1]+1]
            else:
                z = previous['z'][keep]
            t, f = previous['t'][keep], previous['f']
            if changed:
                tail_rows = [r for r in rows if r['t1'] >= cutoff]
                try:
                    tail, tt, ff, _, _ = load_selection(vstore, req, cutoff, t1, layout, tail_rows)
                except HTTPException:
                    return load_selection(vstore, req, t0, t1, layout, rows)
                if not np.array_equal(f, ff):
                    return load_selection(vstore, req, t0, t1, layout, rows)
                z, t = np.concatenate((z, tail)), np.concatenate((t, tt))
            if np.array_equal(t, times):
                evidence = [dict(id=r.get('id'), path=r.get('path'), t0=r['t0'],
                                 t1=r['t1'], obs=(r.get('meta') or {}).get('obs')) for r in rows]
                return z, t, f, evidence, 0
    return load_selection(vstore, req, t0, t1, layout, rows)


@profiled('snapshot')
def snapshot(settings, reader, *, hours=24., reference_input=8, mode='auto', reference='raw',
             fmin=390.625, fmax=484.375, images='all', resolution='avg8', statistic='mean', spectra='all', matrix='all'):
    """With ``images='none'``, ``spectra='none'`` leaves every panel's spectra out
    of the reply, a quantity name keeps only that one, as fixed steps, and
    ``matrix='none'`` leaves out the matrix; the other fields are those of the
    full reply."""
    from .science import UNKNOWN_POSITIONS, geometry, select_layout, station_order, bounded_rows, load_selection
    if resolution not in ('full','avg8') or statistic not in ('latest','mean'):
        raise HTTPException(400, 'Choose native or averaged cache and latest or mean spectrum')
    if spectra not in ('all', 'none', *QUANTITIES) or matrix not in ('all', 'none'):
        raise HTTPException(400, 'Choose spectra=all|none|real|imag|amp|phase and matrix=all|none')
    if images != 'none' and not spectra == matrix == 'all':
        raise HTTPException(400, 'A reply with fewer spectra or no matrix needs images=none')
    stream = STREAM_FULL if resolution == 'full' else STREAM_AVG8
    if mode not in ('auto','cross') or reference not in vis_ops.FRINGE_REFERENCES or images not in IMAGE_VIEWS:
        raise HTTPException(400, 'Unknown visibility mode or reference')
    if not np.isfinite([hours,fmin,fmax]).all() or not .1 <= hours <= 24 or not 0 < fmin < fmax < 1000:
        raise HTTPException(400, 'Choose 0.1–24 hours and increasing frequency bounds')
    clause, args = rowmap.epoch_sql(settings)
    latest = reader.query('SELECT MAX(t1) AS t FROM shards WHERE stream=?' + clause, (stream, *args))
    if not latest or latest[0]['t'] is None:
        raise HTTPException(404, f'No {stream} visibility cache available')
    t1 = float(latest[0]['t'])
    # A rolling window starts at the newest layout change inside it.
    from .science import rolling_note, rolling_start
    t0 = rolling_start(t1-hours*3600, t1)
    layout = select_layout(t0,t1)
    inputs, _ = geometry(layout['path'])
    known = [i for i in inputs if i['position_enu_m'] is not None]
    if known and len(known) < len(inputs) and not layout.get('provisional'):
        raise HTTPException(409, 'Wired antenna has no position in the dated layout')
    if not known and reference != 'raw':
        raise HTTPException(409, UNKNOWN_POSITIONS)
    # Fringe-stopping leaves out inputs without an antenna position.
    inputs = station_order(inputs if reference == 'raw' else known)
    membership = beamforming_membership(settings, reader, inputs)
    inputs = [dict(a, beamforming=a['packet_idx'] in membership['inputs']
                   if membership['status'] == 'complete' else None) for a in inputs]
    if not 1 <= len(inputs) <= MAX_ARRAY_INPUTS or reference_input not in {i['packet_idx'] for i in inputs}:
        raise HTTPException(400, 'Reference must be a wired antenna in the selected layout')
    pairs = [(i['packet_idx'],i['packet_idx']) if mode=='auto' else tuple(sorted((i['packet_idx'],reference_input))) for i in inputs]
    vstore = VisStore(settings,reader)
    # Many inputs at native resolution: keep the newest integrations that fit.
    from .science import fit_window
    asked = t0
    latest_only = images == "none" and statistic == "latest"
    # The latest spectrum reads two integrations, so the window budget does not apply.
    budget = 10**12 if latest_only else SNAPSHOT_CELLS
    t0 = fit_window(vstore, stream, t0, t1, len(pairs), max_cells=budget)
    rows = bounded_rows(vstore,stream,t0,t1,pairs,max_cells=budget)
    from .vis import _shard_meta_times
    saved_times = sorted(t for r in rows for t in _shard_meta_times(r) if t0 <= t <= t1)
    if not saved_times:
        raise HTTPException(404, 'No saved visibility data in this interval')
    layout_identity = tuple((i['packet_idx'],i['antenna'],i['station'],i.get('snap'),i.get('slot'),i.get('adc'),*(i['position_enu_m'] or ())) for i in inputs)
    identities = [manifest_identity(r) for r in rows]
    key = (str(settings.store_root),layout['id'],layout_identity,reference_input,mode,reference,hours,t0,fmin,fmax,resolution,statistic,latest_only,
           json.dumps(membership, sort_keys=True),
           tuple(identities))
    # Warm views and small latest-spectrum reads must not queue behind a cold
    # full-day waterfall. Keep cache bookkeeping separate from expensive work.
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        body = cached['bodies'].get(body_name(images, spectra, matrix)) if cached is not None else None
        if body is not None:
            _CACHE.move_to_end(key)
            return body

    clipped = rolling_note(t1-hours*3600, asked, t1, first=saved_times[0])
    shortened = clipped if t0 <= asked else (
        f'Window shortened to the newest {(t1 - t0) / 3600:.1f} h: {len(inputs)} inputs at native '
        f'resolution exceed the read budget for {hours:g} h. Choose a shorter window or fewer inputs for more.')

    def build():
        return _build_entry(settings, vstore, key, layout, inputs, membership, pairs, rows, identities,
                            saved_times, stream, t0, t1, hours, reference_input, mode, reference,
                            fmin, fmax, resolution, statistic, latest_only, window_note=shortened)

    # One numerical read per key; identical concurrent requests wait for it.
    entry = cached if cached is not None else single_flight(('entry', key), build)

    def render():
        if images == 'none':
            return snapshot_body(entry, images, spectra, matrix)
        # Rendering is outside the read lock; a bounded number of views at once.
        with _RENDERS:
            return snapshot_body(entry, images)

    return single_flight(('body', key, body_name(images, spectra, matrix)), render)


def _build_entry(settings, vstore, key, layout, inputs, membership, pairs, rows, identities,
                 saved_times, stream, t0, t1, hours, reference_input, mode, reference,
                 fmin, fmax, resolution, statistic, latest_only, window_note=None):
    """Read, transform and cache one snapshot's numerical result (no images)."""
    with (_LATEST_LOCK if latest_only else _LOCK):
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
            previous = next((e for k,e in reversed(_CACHE.items()) if k[:-1] == key[:-1]), None)
        if cached is not None:
            return cached
        req = SimpleNamespace(pairs=pairs,reference=reference,resolution=resolution,fmin=fmin,fmax=fmax)
        start = saved_times[-2] if latest_only and len(saved_times)>1 else t0
        read = [(r, identity) for r, identity in zip(rows, identities) if r['t1'] >= start]
        read_rows = [r for r, _ in read]
        read_ids = [identity for _, identity in read]
        with stage('array_window'):
            z,t,f,evidence,_ = load_window(vstore,req,start,t1,layout,read_rows,previous,read_ids)
        with stage('array_spectra'):
            panels = make_panels(z,t,f,inputs,pairs,reference_input,mode,images='none')
        if start > t0:
            for panel in panels:
                for values in panel['spectra'].values():
                    values['mean'] = []  # A latest-only read cannot supply the window mean.
        # All-pairs summary uses only the newest integration, not the history cube.
        ids = sorted(i['packet_idx'] for i in inputs)
        matrix_pairs = [(i,j) for k,i in enumerate(ids) for j in ids[k:]]
        # load_selection needs two integrations; series directly for the one-sample matrix.
        mz,mt,mf,_ = vstore.series(stream,t[-1],t[-1],matrix_pairs,allow_full_fallback=False,rows=rows)
        if len(mt) != 1 or mt[0] != t[-1]:
            raise HTTPException(409, 'Latest integration changed during read; refresh the snapshot')
        mask = (mf>=fmin)&(mf<=fmax)
        mz = mz[:,:,mask]
        if reference != 'raw':
            from .vis import input_positions
            pos=input_positions(layout['path']); rank={p:k for k,p in enumerate(ids)}
            mz=vis_ops.fringe_stop_source(reference,mz,mf[mask],np.array([pos[p] for p in ids]),
                                     [(rank[i],rank[j]) for i,j in matrix_pairs],mt)
        from .science import ALL_WIRED, rebuilt_fields
        defaults = [i['packet_idx'] for i in inputs if i['beamforming']]
        extra = rebuilt_fields(settings, layout, reference)
        if extra and not defaults:
            defaults = [i['packet_idx'] for i in inputs]
            extra['selection_note'] = ALL_WIRED
        if window_note:
            extra['window_note'] = window_note
        result = dict(inputs=inputs,default_inputs=defaults,
                      membership=membership, **extra,
                      reference_input=reference_input,mode=mode,reference=reference,panels=panels,
                      # Elevation of a source reference over the window; raw and Sun replies as before.
                      **({} if reference in ('raw','sun') else
                         dict(reference_altitude=reference_altitude(reference,float(saved_times[0]),float(t[-1])))),
                      freq_mhz=f.tolist(),t0=float(saved_times[0]),t1=float(t[-1]),samples=len(saved_times),integration_s=DT_S,
                      native_resolution=resolution=='full', channel_width_mhz=float(abs(f[1]-f[0])),
                      preview_channel_width_mhz=float(abs(f[1]-f[0]))*(1 if resolution=='full' else int(np.ceil(len(f)/128))),
                      preview_channels=len(f) if resolution=='full' else int(np.ceil(len(f)/int(np.ceil(len(f)/128)))),
                      matrix=matrix_values(mz[-1],matrix_pairs,inputs),
                      selection=dict(hours=hours,reference_input=reference_input,mode=mode,reference=reference,fmin=fmin,fmax=fmax,resolution=resolution,statistic=statistic),
                      provenance=dict(layout=layout,stream=stream,source_shards=evidence,
                                      spectrum='Latest integration or explicitly selected window mean',
                                      amplitude='Mean magnitude; no channel-mean normalization',
                                      phase='Angle of complex value/mean; exact zero is undefined',
                                      previews=('Every native channel and integration retained' if resolution=='full' else 'Frequency-only reduction to at most 128 channels; every time integration retained'),
                                      baseline_convention='V(target, reference); reversed stored pairs are conjugated',
                      membership=membership))
        entry = dict(result=result, z=z, t=t, f=f, row_ids=set(read_ids), bodies=OrderedDict())
        with _CACHE_LOCK:
            _CACHE[key] = entry
            while len(_CACHE)>1 and (len(_CACHE)>4 or sum(e['z'].nbytes for e in _CACHE.values())>512_000_000):
                _CACHE.popitem(last=False)
        return entry


def saved_span(settings, reader):
    """MIN(t0)/MAX(t1) of usable full-resolution shards (rowmap.epoch_sql); 404 when none."""
    clause, args = rowmap.epoch_sql(settings)
    row = reader.query('SELECT MIN(t0) AS start, MAX(t1) AS end FROM shards WHERE stream=?' + clause,
                       (STREAM_FULL, *args))[0]
    if row['end'] is None:
        raise HTTPException(404, 'No saved visibility history available')
    return row


def template_start(settings, oldest, retained, end):
    """Oldest stamp a night template or fit window may use: retained data
    from the origin (``rowmap.index_ts``) on."""
    return max(oldest, retained, rowmap.index_floor(settings))


def refuse_before_index(settings, explicit, end):
    """409 for an explicit template window that starts before the origin."""
    if explicit is not None and explicit[0] < rowmap.index_floor(settings):
        raise HTTPException(409, rowmap.rebuild_refusal(settings))


def night_template_choice(settings, reader, inputs, end, night, estimator='mean'):
    """night_mean.choose for the pair route: ``night`` is 'auto' or 'start,end'."""
    from . import night_mean
    from .visibility_playback import retained_boundary
    row = saved_span(settings, reader)
    start = template_start(settings, float(row['start']), retained_boundary(settings, STREAM_FULL), end)
    explicit = None if night == 'auto' else night_mean.parse_window(night)
    refuse_before_index(settings, explicit, end)
    return night_mean.choose(VisStore(settings, reader).shards, STREAM_FULL, inputs, min(end, float(row['end'])),
                             start, explicit, night_mean.parse_estimator(estimator))


def night_templates(settings, reader, template, pairs):
    """{stored cross pair: template} of a chosen window, shared with the strips
    (night_mean.TEMPLATES); rows read through ROW_CACHE without admitting them."""
    from pathlib import Path
    from . import night_mean
    from .visibility_cache import ROW_CACHE, ReadThrough
    window = template['window']
    base = (str(Path(settings.db_path).resolve()), STREAM_FULL, window, template['digest'], template['estimator'])
    need = night_mean.minimum(window)
    vstore = VisStore(settings, reader)

    def read(batch):
        try:
            z, t, _, _ = vstore.series(STREAM_FULL, window[0], window[1], batch, allow_full_fallback=False,
                                       rows=template['rows'], row_cache=ReadThrough(ROW_CACHE))
        except Exception as exc:
            raise HTTPException(410, 'Saved integrations of the night template window are no longer retained; reload') from exc
        if not len(t):
            raise HTTPException(410, 'Saved integrations of the night template window are no longer retained; reload')
        values = night_mean.estimate(z, need, template['estimator'])
        return {p: values[k] for k, p in enumerate(batch)}
    return night_mean.TEMPLATES.get(base, list(pairs), read)


def delay_fit_choice(settings, reader, source, end, model, inputs):
    """delay_model.choose for the pair route: the fit window around a ``source`` transit ending by ``end``."""
    from . import delay_model
    from .visibility_playback import retained_boundary
    row = saved_span(settings, reader)
    start = template_start(settings, float(row['start']), retained_boundary(settings, STREAM_FULL), end)
    return delay_model.choose(VisStore(settings, reader).shards, STREAM_FULL, source, min(end, float(row['end'])),
                              start, delay_model.parse_model(model), inputs)


def delay_fits(settings, reader, fit, reference, positions, night, pairs):
    """{stored cross pair: delay_model.Fit} of a chosen fit window, shared with
    the strips (delay_model.FITS); rows read through ROW_CACHE without admitting them."""
    from pathlib import Path
    from . import delay_model, night_mean
    from .visibility_cache import ROW_CACHE, ReadThrough
    window = fit['window']
    identity = (night['window'], night['digest'], night['estimator']) if night is not None else None
    base = (str(Path(settings.db_path).resolve()), STREAM_FULL, fit['model'], window, fit['digest'], reference,
            delay_model.positions_digest(positions), identity)
    vstore = VisStore(settings, reader)

    def read(batch):
        try:
            z, t, f, _ = vstore.series(STREAM_FULL, window[0], window[1], batch, allow_full_fallback=False,
                                       rows=fit['rows'], row_cache=ReadThrough(ROW_CACHE))
        except Exception as exc:
            raise HTTPException(410, delay_model.GONE) from exc
        if not len(t):
            raise HTTPException(410, delay_model.GONE)
        templates = night_templates(settings, reader, night, batch) if night is not None else None
        return delay_model.fit(z, t, f, batch, fit['model'], reference, positions, templates, night_mean.minimum(window))
    return delay_model.FITS.get(base, list(pairs), read)


@profiled('pair_snapshot')
def pair_snapshot(settings, reader, *, pairs, t0, t1, quantity='amp', reference='raw',
                  fmin=390.625, fmax=484.375, resolution='avg8', night=None, delay=None):
    """One bounded batch of dynamic spectra, in caller's V(row, column) order.

    Pin all batches to the overview's actual integration endpoints. Keep the
    existing cell budget and serialize reads with the overview, so loading a
    triangle does not materialize an unbounded all-baseline history cube.
    ``night``: a night_mean.choose window whose template is subtracted from
    the cross pairs (native only), before Sun fringe-stopping. ``delay``: a
    delay_model.choose fit window whose delay model is removed from the cross
    pairs after fringe-stopping (native only, with a fringe-stop source).
    """
    from .science import geometry, placed, require_positions, select_layout, bounded_rows, load_selection
    if resolution not in ('full','avg8'):
        raise HTTPException(400, 'Unknown resolution')
    stream = STREAM_FULL if resolution == 'full' else STREAM_AVG8
    if (quantity not in ('amp', 'real', 'imag', 'phase') or reference not in vis_ops.FRINGE_REFERENCES
            or not np.isfinite([t0, t1, fmin, fmax]).all()
            or not 0 < t1-t0 <= 86400 or not 0 < fmin < fmax < 1000):
        raise HTTPException(400, 'Choose a supported quantity/reference, at most 24 hours and increasing MHz bounds')
    if (not 1 <= len(pairs) <= PAIR_BATCH_SIZE or any(len(p) != 2 for p in pairs)
            or len({tuple(sorted(p)) for p in pairs}) != len(pairs)):
        raise HTTPException(400, 'Choose 1–16 distinct baseline pairs per batch')
    if night is not None and resolution != 'full':
        raise HTTPException(400, 'The night template applies to native resolution only')
    if delay is not None and (resolution != 'full' or reference == 'raw'):
        raise HTTPException(400, 'The delay model applies to native resolution with a fringe-stop source only')
    layout = select_layout(t0, t1)
    if night is not None:
        from . import night_mean
        night_mean.check_layout(night['window'], t0, t1)
    if delay is not None:
        from . import delay_model
        delay_model.check_layout(delay['window'], t0, t1)
    inputs, _ = geometry(layout['path'])
    wired = set(placed(inputs))
    if any(i not in wired for p in pairs for i in p):
        raise HTTPException(400, 'Each packet must be wired in the selected dated layout')
    if reference != 'raw':
        require_positions({i['packet_idx']: i['position_enu_m'] for i in inputs}, {i for p in pairs for i in p})
    stored = [tuple(sorted(p)) for p in pairs]
    vstore = VisStore(settings, reader)
    rows = bounded_rows(vstore, stream, t0, t1, stored, max_cells=64_000_000)
    identity = tuple((i['packet_idx'], *i['position_enu_m']) for i in inputs if i['position_enu_m'] is not None)
    key = (str(settings.store_root), layout['id'], identity, tuple(map(tuple, pairs)), t0, t1,
           quantity, reference, fmin, fmax, resolution, tuple(manifest_identity(r) for r in rows))
    if night is not None:
        key += (night['window'], night['digest'], night['estimator'])
    if delay is not None:
        # The inputs too: the reply's delay (unrecorded) is the whole matrix's.
        key += ('delay', delay['model'], delay['window'], delay['digest'], tuple(delay['inputs']))
    fitted = {}
    with _LOCK:
        if key in _PAIR_CACHE:
            _PAIR_CACHE.move_to_end(key)
            return _PAIR_CACHE[key]
        # With a night template or a delay model the reference is applied here, after the subtraction, below.
        manual = night is not None or delay is not None
        req = SimpleNamespace(pairs=stored, reference='raw' if manual else reference, resolution=resolution,
                              fmin=fmin, fmax=fmax)
        z, t, f, evidence, _ = load_selection(vstore, req, t0, t1, layout, rows)
        if not np.allclose([t[0], t[-1]], [t0, t1], rtol=0, atol=.001):
            raise HTTPException(409, 'Snapshot endpoints unavailable; refresh the array')
        if manual:
            from . import delay_model, night_mean
            from .visibility_playback import row_axes
            crosses = [p for p in stored if p[0] != p[1]]
            masks = {}  # stored channels of each window's shards that z holds
            for chosen, rule in ((night, night_mean), (delay, delay_model)):
                if chosen is None:
                    continue
                nchan, top, bw, _ = row_axes(chosen['rows'], 'full', settings.store_root, *chosen['window'])
                full = top - np.arange(nchan, dtype=np.float64) * bw
                masks[rule] = (full >= fmin) & (full <= fmax)
                if not np.array_equal(full[masks[rule]], f):
                    raise HTTPException(422, f'{rule.UNAVAILABLE}: {rule.OTHER_CHANNELS}')
            if night is not None:
                z = night_mean.subtract(z, stored, night_templates(settings, reader, night, crosses), masks[night_mean])
            if reference != 'raw':
                from .vis import input_positions
                pos = input_positions(layout['path'])
                used = sorted({i for p in stored for i in p})
                rank = {p: k for k, p in enumerate(used)}
                z = vis_ops.fringe_stop_source(reference, z, f, np.asarray([pos[i] for i in used]), [(rank[i], rank[j]) for i, j in stored], t)
            if delay is not None:
                fitted = delay_fits(settings, reader, delay, reference, input_positions(layout['path']), night, crosses)
                z = delay_model.apply(z, stored, fitted, masks[delay_model])
            z = np.asarray(z, dtype=np.complex64)
        previews = preview_value(z, None if resolution=='full' else 128, quantity)

        def tile(k):
            i, j = pairs[k]
            values = -previews[:, k] if i > j and quantity in ('imag', 'phase') else previews[:, k]
            return image_tile(values, t, quantity)

        tiles = ordered_map('array', tile, range(len(pairs)))
        panels = []
        for k, (i, j) in enumerate(pairs):
            panels.append(dict(pair=[i, j], stored_pair=list(stored[k]), tile=tiles[k],
                               valid_fraction=float(np.mean(np.isfinite(z[:, k])))))
        result = dict(panels=panels, quantity=quantity, reference=reference,
                      t0=float(t[0]), t1=float(t[-1]), freq_mhz=f.tolist(), samples=len(t),
                      **({'night': night['public']} if night is not None else {}),
                      **({'delay': dict(delay['public'], baselines=delay_model.baselines(fitted))} if delay is not None else {}),
                      provenance=dict(layout=layout, stream=stream, source_shards=evidence,
                                      baseline_convention='V(row, column); reversed stored pairs are conjugated',
                                      previews=('Every native channel and integration retained' if resolution=='full' else 'Frequency-only reduction to at most 128 channels; every integration retained')))
        body = gzip_json(result)
        _PAIR_CACHE[key] = body
        while len(_PAIR_CACHE) > 24 or sum(map(len, _PAIR_CACHE.values())) > 64_000_000:
            _PAIR_CACHE.popitem(last=False)
        return body


# The snapshot the Visibilities page opens with (frontend visSelection.ts).
OPENING_VIEW = dict(resolution='full', statistic='latest', mode='auto', reference='raw', reference_input=8,
                    hours=24., fmin=390.625, fmax=484.375, images='none', spectra='real', matrix='none')


# What a click on Cross-correlations asks for next.
CROSS_VIEW = dict(OPENING_VIEW, mode='cross', spectra='none')


def level_offsets(power, placed):
    """Signal level of each input (dB) against the median antenna input.

    ``power``: autocorrelation power, inputs by channels. The median over the
    ``placed`` rows is taken in each channel, so the bandpass drops out, and an
    input's level is its median difference over the band. None: no power in
    half of the channels or more.
    """
    db = np.full(power.shape, np.nan)
    good = np.isfinite(power) & (power > 0)
    db[good] = 10 * np.log10(power[good])
    if not np.any(placed):
        return [None] * len(db)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)  # channels and inputs without power
        off = db - np.nanmedian(db[placed], axis=0)
        level = np.nanmedian(off, axis=1)
    enough = np.isfinite(off).sum(axis=1) * 2 > db.shape[1]
    return [round(float(v), 1) if ok else None for v, ok in zip(level, enough)]


def signal_levels(settings, reader):
    """Level of every correlated input in the newest saved integration."""
    from .science import geometry, select_layout
    clause, args = rowmap.epoch_sql(settings)
    newest = reader.query('SELECT MAX(t1) AS t FROM shards WHERE stream=?' + clause, (STREAM_FULL, *args))
    if not newest or newest[0]['t'] is None:
        raise HTTPException(404, f'No {STREAM_FULL} visibility cache available')
    t = float(newest[0]['t'])
    layout = select_layout(t, t)
    inputs, _ = geometry(layout['path'])
    ids = [i['packet_idx'] for i in inputs]
    # An input of a provisional layout without a position has no antenna.
    placed = np.array([i['position_enu_m'] is not None or not i.get('provisional') for i in inputs])
    key = (str(settings.store_root), layout['id'], t, tuple(ids), tuple(placed))

    def compute():
        z, stamps, _, _ = VisStore(settings, reader).series(
            STREAM_FULL, t, t, [(p, p) for p in ids], allow_full_fallback=False)
        if not len(stamps):
            raise HTTPException(404, 'No saved visibility data in this interval')
        reply = dict(t=float(stamps[-1]), limit_db=LEVEL_LIMIT_DB,
                     levels={str(p): v for p, v in zip(ids, level_offsets(z[-1].real, placed))})
        with _CACHE_LOCK:
            _LEVELS.clear()
            _LEVELS[key] = reply
        return reply

    with _CACHE_LOCK:
        held = _LEVELS.get(key)
    return held if held is not None else single_flight(('levels', key), compute)


def register_routes(router,settings,reader):
    def opening_view():
        """The gzipped snapshot the Visibilities page opens with."""
        return snapshot(settings, reader, **OPENING_VIEW)

    def prepare():
        """Compute the opening views of the newest integration before anyone asks for them."""
        try:
            opening_view()
            snapshot(settings, reader, **CROSS_VIEW)
        except HTTPException as exc:
            if exc.status_code != 404:  # 404: no visibilities saved yet
                raise

    router.opening_view, router.prepare_opening_view = opening_view, prepare
    @router.get('/array/levels')
    def array_levels():
        return signal_levels(settings, reader)

    @router.get('/array/hover')
    def array_hover(id: str):
        return hover_store.response(id)

    @router.get('/array/pairs')
    def array_pairs(pairs: str, t0: float, t1: float, quantity: str = 'amp', reference: str = 'raw',
                    fmin: float = 390.625, fmax: float = 484.375, resolution: str = 'avg8',
                    night: str | None = None, night_inputs: str | None = None, night_estimator: str | None = None,
                    delay_model: str | None = None, delay_inputs: str | None = None):
        try:
            if len(pairs) > 256 or len(night_inputs or '') > 160 or len(delay_inputs or '') > 160:
                raise ValueError()
            parsed = [tuple(map(int, p.split(':'))) for p in pairs.split(',')]
            night_set = sorted({int(s) for s in night_inputs.split(',')}) if night_inputs else None
            delay_set = sorted({int(s) for s in delay_inputs.split(',')}) if delay_inputs else None
        except ValueError:
            raise HTTPException(400, 'Use comma-separated row:column packet pairs')
        template = None
        if night is None and (night_inputs or night_estimator is not None):
            raise HTTPException(400, 'night_estimator and night_inputs need night')
        if night is not None:
            used = {i for p in parsed for i in p}
            night_set = night_set or sorted(used)
            if not used <= set(night_set) or len(night_set) > 48:
                raise HTTPException(400, 'Night template antennas must include every antenna of the pairs')
            # The window is chosen once per request from the snapshot end; every batch of one matrix gets the same.
            template = night_template_choice(settings, reader, night_set, t1, night, night_estimator or 'mean')
        fit = None
        from . import delay_model as delay_models
        model = delay_models.requested(delay_model)
        if model is None and delay_set:
            raise HTTPException(400, 'delay_inputs needs delay_model')
        if model is not None:
            if reference not in vis_ops.FRINGE_REFERENCES or not np.isfinite(t1):
                raise HTTPException(400, 'Choose a supported quantity/reference, at most 24 hours and increasing MHz bounds')
            if reference == 'raw':
                raise HTTPException(400, delay_models.NEEDS_SOURCE)
            used = {i for p in parsed for i in p}
            delay_set = delay_set or sorted(used)
            if not used <= set(delay_set) or len(delay_set) > 48:
                raise HTTPException(400, 'Delay model antennas must include every antenna of the pairs')
            # One fit window per request from the snapshot end, as the strip tables choose it.
            fit = delay_fit_choice(settings, reader, reference, t1, model, delay_set)
        body = pair_snapshot(settings, reader, pairs=parsed, t0=t0, t1=t1, quantity=quantity,
                             reference=reference, fmin=fmin, fmax=fmax, resolution=resolution, night=template, delay=fit)
        return Response(body, media_type='application/json', headers={'Content-Encoding': 'gzip', 'Cache-Control': 'no-cache'})

    @router.get('/array')
    def array(hours:float=24, reference_input:int=8, mode:str='auto', reference:str='raw',
              fmin:float=390.625, fmax:float=484.375, images:str='all', resolution:str='avg8', statistic:str='mean',
              spectra:str='all', matrix:str='all'):
        body=snapshot(settings,reader,hours=hours,reference_input=reference_input,mode=mode,
                      reference=reference,fmin=fmin,fmax=fmax,images=images,resolution=resolution,statistic=statistic,
                      spectra=spectra,matrix=matrix)
        return Response(body,media_type='application/json',headers={'Content-Encoding':'gzip','Cache-Control':'no-cache'})
