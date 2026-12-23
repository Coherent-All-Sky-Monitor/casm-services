"""GET-only live-data check: local Today, restart history and retained pixels."""
import argparse
import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import numpy as np
from playwright.async_api import async_playwright
from casm_io.site import site_path


async def main(url):
    out=site_path('beams_restart_dir');out.mkdir(exist_ok=True)
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True,args=['--disable-gpu'])
        page=await browser.new_page(viewport={'width':1500,'height':1000})
        errors=[];writes=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        async def guard(route):
            if route.request.method not in ('GET','HEAD'):
                writes.append(route.request.url);await route.abort()
            else:await route.continue_()
        await page.route('**/api/**',guard)
        real=await (await page.request.get(url+'/api/beams?hours=720&combine=true')).json()
        ib=next(b for b in real['series'] if b['beam']=='IB' and len(b.get('observations',[]))>=2)
        sources=sorted(ib['observations'],key=lambda o:o['observation'])
        old,new=sources[-2:]
        assert old['last']<new['first'],sources
        before={**ib,**{k:old[k] for k in ('series','first','last','parts')},'observations':[old]}
        fixture={**real,'series':[before]}
        async def catalog(route):await route.fulfill(json=fixture)
        await page.route('**/api/beams?*',catalog)
        await page.goto(url+'/beams',wait_until='domcontentloaded')
        card=page.locator('.beam-ib');plot=card.locator('.beam-plot')
        await card.locator('svg image').wait_for()
        assert await page.get_by_role('tab',name='Today',exact=True).get_attribute('aria-selected')=='true'
        start,end,*_=map(float,(await plot.get_attribute('data-range')).split(','))
        assert start==max(real['today']['start'],old['first']) and end==old['last']
        assert await plot.get_attribute('data-display-bin')=='10'
        saved=await card.locator('svg image').get_attribute('href')
        gate=asyncio.Event();seen=asyncio.Event()
        async def hold(route):
            if parse_qs(urlsplit(route.request.url).query)['series'][0]==ib['series']:
                seen.set();await gate.wait()
            await route.continue_()
        await page.route('**/api/beams/plot?*',hold)
        fixture={**real,'series':[ib]}
        await page.get_by_role('button',name='Refresh',exact=True).click()
        await asyncio.wait_for(seen.wait(),10)
        assert await card.locator('svg image').get_attribute('href')==saved
        assert float((await plot.get_attribute('data-range')).split(',')[1])==old['last']
        gate.set()
        await page.wait_for_function('(t)=>Number(document.querySelector(".beam-plot").dataset.range.split(",")[1])===t',arg=ib['last'])
        assert await page.locator('.beam-card').count()==1
        ident=await plot.get_attribute('data-plot-id')
        # Read the actual plot response to verify that the restart gap has no
        # invented samples in either the raster values or the channel curves.
        params=dict(series=ib['series'],t0=start,t1=ib['last'],f0=390.6402587890625,f1=484.3902587890625,time_bin=10)
        response=await page.request.get(url+'/api/beams/plot',params=params);assert response.ok
        data=await response.json();assert data['id']==ident
        values=np.frombuffer(await (await page.request.get(url+data['values'])).body(),dtype='<f4').reshape(data['width'],data['height'])
        times=data['t0']+(np.arange(data['width'])+.5)*data['display_dt']
        gap=(times>old['last']+10)&(times<new['first']-10)
        assert gap.any() and np.isnan(values[gap]).all()
        assert all(all(v is None for v,inside in zip(c['values'],gap) if inside) for c in data['channel_curves'])
        await page.get_by_role('group',name='Beam timezone').get_by_role('button',name='UTC',exact=True).click()
        await card.locator('svg image').wait_for()
        assert float((await plot.get_attribute('data-range')).split(',')[0])==start
        await page.get_by_role('tab',name='All available data',exact=True).click()
        await card.locator('svg image').wait_for()
        assert list(map(float,(await plot.get_attribute('data-range')).split(',')[:2]))==[ib['first'],ib['last']]
        await page.get_by_role('button',name='Refresh',exact=True).click()
        assert await page.get_by_role('tab',name='All available data',exact=True).get_attribute('aria-selected')=='true'
        # With no samples today, default to retained history; when today's
        # first samples become available, restore the Today default.
        fixture={**real,'series':[ib],'today':{**real['today'],'start':real['today']['end'],'end':real['today']['end']+86400}}
        await page.reload();await card.locator('svg image').wait_for()
        assert await page.get_by_role('tab',name='Today',exact=True).count()==0
        fixture={**real,'series':[ib]}
        await page.get_by_role('button',name='Refresh',exact=True).click()
        await page.wait_for_function('document.querySelector("[role=tab][aria-selected=true]")?.textContent==="Today"')
        await card.locator('svg image').wait_for()
        await page.screenshot(path=str(out/'today-joined.png'),full_page=False)
        assert not errors,errors
        assert not writes,writes
        report=dict(result='passed',today=real['today'],source_observations=[o['observation'] for o in sources],
                    gap_bins=int(gap.sum()),page_errors=errors,writes=writes)
        (out/'today-check.json').write_text(json.dumps(report,indent=2));print(json.dumps(report))
        await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--url',default='http://127.0.0.1:8063')
    asyncio.run(main(parser.parse_args().url))
