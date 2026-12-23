"""GET-only signed CB display check against a fixed live-cache catalog."""
import argparse
import json
from pathlib import Path
import numpy as np
from playwright.sync_api import sync_playwright


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--url',default='http://127.0.0.1:8063')
    ap.add_argument('--catalog',required=True,type=Path)
    ap.add_argument('--beam',default='57')
    ap.add_argument('--out',required=True,type=Path)
    args=ap.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    catalog=json.loads(args.catalog.read_text())
    catalog['series']=[b for b in catalog['series'] if b['active'] and b['beam'] in ('IB',args.beam)]
    cb=next(b for b in catalog['series'] if b['beam']==args.beam)
    errors=[];writes=[];plots=[];report={}
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=['--disable-gpu'])
        page=browser.new_page(viewport={'width':1500,'height':1100})
        page.set_default_timeout(60000)
        page.on('pageerror',lambda e:errors.append(str(e)))
        def guard(route):
            if route.request.method not in ('GET','HEAD'):
                writes.append(route.request.url);route.abort()
            else:route.continue_()
        page.route('**/api/**',guard)
        page.route('**/api/beams?*',lambda route:route.fulfill(json=catalog))
        def received(response):
            if '/api/beams/plot?' in response.url and cb['series'] in response.url and response.ok:
                plots.append(response.json())
        page.on('response',received)
        page.goto(args.url+'/beams',wait_until='domcontentloaded')
        card=page.locator(f'.beam-card[data-beam="{args.beam}"]')
        card.locator('svg image').wait_for()
        plot=card.locator('.beam-plot')
        page.wait_for_function("document.querySelector('.beam-card[data-beam=\""+args.beam+"\"] .beam-plot')?.getAttribute('aria-busy')==='false'")
        info=plots[-1]
        assert info['scale']=='relative' and info['normalisation']=='matched IB mean'
        assert info['palette']=='RdBu_r' and info['limits'][0]==-info['limits'][1]
        assert card.locator('[data-colour-tick]').count()==5
        assert card.locator('linearGradient stop').count()==17
        curve_range=list(map(float,card.locator('.beam-light-curves').get_attribute('data-range').split(',')))
        assert curve_range[2]<0
        assert card.locator('[data-zero-line]').count()==1
        def check_hover(info):
            data=page.request.get(args.url+info['values']).body()
            raw=np.frombuffer(data,dtype='<f4').reshape(info['width'],info['height'])
            col=info['width']//2
            channel=next(i for i in range(20,info['height']-20) if np.isfinite(raw[col,i]) and raw[col,i]<0)
            t=info['t0']+(col+.5)*(info['t1']-info['t0'])/info['width']
            x0,x1,y0,y1=map(float,plot.get_attribute('data-range').split(','))
            svg=card.locator('.beam-plot > svg');svg.scroll_into_view_if_needed();r=svg.bounding_box()
            page.mouse.move(r['x']+r['width']*(65+590*(t-x0)/(x1-x0))/760,
                            r['y']+r['height']*(20+260*(y1-info['freq'][channel])/(y1-y0))/360)
            page.get_by_role('tooltip').wait_for()
            page.wait_for_function("!document.querySelector('[role=tooltip]')?.innerText.includes('Loading')")
            tip=page.get_by_role('tooltip').inner_text()
            value=float(raw[col,channel])/(info['normalisers'][channel] if info['scale']=='relative' else 1)
            assert info['value_label'] in tip and 'No data' not in tip,tip
            assert f'{value:.6g}' in tip, (value,tip)
            return dict(value=value,text=tip,channel=channel,column=col)
        report['normalised_hover']=check_hover(info)
        report['normalisers_positive']=all(n is not None and n>0 for n in info['normalisers'])
        report['curve_range']=curve_range
        page.mouse.move(10,10);card.screenshot(path=str(args.out/'cb-signed-normalised.png'))
        previous=plot.get_attribute('data-plot-id')
        page.get_by_label('Beam colour scale').select_option('raw')
        page.wait_for_function("([beam,old])=>document.querySelector(`.beam-card[data-beam=\"${beam}\"] .beam-plot`)?.dataset.plotId!==old",arg=[args.beam,previous])
        card.locator('svg image').wait_for();page.wait_for_timeout(150)
        report['raw_hover']=check_hover(plots[-1])
        assert plots[-1]['scale']=='raw'
        # Actual pointer box zoom must load finer bins and retain signed axes.
        before=plot.get_attribute('data-range')
        card.get_by_role('button',name='Box zoom',exact=True).click()
        svg=card.locator('.beam-plot > svg');r=svg.bounding_box()
        page.mouse.move(r['x']+r['width']*.3,r['y']+r['height']*.25)
        page.mouse.down();page.mouse.move(r['x']+r['width']*.55,r['y']+r['height']*.6,steps=8);page.mouse.up()
        page.wait_for_function("([beam,old])=>document.querySelector(`.beam-card[data-beam=\"${beam}\"] .beam-plot`)?.dataset.range!==old",arg=[args.beam,before])
        report['zoom_range']=plot.get_attribute('data-range')
        card.get_by_role('button',name='Reset ranges',exact=True).click()
        page.wait_for_function("([beam,old])=>document.querySelector(`.beam-card[data-beam=\"${beam}\"] .beam-plot`)?.dataset.range===old",arg=[args.beam,before])
        report['zoom_reset']=True
        page.mouse.move(10,10);card.screenshot(path=str(args.out/'cb-signed-raw.png'))
        assert not errors,errors
        assert not writes,writes
        report.update(errors=errors,writes=writes,plot_requests=len(plots),url=args.url)
        (args.out/'browser-result.json').write_text(json.dumps(report,indent=2)+'\n')
        browser.close()
    print(json.dumps(report,indent=2))


if __name__=='__main__':main()
