"""Bounded Search hover checks. Only GETs; no jobs or hardware operations.

--local-build overlays this checkout's assets and renders one real saved API
response locally. No second collector/web lifespan runs. Screenshots precede
the explicitly synthetic refresh test. The live mode tests the deployed API.
"""
import argparse
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import sync_playwright, expect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8061')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--local-build', action='store_true')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    opener = build_opener(ProxyHandler({}))
    with opener.open(args.base_url+'/api/t1', timeout=60) as response:
        data = json.load(response)
    with opener.open(args.base_url+data['plot_url'], timeout=30) as response:
        png = response.read()
    if args.local_build:
        from casm_monitor.web.t1 import render_t1
        hover = {}
        rendered = render_t1(data, hover=hover)
        assert rendered == png, 'Hover metadata must not change the real saved PNG'
        data['plot_hover'] = dict(hover, plot_url=data['plot_url'])
    assert len(data['plot_hover']['panels']) == 5
    (args.output/'evidence.json').write_text(json.dumps(data))
    (args.output/'figure.png').write_bytes(png)
    checks, errors, blocked, requests = [], [], [], []
    static = Path(__file__).resolve().parents[1]/'casm_monitor/web/static'
    fixture = None
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1500, height=1100))
        page.on('pageerror', lambda e: errors.append(str(e)))

        def route_request(route):
            path = urlsplit(route.request.url).path
            requests.append(path)
            if route.request.method not in ('GET', 'HEAD'):
                blocked.append(path)
                route.abort()
            elif path == '/api/t1':
                route.fulfill(json=fixture or data)
            elif path == data['plot_url'] or path == '/api/hover-refresh-fixture.png':
                route.fulfill(content_type='image/png', body=png)
            elif args.local_build and (path == '/search' or path.startswith('/assets/')):
                file = static/('index.html' if path == '/search' else path.lstrip('/'))
                assert file.resolve().is_relative_to(static.resolve())
                route.fulfill(path=str(file))
            else:
                route.continue_()

        page.route('**/*', route_request)
        query = urlencode({k: data[k] for k in ('t0', 't1', 'time_tz')})
        page.goto(args.base_url+'/search?'+query)
        image = page.locator('.search-panel-stream img')
        expect(image).to_be_visible(timeout=60000)
        page.wait_for_function('document.querySelector(".plot-surface img").naturalWidth>0')
        panels = {p['kind']: p for p in data['plot_hover']['panels']}

        def axis_fraction(value, limits, scale):
            return (math.log(value/limits[0])/math.log(limits[1]/limits[0]) if scale == 'log'
                    else (value-limits[0])/(limits[1]-limits[0]))

        def move(img, kind, x, y):
            if not img.evaluate('(e)=>!!e.closest("dialog")'):
                img = page.locator('.search-panel-'+kind+' img')
            panel = panels[kind]
            left, top, width, height = panel['bounds']
            px = left+width*axis_fraction(x, panel['xlim'], panel['xscale'])
            py = top+height*(1-axis_fraction(y, panel['ylim'], panel['yscale']))
            img.evaluate('''(img,p)=>{
              const viewport=img.closest('.figure-zoom-viewport');
              if(viewport){viewport.scrollLeft=img.offsetWidth*p.x-viewport.clientWidth/2;
                viewport.scrollTop=img.offsetHeight*p.y-viewport.clientHeight/2;}
              else {const r=img.getBoundingClientRect();window.scrollBy(0,r.top+r.height*p.y-innerHeight/2);}
            }''', dict(x=px, y=py))
            # Let queued scroll/resize events finish before placing the pointer.
            page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
            box = img.bounding_box()
            page.mouse.move(box['x']+box['width']*px, box['y']+box['height']*py)
            tooltip = page.get_by_role('tooltip')
            expect(tooltip).to_be_visible()
            return tooltip.inner_text()

        # Pick actual recorded candidates. Missing/zero and edge cases are unit-tested.
        ti, stream = next((i,j) for i,row in enumerate(data['activity']['cands']) for j,n in enumerate(row) if n>0)
        tx = sum(data['time_edges_unix'][ti:ti+2])/2
        expected = f"Candidates: {data['activity']['cands'][ti][stream]:,}"
        assert expected in move(image, 'stream', tx, stream+.5)
        page.screenshot(path=str(args.output/'stream-hover.png'))
        bi, beam = next((i,j) for i,row in enumerate(data['beam_time_counts']) for j,n in enumerate(row) if n>0)
        text = move(image, 'beam', sum(data['time_edges_unix'][bi:bi+2])/2, beam+.5)
        assert f'Beam {beam} · Stream {beam//64}' in text
        assert f"Candidates: {data['beam_time_counts'][bi][beam]:,}" in text
        di, dm = next((i,j) for i,row in enumerate(data['dm_time_counts']) for j,n in enumerate(row)
                      if n>0 and j>0 and data['dm_edges'][j]<1000)
        dm_value = math.sqrt(data['dm_edges'][dm]*min(1000,data['dm_edges'][dm+1]))
        assert f"Candidates: {data['dm_time_counts'][di][dm]:,}" in move(
            image,'dm_time',sum(data['time_edges_unix'][di:di+2])/2,dm_value)
        width_text = move(image,'width',0,panels['width']['ylim'][1]/2)
        assert f"Candidates: {data['width_counts'][0]:,}" in width_text
        assert 'Hella width index: 0' in width_text and 'FWHM' not in width_text
        assert f"Candidates: {data['dm_counts'][dm]:,}" in move(image,'dm_hist',dm_value,panels['dm_hist']['ylim'][1]/2)
        page.screenshot(path=str(args.output/'histogram-hover.png'))
        checks.append('all five panels agree with real saved counts')
        page.evaluate('window.scrollBy(0,-30)')
        expect(page.get_by_role('tooltip')).to_have_count(0)
        checks.append('scroll clears a readout whose image coordinates changed')
        page.mouse.move(1,1)
        expect(page.get_by_role('tooltip')).to_have_count(0)
        initial_reads = requests.count('/api/t1')
        page.get_by_role('button',name='Enlarge Search (T1) plots').focus()
        page.keyboard.press('Enter')
        dialog = page.get_by_role('dialog')
        enlarged = dialog.locator('img')
        assert expected in move(enlarged,'stream',tx,stream+.5)
        assert dialog.get_by_role('tooltip').count() == 1
        page.get_by_role('button',name='Zoom in',exact=True).click()
        assert expected in move(enlarged,'stream',tx,stream+.5)
        page.screenshot(path=str(args.output/'zoom-hover.png'))
        assert requests.count('/api/t1') == initial_reads
        checks.append('pinned values survive zoom/pan; no hover or zoom fetch')
        # A fixture changes the background view while the modal stays pinned.
        fixture = deepcopy(data)
        fixture['activity']['cands'][ti][stream] += 101
        fixture['plot_url'] = '/api/hover-refresh-fixture.png'
        fixture['plot_hover']['plot_url'] = fixture['plot_url']
        page.get_by_role('button',name='Inspect interval',exact=True).evaluate('(e)=>e.click()')
        expect(image).to_have_attribute('src',fixture['plot_url'])
        assert expected in move(enlarged,'stream',tx,stream+.5)
        page.keyboard.press('Escape')
        changed = f"Candidates: {fixture['activity']['cands'][ti][stream]:,}"
        assert changed in move(image,'stream',tx,stream+.5)
        checks.append('synthetic background refresh cannot relabel the open image')
        page.set_viewport_size(dict(width=390,height=844))
        assert changed in move(image,'stream',tx,stream+.5)
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        box = page.get_by_role('tooltip').bounding_box()
        assert box['x']>=0 and box['x']+box['width']<=390
        checks.append('mobile resizing and tooltip fit')
        assert not errors and not blocked, (errors,blocked)
        browser.close()
    report = dict(checks=checks,errors=errors,blocked=blocked,png_sha256=hashlib.sha256(png).hexdigest(),
                  local_build=args.local_build,scope='GET only; real screenshots; synthetic refresh has no screenshot')
    (args.output/'report.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))


if __name__ == '__main__':
    main()
