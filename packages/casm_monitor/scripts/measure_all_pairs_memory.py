"""All pairs memory in headless Chromium: canvas bytes per thumbnail size and renderer PSS.

Read-only; run against a separate instance, never the production workspace.

Opens /vis cross, PSS before All pairs; All pairs until every cell is ready; PSS,
canvas sizes; then Larger thumbnails, canvas sizes and PSS again.

    python scripts/measure_all_pairs_memory.py --url URL [--tiles] --out FILE
"""
import argparse, json, os, time
import psutil
from playwright.sync_api import sync_playwright

CANVASES = '''()=>{const c=[...document.querySelectorAll('.pair-dynamics td canvas')],im=[...document.querySelectorAll('.pair-dynamics td img')];
  return {n:c.length,bytes:c.reduce((s,x)=>s+x.width*x.height*4,0),widths:[...new Set(c.map(x=>x.width))],heights:[...new Set(c.map(x=>x.height))],images:im.length,image_px:im.reduce((s,x)=>s+x.naturalWidth*x.naturalHeight,0),
    status:document.querySelector('.matrix-status')?.textContent??''};}'''


def renderers():
    me = psutil.Process(os.getpid())
    return [p for p in me.children(recursive=True) if '--type=renderer' in ' '.join(p.cmdline())]


def pss_mb():
    out = {}
    for p in renderers():
        try:
            out[p.pid] = round(p.memory_full_info().pss / 1e6, 1)
        except psutil.Error:
            pass
    return out


def wait_ready(page, timeout=600):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if a.tiles:
            n = page.evaluate("()=>[...document.querySelectorAll('.pair-dynamics td img')].filter(i=>i.complete&&i.naturalWidth).length")
            if n >= 120:
                return round(time.monotonic() - t, 1)
            page.wait_for_timeout(500)
            continue
        s = page.evaluate(CANVASES)['status']
        if s.startswith(s.split(' / ')[-1].split(' ')[0] + ' / ') and 'Updating' not in s:
            return round(time.monotonic() - t, 1)
        page.wait_for_timeout(500)


p = argparse.ArgumentParser()
p.add_argument('--url', default='http://127.0.0.1:8074')
p.add_argument('--out', required=True)
p.add_argument('--tiles', action='store_true', help='base build: wait for 120 tile images')
a = p.parse_args()
r = {}
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    c = b.new_context(viewport={'width': 1600, 'height': 1200})
    page = c.new_page()
    page.goto(a.url + '/vis', wait_until='domcontentloaded')
    page.locator('.array-results .antenna-plot').first.wait_for(timeout=120000)
    page.get_by_role('button', name='Cross-correlations', exact=True).click()
    page.wait_for_timeout(8000)
    r['cross_pss_mb'] = pss_mb()
    page.get_by_role('button', name='All pairs', exact=True).click()
    r['compact_ready_s'] = wait_ready(page)
    page.wait_for_timeout(2000)
    r['compact'] = page.evaluate(CANVASES)
    r['compact_pss_mb'] = pss_mb()
    page.locator('.matrix-controls select, select').filter(has_text='Larger').first.select_option('large')
    page.wait_for_timeout(5000)
    r['large'] = page.evaluate(CANVASES)
    r['large_pss_mb'] = pss_mb()
    c.close(); b.close()
open(a.out, 'w').write(json.dumps(r, indent=1))
print(json.dumps(r))
