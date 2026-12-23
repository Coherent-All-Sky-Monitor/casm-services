"""GET-only check of the real week view, cached return, and failed refresh."""
import argparse
import asyncio
from datetime import datetime
import json
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from playwright.async_api import async_playwright, expect


async def main(base, output):
    output.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True)
        page=await browser.new_page(viewport={'width':1500,'height':1000})
        errors=[];writes=[];mode='normal';payload=None
        page.on('pageerror',lambda e:errors.append(str(e)))
        async def route_request(route):
            request=route.request
            if request.method not in ('GET','HEAD'):
                writes.append(request.url);await route.abort();return
            if urlsplit(request.url).path=='/api/t1':
                if mode=='failed':
                    await route.fulfill(status=503,json={'detail':'Search history could not finish loading. No partial counts were plotted.'});return
                if mode=='legacy':
                    await route.fulfill(json={**payload,'status':'partial','truncated':True,'reason':'Incomplete historical counts: test warning.'});return
            await route.continue_()
        await page.route('**/api/**',route_request)
        await page.goto(base+'/search',wait_until='domcontentloaded')
        await page.locator('.search-panel-stream img').wait_for()
        async with page.expect_response(lambda r:urlsplit(r.url).path=='/api/t1') as pending:
            await page.get_by_role('button',name='Last week',exact=True).click()
        response=await pending.value;assert response.ok
        payload=await response.json()
        assert payload['status']=='ok' and not payload.get('truncated')
        assert len(payload['time_edges_unix'])==481
        day_counts={}
        for stamp,row in zip(payload['time_edges_unix'],payload['activity']['cands']):
            day=datetime.fromtimestamp(stamp,ZoneInfo('America/Los_Angeles')).date().isoformat()
            day_counts[day]=day_counts.get(day,0)+sum(row)
        # These dates reproduce the reported incident. The script also records
        # all day bins so the evidence stays tied to the actual requested week.
        for day in ('2026-10-23','2026-10-24'):
            if day in day_counts:assert day_counts[day]>0
        image=page.locator('.search-panel-stream img')
        await expect(image).to_have_attribute('src',payload['plot_url'])
        await page.screenshot(path=str(output/'week.png'),full_page=True)
        # An already decoded view must return without decoding it again. Make
        # a new decode hang: the saved plot must still appear immediately.
        await page.locator('nav a[href="/injections"]').click()
        await page.locator('.inj-plot-card').first.wait_for()
        await page.evaluate('''()=>{window.decodeCalls=0;window.originalDecode=HTMLImageElement.prototype.decode;
          HTMLImageElement.prototype.decode=function(){window.decodeCalls++;return new Promise(()=>{});};}''')
        await page.locator('nav a[href="/search"]').click()
        await expect(image).to_have_attribute('src',payload['plot_url'],timeout=1500)
        assert await page.evaluate('decodeCalls')==0
        await page.evaluate('()=>{HTMLImageElement.prototype.decode=window.originalDecode;}')
        saved=await image.get_attribute('src')
        mode='failed'
        await page.get_by_role('button',name='Inspect interval',exact=True).click()
        await expect(page.get_by_text('Search history could not finish loading. No partial counts were plotted.',exact=True)).to_be_visible()
        assert await image.get_attribute('src')==saved
        mode='legacy'
        await page.get_by_role('button',name='Inspect interval',exact=True).click()
        await expect(page.get_by_text('Incomplete historical counts: test warning.',exact=True)).to_be_visible()
        assert await image.get_attribute('src')==saved
        assert not errors,errors
        assert not writes,writes
        report=dict(result='passed',window=[payload['t0'],payload['t1']],rows=payload['n_bin_rows'],
                    candidates=payload['n_candidates'],day_bins=day_counts,page_errors=errors,writes=writes)
        (output/'result.json').write_text(json.dumps(report,indent=2));print(json.dumps(report))
        await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url',default='http://127.0.0.1:8061')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();asyncio.run(main(args.url,args.output))
