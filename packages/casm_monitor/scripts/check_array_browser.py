"""Exercise the live visibility array overview without changing telescope state."""
import json

from playwright.sync_api import sync_playwright
from casm_io.site import site_path

URL='http://127.0.0.1:8061'
OUT=site_path('preview_dir') / 'screenshots'


def check_zoom_refresh(browser):
    page=browser.new_page(viewport={'width':1400,'height':1000})
    # Expose the real array timer callback; the main test still waits for a real minute.
    page.add_init_script('''const original=window.setInterval;
      window.setInterval=(fn,ms,...args)=>{if(ms===60000){window.arrayRefreshForTest=fn;return 987654;}
      return original(fn,ms,...args);};''')
    page.goto(URL+'/vis',wait_until='domcontentloaded')
    page.locator('.antenna-plot .inline-expand').first.wait_for(timeout=90000)
    page.wait_for_function('document.querySelector(".array-results").getAttribute("aria-busy")==="false"')
    page.get_by_role('button',name='Phase',exact=True).click()
    page.locator('.antenna-plot .inline-expand').first.click()
    width=page.get_by_role('dialog').locator('.array-spectrum svg').bounding_box()['width']
    page.get_by_role('button',name='Zoom in',exact=True).click()
    assert page.get_by_role('dialog').locator('.array-spectrum svg').bounding_box()['width']>1.45*width
    with page.expect_response(lambda r:'/api/science/array?' in r.url,timeout=90000):
        page.evaluate('window.arrayRefreshForTest()')
        assert page.get_by_role('dialog').count()==1
    page.wait_for_function('document.querySelector(".array-results").getAttribute("aria-busy")==="false"')
    assert page.get_by_role('dialog').count()==1
    assert page.get_by_label('Display zoom').inner_text()=='150%'
    page.get_by_role('button',name='Fit',exact=True).click()
    page.screenshot(path=str(OUT/'array-phase-axes.png'))
    page.keyboard.press('Escape')
    assert page.locator('.antenna-plot .inline-expand').first.evaluate('(e)=>e===document.activeElement')
    page.close()


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    errors=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page(viewport={'width':1600,'height':1100})
        page.on('pageerror',lambda e:errors.append(str(e)))
        requests=[]
        page.on('request',lambda r:requests.append(r.url) if '/api/science/array?' in r.url else None)
        page.goto(URL+'/vis',wait_until='domcontentloaded')
        snapshot=page.request.get(URL+'/api/science/array').json()
        count=len(snapshot['default_inputs'])
        wired_count=len(snapshot['inputs'])
        triangle=count*(count+1)//2
        page.locator('.antenna-plot').first.wait_for(timeout=90000)
        page.wait_for_function('!document.querySelector(".array-results").getAttribute("aria-busy") || document.querySelector(".array-results").getAttribute("aria-busy")==="false"')
        assert page.locator('.antenna-plot').count()==count
        assert page.locator('.map-antenna[aria-pressed=true]').count()==count
        assert page.get_by_role('link',name='Visibilities',exact=True).count()==1
        assert page.get_by_label('Rolling window').input_value()=='24'
        assert all('hours=24' in url for url in requests)
        assert page.locator('.antenna-plot.expanded').count()==0
        assert page.locator('.station-group').count()==7
        assert page.locator('.station-slot.empty').count()==18
        assert page.locator('.station-slot.hidden').count()==wired_count-count
        assert page.locator('.station-slot.selected').count()==count
        assert page.locator('.antenna-plot').first.evaluate('(el)=>getComputedStyle(el).backgroundColor')=='rgb(255, 255, 255)'
        assert page.locator('.antenna-plot').first.bounding_box()['width']>400
        compact_width=page.locator('.antenna-plot').first.bounding_box()['width']
        snapshot=page.request.get(URL+'/api/science/array').json()
        wired={a['packet_idx']:a for a in snapshot['inputs']}
        requests_before=len(requests)
        page.get_by_role('button',name='SNAP order',exact=True).click()
        packets=[int(v) for v in page.locator('.antenna-plot').evaluate_all('(es)=>es.map(e=>e.dataset.packet)')]
        expected=sorted(snapshot['default_inputs'],key=lambda p:(wired[p]['snap'],wired[p]['slot'],wired[p]['adc']))
        assert packets==expected
        assert page.locator('.snap-group').count()==4
        for panel in page.locator('.antenna-plot').all():
            ant=wired[int(panel.get_attribute('data-packet'))]
            assert panel.locator('.wiring-label').inner_text()==f"SNAP {ant['snap']} · SLOT {ant['slot']} · ADC {ant['adc']}"
        assert len(requests)==requests_before,'Layout switch reread visibility data'
        page.screenshot(path=str(OUT/'array-snap-order.png'),full_page=True)
        page.get_by_role('button',name='Station grid',exact=True).click()
        assert page.locator('.antenna-plot').count()==count
        assert compact_width>1.8*page.locator('.antenna-plot').first.bounding_box()['width']
        page.get_by_role('button',name='Compact panels',exact=True).click()
        page.screenshot(path=str(OUT/'array-autos.png'),full_page=True)
        before=len(requests)
        for q in ['Real(V)','Imag(V)','Phase','|V|']:
            page.get_by_role('button',name=q,exact=True).click()
            assert page.locator('.antenna-plot').count()==count
            labels=page.locator('.antenna-plot').first.locator('.axis-label').all_text_contents()
            assert labels==['Frequency (MHz)',f'{q} ({"rad" if q=="Phase" else "counts"})'+(' · log scale' if q=='|V|' else '')],labels
        assert len(requests)==before,'Quantity switch reread the data'
        # The plot itself, not just its small expand button, opens a focus-trapped viewer.
        page.locator('.antenna-plot .inline-expand').first.click()
        width=page.get_by_role('dialog').locator('.array-spectrum svg').bounding_box()['width']
        page.get_by_role('button',name='Zoom in',exact=True).click()
        assert page.get_by_role('dialog').locator('.array-spectrum svg').bounding_box()['width']>1.45*width
        assert page.get_by_label('Display zoom').inner_text()=='150%'
        assert page.locator('.figure-zoom-viewport').evaluate('(e)=>e.scrollWidth>e.clientWidth')
        page.get_by_role('button',name='Fit',exact=True).click()
        page.keyboard.press('Escape')
        page.get_by_role('button',name='Dynamic spectrum',exact=True).click()
        assert page.locator('.array-dynamic img').count()==count
        assert page.locator('.array-dynamic img').first.bounding_box()['height']>=170
        page.screenshot(path=str(OUT/'array-dynamic.png'),full_page=True)
        page.get_by_role('button',name='N21E1, antenna 9',exact=True).click()
        assert page.locator('.antenna-plot').count()==count-1
        assert page.locator('.station-slot.hidden').count()==wired_count-count+1
        assert len(requests)==before,'Antenna toggle reread the data'
        page.get_by_role('button',name=f'Beamforming · {count}',exact=True).click()
        assert page.locator('.antenna-plot').count()==count
        page.get_by_role('button',name='Clear',exact=True).click()
        assert page.locator('.antenna-plot').count()==0
        page.get_by_role('button',name=f'Beamforming · {count}',exact=True).click()
        page.get_by_role('button',name='Cross-correlations',exact=True).click()
        page.wait_for_function('document.querySelector(".array-results").getAttribute("aria-busy")==="false"',timeout=90000)
        assert page.get_by_role('button',name='Dynamic spectrum',exact=True).get_attribute('class')=='active'
        page.get_by_role('button',name='Phase',exact=True).click()
        assert page.locator('.dynamic-y-label').first.inner_text()=='Frequency (MHz)'
        assert 'Time (' in page.locator('.dynamic-x-label').first.inner_text()
        assert 'Phase (rad)' in page.locator('.tile-scale').first.inner_text()
        page.screenshot(path=str(OUT/'array-cross-phase.png'),full_page=True)
        page.get_by_role('button',name='Expand N11E2',exact=True).click()
        assert page.get_by_role('dialog').count()==1
        assert page.get_by_role('dialog').evaluate('(el)=>getComputedStyle(el).backgroundColor')=='rgb(255, 255, 255)'
        page.keyboard.press('Escape')
        assert page.get_by_role('dialog').count()==0
        page.get_by_role('button',name='All pairs',exact=True).click()
        page.wait_for_function('(n)=>document.querySelectorAll(".array-matrix td button img").length===n',arg=triangle,timeout=120000)
        assert page.locator('.array-matrix td button').count()==triangle
        assert page.locator('.array-matrix .matrix-auto').count()==count
        assert page.locator('.array-matrix .matrix-unused').count()==count*(count-1)//2
        assert page.get_by_label('Reference antenna').count()==0
        page.screenshot(path=str(OUT/'array-matrix.png'),full_page=True)
        cell=page.locator('.array-matrix td button').nth(1)
        src=cell.locator('img').get_attribute('src')
        cell.click()
        assert page.get_by_role('dialog').locator('.dynamic-raster > img').get_attribute('src')==src
        assert 'Phase (rad)' in page.get_by_role('dialog').inner_text()
        page.get_by_role('button',name='Zoom in',exact=True).click()
        page.screenshot(path=str(OUT/'array-matrix-expanded.png'))
        page.keyboard.press('Escape')
        # Changing quantity must never display thumbnails for the previous quantity.
        page.get_by_role('button',name='Imag(V)',exact=True).click()
        page.wait_for_function('(n)=>document.querySelectorAll(".array-matrix td button img").length===n',arg=triangle,timeout=120000)
        assert all('Imag(V) (counts)' in s for s in page.locator('.array-matrix td img').evaluate_all('(els)=>els.map(e=>e.alt)'))
        page.get_by_role('button',name='Phase',exact=True).click()
        page.wait_for_function('(n)=>document.querySelectorAll(".array-matrix td button img").length===n',arg=triangle,timeout=120000)
        page.set_viewport_size({'width':390,'height':844})
        assert page.evaluate('document.documentElement.scrollWidth-window.innerWidth')<=1
        page.screenshot(path=str(OUT/'array-mobile.png'),full_page=True)
        page.get_by_role('button',name='Spectrum',exact=True).click()
        assert page.locator('.antenna-plot').first.bounding_box()['width']>300
        assert page.evaluate('document.documentElement.scrollWidth-window.innerWidth')<=1
        page.screenshot(path=str(OUT/'array-mobile-panels.png'),full_page=True)
        # Opening an auto phase detail must keep the exact newest integration.
        page.set_viewport_size({'width':1600,'height':1100})
        with page.expect_response(lambda r:'/api/science/array?' in r.url) as initial:
            page.goto(URL+'/vis',wait_until='domcontentloaded')
        snapshot=initial.value.json()
        page.locator('.antenna-plot').first.wait_for(timeout=90000)
        page.wait_for_function('document.querySelector(".array-results").getAttribute("aria-busy")==="false"')
        page.get_by_role('button',name='Phase',exact=True).click()
        page.get_by_role('button',name='Expand N21E1',exact=True).click()
        with page.expect_response(lambda r:r.url.endswith('/api/science/render'),timeout=45000) as rendered:
            page.get_by_role('button',name='Open stored-pair plot',exact=True).click()
        product=rendered.value.json()
        assert rendered.value.status==200,product
        assert product['selection']['kind']=='phase_spectrum'
        assert product['selection']['spectrum_statistic']=='latest'
        assert product['provenance']['actual_t1']==snapshot['t1']
        assert product['provenance']['samples']==snapshot['samples']
        assert snapshot['selection']['hours']==24
        assert 'Rolling 24 h · updates every minute.' in page.locator('main').inner_text()
        page.locator('.plot-image-trigger').first.click()
        assert page.get_by_role('dialog').count()==1
        page.get_by_role('button',name='Zoom in',exact=True).click()
        page.keyboard.press('Escape')
        page.get_by_label('Geometry preset').select_option('same_row')
        for label in page.locator('.baseline small').all_text_contents():
            a,b=label.split(' × ')
            assert a.split('E')[0]==b.split('E')[0],label
        # Wait for the real minute timer, without pressing Refresh/Render.
        with page.expect_response(lambda r:r.url.endswith('/api/science/render'),timeout=75000) as refreshed:
            pass
        assert refreshed.value.status==200
        rolling=refreshed.value.json()['selection']
        assert rolling['t1']>product['selection']['t1']
        assert abs(rolling['t1']-rolling['t0']-86400)<1
        assert not errors,errors
        check_zoom_refresh(browser)
        browser.close()
    print(json.dumps({'result':'passed','screenshots':str(OUT),'console_errors':errors}))


if __name__=='__main__':main()
