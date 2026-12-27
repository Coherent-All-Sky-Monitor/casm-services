"""SNAPs History on real saved reads, in a browser. GET requests only.

Checks the first picture, fixed axes, clocks, play, seeks, longer periods, a slow
and a failed download, the enlarged antenna and small screens.
"""
import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

FRAMES = '**/spectra-playback-frames?**'
STAGE = "document.querySelector('.snap-movie-stage')"
READY = STAGE + ".dataset.frame!==undefined"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8061')
    parser.add_argument('--output', type=Path, required=True, help='Folder for the result and screenshots')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1500, 'height': 1000}, accept_downloads=True)
        errors, changes, requests = [], [], []
        page.on('pageerror', lambda e: errors.append(str(e)))

        def guard(route):
            requests.append(route.request.url)
            if route.request.method != 'GET':
                changes.append(route.request.url)
                route.abort()
            else:
                route.continue_()

        page.route('**/api/**', guard)

        def wait(expression):
            page.wait_for_function(expression, polling=50, timeout=60000)

        def click(name):
            button = page.get_by_role('button', name=name, exact=True)
            expect(button).to_be_enabled(timeout=60000)
            button.click()

        def slide(label, value):
            page.get_by_label(label, exact=True).evaluate('''(e, v) => {
              Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(e, v);
              e.dispatchEvent(new Event('input', {bubbles: true}));}''', str(value))

        def clock(selector='.snap-movie-clock .snap-clock-row'):
            shown = page.locator(selector).evaluate('''e => ({at: e.dataset.timestamp, utc: e.querySelector('[data-clock=utc]').dateTime,
              local: e.querySelector('[data-clock=local]').dateTime, lst: e.querySelector('[data-clock=lst]').textContent})''')
            assert shown['utc'] == shown['local'] and len(shown['lst'].split(':')) == 3, shown
            return shown['at']

        def axes():
            found = set(page.locator('.snap-movie-card svg').evaluate_all('es => es.map(e => e.dataset.yMin + "," + e.dataset.yMax)'))
            assert len(found) == 1, found
            return found.pop()

        def frame():
            return int(page.evaluate(STAGE + '.dataset.frame'))

        page.goto(args.url + '/snaps')
        wait("document.querySelectorAll('.snap-spectrum-card').length>0")
        count = page.locator('.snap-spectrum-card').count()
        assert page.get_by_role('button', name='Live', exact=True).get_attribute('aria-pressed') == 'true'
        click('History')
        wait(READY)
        assert page.locator('.snap-movie-card').count() == count and frame() == 0
        drawn = page.locator(".snap-movie-plot canvas[data-drawn=true]").count()
        assert drawn, 'The first picture has no spectrum'
        clock()
        wait(STAGE + ".dataset.buffered==='true'")
        page.wait_for_timeout(1000)
        fixed = axes()
        last = int(page.get_by_label('Playback saved time').get_attribute('max'))
        page.screenshot(path=str(args.output / 'snaps-playback.png'))

        # Play at four reads per second, then step and seek: the axes stay, no read is skipped.
        page.get_by_label('Playback speed').select_option('4')
        page.evaluate('''() => {window.seen = []; const stage = document.querySelector('.snap-movie-stage');
          new MutationObserver(() => {if (stage.dataset.frame !== undefined) window.seen.push([Number(stage.dataset.frame), performance.now()]);})
            .observe(stage, {attributes: true, attributeFilter: ['data-frame']});}''')
        click('Play playback')
        wait(f'window.seen.length>={min(last, 12)}')
        if last > 12:
            click('Pause playback')
        seen = page.evaluate('window.seen')
        assert [b[0] - a[0] for a, b in zip(seen, seen[1:])] == [1]*(len(seen) - 1), seen
        intervals = [round(b[1] - a[1]) for a, b in zip(seen, seen[1:])]
        at = page.get_by_label('Playback saved time').input_value()
        page.wait_for_timeout(600)
        assert page.get_by_label('Playback saved time').input_value() == at
        slide('Playback saved time', last//2)
        wait(f'{STAGE}.dataset.frame==="{last//2}"')
        click('Playback next read')
        wait(f'{STAGE}.dataset.frame==="{last//2 + 1}"')
        assert axes() == fixed

        # While another period loads, the last picture stays with its own times.
        held, before = [], clock()
        page.route(FRAMES, lambda route: held.append(route))
        click('Last week')
        wait("document.querySelector('.snap-movie-clock').textContent.includes('Loading this read')")
        page.wait_for_timeout(300)
        assert clock() == before and page.locator('.snap-movie-card').count() == count
        page.unroute(FRAMES)
        for route in held:
            route.continue_()
        wait(READY)
        assert clock() != before
        week = int(page.get_by_label('Playback saved time').get_attribute('max'))
        slide('Playback saved time', week*3//4)
        wait(f'{STAGE}.dataset.frame==="{week*3//4}"')

        # The enlarged antenna plays the same reads and gives the grid back at the same one.
        page.locator('.snap-movie-card .snap-plot-trigger').first.click()
        wait("document.querySelector('.snap-expanded svg')!==null")
        clock('.figure-modal .snap-clock-row')
        click('Next antenna read')
        wait(f'document.querySelector(".snap-expanded").dataset.frame==="{week*3//4 + 1}"')
        with page.expect_download():
            click('Download')
        page.keyboard.press('Escape')
        wait("document.querySelector('.figure-modal')===null")
        assert frame() == week*3//4 + 1
        page.get_by_label('Playback time zone').select_option('America/Los_Angeles')
        assert any(zone in page.locator('.snap-movie-card footer').first.inner_text() for zone in ('PST', 'PDT'))
        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 900})
            assert page.locator('.snap-movie').evaluate('e => e.scrollWidth <= e.clientWidth + 2')
        page.set_viewport_size({'width': 1500, 'height': 1000})
        click('Open this read')
        wait("document.querySelector('.snap-movie')===null&&document.querySelector('.snap-history-bar .snap-clock-row')!==null")

        # A refused download says so and can be asked for again.
        page.reload()
        wait("document.querySelectorAll('.snap-spectrum-card').length>0")
        page.route(FRAMES, lambda route: route.fulfill(status=422, body='{"detail": "Test: refused"}'))
        click('History')
        wait("document.querySelector('.snap-movie-error')!==null")
        page.unroute(FRAMES)
        click('Retry saved read')
        wait(READY)
        click('Close playback')
        assert not errors and not changes, (errors, changes)
        result = dict(inputs=count, drawn_first=drawn, reads=last + 1, reads_of_a_week=week + 1, intervals_ms=intervals, axes=fixed,
                      frame_requests=sum('/spectra-playback-frames?' in u for u in requests))
        (args.output / 'snaps-playback-check.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(result))
        browser.close()


if __name__ == '__main__':
    main()
