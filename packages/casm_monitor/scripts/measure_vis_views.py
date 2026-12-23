"""Visibilities views: time to first content and to complete, wire bytes, per combination.

Read-only; run against a separate instance, never the production workspace.

Fresh browser per combination (empty HTTP cache), 1600 x 1200, optional CDP
throttling. Steps from the default page (auto spectrum) to the combination; the
clock starts at the last click (for 'reload', at navigation). Records:
  first     first panel content: a spectrum line, a strip canvas with a coloured
            (non-shade) pixel in its middle row, or a tile image
  shade     first panel showing the loading shade frame (strip views)
  complete  aria-busy false, no Updating/Loading in the status line, all panels drawn,
            no page read in flight, confirmed by 0.5 s without a new request
  bytes     wire bytes by kind from the clock start to complete

    python scripts/measure_vis_views.py --url URL [--rate 1.4] --combos reload,auto-dynamic,... --out FILE
"""
import argparse
import json
import time

from playwright.sync_api import sync_playwright

STATE = '''()=>{
  const res=document.querySelector('.array-results');
  const status=document.querySelector('.array-status')?.textContent??'';
  const panels=[...document.querySelectorAll('.array-results .antenna-plot')];
  let lines=0,coloured=0,shaded=0,images=0;
  for(const p of panels){
    const path=p.querySelector('.array-spectrum svg path[d], .array-spectrum svg polyline[points]');
    if(path&&(path.getAttribute('d')||path.getAttribute('points')||'').length>20)lines++;
    if(p.querySelector('.dynamic-raster > img'))images++;
    if(p.querySelector('.dynamic-loading'))shaded++;
    const c=p.querySelector('.dynamic-raster > canvas');
    if(c&&c.width){const d=c.getContext('2d').getImageData(0,c.height>>1,c.width,1).data;let col=false,sh=false;
      for(let i=0;i<d.length;i+=4){if(d[i+3]===0)continue;if(d[i]===206&&d[i+1]===211&&d[i+2]===218)sh=true;else col=true;}
      if(col)coloured++;if(sh)shaded++;}
  }
  const expanded=document.querySelector('.antenna-plot.expanded .dynamic-raster > canvas');
  return {busy:res?.getAttribute('aria-busy'),status,panels:panels.length,lines,coloured,shaded,images,
    expanded:expanded?expanded.width:0};
}'''

COMBOS = {
    # name: (clicks after the default page, kind of content)
    'reload': ([], 'spectrum'),
    'auto-dynamic': ([('button', 'Dynamic spectrum')], 'waterfall'),
    # From a settled cross dynamic view (12 s idle), as an operator switching back.
    'cross-spectrum': ([('button', 'Cross-correlations'), ('settle', 12), ('button', 'Spectrum')], 'spectrum'),
    # Spectrum 0.3 s after opening the cross view (before it is complete).
    'quick-spectrum': ([('button', 'Cross-correlations'), ('button', 'Spectrum')], 'spectrum'),
    # Spectrum 3 s after opening the cross view (first colours drawn, strips still loading).
    'spectrum-3s': ([('button', 'Cross-correlations'), ('wait', 2.7), ('button', 'Spectrum')], 'spectrum'),
    'cross-mean': ([('button', 'Cross-correlations'), ('button', 'Spectrum'), ('mean', None)], 'spectrum'),
    'cross-dynamic': ([('button', 'Cross-correlations')], 'waterfall'),
    'cross-phase': ([('button', 'Cross-correlations'), ('button', 'Phase')], 'waterfall'),
    'auto-mean': ([('mean', None)], 'spectrum'),
    'expand': ([('button', 'Cross-correlations'), ('expand', None)], 'expanded'),
}


def kind(url):
    for key, name in (('/array/strip?', 'strips'), ('/array/strips?', 'tables'), ('/api/science/array?', 'snapshot'),
                      ('/array/pairs?', 'pairs'), ('/array/strip-hover', 'hover')):
        if key in url:
            return name
    return 'other'


def settle(page, seconds):
    t = time.monotonic()
    while time.monotonic() - t < 300:
        s = page.evaluate(STATE)
        if s['busy'] == 'false' and 'Updating' not in s['status'] and 'Loading' not in s['status']:
            break
        page.wait_for_timeout(250)
    page.wait_for_timeout(seconds * 1000)


def click(page, step):
    what, name = step
    if what == 'settle':
        settle(page, name)
    elif what == 'wait':
        page.wait_for_timeout(name * 1000)
    elif what == 'button':
        page.get_by_role('button', name=name, exact=True).click()
    elif what == 'mean':
        page.locator('details.array-options summary').first.click()
        page.get_by_label('Spectrum at').select_option('mean')
    elif what == 'expand':
        page.locator('.array-results .antenna-plot footer button').first.click()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--url', default='http://127.0.0.1:8074')
    p.add_argument('--rate', type=float, default=0.)
    p.add_argument('--latency', type=float, default=80.)
    p.add_argument('--combos', default=','.join(COMBOS))
    p.add_argument('--timeout', type=float, default=300.)
    p.add_argument('--out', required=True)
    args = p.parse_args()
    results = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for name in args.combos.split(','):
            steps, content = COMBOS[name]
            context = browser.new_context(viewport={'width': 1600, 'height': 1200})
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            cdp = context.new_cdp_session(page)
            done, urls, flying = [], {}, set()
            cdp.send('Network.enable')

            def sent(e):
                urls[e['requestId']] = e['request']['url']
                if kind(e['request']['url']) != 'other':
                    flying.add(e['requestId'])
            cdp.on('Network.requestWillBeSent', sent)
            cdp.on('Network.loadingFinished', lambda e: (flying.discard(e['requestId']), done.append((time.monotonic(), urls.get(e['requestId'], ''), e['encodedDataLength']))))
            cdp.on('Network.loadingFailed', lambda e: flying.discard(e['requestId']))
            if args.rate:
                rate = args.rate * 1e6
                cdp.send('Network.emulateNetworkConditions', dict(offline=False, latency=args.latency, downloadThroughput=rate, uploadThroughput=rate))
            start = time.monotonic()
            page.goto(args.url + '/vis', wait_until='domcontentloaded')
            if steps:
                page.locator('.array-results .antenna-plot').first.wait_for(timeout=180000)
                # Let the default view settle so its reads do not count.
                t = time.monotonic()
                while time.monotonic() - t < 120 and page.evaluate(STATE)['busy'] != 'false':
                    page.wait_for_timeout(250)
                for step in steps[:-1]:
                    click(page, step)
                    page.wait_for_timeout(300)
                    if step[0] == 'button' and step[1] == 'Cross-correlations' and steps[-1][0] == 'expand':
                        t = time.monotonic()
                        while time.monotonic() - t < 300 and (page.evaluate(STATE)['busy'] != 'false' or 'Updating' in page.evaluate(STATE)['status']):
                            page.wait_for_timeout(250)
                mark, start = len(done), time.monotonic()
                click(page, steps[-1])
            else:
                mark = 0
            marks, log, candidate, started = {}, [], None, 0
            while time.monotonic() - start < args.timeout:
                s = page.evaluate(STATE)
                t = round(time.monotonic() - start, 2)
                log.append((t, s['busy'], s['lines'], s['coloured'], s['shaded'], s['images'], s['expanded'], s['status'][-40:]))
                drawn = s['expanded'] if content == 'expanded' else (s['lines'] if content == 'spectrum' else s['coloured'] + s['images'])
                if drawn and 'first' not in marks:
                    marks['first'] = t
                if s['shaded'] and 'shade' not in marks:
                    marks['shade'] = t
                # No page read in flight (a stale view can look complete before its new read starts).
                quiet = (s['busy'] == 'false' and 'Updating' not in s['status'] and 'Loading' not in s['status']
                         and not flying)
                full = s['expanded'] if content == 'expanded' else (s['lines'] == s['panels'] if content == 'spectrum' else s['coloured'] + s['images'] >= s['panels'] and not s['shaded'])
                # Complete once quiet and full, confirmed by 0.5 s with no new page read.
                if quiet and full and s['panels']:
                    if candidate is None or started != len(urls):
                        candidate, started = t, len(urls)
                    elif t - candidate >= .5:
                        marks['complete'] = candidate
                        break
                else:
                    candidate = None
                page.wait_for_timeout(100)
            out = {}
            for when, url, size in done[mark:]:
                if when - start > marks.get('complete', 1e9) + .05:
                    continue
                k = kind(url)
                out[k] = out.get(k, 0) + size
            results[name] = dict(marks=marks, bytes={k: round(v / 1e6, 3) for k, v in out.items()}, errors=errors, log=log[::5])
            print(name, json.dumps({k: v for k, v in results[name].items() if k != 'log'}), flush=True)
            context.close()
        browser.close()
    open(args.out, 'w').write(json.dumps(results, indent=1))


if __name__ == '__main__':
    main()
