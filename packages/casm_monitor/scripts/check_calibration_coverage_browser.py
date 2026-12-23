"""Check served preparation against real file metadata; intercept all job writes."""
import json
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright
from casm_io.site import site_path

BASE = 'http://127.0.0.1:8061'
OUT = site_path('preview_dir') / 'screenshots/calibration-coverage-20261026'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    errors, writes, checks = [], [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 1100}, timezone_id='Asia/Tokyo')
        page.on('pageerror', lambda error: errors.append(str(error)))

        def guard(route):
            if route.request.method not in ('GET', 'HEAD'):
                writes.append({'url': route.request.url, 'body': route.request.post_data_json})
                route.fulfill(status=400, json={'detail': 'Browser check intercepted this request. No job submitted.'})
            else:
                route.continue_()

        page.route('**/api/**', guard)
        page.goto(BASE + '/cal', wait_until='domcontentloaded')
        date = page.get_by_label('Solar date', exact=True)
        date.wait_for()
        with page.expect_response(lambda response: urlparse(response.url).path == '/api/calibration'
                                 and 'date=2026-10-20' in response.url):
            date.fill('2026-10-20')
        page.get_by_role('group', name='Solve time zone').get_by_role('button', name='UTC', exact=True).click()
        page.get_by_label('Solve start', exact=True).fill('2026-10-20T19:08')
        page.get_by_label('Solve end', exact=True).fill('2026-10-20T20:08')
        night = page.get_by_role('checkbox', name='Subtract a matched night-time')
        night.check()
        page.get_by_label('Static start', exact=True).fill('2026-10-20T03:00')
        page.get_by_label('Static end', exact=True).fill('2026-10-20T03:30')
        banner = page.get_by_label('Visibility data coverage', exact=True).first
        expect(banner).to_contain_text('Missing or unusable visibility data')
        expect(banner).to_contain_text('Empty visibility file')
        expect(banner).to_contain_text('2026-10-19 20:00:00 PDT')
        expect(banner).to_contain_text('2026-10-20 03:00:00 UTC')
        solve = page.get_by_role('button', name='Calibrate with the Sun')
        review = page.get_by_role('checkbox', name='I reviewed the windows')
        review.check()
        expect(solve).to_be_disabled()
        banner.screenshot(path=str(OUT / 'missing-night.png'))
        checks.append('real empty night files block submission with UTC/PDT intervals')

        night.uncheck()
        expect(page.get_by_label('Static start', exact=True)).to_have_count(0)
        expect(page.locator('[data-window="Suggested static"]')).to_have_count(0)
        expect(banner).to_contain_text('Visibility data found')
        review.check()
        expect(solve).to_be_enabled()
        page.screenshot(path=str(OUT / 'no-night.png'), full_page=True)

        # Hold an obsolete night check while a new no-night check completes.
        held = []
        def hold(route):
            if 'night_start' in parse_qs(urlparse(route.request.url).query):
                held.append(route)
            else:
                route.continue_()
        page.route('**/api/calibration/coverage?*', hold)
        night.check()
        page.wait_for_timeout(500)
        expect(solve).to_be_disabled()
        assert held
        night.uncheck()
        expect(banner).to_contain_text('Visibility data found')
        review.check()
        expect(solve).to_be_enabled()
        for route in held:
            route.fulfill(json={'available': False, 'windows': []})
        page.wait_for_timeout(100)
        expect(banner).to_contain_text('Visibility data found')
        expect(solve).to_be_enabled()
        page.unroute('**/api/calibration/coverage?*', hold)
        checks.append('obsolete night response cannot override newer no-night approval')

        solve.click()
        assert writes[-1]['body']['static_window'] is None
        assert writes[-1]['body']['night_window'] is None
        assert writes[-1]['body']['use_night_window'] is False
        checks.append('no-night submit payload contains no night or static window')

        night.check()
        page.get_by_label('Static start', exact=True).fill('2026-10-21T03:00')
        page.get_by_label('Static end', exact=True).fill('2026-10-21T03:30')
        expect(banner).to_contain_text('Visibility data found')
        review.check()
        expect(solve).to_be_enabled()
        solve.click()
        assert writes[-1]['body']['use_night_window'] is True
        assert writes[-1]['body']['night_window'] == writes[-1]['body']['static_window']
        checks.append('readable requested night interval passes and is explicitly submitted')

        page.set_viewport_size({'width': 360, 'height': 900})
        page.get_by_label('Static start', exact=True).fill('2026-10-20T03:00')
        page.get_by_label('Static end', exact=True).fill('2026-10-20T03:30')
        expect(banner).to_contain_text('Empty visibility file')
        banner.scroll_into_view_if_needed()
        page.screenshot(path=str(OUT / 'missing-night-mobile.png'))
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth + 1')
        assert not errors, errors
        assert all(urlparse(item['url']).path == '/api/calibration/builds' for item in writes), writes
        result = {'checks': checks, 'page_errors': errors, 'intercepted_submissions': writes,
                  'live_submissions': 0, 'screenshot_directory': str(OUT)}
        (OUT / 'result.json').write_text(json.dumps(result, indent=2))
        print(json.dumps({**result, 'intercepted_submissions': len(writes)}, indent=2))
        browser.close()


if __name__ == '__main__':
    main()
