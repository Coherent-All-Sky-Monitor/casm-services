"""All pairs (upper-triangle matrix) load and refresh in headless Chromium.

Read-only; run against a separate instance, never the production workspace.

Fresh browser (empty cache) at 1600 x 1200, optional CDP throttling. Opens /vis,
selects cross-correlations, waits 3 s quiet, clicks All pairs and records from
the click: first cell drawn, every cell drawn ("N / N dynamic spectra ready"),
settled (no Updating), wire bytes per kind. Then, with --refresh, waits for the
next snapshot with a new end time and times that refresh the same way.

    python scripts/measure_all_pairs.py --url URL [--rate 1.4] [--latency 80] [--refresh] --out FILE

Also reports strip finish times per 5 s and the main thread's task and script
seconds (Performance.getMetrics) over the first load.
"""
import argparse
import json
import time
import urllib.parse

from playwright.sync_api import sync_playwright

STATE = '''()=>{
  const s=document.querySelector('.matrix-status')?.textContent??'';
  const m=/(\\d+) \\/ (\\d+) dynamic spectra ready/.exec(s);
  const cells=[...document.querySelectorAll('.pair-dynamics td button')];
  const drawn=cells.filter(b=>{const c=b.querySelector('canvas,img');return !!c;}).length;
  let shaded=0,full=0;
  for(const b of cells){const c=b.querySelector('canvas');if(!c||!c.width)continue;
    const d=c.getContext('2d').getImageData(0,c.height>>1,c.width,1).data;let any=false;
    for(let i=0;i<d.length;i+=4)if(d[i]===206&&d[i+1]===211&&d[i+2]===218){any=true;break;}
    if(any)shaded++;else full++;}
  return {status:s,ready:m?+m[1]:null,total:m?+m[2]:null,cells:cells.length,drawn,shaded,full,
    window:document.querySelector('.matrix-window')?.textContent??'',busy:document.querySelector('.array-results')?.getAttribute('aria-busy')};
}'''


def kind(url):
    if '/array/pairs?' in url:
        return 'pairs'
    if '/array/strip?' in url:
        return 'strips'
    if '/array/strips?' in url:
        return 'tables'
    if '/api/science/array?' in url:
        return 'snapshot'
    return 'other'


class Wire:
    def __init__(self, cdp):
        self.urls, self.done = {}, []
        cdp.send('Network.enable')
        cdp.on('Network.requestWillBeSent', lambda e: self.urls.__setitem__(e['requestId'], e['request']['url']))
        cdp.on('Network.loadingFinished', lambda e: self.done.append((time.monotonic(), self.urls.get(e['requestId'], ''), e['encodedDataLength'])))

    def since(self, mark):
        out = {}
        for _, url, size in self.done[mark:]:
            k = kind(url)
            out[k] = out.get(k, 0) + size
            out[k + '_n'] = out.get(k + '_n', 0) + 1
        return {k: (round(v / 1e6, 3) if not k.endswith('_n') else v) for k, v in out.items()}


def metrics(cdp):
    m = {x['name']: x['value'] for x in cdp.send('Performance.getMetrics')['metrics']}
    return {k: m[k] for k in ('TaskDuration', 'ScriptDuration', 'LayoutDuration', 'RecalcStyleDuration', 'JSHeapUsedSize')}


def timeline(wire, mark, start):
    t = [round(when - start, 2) for when, url, _ in wire.done[mark:] if kind(url) == 'strips']
    if not t:
        return {}
    bins = {}
    for x in t:
        bins[int(x // 5) * 5] = bins.get(int(x // 5) * 5, 0) + 1
    return dict(first=t[0], last=t[-1], per_5s=bins)


def watch(page, start, timeout, until_window=None):
    marks, log = {}, []
    while time.monotonic() - start < timeout:
        s = page.evaluate(STATE)
        t = round(time.monotonic() - start, 2)
        if until_window and s['window'] == until_window:
            page.wait_for_timeout(250)
            continue
        log.append((t, s['ready'], s['total'], s['drawn'], s['full'], s['status'][-30:]))
        if s['drawn'] and 'first_cell' not in marks:
            marks['first_cell'] = t
        if s['total'] and s['ready'] == s['total'] and 'all_ready' not in marks:
            marks['all_ready'] = t
        if s['cells'] and s['full'] == s['cells'] and 'all_full' not in marks:
            marks['all_full'] = t
        if 'all_ready' in marks and 'Updating' not in s['status'] and 'Loading' not in s['status'] and (s['full'] == s['cells'] or s['full'] == 0):
            marks['settled'] = t
            break
        page.wait_for_timeout(250)
    return marks, log, s


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--url', default='http://127.0.0.1:8074')
    p.add_argument('--rate', type=float, default=0.)
    p.add_argument('--latency', type=float, default=80.)
    p.add_argument('--refresh', action='store_true')
    p.add_argument('--timeout', type=float, default=900.)
    p.add_argument('--out', required=True)
    args = p.parse_args()
    result, errors = dict(args=vars(args)), []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1600, 'height': 1200})
        page = context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        cdp = context.new_cdp_session(page)
        wire = Wire(cdp)
        if args.rate:
            rate = args.rate * 1e6
            cdp.send('Network.emulateNetworkConditions', dict(offline=False, latency=args.latency, downloadThroughput=rate, uploadThroughput=rate))
        page.goto(args.url + '/vis', wait_until='domcontentloaded')
        page.locator('.array-results .antenna-plot').first.wait_for(timeout=120000)
        page.get_by_role('button', name='Cross-correlations', exact=True).click()
        page.wait_for_timeout(1500)
        page.get_by_role('button', name='All pairs', exact=True).click()
        page.wait_for_timeout(200)
        cdp.send('Performance.enable')
        mark, start = len(wire.done), time.monotonic()
        perf0 = metrics(cdp)
        marks, log, s = watch(page, start, args.timeout)
        perf1 = metrics(cdp)
        result['first'] = dict(marks=marks, bytes=wire.since(mark), cells=s['cells'], window=s['window'],
                               strips=timeline(wire, mark, start),
                               main={k: round(perf1[k] - perf0[k], 2) for k in perf0},
                               heap_mb=round(perf1['JSHeapUsedSize'] / 1e6, 1), log=log[::4])
        print(json.dumps({k: v for k, v in result['first'].items() if k != 'log'}), flush=True)
        if args.refresh:
            # Log until a new window is complete: a new integration, then the page's minute refresh.
            window, mark, t_base = s['window'], len(wire.done), time.monotonic()
            log, changed = [], None
            while time.monotonic() - t_base < args.timeout:
                s = page.evaluate(STATE)
                t = round(time.monotonic() - t_base, 2)
                log.append((t, s['ready'], s['total'], s['full'], s['window'][-20:], s['status'][-25:]))
                if s['window'] != window and changed is None:
                    changed = t
                if changed is not None and s['total'] and s['ready'] == s['total'] and 'Updating' not in s['status'] and 'Loading' not in s['status']:
                    break
                page.wait_for_timeout(500)
            snaps = [round(t - t_base, 2) for t, url, _ in wire.done[mark:] if kind(url) == 'snapshot']
            result['refresh'] = dict(window_changed_s=changed, done_s=log[-1][0], snapshot_finishes_s=snaps, bytes=wire.since(mark), log=log)
            print(json.dumps({k: v for k, v in result['refresh'].items() if k != 'log'}), flush=True)
        result['errors'] = errors
        context.close()
        browser.close()
    open(args.out, 'w').write(json.dumps(result, indent=1))


if __name__ == '__main__':
    main()
