"""GET-only UI check: streaming labels and Overview count match saved evidence."""
import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright, expect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8061')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1500,height=1100))
        errors, writes = [], []
        page.on('pageerror',lambda e:errors.append(str(e)))
        def guard(route):
            if route.request.method not in {'GET','HEAD'}:
                writes.append(route.request.url)
                route.abort()
            else:
                route.continue_()
        page.route('**/api/**',guard)
        with page.expect_response(lambda r:r.url.endswith('/api/snap-workspace/health')) as response:
            page.goto(args.url+'/snaps')
        data = response.value.json()
        expect(page.locator('.snap-health-chip')).to_have_count(len(data['boards']))
        for board in data['boards']:
            chip=page.locator('.snap-health-chip').filter(has_text=board['ip'])
            expect(chip).to_contain_text('Streaming · '+board['streaming']['label'])
            badge=chip.locator('.snap-health-badge').filter(has_text='Streaming')
            expect(badge).to_have_attribute('class','snap-health-badge '+board['streaming']['state'])
        page.locator('.snap-health-section').screenshot(path=str(args.output/'status.png'))
        page.get_by_text('Board status details',exact=True).click()
        expect(page.locator('.snap-health-box').filter(has_text='Last TX check · hourly')).to_have_count(len(data['boards']))
        page.locator('.snap-health-section').screenshot(path=str(args.output/'details.png'))
        with page.expect_response(lambda r:r.url.endswith('/api/snap-workspace/health')) as response:
            page.goto(args.url+'/')
        current=response.value.json()['streaming']
        card=page.get_by_role('link',name='SNAP streaming',exact=False)
        expect(card).to_contain_text(f"{current['ok']} / {current['total']}")
        assert not errors and not writes, (errors,writes)
        (args.output/'browser.json').write_text(json.dumps(dict(health=data,errors=errors,writes=writes),indent=2))
        print(json.dumps(dict(streaming=current,labels={b['feng_id']:b['streaming']['label'] for b in data['boards']},errors=errors,writes=writes)))
        browser.close()


if __name__ == '__main__':
    main()
