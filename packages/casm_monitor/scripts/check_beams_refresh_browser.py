"""GET-only regression: delayed JSON/PNG, failed refresh and per-beam bounds."""
import argparse
import asyncio
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright
from casm_io.site import site_path


async def main(url,out=None):
    out = site_path('beams_preview', override=out)
    out.mkdir(parents=True,exist_ok=True)
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True,args=['--disable-gpu'])
        page=await browser.new_page(viewport={'width':1500,'height':1000})
        # Above-the-fold plots must load without waiting for the browser's
        # idle IntersectionObserver callback. Hold it until both are visible.
        await page.add_init_script("""window.beamIntersections=[];
          const OriginalObserver=window.IntersectionObserver;
          window.IntersectionObserver=class extends OriginalObserver {
            constructor(callback,options){super((rows,observer)=>{
              const deliver=()=>callback(rows,observer);
              if(window.beamIntersections)window.beamIntersections.push(deliver);else deliver();
            },options);}
          };""")
        errors=[];writes=[];requests=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        async def guard(route):
            if route.request.method not in ('GET','HEAD'):
                writes.append(route.request.url);await route.abort()
            else:await route.continue_()
        await page.route('**/api/**',guard)
        real=await (await page.request.get(url+'/api/beams?hours=720&combine=true')).json()
        ib=next(dict(b) for b in real['series'] if b['beam']=='IB' and b['parts'])
        cb=next(dict(b) for b in real['series'] if b['beam']!='IB' and b['parts'])
        # These fixture windows are inside genuine cached data. Their different
        # starts reproduce the long IB history / short CB history condition.
        ib['first']+=120;cb['first']+=60;cb['last']-=60
        fixture={**real,'series':[ib,cb]}
        async def catalog(route):await route.fulfill(json=fixture)
        await page.route('**/api/beams?*',catalog)
        json_gate=asyncio.Event();json_gate.set()
        png_gate=asyncio.Event();png_gate.set()
        json_seen=asyncio.Event();png_seen=asyncio.Event()
        fail_json=False;fail_png=False
        async def plot(route):
            series=parse_qs(urlsplit(route.request.url).query)['series'][0]
            requests.append(series)
            if series==cb['series']:
                json_seen.set();await json_gate.wait()
                if fail_json:
                    await route.fulfill(status=503,json={'detail':'simulated refresh failure'});return
            await route.continue_()
        async def png(route):
            png_seen.set();await png_gate.wait()
            if fail_png:await route.fulfill(status=503,body='simulated image failure')
            else:await route.continue_()
        await page.route('**/api/beams/plot?*',plot)
        await page.route('**/api/beams/plots/*.png',png)
        await page.goto(url+'/beams',wait_until='domcontentloaded')
        await page.get_by_role('tab',name='All available data',exact=True).click()
        card=page.locator(f'.beam-card[data-beam="{cb["beam"]}"]')
        await page.locator('.beam-ib svg image').wait_for()
        await card.scroll_into_view_if_needed()
        await card.locator('svg image').wait_for()
        await page.locator('.beam-ib svg image').wait_for()
        await page.evaluate('window.beamIntersections.forEach(f=>f());window.beamIntersections=null')
        async def state():
            return await card.evaluate("""el=>({
                height:el.getBoundingClientRect().height,
                range:el.querySelector('.beam-plot').dataset.range,
                image:el.querySelector('svg image')?.getAttribute('href'),
                curves:[...el.querySelectorAll('[data-curve]')].map(p=>p.getAttribute('d'))
            })""")
        baseline=await state()
        assert list(map(float,baseline['range'].split(',')[:2]))==[cb['first'],cb['last']],f"CB axis {baseline['range']} does not fit {cb['first']} to {cb['last']}"
        ib_range=await page.locator('.beam-ib .beam-plot').get_attribute('data-range')
        assert list(map(float,ib_range.split(',')[:2]))==[ib['first'],ib['last']]
        assert await page.locator('.beam-ib .beam-plot').get_attribute('data-display-bin')==await card.locator('.beam-plot').get_attribute('data-display-bin')
        if max(ib['last'],cb['last'])-min(ib['first'],cb['first'])<=90000:
            assert await card.locator('.beam-plot').get_attribute('data-display-bin')=='10'
        # Record every painted frame, including transient image/curve removals.
        await card.evaluate("""el=>{
          window.beamRefreshFrames=[];window.beamRefreshWatching=true;
          const sample=()=>{if(!window.beamRefreshWatching)return;
            window.beamRefreshFrames.push({image:el.querySelector('svg image')?.getAttribute('href')??null,
              range:el.querySelector('.beam-plot')?.dataset.range,
              curves:el.querySelectorAll('[data-curve]').length});requestAnimationFrame(sample);};sample();
        }""")
        json_seen.clear();png_seen.clear();json_gate.clear();png_gate.clear()
        cb['last']+=30;cb['parts']+=1
        await page.get_by_role('button',name='Refresh',exact=True).click()
        await asyncio.wait_for(json_seen.wait(),10)
        await page.wait_for_timeout(800)
        assert await state()==baseline,'plot cleared or changed while JSON was pending'
        json_gate.set();await asyncio.wait_for(png_seen.wait(),20)
        await page.wait_for_timeout(800)
        assert await state()==baseline,'plot or axes changed before PNG decoded'
        png_gate.set()
        await page.wait_for_function("([beam,old])=>document.querySelector(`[data-beam='${beam}'] svg image`)?.getAttribute('href')!==old",arg=[cb['beam'],baseline['image']])
        after=await state()
        assert list(map(float,after['range'].split(',')[:2]))==[cb['first'],cb['last']]
        frames=await page.evaluate('window.beamRefreshFrames')
        assert frames and all(f['image'] and f['curves']==5 for f in frames),frames
        assert all(f['range']==(baseline['range'] if f['image']==baseline['image'] else after['range']) for f in frames)
        await page.evaluate('window.beamRefreshWatching=false')
        # IB backfill must not refetch or stretch the unchanged CB.
        requests.clear();ib['first']-=60;ib['parts']+=1
        await page.get_by_role('button',name='Refresh',exact=True).click()
        await page.wait_for_function("t=>Number(document.querySelector('.beam-ib .beam-plot').dataset.range.split(',')[0])===t",arg=ib['first'])
        assert cb['series'] not in requests and await state()==after
        # Retain the last complete plot if an image or metadata refresh fails.
        fail_png=True;cb['first']+=15;cb['parts']+=1
        await page.get_by_role('button',name='Refresh',exact=True).click()
        await card.get_by_text('Update unavailable · showing the saved plot.',exact=True).wait_for()
        assert await state()==after
        fail_png=False;fail_json=True;cb['first']+=15;cb['parts']+=1;json_seen.clear()
        await page.get_by_role('button',name='Refresh',exact=True).click()
        await asyncio.wait_for(json_seen.wait(),10)
        await page.wait_for_timeout(500)
        assert await state()==after
        # A later successful refresh replaces the preserved snapshot normally.
        fail_json=False;cb['parts']+=1
        await page.get_by_role('button',name='Refresh',exact=True).click()
        await page.wait_for_function("([beam,t])=>Number(document.querySelector(`[data-beam='${beam}'] .beam-plot`).dataset.range.split(',')[0])===t",arg=[cb['beam'],cb['first']])
        await card.screenshot(path=str(out/'beam-refresh-stable.png'))
        assert not errors,errors
        assert not writes,writes
        await browser.close()
    report={'result':'passed','frames_without_blank':len(frames),'page_errors':errors,'writes':writes}
    (out/'refresh-check.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report))


if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--url',default='http://127.0.0.1:8063')
    ap.add_argument('--output',type=Path)
    args=ap.parse_args();asyncio.run(main(args.url,args.output))
