"""GET-only browser check of the enabled outrigger alongside core spectra."""
import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8061')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width':1500,'height':1100})
        errors, writes = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))

        def guard(route):
            if route.request.method not in {'GET','HEAD'}:
                writes.append(route.request.url)
                route.abort()
            else:
                route.continue_()

        page.route('**/api/**', guard)
        page.goto(args.url+'/snaps')
        boards = page.request.get(args.url+'/api/snaps/boards').json()['boards']
        receiver = next(b for b in boards if b['role'] == 'outrigger')
        adc = next(i['adc'] for i in receiver['inputs'] if i['show_by_default'])
        key = f"{receiver['ip']}/{adc}"
        card = page.locator(f'.snap-spectrum-card[data-input-key="{key}"]')
        expect(card).to_be_visible(timeout=60000)
        expect(card.locator('.snap-trace')).to_have_attribute('d', re.compile('.*L.*'))
        expect(card).not_to_have_class(re.compile('in-beamforming'))
        members = page.request.get(args.url+'/api/snap-workspace/beamforming').json()
        expected = {f"{i['ip']}/{i['adc']}" for i in members['inputs'] if i['beamforming']}
        expect(page.locator('.snap-spectrum-card')).to_have_count(len(expected)+1)
        actual = set(page.locator('.snap-spectrum-card').evaluate_all('es=>es.map(e=>e.dataset.inputKey)'))
        assert actual == expected | {key}
        health = page.request.get(args.url+'/api/snap-workspace/health').json()
        assert health['streaming']['total'] == 4 and health['timing']['total'] == 4
        extra = next(b for b in health['boards'] if b['ip']==receiver['ip'])
        assert extra['acquisition_status']['state'] == 'ok'
        assert extra['pps_status']['alignment'] == 'unknown'
        assert page.locator('.snap-health-chip').count() == 5
        card.get_by_role('button', name='Inspect', exact=True).click()
        card.locator('svg').hover(position={'x':160,'y':65})
        expect(card.locator('.snap-readout')).to_contain_text('MHz')
        card.screenshot(path=str(args.output/'outrigger-spectrum.png'))
        page.locator('.snap-health-section').screenshot(path=str(args.output/'board-status.png'))
        for label in ('Compact · station order','Station grid','Compact · SNAP order'):
            page.get_by_role('button',name=label,exact=True).click()
            expect(card).to_be_visible()
        page.get_by_role('switch',name='All 12 ADCs per SNAP',exact=False).click()
        expect(page.locator('.snap-spectrum-card')).to_have_count(60)
        page.get_by_role('switch',name='All 12 ADCs per SNAP',exact=False).click()
        expect(page.locator('.snap-spectrum-card')).to_have_count(len(expected)+1)
        with page.expect_response(lambda r:'/spectra-playback-frames?' in r.url,timeout=60000) as response:
            page.get_by_role('button',name='History',exact=True).click()
        assert response.value.status == 200
        dialog = page.get_by_role('dialog',name='SNAP history playback')
        expect(dialog.locator('.snap-movie-stage')).to_have_attribute('aria-busy','false',timeout=60000)
        expect(dialog.locator(f'.snap-movie-card[data-input-key="{key}"]')).to_be_visible()
        page.get_by_role('button',name='Close playback',exact=True).click()
        assert not writes and not errors, (writes,errors)
        result = dict(url=args.url, default_panels=len(expected)+1, all_adc_panels=60,
                      status=health, browser_errors=errors, blocked_writes=writes)
        (args.output/'browser.json').write_text(json.dumps(result,indent=2))
        browser.close()
        print(json.dumps({k:result[k] for k in ('url','default_panels','all_adc_panels','browser_errors','blocked_writes')}))


if __name__ == '__main__':
    main()
