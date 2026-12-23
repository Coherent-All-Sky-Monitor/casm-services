"""Read-only native history switching, buffering and concurrent-page regression.

Reports local browser timings; these are not SSH bandwidth guarantees. The one
HTTP 410 is a browser fixture. It never changes the database or acquires data.
"""
import argparse
import json
import time
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8061')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = dict(timings={}, errors=[], manifests=[], expiry_fixture=0)
    requests = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport=dict(width=1500, height=1100))
        def guard(route):
            assert route.request.method in ('GET', 'HEAD'), route.request.url
            route.continue_()
        context.route('**/api/**', guard)
        page = context.new_page()
        page.on('pageerror', lambda error: report['errors'].append(str(error)))
        page.on('request', lambda r: requests.append(r.url))
        def response(r):
            if '/array/playback?' in r.url and r.ok:
                m = r.json()
                assert m['native_resolution'] and len(m['freq_mhz']) == 3072
                report['manifests'].append(dict(id=m['id'], frames=len(m['times']), pairs=len(m['pairs']), selection=m['selection']))
        page.on('response', response)
        def wait_ready():
            page.wait_for_function("document.querySelector('.snap-movie-stage')?.dataset.buffered==='true'||!!document.querySelector('.snap-movie-error')", timeout=90000)
            assert page.locator('.snap-movie-error').count() == 0
            assert page.get_by_role('button', name='Play visibility playback', exact=True).is_enabled()
        def measure(name, action):
            start = time.monotonic(); action(); wait_ready()
            report['timings'][name] = round(time.monotonic()-start, 3)
            args.output.write_text(json.dumps(report, indent=2)+'\n')
            print(name, report['timings'][name], flush=True)
        def choose(label, value):
            page.get_by_label(label, exact=True).select_option(value)
        def button(name):
            page.get_by_role('button', name=name, exact=True).click()
        def period(hours):
            button(f'{hours} hours')
        def chunk_count():
            return sum('/playback-chunk?' in u for u in requests)
        start = time.monotonic(); page.goto(args.url+'/vis'); page.locator('.antenna-plot').first.wait_for(timeout=60000)
        report['timings']['live_vis'] = round(time.monotonic()-start, 3)
        measure('auto24', lambda: button('History'))
        measure('auto48', lambda: period(48))
        measure('cross48', lambda: choose('Playback correlation', 'cross'))
        assert page.get_by_label('Playback view', exact=True).input_value() == 'spectrum'
        assert report['manifests'][-1]['selection']['include_context'] is False
        before = chunk_count()
        measure('cross24_subset', lambda: period(24))
        assert chunk_count() == before, 'Contained interval downloaded arrays again'
        measure('cross48_return', lambda: period(48))
        assert chunk_count() == before
        choose('Visibility playback speed', '32')
        frame = int(page.locator('.snap-movie-stage').get_attribute('data-frame'))
        button('Play visibility playback')
        page.wait_for_function('(i)=>Number(document.querySelector(".snap-movie-stage").dataset.frame)>i+32', arg=frame, timeout=10000)
        button('Pause visibility playback')
        assert chunk_count() == before, 'Fully buffered playback fetched again'
        # Start a cold reference, then abandon it while another browser page loads.
        options = page.get_by_label('Playback reference antenna', exact=True).locator('option').evaluate_all('(es)=>es.map(e=>e.value)')
        choose('Playback reference antenna', next(v for v in options if v != '8'))
        page.wait_for_timeout(350)
        other = context.new_page(); start = time.monotonic(); other.goto(args.url+'/snaps')
        other.locator('.snap-spectrum-card').first.wait_for(timeout=30000)
        report['timings']['live_snaps_during_history'] = round(time.monotonic()-start, 3)
        other.close()
        measure('cancel_cross_return_auto', lambda: choose('Playback correlation', 'auto'))
        # A single synthetic expired chunk must recover without user intervention.
        def expired(route):
            if report['expiry_fixture'] == 0:
                report['expiry_fixture'] += 1
                route.fulfill(status=410, content_type='application/json', body=json.dumps({'detail':'Playback session expired; reopen history'}))
            else:
                route.continue_()
        page.route('**/api/science/array/playback-chunk?**', expired)
        choose('Playback view', 'dynamic')
        page.wait_for_function("document.querySelector('.snap-movie-stage')?.dataset.buffered==='true'", timeout=90000)
        assert report['expiry_fixture'] == 1
        assert page.locator('.snap-movie-error').count() == 0
        choose('Playback view', 'spectrum'); wait_ready()
        page.get_by_text('Plot options & antennas', exact=True).click()
        measure('all_wired_auto48', lambda: page.get_by_role('dialog', name='Visibility history playback', exact=True).get_by_role('button', name='All wired', exact=True).click())
        assert len(report['manifests'][-1]['selection']['inputs']) > 15
        before = chunk_count()
        measure('all_wired_auto24_subset', lambda: period(24))
        assert chunk_count() == before
        button('Close visibility playback')
        nav = page.get_by_role('navigation', name='Main navigation')
        start = time.monotonic(); nav.get_by_role('link', name='SNAPs', exact=True).click()
        page.locator('.snap-spectrum-card').first.wait_for(timeout=30000)
        report['timings']['snaps_navigation'] = round(time.monotonic()-start, 3)
        start = time.monotonic(); nav.get_by_role('link', name='Visibilities', exact=True).click()
        page.locator('.antenna-plot').first.wait_for(timeout=30000)
        report['timings']['vis_navigation_cached'] = round(time.monotonic()-start, 3)
        assert not report['errors'], report['errors']
        report['fully_buffered'] = True
        args.output.write_text(json.dumps(report, indent=2)+'\n')
        print(json.dumps(report['timings'], indent=2)); browser.close()


if __name__ == '__main__':
    main()
