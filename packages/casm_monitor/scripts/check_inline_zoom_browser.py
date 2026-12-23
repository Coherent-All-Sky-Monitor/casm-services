"""Main-view drag zoom acceptance. GET only; no acquisition or server jobs.

Local mode overlays built assets and additive geometry on real saved Search
data. Refresh fixtures run after screenshots and never change server state.
"""
import argparse
from copy import deepcopy
import io
import json
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import expect, sync_playwright
from PIL import Image
import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8061')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--local-build', action='store_true')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    static = Path(__file__).resolve().parents[1]/'casm_monitor/web/static'
    opener = build_opener(ProxyHandler({}))
    with opener.open(args.base_url+'/api/t1', timeout=90) as r:
        search = json.load(r)
    if args.local_build:
        from casm_monitor.web.t1 import render_t1
        hover = {}
        render_t1(search, hover=hover)
        search['plot_hover'] = dict(hover, plot_url=search['plot_url'])
    (args.output/'search-evidence.json').write_text(json.dumps(search))
    report = dict(checks=[], errors=[], writes=[], requests=[], release_ms=[], page_ready_ms={}, complete=False)
    fixtures = {}

    def save():
        (args.output/'report.json').write_text(json.dumps(report, indent=2))

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1500, height=1100))
        page.on('pageerror', lambda e: report['errors'].append(str(e)))

        def route_request(route):
            path = urlsplit(route.request.url).path
            if route.request.method not in ('GET', 'HEAD'):
                report['writes'].append(path)
                route.abort()
            elif path in fixtures:
                route.fulfill(json=fixtures[path])
            elif path == '/api/t1':
                report['requests'].append(path)
                route.fulfill(json=search)
            elif args.local_build and not path.startswith('/api/') and path != '/ws':
                file = static/(path.lstrip('/') if path.startswith('/assets/') else 'index.html')
                if file.is_file() and file.resolve().is_relative_to(static.resolve()):
                    route.fulfill(path=str(file))
                else:
                    route.continue_()
            else:
                if path.startswith('/api/'):
                    report['requests'].append(path)
                route.continue_()

        page.route('**/*', route_request)

        def frame():
            page.evaluate('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')

        def limits(plot):
            return [float(plot.get_attribute('data-'+k)) for k in ('x-min', 'x-max', 'y-min', 'y-max')]

        def drag(plot, region, a=(.2, .25), b=(.8, .75), cancel=False):
            plot.scroll_into_view_if_needed()
            frame()
            r = plot.bounding_box()
            l, t, w, h = region
            page.mouse.move(r['x']+(l+a[0]*w)*r['width'], r['y']+(t+a[1]*h)*r['height'])
            page.mouse.down()
            page.mouse.move(r['x']+(l+b[0]*w)*r['width'], r['y']+(t+b[1]*h)*r['height'], steps=6)
            if cancel:
                page.keyboard.press('Escape')
            start = time.monotonic()
            page.mouse.up()
            frame()
            report['release_ms'].append(round((time.monotonic()-start)*1000, 1))

        def check(plot, region, name):
            control = plot.locator('xpath=ancestor::div[contains(concat(" ",normalize-space(@class)," ")," inline-plot ")][1]')
            initial = limits(plot)
            assert plot.get_attribute('data-range-mode') == 'box'
            before = len(report['requests'])
            control.get_by_role('button', name='Pan', exact=True).click()
            drag(plot, region)
            assert limits(plot) == initial
            expect(control).to_have_attribute('data-pinned', 'false')
            control.get_by_role('button', name='Box zoom', exact=True).click()
            drag(plot, region, cancel=True)
            assert limits(plot) == initial
            expect(control).to_have_attribute('data-pinned', 'false')
            drag(plot, region)
            zoomed = limits(plot)
            assert initial[0] < zoomed[0] < zoomed[1] < initial[1], (name, initial, zoomed)
            assert initial[2] < zoomed[2] < zoomed[3] < initial[3], (name, initial, zoomed)
            expect(control).to_have_attribute('data-pinned', 'true')
            assert not page.locator('.figure-modal').count(), 'drag opened expanded viewer'
            control.get_by_role('button', name='Pan', exact=True).click()
            drag(plot, region, a=(.5, .5), b=(.6, .55))
            assert limits(plot) != zoomed
            control.get_by_role('button', name='Back', exact=True).click()
            assert limits(plot) == zoomed
            page.mouse.move(1, 1)
            control.screenshot(path=str(args.output/(name+'.png')))
            unexpected = [path for path in report['requests'][before:] if path not in ('/api/t1/status', '/api/snap-workspace/health')]
            assert not unexpected, (name, 'range requested data', unexpected)
            control.get_by_role('button', name='Reset ranges', exact=True).click()
            expect(control).to_have_attribute('data-pinned', 'false')
            assert limits(plot) == initial
            control.get_by_role('button', name='Box zoom', exact=True).click()
            report['checks'].append(name+': direct drag, cancel, pin, pan, back, reset; no dialog or range fetch')
            save()
            return control

        start = time.monotonic()
        page.goto(args.base_url+'/search')
        expect(page.locator('.search-panel-card')).to_have_count(5, timeout=120000)
        expect(page.get_by_role('button', name='Mark for investigation', exact=True)).to_have_count(0)
        expect(page.get_by_role('link', name='Download evidence JSON', exact=True)).to_have_count(0)
        expect(page.get_by_text('Full evidence and coverage', exact=True)).to_have_count(0)
        page.wait_for_function('''()=>{const imgs=[...document.querySelectorAll('.search-panel-card img')];
            return imgs.length===5&&imgs.every(img=>img.complete&&img.naturalWidth>0);}''')
        for kind in ('width', 'dm_hist'):
            card = page.locator('.search-panel-'+kind)
            page.mouse.move(1, 1)
            pixels = np.asarray(Image.open(io.BytesIO(card.screenshot(path=str(args.output/(kind+'-original.png'))))).convert('RGB')).astype(int)
            purple = (pixels[..., 0] > pixels[..., 1]+10) & (pixels[..., 2] > pixels[..., 0]+10)
            # Browser text antialiasing can tint isolated pixels purple. A
            # neighbouring waterfall produces a wide horizontal run instead.
            assert purple.sum(axis=1).max() < pixels.shape[1]*.05, kind+' crop contains neighbouring waterfall pixels'
        report['checks'].append('histograms have no purple waterfall spillover; Search investigation/raw-evidence controls absent')
        report['page_ready_ms']['search'] = round((time.monotonic()-start)*1000, 1)
        for kind in ('stream', 'beam', 'dm_time', 'width', 'dm_hist'):
            panel = page.locator(f'.search-panel-card [data-panel="{kind}"]')
            other = page.locator('.search-panel-card [data-panel]').evaluate_all('(es)=>es.map(e=>[e.dataset.panel,e.dataset.xMin,e.dataset.xMax])')
            check(panel, (0, 0, 1, 1), 'search-'+kind)
            assert page.locator('.search-panel-card [data-panel]').evaluate_all('(es)=>es.map(e=>[e.dataset.panel,e.dataset.xMin,e.dataset.xMax])') == other
        page.locator('.search-panel-stream .inline-expand').click()
        expect(page.locator('.figure-modal .search-range-panel')).to_have_count(1)
        with page.expect_download() as event:
            page.locator('.figure-modal').get_by_role('button', name='Download', exact=True).click()
        event.value.save_as(args.output/'search-stream-download.png')
        page.keyboard.press('Escape')
        page.set_viewport_size(dict(width=390, height=844))
        check(page.locator('.search-panel-stream [data-panel]'), (0, 0, 1, 1), 'search-mobile')
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        page.set_viewport_size(dict(width=1500, height=1100))
        page.locator('.search-panel-grid').screenshot(path=str(args.output/'search-panels.png'))

        # A synthetic value refresh must not replace a zoomed panel's evidence.
        panel = page.locator('.search-panel-width [data-panel]')
        drag(panel, (0, 0, 1, 1))
        before = panel.locator('canvas').screenshot()
        fixture = deepcopy(search)
        fixture['width_counts'] = [0 for v in fixture['width_counts']]
        fixtures['/api/t1'] = fixture
        with page.expect_response(lambda r: urlsplit(r.url).path == '/api/t1') as response:
            page.get_by_role('button', name='Inspect interval', exact=True).click()
        assert response.value.json()['width_counts'] == fixture['width_counts']
        expect(page.get_by_role('button', name='Inspect interval', exact=True)).to_be_enabled()
        frame()
        assert panel.locator('canvas').screenshot() == before
        page.locator('.search-panel-width').get_by_role('button', name='Reset ranges', exact=True).click()
        drag(panel, (0, 0, 1, 1))
        assert panel.locator('canvas').screenshot() != before
        report['checks'].append('Search pin survives synthetic refresh; reset adopts refreshed evidence; no fixture screenshots saved')
        fixtures.clear()

        for route, selector, region, name in (
            ('/vis', '.antenna-plot .array-spectrum svg', (64/324, 12/192, 244/324, 137/192), 'visibility-spectrum'),
            ('/snaps', '.snap-spectrum-card .snap-plot svg', (.18, .1, .76, .65), 'snap-spectrum'),
        ):
            start = time.monotonic()
            page.goto(args.base_url+route)
            plot = page.locator(selector).first
            expect(plot).to_be_visible(timeout=120000)
            report['page_ready_ms'][route] = round((time.monotonic()-start)*1000, 1)
            control = check(plot, region, name)
            control.get_by_role('button', name='Expand plot', exact=True).click()
            expect(page.locator('.figure-modal')).to_be_visible()
            page.keyboard.press('Escape')
            if route == '/vis':
                page.get_by_role('button', name='Dynamic spectrum', exact=True).click()
                raster = page.locator('.antenna-plot .dynamic-raster').first
                expect(raster).to_be_visible(timeout=120000)
                raster.hover()
                page.wait_for_function('''()=>{const e=document.querySelector('[role="tooltip"]');return e&&!/Loading/.test(e.textContent);}''')
                page.mouse.move(1, 1)
                check(raster, (0, 0, 1, 1), 'visibility-waterfall')
        assert not report['errors'], report['errors']
        assert not report['writes'], report['writes']
        report['complete'] = True
        save()
        page.wait_for_load_state('networkidle')
        browser.close()
    print(json.dumps({k: v for k, v in report.items() if k != 'requests'}, indent=2))


if __name__ == '__main__':
    main()
