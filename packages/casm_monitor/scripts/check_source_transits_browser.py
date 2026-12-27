"""Read-only preview acceptance for source-tracking visibility beam galleries."""
import json
import sys

from playwright.sync_api import sync_playwright

from check_visibility_ticks import no_overlap
from casm_io.site import site_path

URL = sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8061'
OUT = site_path('preview_dir')


def main():
    (OUT/'screenshots').mkdir(parents=True,exist_ok=True)
    report = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1500,height=1100))
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(URL+'/sources')
        page.locator('.history-entry').first.wait_for()
        buttons=page.get_by_role('group',name='Choose source').get_by_role('button')
        assert buttons.all_text_contents() == ['B0329+54','B1133+16','Crab pulsar','Sun','Cyg A','Cas A','Tau A']
        assert buttons.first.get_attribute('aria-pressed') == 'true'
        for query,name in [('Sun','Sun'),('cyg-a','Cyg A'),('cas-a','Cas A'),('tau-a','Tau A')]:
            catalog = page.request.get(URL+'/api/sources',params=dict(q=query)).json()
            assert catalog['kind'] == 'visibility_beam' and catalog['transits']
            page.get_by_role('button',name=name,exact=True).click()
            assert page.get_by_role('button',name=name,exact=True).get_attribute('aria-pressed') == 'true'
            expected = len(catalog['transits'])
            shown = '.source-history-page > section:not([hidden])'
            pols = len(catalog['calibration']['files'])
            page.wait_for_function('([s,n])=>document.querySelectorAll(s+" .transit-entry .dynamic-raster > img").length===n',
                                   arg=[shown,expected*pols],timeout=240000)
            page.wait_for_function('Array.from(document.querySelectorAll(".dynamic-raster > img")).every(i=>i.naturalWidth>0)')
            assert page.locator(shown+' .history-entry').count() == expected
            assert catalog['calibration']['name'] in page.locator(shown+' .history-cal').inner_text()
            assert page.locator(shown).get_by_label('Show',exact=True).count() == 0
            for card in page.locator(shown+' .transit-entry').all():
                headings = card.locator('h4').all_text_contents()
                assert headings == (['Pol 1','Pol 2'] if pols == 2 else [])
                assert 'Frequency (MHz)' in card.inner_text()
                assert 'Beam cross-power (weighted counts)' in card.inner_text()
                assert 'Real(V)' not in card.inner_text()
                assert card.locator('.dynamic-marker').count() == pols
                assert card.locator('.beam-light-curve').count() == pols
                assert card.locator('.curve-point').count() > 0
                assert 'Power (weighted counts)' in card.inner_text()
                assert 'Fixed beam at transit · ±2 hours' in page.locator(shown+' .source-transits').inner_text()
                figure = card.locator('.plot-zoom-trigger').first
                assert no_overlap(figure.locator('.curve-time-tick'),'x') >= 3
                assert no_overlap(figure.locator('.dynamic-frequency > span'),'y') >= 8
                assert no_overlap(figure.locator('.dynamic-time > span'),'x') >= 3
            first = page.locator(shown+' .transit-entry').first
            first.locator('summary').click()
            assert 'autos excluded' in first.inner_text()
            assert 'not Jy' in first.inner_text()
            first.locator('summary').click()
            page.screenshot(path=str(OUT/'screenshots'/f'source-transits-{catalog["source"]}.png'))
            first.locator('.plot-zoom-trigger').first.click()
            dialog = page.get_by_role('dialog')
            assert dialog.locator('.dynamic-marker').count() == 1
            assert dialog.locator('.beam-light-curve').count() == 1
            assert 'cross-power only' in dialog.inner_text()
            page.get_by_role('button',name='Zoom in',exact=True).click()
            assert page.get_by_label('Display zoom').inner_text() == '150%'
            page.keyboard.press('Escape')
            page.set_viewport_size(dict(width=390,height=844))
            page.wait_for_timeout(150)
            assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
            figure = first.locator('.plot-zoom-trigger').first
            no_overlap(figure.locator('.dynamic-time > span'),'x')
            no_overlap(figure.locator('.curve-time-tick'),'x')
            page.screenshot(path=str(OUT/'screenshots'/f'source-transits-{catalog["source"]}-mobile.png'))
            report[catalog['source']] = dict(dates=expected,calibration=catalog['calibration']['name'],
                utc_dates=[r['date'] for r in catalog['transits']],stream=catalog['coverage']['stream'])
            page.set_viewport_size(dict(width=1500,height=1100))
        page.get_by_role('button',name='B0329+54',exact=True).click()
        page.locator(shown).get_by_label('Show',exact=True).wait_for()
        assert page.locator(shown+' .history-entry').count() and not page.locator(shown+' .transit-entry').count()
        # Isolated display fixture, after every real screenshot: missing samples
        # and long time gaps must split the line, and signed values remain signed.
        sun_catalog=page.request.get(URL+'/api/sources',params=dict(q='sun')).json()
        day=sun_catalog['transits'][0]['date']
        body=page.request.get(URL+f'/api/sources/transits/sun/{day}',params=dict(calibration_id=sun_catalog['calibration']['id'])).json()
        t0,dt=body['pols'][0]['t0'],body['pols'][0]['integration_s']
        curve={**body['pols'][0]['light_curve'],'time_unix':[t0+i*dt for i in [0,1,2,5,6]],
               'cross_power':[1,2,None,-1,-2]}
        page.route('**/api/sources/transits/sun/**',lambda route:route.fulfill(json={**body,'pols':[{**body['pols'][0],'light_curve':curve}]}))
        # A new page without the figures this one keeps.
        page.evaluate("caches.delete('casm-transit-figures-v1')")
        page.reload()
        page.get_by_role('button',name='Sun',exact=True).click()
        trace=page.locator(shown+' .transit-entry .curve-trace').first
        trace.wait_for()
        assert trace.get_attribute('d').count('M')==2
        assert page.locator(shown+' .transit-entry').first.locator('.curve-point').count()==4
        page.unroute('**/api/sources/transits/sun/**')
        # Missing calibration must not leave a permanent loading indicator.
        page.route('**/api/sources?q=Sun',lambda route:route.fulfill(json={**catalog,
            'source':'sun','name':'Sun','calibration':None,'state':'unavailable'}))
        page.reload()
        page.get_by_role('button',name='Sun',exact=True).click()
        page.get_by_text('Deployed calibration unavailable.',exact=True).wait_for()
        assert page.get_by_text('Loading beam…',exact=True).count() == 0
        assert not errors,errors
        browser.close()
    (OUT/'source-transits-browser.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
    print('Passed: beam dates, axes, calibration, zoom, mobile, missing-cal state and B0329 separation')


if __name__ == '__main__':
    main()
