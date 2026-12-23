"""All pairs after a change: one antenna added to a drawn matrix, and every wired antenna (24 h).

Read-only; run against a separate instance, never the production workspace.

Fresh headless Chromium per case (empty cache) at 1600 x 1200, optional CDP
throttling, from the default page with cross-correlations selected.

  add      For the antenna first, in the middle and last in matrix order (north
           to south, then west to east) of the beamforming selection: open All
           pairs without it, wait until every cell is ready, select it on the
           layout map and record wire bytes by kind and the time until every
           cell is ready again.
  wired    Select every wired antenna, open All pairs and record the first cell,
           every cell ready, wire bytes and the line above the matrix; then click
           Phase and record the same, with the first coloured strip cell drawn
           without any scroll or resize.

    python scripts/measure_all_pairs_changes.py --url URL --case add|wired [--rate 1.4] --out FILE
"""
import argparse
import json
import time

from playwright.sync_api import sync_playwright

STATE = '''()=>{
  const s=document.querySelector('.matrix-status')?.textContent??'';
  const m=/(\\d+) \\/ (\\d+) dynamic spectra ready/.exec(s);
  const cells=[...document.querySelectorAll('.pair-dynamics td button')];
  let images=0,coloured=0;
  for(const b of cells){
    if(b.querySelector('img'))images++;
    const c=b.querySelector('canvas');if(!c||!c.width)continue;
    const d=c.getContext('2d').getImageData(0,c.height>>1,c.width,1).data;
    for(let i=0;i<d.length;i+=4)if(d[i+3]&&!(d[i]===206&&d[i+1]===211&&d[i+2]===218)){coloured++;break;}
  }
  const heads=[...document.querySelectorAll('.pair-dynamics thead th[scope=col]')].map(th=>th.childNodes[0]?.textContent??'');
  return {status:s,ready:m?+m[1]:null,total:m?+m[2]:null,cells:cells.length,images,coloured,heads,
    note:document.querySelector('.matrix-note')?.textContent??''};
}'''


def kind(url):
    for key, name in (('/array/pairs?', 'pairs'), ('/array/strip?', 'strips'), ('/array/strips?', 'tables'), ('/api/science/array?', 'snapshot')):
        if key in url:
            return name
    return 'other'


class Wire:
    def __init__(self, cdp):
        self.urls, self.done = {}, []
        cdp.send('Network.enable')
        cdp.on('Network.requestWillBeSent', lambda e: self.urls.__setitem__(e['requestId'], e['request']['url']))
        cdp.on('Network.loadingFinished', lambda e: self.done.append((self.urls.get(e['requestId'], ''), e['encodedDataLength'])))

    def since(self, mark):
        out = {}
        for url, size in self.done[mark:]:
            k = kind(url)
            out[k] = out.get(k, 0) + size
            out[k + '_n'] = out.get(k + '_n', 0) + 1
        return {k: (round(v / 1e6, 3) if not k.endswith('_n') else v) for k, v in out.items()}


def ready(page, start, timeout, first=None):
    """Seconds to the first drawn cell and to every cell ready (settled: no Updating)."""
    marks = {}
    while time.monotonic() - start < timeout:
        s = page.evaluate(STATE)
        t = round(time.monotonic() - start, 2)
        if (s['images'] or s['coloured']) and 'first' not in marks:
            marks['first'] = t
        if s['total'] and s['ready'] == s['total'] and 'Updating' not in s['status'] and (first is None or first(s)):
            marks['ready'] = t
            break
        page.wait_for_timeout(200)
    return marks, page.evaluate(STATE)


def browser_page(pw, args):
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1200})
    page = context.new_page()
    cdp = context.new_cdp_session(page)
    wire = Wire(cdp)
    if args.rate:
        rate = args.rate * 1e6
        cdp.send('Network.emulateNetworkConditions', dict(offline=False, latency=args.latency, downloadThroughput=rate, uploadThroughput=rate))
    page.goto(args.url + '/vis', wait_until='domcontentloaded')
    page.locator('.array-results .antenna-plot').first.wait_for(timeout=180000)
    page.get_by_role('button', name='Cross-correlations', exact=True).click()
    page.wait_for_timeout(1500)
    return browser, page, wire


def matrix_order(page):
    """Stations of the beamforming selection in matrix order, from a rendered matrix."""
    page.get_by_role('button', name='All pairs', exact=True).click()
    page.locator('.pair-dynamics thead th[scope=col]').first.wait_for(timeout=60000)
    return page.evaluate(STATE)['heads']


def toggle(page, station):
    page.locator(f'.array-map button[aria-label^="{station},"]').click()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--url', default='http://127.0.0.1:8084')
    p.add_argument('--case', choices=('add', 'wired'), required=True)
    p.add_argument('--rate', type=float, default=0.)
    p.add_argument('--latency', type=float, default=80.)
    p.add_argument('--timeout', type=float, default=900.)
    p.add_argument('--out', required=True)
    args = p.parse_args()
    result = dict(args=vars(args))
    with sync_playwright() as pw:
        if args.case == 'add':
            browser, page, _ = browser_page(pw, args)
            order = matrix_order(page)
            browser.close()
            result['order'] = order
            for name, k in (('first', 0), ('middle', len(order) // 2), ('last', len(order) - 1)):
                browser, page, wire = browser_page(pw, args)
                toggle(page, order[k])
                page.get_by_role('button', name='All pairs', exact=True).click()
                held, s = ready(page, time.monotonic(), args.timeout, lambda s: s['total'] == len(order) * (len(order) - 1) // 2)
                mark, start = len(wire.done), time.monotonic()
                toggle(page, order[k])
                marks, s = ready(page, start, args.timeout, lambda s: s['total'] == len(order) * (len(order) + 1) // 2)
                result[name] = dict(station=order[k], held_s=held.get('ready'), added=marks, bytes=wire.since(mark), status=s['status'])
                print(name, json.dumps(result[name]), flush=True)
                browser.close()
        else:
            browser, page, wire = browser_page(pw, args)
            page.get_by_role('button', name='All wired', exact=True).click()
            page.wait_for_timeout(500)
            mark, start = len(wire.done), time.monotonic()
            page.get_by_role('button', name='All pairs', exact=True).click()
            marks, s = ready(page, start, args.timeout)
            result['amplitude'] = dict(marks=marks, bytes=wire.since(mark), cells=s['cells'], images=s['images'], note=s['note'], status=s['status'])
            print('amplitude', json.dumps(result['amplitude']), flush=True)
            mark, start = len(wire.done), time.monotonic()
            page.get_by_role('button', name='Phase', exact=True).click()
            # No scroll or resize: the first coloured strip cell must come from the layout effect alone.
            marks, s = ready(page, start, args.timeout, lambda s: s['coloured'] == s['cells'])
            result['phase'] = dict(marks=marks, bytes=wire.since(mark), cells=s['cells'], coloured=s['coloured'], note=s['note'], status=s['status'])
            print('phase', json.dumps(result['phase']), flush=True)
            browser.close()
    open(args.out, 'w').write(json.dumps(result, indent=1))


if __name__ == '__main__':
    main()
