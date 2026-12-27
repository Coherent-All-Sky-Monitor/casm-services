"""Linear delay fit with and without 420-430 MHz, per baseline, on a running instance.

Read-only; run against your own instance (never the production workspace).
Reads the strip table with the linear delay model (its fit window and the
server's per-baseline fit, 420-430 MHz left out), then the float32 Real and
Imag strips of the same view without the delay model over that fit window. It
takes each stored pair's time-mean as the server does (night_mean.minimum
finite samples per channel), fits it with delay_model.linear_params over the
channels outside 420-430 MHz and over every finite channel, and prints per
baseline the delay (ns), r_squared and low_quality of both, their difference,
and the server's values as a cross-check.

    python scripts/check_delay_mask.py --url http://127.0.0.1:8088 [--inputs 31,8,9] [--source sun] [--end UNIX_S] [--out FILE]
"""
import argparse
import json
import sys
import urllib.parse
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_delay_model import decode, read  # noqa: E402
from measure_night_mean_browser import own  # noqa: E402
from casm_monitor.web import delay_model, night_mean  # noqa: E402
from casm_monitor.web.visibility_strips import full_axis  # noqa: E402

DEFAULT_INPUTS = '31,8,9,35,25,14,23,22,21,18,44,43,41,39,37'


def table(base, inputs, reference_input, source, end, model=None):
    q = dict(inputs=','.join(map(str, inputs)), mode='cross', reference_input=reference_input, reference=source, hours=24)
    if end:
        q['end'] = end
    if model:
        q['delay_model'] = model
    return json.loads(read(f'{base}/api/science/array/strips?{urllib.parse.urlencode(q)}')[0])


def window_values(base, m, first, last):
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


def summary(p):
    if p is None:
        return None
    return dict(delay_ns=round(p['delay_ns'], 3), r_squared=round(p['r_squared'], 4),
                peak_to_secondary_ratio=round(p['peak_to_secondary_ratio'], 3), low_quality=p['low_quality'],
                at_edge=p['at_edge'], channels=p['channels'])


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8088')
    p.add_argument('--inputs', default=DEFAULT_INPUTS)
    p.add_argument('--reference-input', type=int, default=8)
    p.add_argument('--source', default='sun')
    p.add_argument('--end', default='', help='display window end (Unix s); default the newest data')
    p.add_argument('--out', default='')
    args = p.parse_args()
    base = own(args.url).rstrip('/')
    inputs = [int(s) for s in args.inputs.split(',')]
    linear = table(base, inputs, args.reference_input, args.source, args.end, 'linear')
    off = table(base, inputs, args.reference_input, args.source, args.end)
    fit = linear['delay']
    server = {tuple(b['pair']): b for b in fit['baselines']}
    f = np.asarray(full_axis(off)['freq_mhz'], float)
    v, t = window_values(base, off, fit['start'], fit['end'])
    minimum = night_mean.minimum((fit['start'], fit['end']))
    result = dict(source=args.source, reference_input=args.reference_input, window=[fit['start'], fit['end']],
                  integrations=int(len(t)), minimum=minimum, excluded_mhz=list(delay_model.BAD_BAND), baselines={})
    for k, (a, b) in enumerate(off['pairs']):
        if a == b:
            continue
        x = v[k] if a < b else np.conj(v[k])  # the stored pair (min, max) the server fits
        finite = np.isfinite(x)
        with np.errstate(invalid='ignore'):
            mean = np.where(finite.sum(axis=1) >= minimum, np.nansum(np.where(finite, x, 0), axis=1) / finite.sum(axis=1), np.nan)
        masked = summary(delay_model.linear_params(mean, f))
        whole = summary(delay_model.linear_params(mean, f, np.isfinite(mean)))
        pair = (min(a, b), max(a, b))
        row = dict(masked=masked, whole_band=whole, server=server.get(pair))
        if masked and whole:
            row['delay_change_ns'] = round(whole['delay_ns'] - masked['delay_ns'], 3)
        result['baselines'][f'{pair[0]}x{pair[1]}'] = row
    changes = [abs(r['delay_change_ns']) for r in result['baselines'].values() if 'delay_change_ns' in r]
    result['abs_delay_change_ns'] = dict(median=round(float(np.median(changes)), 3), max=round(float(np.max(changes)), 3)) if changes else None
    result['server_check_max_ns'] = round(max((abs(r['masked']['delay_ns'] - r['server']['delay_ns']) for r in result['baselines'].values()
                                               if r['masked'] and r['server'] and r['server'].get('delay_ns') is not None), default=float('nan')), 3)
    text = json.dumps(result, indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
