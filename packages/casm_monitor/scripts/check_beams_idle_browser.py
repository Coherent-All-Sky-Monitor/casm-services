"""Check idle Beams without rendering arrays or changing recording services."""
import argparse
import json
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8061')
    parser.add_argument('--static', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    now = time.time()
    beam = dict(series='a'*24, beam='IB', host='local', observation='fixture',
                active=False, first=now-86400, last=now-3600, parts=10)
    fixture = dict(enabled=True, status='idle', series=[beam],
                   window=[now-30*86400, now], hosts={}, pending_parts=0)
    report = dict(errors=[], blocked_writes=[], plots=[], images=[], checks=[])

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1440, height=900))
        page.clock.install()
        page.on('pageerror', lambda e: report['errors'].append(str(e)))

        def route_request(route):
            path = urlsplit(route.request.url).path
            if route.request.method not in ('GET', 'HEAD'):
                report['blocked_writes'].append(path)
                route.abort()
            elif path == '/api/beams':
                route.fulfill(json=fixture)
            elif path == '/api/beams/config':
                route.fulfill(json={'enabled': True})
            elif path == '/api/beams/plot':
                report['plots'].append(route.request.url)
                route.fulfill(json={'status': 'empty', 'message': 'Fixture preview'})
            elif path.startswith('/api/beams/plots/'):
                report['images'].append(path)
                route.abort()
            elif args.static and not path.startswith(('/api/', '/ws')):
                source = args.static/(path.lstrip('/') if path.startswith('/assets/') else 'index.html')
                route.fulfill(path=str(source))
            else:
                route.continue_()

        page.route('**/*', route_request)
        idle = page.get_by_text('No beams are dumped at the moment.', exact=True)

        def check_idle():
            expect(idle).to_be_visible()
            expect(page.locator('.beam-card')).to_have_count(0)
            expect(page.get_by_label('Beam display controls')).to_have_count(0)

        page.goto(args.url+'/beams', wait_until='domcontentloaded')
        check_idle()
        assert not report['plots'] and not report['images']
        report['checks'].append('idle with history: no plot or image requests')
        page.screenshot(path=str(args.output/'idle-desktop.png'))
        page.set_viewport_size(dict(width=390, height=844))
        check_idle()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        page.screenshot(path=str(args.output/'idle-mobile.png'))

        # A new writer is discovered by the existing minute poll.
        fixture = {**fixture, 'status': 'recording', 'series': [{**beam, 'active': True}]}
        page.clock.fast_forward(61000)
        expect(page.locator('.beam-card')).to_have_count(1)
        expect(page.get_by_text('Fixture preview', exact=True)).to_be_visible()
        assert report['plots']
        report['checks'].append('recording resumes automatically')

        # Stopping hides existing panels. Later idle polls cannot render history.
        fixture = {**fixture, 'status': 'idle', 'series': [beam]}
        page.get_by_role('button', name='Refresh', exact=True).click()
        check_idle()
        before = len(report['plots'])
        page.clock.fast_forward(61000)
        check_idle()
        assert len(report['plots']) == before
        page.get_by_role('link', name='Injections', exact=True).click()
        page.get_by_role('link', name='Beams', exact=True).click()
        check_idle()
        assert len(report['plots']) == before
        report['checks'].append('stop, idle polling and tab return do not load history')

        fixture = {**fixture, 'status': 'unknown', 'series': [], 'hosts': {'remote': ['Check failed']}}
        page.get_by_role('button', name='Refresh', exact=True).click()
        expect(page.get_by_text('Current beam recording status unavailable. Showing saved previews where available.', exact=True)).to_be_visible()
        expect(idle).to_have_count(0)
        report['checks'].append('failed discovery stays unknown')
        assert not report['errors'], report['errors']
        assert not report['images'], report['images']
        report['result'] = 'passed'
        (args.output/'result.json').write_text(json.dumps(report, indent=2))
        print(json.dumps(report))
        browser.close()


if __name__ == '__main__':
    main()
