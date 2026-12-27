"""Read-only hover checks of the live waterfalls (History: check_history_browser.py). No operational POSTs."""
import asyncio
import json

from playwright.async_api import async_playwright
from casm_io.site import site_path

OUT = site_path('preview_dir') / 'visibility-hover-check'


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport=dict(width=1500, height=1050))
        errors, writes = [], []
        page.on('pageerror', lambda e: errors.append(str(e)))

        async def guard(route):
            if route.request.method not in ('GET', 'HEAD'):
                writes.append(route.request.url)
                await route.abort()
            else:
                await route.continue_()
        await page.route('**/api/**', guard)

        async def click(loc):
            await loc.evaluate('(e)=>e.click()')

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
        await click(page.get_by_role('button', name='Autocorrelations', exact=True))
        await click(page.get_by_role('button', name='Dynamic spectrum', exact=True))
        await page.wait_for_function('document.querySelector(".dynamic-raster")?.getAttribute("aria-label")==="Power (dB) dynamic spectrum"')
        auto = await hover(page.locator('.dynamic-raster').first)
        assert 'Power (dB)' in auto, auto
        assert not errors, errors
        assert not writes, writes
        result = dict(live=live, zoom=zoom, auto_power=auto, errors=errors, operational_writes=writes)
        OUT.joinpath('result.json').write_text(json.dumps(result, indent=2)+'\n')
        print(json.dumps(result, indent=2))
        await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
