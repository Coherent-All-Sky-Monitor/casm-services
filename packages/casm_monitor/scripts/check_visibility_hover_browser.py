"""Read-only live UI + saved movie hover/cadence checks. No operational POSTs."""
import asyncio
import json
import statistics

from playwright.async_api import async_playwright
from casm_io.site import site_path

OUT = site_path('preview_dir') / 'visibility-hover-check'


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport=dict(width=1500, height=1050))
        errors, writes, manifests, chunk_requests = [], [], [], []
        gate = asyncio.Event()
        gate.set()
        fail_forward = False
        fail_after = 0
        page.on('pageerror', lambda e: errors.append(str(e)))

        async def guard(route):
            nonlocal fail_forward
            if route.request.method not in ('GET', 'HEAD'):
                writes.append(route.request.url)
                await route.abort()
            else:
                if '/array/playback-chunk?' in route.request.url:
                    chunk_requests.append(route.request.url)
                    if fail_forward and 'encoding=complex' in route.request.url:
                        from urllib.parse import parse_qs, urlparse
                        t0 = float(parse_qs(urlparse(route.request.url).query)['t0'][0])
                        if t0 > fail_after:  # first stamp after the current frame: a forward read
                            fail_forward = False
                            await route.fulfill(status=503, content_type='application/json', body='{"detail":"Test forward-read failure"}')
                            return
                    await asyncio.sleep(.2)  # additional tunnel-like latency
                    await gate.wait()
                await route.continue_()
        await page.route('**/api/**', guard)

        async def response(r):
            if '/array/playback?' in r.url and r.ok:
                manifests.append(await r.json())
        page.on('response', response)

        async def click(loc):
            await loc.evaluate('(e)=>e.click()')

        async def ready():
            await page.wait_for_function('document.querySelector(".vis-movie .snap-movie-stage")?.getAttribute("aria-busy")==="false"', timeout=180000)

        async def hover(loc, x=.55, y=.4):
            await loc.scroll_into_view_if_needed()
            r = await loc.bounding_box()
            await page.mouse.move(r['x']+r['width']*x, r['y']+r['height']*y)
            await page.wait_for_function('''()=>{const e=document.querySelector('.dynamic-hover-readout');
              return e && !/Loading|unavailable|expired/.test(e.textContent);}''', timeout=10000)
            text = await page.locator('.dynamic-hover-readout').inner_text()
            assert 'MHz' in text and any(z in text for z in ('GMT', 'UTC', 'PDT', 'PST')), text
            return text

        await page.goto('http://127.0.0.1:8061/vis', wait_until='domcontentloaded')
        await page.wait_for_selector('.antenna-plot', timeout=90000)
        await click(page.get_by_role('button', name='Cross-correlations', exact=True))
        await page.wait_for_selector('.dynamic-raster', timeout=90000)
        live = await hover(page.locator('.dynamic-raster').first)
        assert '|V| (counts)' in live, live
        await click(page.locator('.antenna-plot .inline-expand').first)
        zoom = await hover(page.locator('.figure-modal .dynamic-raster').first)
        await page.screenshot(path=str(OUT/'live-hover.png'))
        await click(page.locator('.figure-modal').get_by_role('button', name='Close ×', exact=True))
        await click(page.get_by_role('button', name='History', exact=True))
        await ready()
        movie = await hover(page.locator('.vis-movie canvas').first)
        # A delayed seek must retain the last complete canvas and timestamp.
        gate.clear()
        await click(page.locator('.vis-movie-trigger').first)
        await click(page.locator('.figure-modal').get_by_role('button', name='Zoom in', exact=True))
        old_frame = await page.locator('.figure-modal canvas').get_attribute('data-frame')
        target = len(manifests[-1]['times'])-1
        async def seek(index, label='Visibility saved time'):
            await page.get_by_label(label, exact=True).evaluate('''(e,v)=>{
              Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(e,String(v));
              e.dispatchEvent(new Event('input',{bubbles:true}));}''', index)
        await seek(target, 'Zoomed baseline saved time')
        await page.wait_for_function('document.querySelector(".snap-movie-stage")?.getAttribute("aria-busy")==="true"')
        assert await page.locator('.figure-modal canvas').get_attribute('data-frame') == old_frame
        assert await page.locator('.figure-modal').get_by_role('button', name='Download', exact=True).is_disabled()
        gate.set()
        await ready()
        assert await page.locator('.figure-modal canvas').get_attribute('data-frame') == str(target)
        assert await page.get_by_label('Display zoom').inner_text() == '150%'
        await click(page.locator('.figure-modal').get_by_role('button', name='Close ×', exact=True))
        await seek(manifests[-1]['first_frame'])
        await ready()
        # High-speed playback should keep contiguous frames and never blank them.
        await page.get_by_label('Visibility playback speed', exact=True).select_option('32')
        await page.evaluate('''()=>{window.frameEvents=[];const e=document.querySelector('.snap-movie-stage');
          window.frameObserver=new MutationObserver(()=>window.frameEvents.push([performance.now(),e.dataset.frame,e.getAttribute('aria-busy')]));
          window.frameObserver.observe(e,{attributes:true,attributeFilter:['data-frame','aria-busy']});}''')
        await click(page.get_by_role('button', name='Play visibility playback', exact=True))
        await page.wait_for_function('window.frameEvents.filter(e=>e[2]==="false").length>=100', timeout=60000)
        await click(page.get_by_role('button', name='Pause visibility playback', exact=True))
        events = await page.evaluate('window.frameObserver.disconnect();window.frameEvents')
        frames = [e for e in events if e[2] == 'false']
        assert all(e[1] is not None for e in events), events
        assert all(int(b[1]) == int(a[1])+1 for a, b in zip(frames, frames[1:])), frames
        waits = [e for e in events if e[2] == 'true']
        assert not waits, waits
        intervals = [b[0]-a[0] for a, b in zip(frames, frames[1:])]
        await click(page.locator('.vis-movie-trigger').first)
        expanded = await hover(page.locator('.figure-modal canvas'))
        await page.screenshot(path=str(OUT/'history-hover.png'))
        await click(page.locator('.figure-modal').get_by_role('button', name='Close ×', exact=True))
        await click(page.locator('[aria-label="Playback quantity"]').get_by_role('button', name='Phase', exact=True))
        phase = await hover(page.locator('.vis-movie canvas').first)
        assert 'Phase (rad)' in phase, phase
        fail_forward = True
        fail_after = manifests[-1]['times'][int(await page.get_by_label('Visibility saved time', exact=True).input_value())]
        await page.get_by_label('Playback view', exact=True).select_option('spectrum')
        await page.get_by_text('Test forward-read failure', exact=True).wait_for(timeout=30000)
        await click(page.get_by_role('button', name='Reload saved sequence', exact=True))
        await ready()
        assert not await page.get_by_text('Test forward-read failure', exact=True).count()
        await click(page.get_by_role('button', name='Close visibility playback', exact=True))
        await click(page.get_by_role('button', name='Autocorrelations', exact=True))
        await click(page.get_by_role('button', name='Dynamic spectrum', exact=True))
        await page.wait_for_function('document.querySelector(".dynamic-raster")?.getAttribute("aria-label")==="Power (dB) dynamic spectrum"')
        auto = await hover(page.locator('.dynamic-raster').first)
        assert 'Power (dB)' in auto, auto
        assert not errors, errors
        assert not writes, writes
        result = dict(live=live, zoom=zoom, movie=movie, expanded=expanded, phase=phase, auto_power=auto, delayed_seek_retained_frame=True, forward_failure_retry=True,
                      frames=len(frames), buffering_events=len(waits),
                      median_ms=statistics.median(intervals), max_ms=max(intervals),
                      chunk_requests=len(chunk_requests), additional_latency_ms=200,
                      errors=errors, operational_writes=writes)
        OUT.joinpath('result.json').write_text(json.dumps(result, indent=2)+'\n')
        print(json.dumps(result, indent=2))
        await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
