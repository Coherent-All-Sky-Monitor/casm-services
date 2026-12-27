"""Delay model on a running instance: residual phase scatter before and after, and request cost.

Read-only; run against your own instance (never the production workspace).
For cross pairs to --reference-input, fringe-stopped toward --source, reads the
float32 (format 1) Real and Imag strips of the last 24 h with the delay model
off, linear and per-channel phasor, and prints per baseline the residual phase
over the fit window the server chose: the angle of each channel's complex time
mean, its RMS over channels, and the median per-integration RMS. 420-430 MHz is
left out of the statistics. Also prints the cold and warm cost of one table and
one strip, and the fit window and Sun elevation the table names.

    python scripts/check_delay_model.py --url http://127.0.0.1:8088 [--inputs 9,18,44] [--source sun] [--out FILE]
"""
import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_night_mean_browser import own  # noqa: E402
from casm_monitor.web.visibility_strips import full_axis  # noqa: E402

MODELS = ('off', 'linear', 'phasor')
BAD_BAND = (420., 430.)  # left out of every statistic


def read(url):
    started = time.perf_counter()
    with urllib.request.urlopen(url, timeout=600) as r:
        body = r.read()
    return body, time.perf_counter() - started


def decode(body):
    n = int.from_bytes(body[:4], 'little')
    meta = json.loads(body[4:4 + n])
    data = np.frombuffer(body[4 + n:], np.uint8)
    assert meta['code'] == 'f32', meta['code']
    return meta, data.reshape(4, -1).T.copy().view('<f4').reshape(meta['shape'])


def table(base, inputs, reference_input, source, model):
    q = dict(inputs=','.join(map(str, inputs)), mode='cross', reference_input=reference_input, reference=source, hours=24)
    if model != 'off':
        q['delay_model'] = model
    body, seconds = read(f'{base}/api/science/array/strips?{urllib.parse.urlencode(q)}')
    return json.loads(body), seconds


def values(base, m, first, last):
    """Complex V(target, reference) [pair, channel, time] of the table's strips with stamps in [first, last]."""
    out, stamps = [], []
    for c in m['chunks']:
        times = m['times'][c['first']:c['first'] + c['count']]
        if times[-1] < first or times[0] > last:
            continue
        url = base + c['url'].replace(f"format={m['format']}", 'format=1')
        re = decode(read(url + '&encoding=real')[0])[1]
        im = decode(read(url + '&encoding=imag')[0])[1]
        out.append(re.astype(np.float64) + 1j * im)
        stamps += times
    v, t = np.concatenate(out, axis=2), np.asarray(stamps)
    keep = (t >= first) & (t <= last)
    return v[:, :, keep], t[keep]


def rms(a):
    a = a[np.isfinite(a)]
    return float(np.sqrt(np.mean(a ** 2))) if a.size else float('nan')


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8088')
    p.add_argument('--inputs', default='9,18,44')
    p.add_argument('--reference-input', type=int, default=8)
    p.add_argument('--source', default='sun')
    p.add_argument('--out', default='')
    args = p.parse_args()
    base = own(args.url).rstrip('/')
    inputs = [int(s) for s in args.inputs.split(',')]
    result = dict(source=args.source, reference_input=args.reference_input, inputs=inputs, cost={}, baselines={})
    tables = {}
    for model in MODELS:
        m, seconds = table(base, inputs, args.reference_input, args.source, model)
        tables[model] = m
        result['cost'][f'table_{model}_s'] = round(seconds, 3)
    fit = tables['linear']['delay']
    result['fit'] = fit
    # Cost of one strip with the phasor model, cold (its fits computed) and warm.
    last = base + tables['phasor']['chunks'][-1]['url']
    result['cost']['strip_phasor_cold_s'] = round(read(last + '&encoding=phase')[1], 3)
    result['cost']['strip_phasor_warm_s'] = round(read(last + '&encoding=phase')[1], 3)
    freq = np.asarray(full_axis(tables['off'])['freq_mhz'])
    good = ~((freq >= BAD_BAND[0]) & (freq <= BAD_BAND[1]))
    shown = {model: values(base, m, fit['start'], fit['end']) for model, m in tables.items()}
    pairs = tables['off']['pairs']
    for k, pair in enumerate(pairs):
        if pair[0] == pair[1]:
            continue
        row = {}
        for model, (v, t) in shown.items():
            x = v[k][good]
            with np.errstate(invalid='ignore'):
                mean = np.nanmean(x, axis=1)
            row[model] = dict(mean_phase_rms_rad=round(rms(np.angle(mean)), 4),
                              integration_phase_rms_rad=round(float(np.nanmedian([rms(np.angle(x[:, j])) for j in range(x.shape[1])])), 4),
                              channels=int(np.isfinite(mean).sum()), integrations=int(x.shape[1]))
        result['baselines'][f'{pair[0]}x{pair[1]}'] = row
    # Median over baselines of each statistic, per model.
    result['median'] = {model: {s: round(float(np.nanmedian([b[model][s] for b in result['baselines'].values()])), 4)
                                for s in ('mean_phase_rms_rad', 'integration_phase_rms_rad')} for model in MODELS}
    text = json.dumps(result, indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
