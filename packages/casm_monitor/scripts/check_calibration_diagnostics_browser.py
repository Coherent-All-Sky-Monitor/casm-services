"""Read-only browser acceptance against saved diagnostics and real file metadata."""
import json
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright
from casm_io.site import site_path

BASE = 'http://127.0.0.1:8061'
TAG = 'sun_20261020_161306'
OUT = site_path('preview_dir') / 'screenshots/calibration-diagnostics-20261027'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    errors, writes = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1550, 'height': 1100}, accept_downloads=True)
        page.on('pageerror', lambda error: errors.append(str(error)))
        def guard(route):
            if route.request.method not in ('GET', 'HEAD'):
                writes.append(route.request.url)
                route.fulfill(status=400, json={'detail': 'No writes in browser acceptance'})
            else:
                route.continue_()
        page.route('**/api/**', guard)
        preparation_requests = []
        page.on('request', lambda request: preparation_requests.append(request.url))
        page.goto(BASE+'/cal', wait_until='domcontentloaded')
        defaults = page.request.get(BASE+'/api/calibration').json()['defaults']
        expect(page.get_by_label('Solar date', exact=True)).to_have_value(defaults['date'])
        coverage = page.get_by_label('Visibility data coverage', exact=True)
        expect(coverage).to_contain_text('Visibility data found', timeout=30000)
        assert any(parse_qs(urlparse(url).query).get('source_start') == [defaults['source_window'][0]]
                   for url in preparation_requests if urlparse(url).path == '/api/calibration/coverage')
        assert not any('/diagnostic-coverage' in url for url in preparation_requests)
        expect(page.get_by_text('Separate Cyg A validation', exact=False)).to_have_count(0)
        coverage.scroll_into_view_if_needed()
        page.screenshot(path=str(OUT/'uploaded-defaults.png'))
        page.get_by_role('checkbox', name='I reviewed the windows').check()
        expect(page.get_by_role('button', name='Calibrate with the Sun')).to_be_enabled()
        page.goto(BASE+'/cal/'+TAG, wait_until='domcontentloaded')
        history = page.locator('#cal-history')
        expect(history.get_by_label('Samples')).to_have_value('single')
        expect(history).to_contain_text('2026-10-18: no comparison data', timeout=60000)
        expect(history.get_by_role('button', name='Compare days', exact=True)).to_be_enabled()
        image = history.locator('img').first
        image.scroll_into_view_if_needed()
        page.wait_for_function("() => {const i=document.querySelector('#cal-history img');return i&&i.complete&&i.naturalWidth>0}", timeout=60000)
        image.click()
        expect(page.locator('.figure-modal')).to_be_visible()
        with page.expect_download() as download:
            page.locator('.figure-modal').get_by_role('button', name='Download', exact=True).click()
        download.value.save_as(str(OUT/'raw-and-calibrated.png'))
        page.keyboard.press('Escape')
        history.scroll_into_view_if_needed()
        page.screenshot(path=str(OUT/'history.png'))

        page.get_by_role('button', name='03Validate on sky').click()
        date = page.get_by_label('Transit date · UTC')
        expect(date).to_have_value('2026-10-20')
        banner = page.get_by_label('Visibility data coverage', exact=True)
        expect(banner).to_contain_text('Empty visibility file', timeout=30000)
        run = page.get_by_role('button', name='Run stationary transit check')
        expect(run).to_be_disabled()
        banner.scroll_into_view_if_needed()
        page.screenshot(path=str(OUT/'missing-transit.png'))
        date.fill('2026-10-21')
        expect(run).to_be_disabled()
        expect(banner).to_contain_text('Visibility data found', timeout=30000)
        expect(run).to_be_enabled()
        date.fill('2026-10-20')
        expect(run).to_be_disabled()
        expect(banner).to_contain_text('Empty visibility file')
        page.set_viewport_size({'width': 390, 'height': 900})
        banner.scroll_into_view_if_needed()
        page.screenshot(path=str(OUT/'missing-transit-mobile.png'))
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth+1')

        page.goto(BASE+'/cal', wait_until='domcontentloaded')
        page.get_by_label('Solar date', exact=True).fill('2026-10-20')
        night = page.get_by_role('checkbox', name='Subtract a matched night-time')
        expect(page.locator('.cal-sun-peak')).to_contain_text('2026-10-20', timeout=30000)
        night.uncheck()
        expect(page.get_by_label('Visibility data coverage', exact=True)).to_contain_text('Visibility data found', timeout=30000)
        expect(page.get_by_text('Separate Cyg A validation', exact=False)).to_have_count(0)
        page.get_by_role('checkbox', name='I reviewed the windows').check()
        expect(page.get_by_role('button', name='Calibrate with the Sun')).to_be_enabled()
        assert not errors, errors
        assert not writes, writes
        (OUT/'browser.json').write_text(json.dumps(dict(page_errors=errors, server_writes=0,
            bad_transit_blocked=True, good_transit_enabled=True, solar_solve_independent=True,
            history_download=True, missing_day_label=True, mobile_fits=True,
            uploaded_defaults_unchanged=True, prepare_has_no_transit_requests=True,
            source_window=defaults['source_window']), indent=2))
        print('Browser diagnostic checks passed; no writes')
        browser.close()


if __name__ == '__main__':
    main()
