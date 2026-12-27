"""History window in a browser: every choice draws the right picture, and how long each takes.

Read-only (writes are refused); run it against a private copy, not the live
page. Headless Chromium opens /vis, chooses cross-correlations and opens
History, then steps, jumps, plays, changes quantity, correlation, view, board,
day and period, zooms and reads a hover value. For each action it reports the
seconds to a picture of the choice on every board on screen (every channel of
every 4th integration) and to every integration. --rate and --latency throttle the
browser's link (MB/s and ms, DevTools protocol: no queue, so an SSH tunnel is
slower); --shots DIR saves a screenshot of each.

    python scripts/check_history_browser.py --url URL [--rate 0] [--latency 0] [--settle 3] [--shots DIR] [--out FILE]
"""
import argparse
import json
import os
import time
from datetime import date, timedelta
from pathlib import Path

from playwright.sync_api import sync_playwright

STATE = '''()=>{const s=document.querySelector('.vis-movie .snap-movie-stage');if(!s)return null;
  const range=document.querySelector('.vis-movie .snap-movie-timeline input'),view=s.getBoundingClientRect();
  const cards=[...s.querySelectorAll('.vis-movie-card')].filter(e=>{const r=e.getBoundingClientRect();return r.bottom>view.top&&r.top<view.bottom;});
  return {picture:s.dataset.buffered==='true'&&(cards.length>0||!!s.querySelector('.vis-movie-matrix canvas')),every:s.dataset.complete==='true',frame:+range?.value,first:+range?.min,last:+range?.max,cards:cards.length,
    label:cards[0]?.querySelector('footer')?.textContent??'',drawn:cards[0]?.querySelector('canvas')?'dynamic':cards[0]?.querySelector('svg')?'spectrum':'',
    boards:[...s.querySelectorAll('[data-board]')].map(b=>[b.dataset.board,b.dataset.buffered]),error:document.querySelector('.vis-movie .snap-movie-error')?.textContent??''};}'''


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8075')
    p.add_argument('--rate', type=float, default=0.)
    p.add_argument('--latency', type=float, default=0.)
    p.add_argument('--settle', type=float, default=3., help='seconds on the live page before History opens')
    p.add_argument('--timeout', type=float, default=120.)
    p.add_argument('--shots', default='')
    p.add_argument('--out', default='')
    args = p.parse_args()
    report, errors, writes = dict(args=vars(args), steps={}), [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(env={k: v for k, v in os.environ.items() if k != 'DISPLAY'})
        page = browser.new_context(viewport=dict(width=1600, height=1200)).new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))

        def guard(route):
            # Coloured figures are drawn from a POST that changes nothing.
            if route.request.method in ('GET', 'HEAD') or '/api/science/render' in route.request.url:
                return route.continue_()
            writes.append(route.request.url)
            route.abort()
        page.route('**/api/**', guard)
        if args.rate or args.latency:
            cdp = page.context.new_cdp_session(page)
            cdp.send('Network.enable')
            rate = args.rate * 1e6 if args.rate else -1
            cdp.send('Network.emulateNetworkConditions', dict(offline=False, latency=args.latency, downloadThroughput=rate, uploadThroughput=rate))
        movie = page.locator('.vis-movie')
        state = lambda: page.evaluate(STATE)

        def step(name, act, right=lambda now, before: True):
            """Seconds from the action to its picture and to every integration of it."""
            before, start, picture = state(), time.monotonic(), None
            act()
            while True:
                now, at = state(), time.monotonic() - start
                assert not (now and now['error']), (name, now['error'])
                ok = now and now['picture'] and right(now, before)
                if ok and picture is None:
                    picture = at
                if ok and now['every']:
                    break
                assert at < args.timeout, (name, now)
                page.wait_for_timeout(50)
            report['steps'][name] = dict(picture_s=round(picture, 2), every_s=round(at, 2), cards=now['cards'])
            if args.shots:
                Path(args.shots).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(args.shots) / f'history-{name.replace(" ", "-")}.png'))
            return now

        choose = lambda label, value: lambda: movie.get_by_label(label, exact=True).select_option(value)
        press = lambda name: lambda: movie.get_by_role('button', name=name, exact=True).first.click()
        shows = lambda text: lambda now, before: now['label'].startswith(text)
        page.goto(args.url + '/vis', wait_until='domcontentloaded')
        page.get_by_role('button', name='Cross-correlations', exact=True).first.click(timeout=90000)
        page.locator('.dynamic-raster').first.wait_for(timeout=90000)
        page.wait_for_timeout(1000 * args.settle)
        now = step('open', lambda: page.locator('.vis-history-mode').get_by_role('button', name='History', exact=True).click())
        assert now['frame'] == now['first'] and now['label'].startswith('|V|') and '30.52 kHz' in now['label'], now
        step('next integration', press('Next visibility frame'), lambda now, before: now['frame'] == before['frame'] + 1)

        def middle():
            movie.get_by_label('Visibility saved time', exact=True).evaluate('''e=>{const v=Math.round((+e.min+ +e.max)/2);
              Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(e,v);e.dispatchEvent(new Event('input',{bubbles:true}));}''')
        step('jump to the middle', middle, lambda now, before: now['frame'] > before['frame'] + 1)

        # Playing goes through every integration, one after another.
        choose('Visibility playback speed', '8')()
        page.evaluate('''()=>{const e=document.querySelector('.vis-movie .snap-movie-stage');window.played=[+e.dataset.frame];
          window.playing=new MutationObserver(()=>{if(e.dataset.frame!==undefined&&+e.dataset.frame!==window.played.at(-1))window.played.push(+e.dataset.frame);});
          window.playing.observe(e,{attributes:true,attributeFilter:['data-frame']});}''')
        press('Play visibility playback')()
        page.wait_for_timeout(8000)
        press('Pause visibility playback')()
        played = page.evaluate('()=>{window.playing.disconnect();return window.played;}')
        assert len(played) > 8 and played == list(range(played[0], played[0] + len(played))), played
        report['played_at_8x'] = dict(seconds=8, integrations=len(played) - 1)

        step('phase', press('Phase'), shows('Phase'))
        step('amplitude', press('|V|'), shows('|V|'))
        # Zoom: the hover value is read from the saved data.
        page.locator('.vis-movie-trigger').first.click()
        figure = page.locator('.figure-modal canvas').first
        box = figure.bounding_box()
        page.mouse.move(box['x'] + .55 * box['width'], box['y'] + .4 * box['height'])
        page.wait_for_function('''()=>{const e=document.querySelector('.dynamic-hover-readout');return e&&!/Loading|unavailable|expired/.test(e.textContent);}''', timeout=30000)
        report['hover'] = page.locator('.dynamic-hover-readout').inner_text().split('\n')
        assert any('MHz' in line for line in report['hover']) and report['hover'][-1].startswith('|V| (counts)'), report['hover']
        page.locator('.figure-modal').get_by_role('button', name='Close ×', exact=True).click()

        step('one spectrum', choose('Playback view', 'spectrum'), lambda now, before: now['drawn'] == 'spectrum')
        step('autocorrelations', choose('Playback correlation', 'auto'), shows('Power'))
        axes = lambda: page.evaluate('''()=>[...document.querySelectorAll('.vis-movie .vis-movie-card .array-spectrum svg')].map(e=>e.dataset.yMin+','+e.dataset.yMax)''')
        press('Shared across antennas')()
        page.wait_for_timeout(300)
        assert len(set(axes())) == 1, 'one axis for every antenna'
        press('Fixed through history')()
        # The limits change once more when the last part of the period is here.
        fixed, still = axes(), 0
        while still < 8:
            page.wait_for_timeout(300)
            fixed, still = axes(), still + 1 if axes() == fixed else 0
        assert len(set(fixed)) > 1
        step('next spectrum', press('Next visibility frame'), lambda now, before: now['frame'] == before['frame'] + 1)
        # The period's range comes from every 4th integration: one between them may widen it, never narrow it.
        ranges = [[tuple(map(float, a.split(','))) for a in now] for now in (fixed, axes())]
        assert all(b[0] <= a[0] and b[1] >= a[1] for a, b in zip(*ranges)), f'axes hold over the period: {ranges}'
        report['axes_widened'] = sum(a != b for a, b in zip(*ranges))
        step('dynamic spectrum', choose('Playback view', 'dynamic'), lambda now, before: now['drawn'] == 'dynamic')
        step('crosses', choose('Playback correlation', 'cross'), shows('|V|'))
        boards = state()['boards']
        if boards:
            step('last board', press(f'Board {boards[-1][0]}'), lambda now, before: dict(now['boards'])[boards[-1][0]] == 'true')
        day = movie.get_by_label('Visibility playback date (UTC)', exact=True)
        older = str(date.fromisoformat(day.input_value()) - timedelta(days=1))
        clock = lambda: movie.locator('.snap-movie-clock').inner_text().split('\n')[1]
        shown = clock()
        step('day before', lambda: day.fill(older), lambda now, before: clock() != shown)
        for name in movie.locator('[aria-label="Visibility playback period"] button').all_inner_texts()[1:]:
            shown = clock()
            step(name, press(name), lambda now, before: clock() != shown)
        step('all pairs', choose('Playback view', 'matrix'), lambda now, before: page.locator('.vis-movie-matrix canvas').count() > 0)
        press('Close visibility playback')()
        browser.close()
    assert not errors, errors
    assert not writes, writes
    text = json.dumps(report, indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
