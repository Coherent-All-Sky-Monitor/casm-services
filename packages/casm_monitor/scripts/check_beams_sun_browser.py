"""GET-only solar annotation checks with browser-local clock/catalog fixtures."""
import argparse
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright
from casm_io.site import site_path


def main(url):
    out = site_path('beams_preview')
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=['--disable-gpu'])
        page = browser.new_page(viewport={'width': 1400, 'height': 1000})
        errors, writes, reads = [], [], []
        page.on('pageerror', lambda e: errors.append(str(e)))
        def guard(route):
            if route.request.method not in ('GET', 'HEAD'):
                writes.append(route.request.url); route.abort()
            else: route.continue_()
        page.route('**/api/**', guard)
        page.on('request', lambda r: reads.append(r.url) if '/api/beams/plot' in r.url else None)
        real = page.request.get(url+'/api/beams?hours=720&combine=true').json()
        cb = next(dict(b) for b in real['series'] if b['beam'] != 'IB' and b['parts'])
        start, end = cb['first'], cb['last']; span = end-start
        now = (start+end)/2
        day = datetime.fromtimestamp(now, ZoneInfo('America/Los_Angeles')).date().isoformat()
        cb['solar_passages'] = [dict(start=start+.25*span, end=start+.75*span, peak=now, peak_response=.95, local_date=day, basis='array_factor_half_power')]
        cb['solar_model_day'] = day
        cb['fwhm_az_deg'] = 10.4; cb['fwhm_alt_deg'] = 6.2
        fixture = {**real, 'series': [cb], 'window': [now-86400, now],
                   'sun': dict(checked=now, alt_deg=cb['alt_deg'], az_deg=cb['az_deg'])}
        page.route('**/api/beams?*', lambda r: r.fulfill(json=fixture))
        page.goto(url+'/beams', wait_until='domcontentloaded')
        page.get_by_role('tab', name='All available data', exact=True).click()
        page.locator('.beam-plot > svg image').wait_for()
        overview_bin=float(page.locator('.beam-plot').get_attribute('data-display-bin'))
        marker = page.locator('.beam-sun-marker')
        assert 'Sun now: 0.0° from beam centre' in marker.inner_text()
        assert 'In modelled window now' in marker.inner_text()
        assert page.get_by_text('FWHM: 10.4° az × 6.2° alt', exact=True).count() == 1
        assert 'PDT' in marker.inner_text()
        band = marker.locator('[data-solar-window]')
        assert abs(float(band.get_attribute('x')) - (65+590*.25)) < .01
        assert abs(float(band.get_attribute('width')) - 590*.5) < .01
        assert marker.locator('[data-solar-now]').get_attribute('data-outside') == ''
        assert page.locator('.beams-note').count() == 0
        assert 'Sun model ≥50%' not in marker.inner_text()
        # The small live annotation ticks without fetching a new plot or image.
        page.wait_for_timeout(200)
        before = page.locator('.beam-plot > svg image').get_attribute('href')
        reads.clear(); page.wait_for_timeout(10500)
        assert float(marker.get_attribute('data-now')) >= now+10
        assert not reads, reads
        assert page.locator('.beam-plot > svg image').get_attribute('href') == before
        page.locator('.beam-card').screenshot(path=str(out/'beam-sun-marker.png'))
        # Time labels change to UTC, with identical absolute marker coordinates.
        page.get_by_role('group', name='Beam timezone').get_by_role('button', name='UTC', exact=True).click()
        page.locator('.beam-plot > svg image').wait_for()
        assert 'UTC' in marker.inner_text()
        assert abs(float(marker.locator('[data-solar-window]').get_attribute('x'))-(65+590*.25)) < .01
        # Zoom clips the band to the displayed raster bounds.
        svg = page.locator('.beam-plot > svg'); svg.scroll_into_view_if_needed(); r = svg.bounding_box()
        page.mouse.move(r['x']+r['width']*.13, r['y']+r['height']*.25)
        page.mouse.down(); page.mouse.move(r['x']+r['width']*.84, r['y']+r['height']*.7, steps=5); page.mouse.up()
        page.wait_for_function('(t)=>Number(document.querySelector(".beam-plot").dataset.range.split(",")[0])>t', arg=start)
        assert marker.get_attribute('data-range') == ','.join(page.locator('.beam-plot').get_attribute('data-range').split(',')[:2])
        assert float(page.locator('.beam-plot').get_attribute('data-display-bin'))<=overview_bin
        band = marker.locator('[data-solar-window]')
        assert float(band.get_attribute('x')) >= 65
        assert float(band.get_attribute('x'))+float(band.get_attribute('width')) <= 655.01
        page.get_by_role('button', name='Reset ranges', exact=True).click()
        page.wait_for_function('(t)=>Number(document.querySelector(".beam-plot").dataset.range.split(",")[0])===t', arg=start)
        # Now outside the available data is an arrow, never a false in-range tick.
        fixture['window'][1] = end+3600; fixture['sun']['checked'] = end+3600
        page.get_by_role('button', name='Refresh', exact=True).click()
        page.wait_for_function('document.querySelector("[data-solar-now]")?.dataset.outside==="after"')
        assert 'Now →' in marker.inner_text()
        assert marker.locator('[data-solar-now] path').count() == 0
        fixture['sun']['checked'] = end-3600
        page.get_by_role('button', name='Refresh', exact=True).click()
        marker.get_by_text('Sun position stale', exact=True).wait_for()
        cb['solar_passages'] = [dict(start=end+300, end=end+900, peak=end+600, peak_response=.95, local_date=day, basis='array_factor_half_power')]
        page.get_by_role('button', name='Refresh', exact=True).click()
        page.wait_for_function('document.querySelector(".beam-sun-marker")?.textContent.includes("awaiting data")')
        cb['last'] = end+600; cb['parts'] += 1
        page.get_by_role('button', name='Refresh', exact=True).click()
        marker.locator('[data-solar-window]').wait_for()
        assert 'awaiting data' not in marker.inner_text()
        # Future schedule dates must never be presented as today's transit.
        cb['solar_passages'] = [dict(start=end+86400, end=end+90000, peak=end+88000, peak_response=.9, local_date='2099-01-01', basis='array_factor_half_power')]
        cb['solar_model_day'] = '2099-01-01'
        page.get_by_role('button', name='Refresh', exact=True).click()
        marker.get_by_text('Prediction unavailable today', exact=True).wait_for()
        assert marker.locator('[data-solar-window]').count() == 0
        assert 'outside shown data' not in marker.inner_text()
        page.set_viewport_size({'width': 390, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
        assert not errors, errors
        assert not writes, writes
        browser.close()
    print(json.dumps(dict(result='passed', page_errors=errors, writes=writes)))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--url', default='http://127.0.0.1:8063')
    main(ap.parse_args().url)
