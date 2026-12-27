"""Read-only preview acceptance for the transit curves of the visibility sources."""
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
            page.wait_for_function('([s,n])=>document.querySelectorAll(s+" .curve-trace").length===n',
                                   arg=[shown,expected*pols],timeout=240000)
            charts = page.locator(shown+' .transit-entry')
            assert charts.locator('h3').all_text_contents() == (['Pol 1','Pol 2'] if pols == 2 else ['All antennas'])
            assert catalog['calibration']['name'] in page.locator(shown+' .history-cal').inner_text()
            assert page.locator(shown).get_by_label('Show',exact=True).count() == 0
            # Under each curve the picture of the latest day, on the same time axis.
            drawn = '([s,n])=>{const i=[...document.querySelectorAll(s+" .dynamic-raster > img")];return i.length===n&&i.every(x=>x.complete&&x.naturalWidth>0)}'
            page.wait_for_function(drawn,arg=[shown,pols])
            pictures = charts.locator('.dynamic-raster > img')
            assert pictures.evaluate_all('i=>i.map(x=>x.naturalHeight)') == [3072]*pols  # every channel
            assert charts.locator('.transit-days button[aria-pressed="true"]').count() == pols
            for chart in charts.all():
                assert chart.locator('.transit-days button').count() == expected
                colours = chart.locator('.curve-trace').evaluate_all('paths=>paths.map(p=>p.getAttribute("stroke"))')
                assert len(set(colours)) == expected
                assert 'Power (weighted counts)' in chart.inner_text() and 'Hours from the transit' in chart.inner_text()
                assert no_overlap(chart.locator('.curve-time-tick'),'x') >= 3
                assert no_overlap(chart.locator('.curve-power-tick'),'y') >= 3
                assert 'Frequency (MHz)' in chart.inner_text() and 'every channel' in chart.inner_text()
                assert 'Beam cross-power (weighted counts)' in chart.inner_text() and 'Real(V)' not in chart.inner_text()
                edges = chart.evaluate('''e=>{const at=(s,k)=>e.querySelector(s).getBoundingClientRect()[k];
                    return [[at('.dynamic-raster','left'),at('.curve-axis','left')],[at('.dynamic-raster','right'),at('.curve-axis','right')],
                            [at('.dynamic-marker > span','left'),at('.curve-transit','left')]]}''')
                assert all(abs(a-b) <= 1.5 for a,b in edges),edges
            plot = charts.first.locator('svg')
            box = plot.bounding_box()
            plot.hover(position=dict(x=box['width']*.55,y=box['height']*.5))
            assert 'transit' in charts.first.locator('.curve-readout').inner_text()
            assert charts.first.locator('.curve-point').count() == expected
            notes = page.locator(shown+' .history-notes')
            notes.locator('summary').click()
            assert 'autos excluded' in notes.inner_text() and 'not Jy' in notes.inner_text()
            notes.locator('summary').click()
            page.mouse.move(0,0)
            page.screenshot(path=str(OUT/'screenshots'/f'source-transits-{catalog["source"]}.png'),full_page=True)
            # A button changes the day in both polarizations, a line too.
            before = pictures.evaluate_all('i=>i.map(x=>x.src)')
            charts.last.locator('.transit-days button').last.click()
            page.wait_for_function(drawn,arg=[shown,pols])
            assert expected == 1 or not set(before) & set(pictures.evaluate_all('i=>i.map(x=>x.src)'))
            oldest = charts.last.locator('.transit-days button').last.inner_text()
            assert all(oldest in t for t in charts.locator('.transit-picture > p').all_text_contents())
            charts.first.locator('.curve-pick').first.dispatch_event('click')
            assert page.get_by_role('dialog').count() == 0
            assert expected == 1 or oldest not in charts.first.locator('.transit-picture > p').inner_text()
            raster = charts.first.locator('.dynamic-raster')
            raster.hover(position=dict(x=100,y=100))
            readout = page.locator('.dynamic-hover-readout')
            readout.get_by_text('weighted counts').wait_for()
            assert 'MHz' in readout.inner_text()
            page.mouse.move(0,0)
            raster.click()
            dialog = page.get_by_role('dialog')
            assert dialog.locator('.curve-trace').count() == expected
            assert dialog.locator('.dynamic-raster').count() == 1 and dialog.locator('.dynamic-marker').count() == 1
            assert 'cross-power only' in dialog.inner_text()
            page.get_by_role('button',name='Zoom in',exact=True).click()
            assert page.get_by_label('Display zoom').inner_text() == '150%'
            page.get_by_role('button',name='Fit',exact=True).click()
            dialog.locator('.transit-days button').last.click()
            page.wait_for_function('(()=>{const i=document.querySelector("dialog .dynamic-raster > img");return i&&i.complete&&i.naturalWidth>0})()')
            assert oldest in dialog.locator('h3').inner_text()
            assert no_overlap(dialog.locator('.dynamic-frequency > span'),'y') >= 8
            assert no_overlap(dialog.locator('.dynamic-time > span'),'x') >= 3
            page.screenshot(path=str(OUT/'screenshots'/f'source-transits-{catalog["source"]}-day.png'))
            page.keyboard.press('Escape')
            page.set_viewport_size(dict(width=390,height=844))
            page.wait_for_timeout(150)
            assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
            no_overlap(charts.first.locator('.curve-time-tick'),'x')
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
        trace.wait_for(state='attached')
        assert trace.get_attribute('d').count('M')==2 and trace.get_attribute('d').count('L')==2
        page.unroute('**/api/sources/transits/sun/**')
        # Missing calibration must not leave a permanent loading indicator.
        page.route('**/api/sources?q=Sun',lambda route:route.fulfill(json={**catalog,
            'source':'sun','name':'Sun','calibration':None,'state':'unavailable'}))
        page.reload()
        page.get_by_role('button',name='Sun',exact=True).click()
        page.get_by_text('Deployed calibration unavailable.',exact=True).wait_for()
        assert page.get_by_role('status').filter(has_text='Loading').count() == 0
        assert not errors,errors
        browser.close()
    (OUT/'source-transits-browser.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
    print('Passed: one line per day, the picture of every day under it on the same axis, readouts, calibration, zoom, mobile, missing-cal state and B0329 separation')


if __name__ == '__main__':
    main()
