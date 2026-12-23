"""GET-only browser acceptance, defaulting to the isolated monitor on 8063."""
import argparse
import json
from playwright.sync_api import sync_playwright
from casm_io.site import site_path


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--url',default='http://127.0.0.1:8063');args=ap.parse_args()
    out=site_path('beams_preview');out.mkdir(exist_ok=True)
    errors=[];writes=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=['--disable-gpu'])
        page=browser.new_page(viewport={'width':1500,'height':1000})
        page.set_default_timeout(30000)
        page.on('pageerror',lambda e:errors.append(str(e)))
        def guard(route):
            if route.request.method not in ('GET','HEAD'):
                writes.append(route.request.url);route.abort()
            else:route.continue_()
        page.route('**/api/**',guard)
        with page.expect_response(lambda r:'/api/beams?hours=720&combine=true' in r.url) as response:
            page.goto(args.url+'/beams',wait_until='domcontentloaded')
        live=response.value.json()
        page.locator('.beam-card').first.wait_for()
        assert page.locator('.beam-card').first.get_attribute('data-beam')=='IB'
        assert page.get_by_role('link',name='Beams',exact=True).count()==1
        assert page.locator('.beam-card').count()>=2
        page.get_by_role('tab',name='All available data',exact=True).click()
        assert page.get_by_role('tab',name='All available data',exact=True).get_attribute('aria-selected')=='true'
        chart=page.locator('.beam-card').first
        chart.locator('svg image').wait_for()
        plot=chart.locator('.beam-plot'); before=plot.get_attribute('data-range')
        svg=chart.locator('.beam-plot > svg');svg.scroll_into_view_if_needed();r=svg.bounding_box()
        # Hit a real cached sample, not a grey gap, and load its numeric value.
        ib=next(b for b in live['series'] if b['beam']=='IB' and b['last'])
        t0,t1,*_=map(float,before.split(','))
        assert t0==ib['first'] and t1==ib['last']
        fraction=(ib['last']-30-t0)/(t1-t0)
        assert 0<fraction<1
        page.mouse.move(r['x']+r['width']*(65+590*fraction)/760,r['y']+r['height']*.45)
        page.get_by_role('tooltip').wait_for()
        page.wait_for_function("!document.querySelector('[role=tooltip]')?.innerText.includes('Loading')")
        assert 'MHz' in page.get_by_role('tooltip').inner_text()
        assert 'No data' not in page.get_by_role('tooltip').inner_text()
        assert 'Normalised channel power' in page.get_by_role('tooltip').inner_text()
        assert chart.locator('[data-colour-tick]').count()==5
        assert chart.locator('.beam-light-curves path[data-curve]').count()==5
        sky=page.get_by_label('Current time and Sun position')
        assert 'Current time' in sky.inner_text()
        if live.get('sun'):assert 'Alt ' in sky.inner_text() and 'Az ' in sky.inner_text()
        for b in live['series']:
            if b.get('alt_deg') is not None:
                assert f"Alt {b['alt_deg']:.1f}°" in page.locator(f'.beam-card[data-beam="{b["beam"]}"] h3').first.inner_text()
        # Actual pointer box zoom changes the API range and redraws axis ticks.
        page.mouse.move(r['x']+r['width']*.65,r['y']+r['height']*.2)
        page.mouse.down();page.mouse.move(r['x']+r['width']*.84,r['y']+r['height']*.65,steps=8);page.mouse.up()
        page.wait_for_function("(before)=>document.querySelector('.beam-plot').dataset.range!==before",arg=before)
        assert chart.locator('.inline-plot').get_attribute('data-pinned')=='true'
        chart.locator('svg image').wait_for()
        chart.screenshot(path=str(out/'beam-zoom.png'))
        chart.get_by_role('button',name='Reset ranges',exact=True).click()
        page.wait_for_function('(before)=>document.querySelector(".beam-plot").dataset.range===before',arg=before)
        # Channel curves have their own numeric readout and actual range zoom.
        curve=chart.locator('.beam-light-curves');curve_svg=curve.locator('svg')
        curve_svg.scroll_into_view_if_needed();cr=curve_svg.bounding_box()
        curve_before=curve.get_attribute('data-range')
        page.mouse.move(cr['x']+cr['width']*(65+590*fraction)/760,cr['y']+cr['height']*.5)
        page.get_by_role('tooltip').wait_for()
        assert 'ch 504–511' in page.get_by_role('tooltip').inner_text()
        assert 'PDT' in page.get_by_role('tooltip').inner_text()
        page.mouse.move(cr['x']+cr['width']*.3,cr['y']+cr['height']*.3)
        page.mouse.down();page.mouse.move(cr['x']+cr['width']*.7,cr['y']+cr['height']*.7,steps=8);page.mouse.up()
        page.wait_for_function('(before)=>document.querySelector(".beam-light-curves").dataset.range!==before',arg=curve_before)
        chart.get_by_role('button',name='Reset ranges',exact=True).click()
        assert curve.get_attribute('data-range')==curve_before
        page.get_by_label('Beam power statistic').select_option('peak')
        page.locator('.beam-card').first.locator('svg image').wait_for()
        page.get_by_label('Beam colour scale').select_option('raw')
        page.locator('.beam-card').first.locator('svg image').wait_for()
        page.get_by_role('group',name='Beam timezone').get_by_role('button',name='UTC',exact=True).click()
        page.locator('.beam-card').first.locator('svg image').wait_for()
        assert chart.get_by_text('Time (UTC)',exact=True).count()==2
        assert 'UTC' in sky.inner_text()
        page.get_by_role('group',name='Beam timezone').get_by_role('button',name='Local (PDT)',exact=True).click()
        page.locator('.beam-card').first.locator('svg image').wait_for()
        assert chart.get_by_text('Time (PDT)',exact=True).count()==2
        assert 'PDT' in sky.inner_text()
        page.locator('.beam-card').first.get_by_role('button',name='Expand plot',exact=True).click()
        page.locator('.figure-modal svg image').wait_for()
        with page.expect_download() as download:
            page.get_by_role('button',name='Download',exact=True).click()
        download.value.save_as(str(out/'beams-download.png'))
        page.get_by_role('button',name='Close ×',exact=True).click()
        page.evaluate('window.scrollTo(0,0)')
        page.screenshot(path=str(out/'beams-top.png'))
        page.screenshot(path=str(out/'beams-desktop.png'),full_page=True)
        page.set_viewport_size({'width':390,'height':844})
        assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
        page.screenshot(path=str(out/'beams-mobile.png'),full_page=True)
        # Range controls follow cached coverage, including after expiry and
        # for an observation that stopped long before the current wall time.
        now=live['window'][1]
        fixture={**live,'today':None,'series':[{**ib,'first':now-1800,'last':now-60}]}
        page.route('**/api/beams?*',lambda r:r.fulfill(json=fixture))
        page.reload();page.get_by_role('tab',name='All available data',exact=True).wait_for()
        assert page.get_by_role('tab').all_text_contents()==['All available data']
        fixture={**live,'today':None,'series':[{**ib,'first':now-26*3600,'last':now-60}]}
        page.get_by_role('button',name='Refresh',exact=True).click()
        page.get_by_role('tab',name='24 h',exact=True).wait_for()
        assert page.get_by_role('tab').all_text_contents()==['All available data','1 h','6 h','24 h']
        page.get_by_role('tab',name='24 h',exact=True).click()
        page.wait_for_function("document.querySelector('[role=tab][aria-selected=true]')?.textContent==='24 h'")
        # Refresh onto shorter history without reloading the selection.
        fixture={**live,'today':None,'series':[{**ib,'first':now-1800,'last':now-60}]}
        page.get_by_role('button',name='Refresh',exact=True).click()
        page.wait_for_function("document.querySelector('[role=tab][aria-selected=true]')?.textContent==='All available data'")
        assert page.get_by_role('tab').all_text_contents()==['All available data']
        fixture={**live,'today':None,'status':'idle','series':[{**ib,'active':False,'first':now-72*3600,'last':now-36*3600}]}
        page.get_by_role('button',name='Refresh',exact=True).click()
        page.get_by_text('No beams are dumped at the moment.',exact=True).wait_for()
        assert page.get_by_role('tab').count()==0
        assert page.locator('.beam-card').count()==0
        page.unroute('**/api/beams?*')
        # Verify changing beam count, no-dump and unknown states without any
        # service or source changes. These response fixtures are browser-local.
        changed=[{**live['series'][0],'beam':'IB','series':'a'*24,'last':None,'parts':0},
                 {**live['series'][0],'beam':'42','series':'b'*24,'last':None,'parts':0},
                 {**live['series'][0],'beam':'7','series':'c'*24,'last':None,'parts':0}]
        page.route('**/api/beams?*',lambda r:r.fulfill(json={**live,'status':'recording','series':changed}))
        page.reload();page.locator('.beam-card[data-beam="7"]').wait_for()
        assert page.locator('.beam-card').evaluate_all('(els)=>els.map(el=>el.dataset.beam)')==['IB','42','7']
        page.unroute('**/api/beams?*')
        page.route('**/api/beams?*',lambda r:r.fulfill(json={**live,'status':'idle','series':[]}))
        page.reload();page.get_by_text('No beams are dumped at the moment.',exact=True).wait_for()
        assert page.get_by_role('tab').count()==0
        page.unroute('**/api/beams?*')
        page.route('**/api/beams?*',lambda r:r.fulfill(json={**live,'status':'unknown','series':[]}))
        page.reload();page.get_by_text('Current beam recording status unavailable. Showing saved previews where available.',exact=True).wait_for()
        assert not errors,errors
        assert not writes,writes
        browser.close()
    print(json.dumps({'result':'passed','page_errors':errors,'writes':writes,'screenshots':str(out)}))


if __name__=='__main__':main()
