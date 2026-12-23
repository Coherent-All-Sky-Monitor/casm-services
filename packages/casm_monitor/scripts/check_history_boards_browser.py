"""All-boards History in a browser: per-board manifests, lazy loading and the shared buffer.

Read-only; run against a separate instance, never the production workspace.
Headless Chromium at 1600 x 1200 opens /vis with the default all-wired
selection, picks a correlation mode and view, opens History and records, per
board block in the dialog, when its state changes (waiting, preparing,
loading, buffered). It then jumps to the --jump board and records the same,
the chunk requests per board and the browser and server memory. --rate
throttles the link (MB/s, DevTools protocol); --shots DIR saves screenshots.

    python scripts/check_history_boards_browser.py --url URL [--mode cross|auto] [--view dynamic|spectrum] [--jump D]
        [--server-pid PID] [--rate 0] [--shots DIR] [--out FILE]
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_board_blocks import heap  # noqa: E402

BOARDS = '''()=>[...document.querySelectorAll('section.vis-movie-board')].map(s=>({board:s.dataset.board,buffered:s.dataset.buffered==='true',
  cards:s.querySelectorAll('.vis-movie-card').length,status:s.querySelector('header [role=status]')?.textContent??''}))'''


def server_rss(pid):
    if not pid:
        return {}
    status = dict(line.split(':', 1) for line in Path(f'/proc/{pid}/status').read_text().splitlines() if ':' in line)
    return dict(server_rss_mib=round(int(status['VmRSS'].split()[0]) / 1024), server_hwm_mib=round(int(status['VmHWM'].split()[0]) / 1024))


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8075')
    p.add_argument('--mode', default='cross', choices=('cross', 'auto'))
    p.add_argument('--view', default='dynamic', choices=('dynamic', 'spectrum'))
    p.add_argument('--jump', default='D')
    p.add_argument('--rate', type=float, default=0.)
    p.add_argument('--latency', type=float, default=50.)
    p.add_argument('--server-pid', type=int, default=0)
    p.add_argument('--timeout', type=float, default=1800.)
    p.add_argument('--shots', default='')
    p.add_argument('--out', default='')
    args = p.parse_args()
    result, errors, requests = dict(args=vars(args)), [], []
    with sync_playwright() as pw:
        # A headless shell with DISPLAY set to a forwarded X display produces no frames.
        env = {k: v for k, v in os.environ.items() if k != 'DISPLAY'}
        profile = tempfile.mkdtemp(prefix='history-boards-')
        context = pw.chromium.launch_persistent_context(profile, headless=True, viewport={'width': 1600, 'height': 1200}, env=env)
        page = context.pages[0] if context.pages else context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('request', lambda r: requests.append((time.monotonic(), r.url)) if '/api/science/array/playback' in r.url else None)
        cdp = context.new_cdp_session(page)
        cdp.send('Performance.enable')
        if args.rate:
            rate = args.rate * 1e6
            cdp.send('Network.enable')
            cdp.send('Network.emulateNetworkConditions', dict(offline=False, latency=args.latency, downloadThroughput=rate, uploadThroughput=rate))
        page.goto(args.url + '/vis', wait_until='domcontentloaded')
        page.locator('.array-results .antenna-plot').first.wait_for(timeout=120000)
        page.wait_for_timeout(1500)
        if args.mode == 'cross':
            page.get_by_role('button', name='Cross-correlations', exact=True).click()
        if args.view == 'dynamic' and args.mode == 'auto':
            page.get_by_role('button', name='Dynamic spectrum', exact=True).click()
        if args.view == 'spectrum' and args.mode == 'cross':
            page.get_by_role('button', name='Spectrum', exact=True).click()
        page.wait_for_timeout(3000)
        result['chosen'] = page.locator('.array-layout-panel .section-heading span').inner_text()
        start = time.monotonic()
        page.locator('.vis-history-mode').get_by_role('button', name='History', exact=True).click()
        page.locator('section.vis-movie-board').first.wait_for(timeout=60000)
        since = lambda: round(time.monotonic() - start, 1)
        seen, events = set(), []

        def watch(board, timeout):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                for b in page.evaluate(BOARDS):
                    key = (b['board'], 'buffered' if b['buffered'] else b['status'].split(' ·')[0])
                    if key not in seen:
                        seen.add(key)
                        events.append(dict(t=since(), board=b['board'], state=key[1], cards=b['cards']))
                    if b['board'] == board and b['buffered'] and b['cards']:
                        return True
                page.wait_for_timeout(250)
            return False

        first = page.evaluate(BOARDS)[0]['board']
        result['first_buffered'] = watch(first, args.timeout)
        result['first_s'] = since()
        result['after_first'] = dict(**heap(cdp, profile), **server_rss(args.server_pid))
        if args.shots:
            page.screenshot(path=str(Path(args.shots) / f'history-{first}.png'))
        page.locator('.vis-movie').get_by_role('group', name='Jump to board').get_by_role('button', name=f'Board {args.jump}', exact=True).click()
        mark = since()
        result['jump_buffered'] = watch(args.jump, args.timeout)
        result['jump_s'] = round(since() - mark, 1)
        page.wait_for_timeout(1000)
        result['after_jump'] = dict(**heap(cdp, profile), **server_rss(args.server_pid))
        result['boards'] = page.evaluate(BOARDS)
        if args.shots:
            page.screenshot(path=str(Path(args.shots) / f'history-{args.jump}.png'))
        chunks = {}
        for _, url in requests:
            if '/playback-chunk?' in url:
                inputs = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get('inputs', ['?'])[0]
                chunks[inputs] = chunks.get(inputs, 0) + 1
        result['manifest_requests'] = sum('/playback?' in u for _, u in requests)
        result['chunk_requests_by_inputs'] = chunks
        result['events'] = events
        result['errors'] = errors
        context.close()
        shutil.rmtree(profile, ignore_errors=True)
    text = json.dumps(result, indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
