"""Tab memory of the Visibilities page waterfalls in headless Chromium, per panel count.

Read-only; run against a separate instance (default 127.0.0.1:8074). Strip table
requests are rewritten to end at --end, so a past window (for example one with a
restart offset, whose raster is up to 8192 columns wide) can be measured. Each
panel count runs in a fresh browser: the page draws cross |V| waterfalls of the
first N wired inputs, waits until they are complete, collects garbage and reports
the canvas pixel bytes, the JS heap and the proportional set size (PSS) of every
Chromium process. Optional --expand also opens the first panel's zoom viewer.

    python scripts/measure_strip_canvas_memory.py [--url URL] [--end UNIX] [--hours H] [--panels 15,24] [--out FILE]
"""
import argparse
import json
import os
import time
import urllib.parse

import psutil
from playwright.sync_api import sync_playwright

SETTLED = '''(()=>{const r=document.querySelector('.array-results');
  const plots=document.querySelectorAll('.antenna-plot .dynamic-raster > canvas');
  return !!r&&r.getAttribute('aria-busy')==='false'&&plots.length>0
    &&!/Loading waterfalls/.test(document.querySelector('.refresh-status')?.textContent??'');})()'''
CANVASES = '''(sel)=>[...document.querySelectorAll(sel)].map(c=>[c.width,c.height])'''


def chromium_pss():
    """PSS (bytes) of every browser process started by this script."""
    total = 0
    for child in psutil.Process(os.getpid()).children(recursive=True):
        try:
            if 'chrom' in child.name().lower() or 'headless' in child.name().lower():
                total += child.memory_full_info().pss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return total


def run(pw, args, count):
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1200}, device_scale_factor=args.dpr)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))

    def window(route):
        u = urllib.parse.urlsplit(route.request.url)
        q = dict(urllib.parse.parse_qsl(u.query))
        if args.end:
            q['end'] = repr(args.end)
        if args.hours:
            q['hours'] = str(args.hours)
        route.continue_(url=urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q, safe=','))))
    page.route('**/api/science/array/strips?*', window)
    cdp = context.new_cdp_session(page)
    page.goto(args.url + '/vis', wait_until='domcontentloaded')
    page.locator('.array-layout-panel .map-antenna').first.wait_for(timeout=120000)
    snapshot = page.request.get(args.url + '/api/science/array?resolution=full&statistic=latest&mode=auto&images=none&hours=0.5').json()
    inputs = [a['packet_idx'] for a in snapshot['inputs']][:count]
    label = {a['packet_idx']: f"{a['station']}, antenna {a['antenna']}" for a in snapshot['inputs']}
    presets = page.locator('.array-preset-buttons')
    presets.get_by_role('button', name='Clear', exact=True).click()
    for packet in inputs:
        page.get_by_role('button', name=label[packet], exact=True).click()
    page.get_by_role('button', name='Cross-correlations', exact=True).click()
    page.get_by_role('button', name='Dynamic spectrum', exact=True).click()
    start = time.monotonic()
    page.wait_for_function(SETTLED, timeout=900000, polling=200)
    page.wait_for_timeout(3000)  # paint queue
    seconds = round(time.monotonic() - start, 1)

    def measure():
        cdp.send('HeapProfiler.collectGarbage')
        page.wait_for_timeout(1000)
        sizes = page.evaluate(CANVASES, '.antenna-plot .dynamic-raster > canvas')
        return dict(canvases=len(sizes), widths=sorted({w for w, _ in sizes}), height=sizes[0][1] if sizes else None,
                    canvas_mb=round(sum(w*h*4 for w, h in sizes)/1e6, 1),
                    js_heap_mb=round(cdp.send('Runtime.getHeapUsage')['usedSize']/1e6, 1),
                    pss_mb=round(chromium_pss()/1e6, 1))
    result = dict(panels=count, inputs=inputs, settle_s=seconds, page=measure())
    if args.expand:
        page.locator('.antenna-plot footer button[aria-label^="Expand "]').first.click()
        page.locator('dialog.figure-modal .dynamic-raster canvas').first.wait_for(timeout=60000)
        page.wait_for_timeout(3000)
        zoom = page.evaluate(CANVASES, 'dialog.figure-modal .dynamic-raster > canvas')
        result['expanded'] = dict(canvas=zoom[0] if zoom else None, **measure())
    result['errors'] = errors
    browser.close()
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8074')
    p.add_argument('--end', type=float, default=None, help='strip table end (UNIX s); default: live')
    p.add_argument('--hours', type=float, default=None, help='strip table hours; default: the page selection')
    p.add_argument('--panels', default='15,24')
    p.add_argument('--dpr', type=float, default=1.)
    p.add_argument('--expand', action='store_true')
    p.add_argument('--out', default=None)
    args = p.parse_args()
    with sync_playwright() as pw:
        results = [run(pw, args, int(n)) for n in args.panels.split(',')]
    text = json.dumps(dict(end=args.end, hours=args.hours, dpr=args.dpr, runs=results), indent=1)
    if args.out:
        with open(args.out, 'w') as f:
            f.write(text + '\n')
    print(text)


if __name__ == '__main__':
    main()
