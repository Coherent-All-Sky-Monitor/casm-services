"""Cross Dynamic spectrum over a throttled link: one board, or every board of the all-boards page.

Read-only; run against a separate instance, never the production workspace.
Headless Chromium at 1600 x 1200 opens /vis, optionally throttled by the
DevTools protocol (Network.emulateNetworkConditions: --rate MB/s both ways,
--latency ms per request), and clicks Cross-correlations (24 h, the page's
default window).

  --mode board  selects Board A first (12 inputs, one strip table) and
                records the time and wire bytes until every panel is complete.
  --mode all    keeps the default all-wired selection (72 inputs: one block
                per board). It records when the first board is complete, then
                scrolls each next board to the top of the screen as soon as the
                one before it is complete, recording each board, the wire bytes
                and the JS heap at the end. --shots DIR saves screenshots.

A panel is complete when one canvas row (channel 1536) has no pixel of the
loading shade; a board when its block says so (data-complete) and every panel
is complete. Wire bytes come from encodedDataLength per request
(check_strip_waterfalls_browser.Wire).

    python scripts/measure_board_blocks.py --url URL --mode board|all [--rate 0.4] [--latency 50] [--shots DIR] [--out FILE]
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_strip_waterfalls_browser import Wire, mb  # noqa: E402

PANELS = '''(root)=>{
  const scope=root?document.querySelector(root):document.querySelector('.array-results');
  if(!scope)return null;
  const plots=[...scope.querySelectorAll('.antenna-plot')];let full=0;
  for(const a of plots){
    const c=a.querySelector('.dynamic-raster > canvas');if(!c||!c.width)continue;
    const d=c.getContext('2d').getImageData(0,c.height>>1,c.width,1).data;let ok=true;
    for(let i=0;i<d.length;i+=4)if(d[i]===206&&d[i+1]===211&&d[i+2]===218){ok=false;break;}
    full+=ok;
  }
  const status=document.querySelector('.refresh-status')?.textContent??'';
  return {plots:plots.length,full,complete:scope.dataset?.complete==='true',
    busy:document.querySelector('.array-results')?.getAttribute('aria-busy')==='true',loading:/Loading waterfalls/.test(status)};
}'''


def wait_for(page, check, timeout_s, step_ms=100):
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        page.wait_for_timeout(step_ms)
    raise TimeoutError('timed out')


def tree_rss(profile):
    """RSS (MiB) of the browser started with `profile` and its descendants, and of its largest renderer."""
    procs = {}
    for d in Path('/proc').iterdir():
        if not d.name.isdigit():
            continue
        try:
            cmd = (d / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
            status = dict(line.split(':', 1) for line in (d / 'status').read_text().splitlines() if ':' in line)
        except OSError:
            continue
        procs[int(d.name)] = (int(status['PPid']), int(status.get('VmRSS', '0 kB').split()[0]), cmd)
    roots = [pid for pid, (_, _, cmd) in procs.items() if profile in cmd and '--type=' not in cmd]
    tree, grew = set(roots), True
    while grew:
        grew = False
        for pid, (ppid, _, _) in procs.items():
            if ppid in tree and pid not in tree:
                tree.add(pid)
                grew = True
    renderers = [procs[p][1] for p in tree if '--type=renderer' in procs[p][2]]
    return dict(browser_tree_rss_mib=round(sum(procs[p][1] for p in tree) / 1024), renderer_rss_mib=round(max(renderers, default=0) / 1024))


def heap(cdp, profile):
    """V8 heap, ArrayBuffer backing stores (decoded strips live there) and process RSS."""
    metrics = {m['name']: m['value'] for m in cdp.send('Performance.getMetrics')['metrics']}
    usage = cdp.send('Runtime.getHeapUsage')
    out = dict(js_heap_used_mib=round(metrics['JSHeapUsedSize'] / 2**20, 1), js_heap_total_mib=round(metrics['JSHeapTotalSize'] / 2**20, 1))
    if 'backingStorageSize' in usage:
        out['array_buffers_mib'] = round(usage['backingStorageSize'] / 2**20, 1)
    return dict(out, **tree_rss(profile))


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8075')
    p.add_argument('--mode', default='board', choices=('board', 'all'))
    p.add_argument('--rate', type=float, default=0.4, help='MB/s each way; 0 leaves the link unthrottled')
    p.add_argument('--latency', type=float, default=50.)
    p.add_argument('--timeout', type=float, default=1800.)
    p.add_argument('--shots', default='')
    p.add_argument('--out', default='')
    args = p.parse_args()
    result, errors = dict(args=vars(args)), []
    with sync_playwright() as pw:
        # A headless shell with DISPLAY set to a forwarded X display produces no frames.
        env = {k: v for k, v in os.environ.items() if k != 'DISPLAY'}
        profile = tempfile.mkdtemp(prefix='board-blocks-')
        context = pw.chromium.launch_persistent_context(profile, headless=True, viewport={'width': 1600, 'height': 1200}, env=env)
        page = context.pages[0] if context.pages else context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        cdp = context.new_cdp_session(page)
        cdp.send('Performance.enable')
        wire = Wire(cdp)
        if args.rate:
            rate = args.rate * 1e6
            cdp.send('Network.emulateNetworkConditions', dict(offline=False, latency=args.latency, downloadThroughput=rate, uploadThroughput=rate))
        page.goto(args.url + '/vis', wait_until='domcontentloaded')
        page.locator('.array-results .antenna-plot').first.wait_for(timeout=args.timeout * 1000)
        page.wait_for_timeout(2000)
        if args.mode == 'board':
            page.locator('.array-preset-buttons').get_by_role('button', name='Board A', exact=True).click()
            page.wait_for_timeout(1000)
        result['chosen'] = page.locator('.array-layout-panel .section-heading span').inner_text()
        mark, start = wire.mark(), time.monotonic()
        page.get_by_role('button', name='Cross-correlations', exact=True).click()
        since = lambda: round(time.monotonic() - start, 2)
        if args.mode == 'board':
            def done():
                s = page.evaluate(PANELS, None)
                return s and s['plots'] > 0 and s['full'] == s['plots'] and not s['busy'] and not s['loading'] and s
            state = wait_for(page, done, args.timeout)
            result['board'] = dict(seconds=since(), panels=state['plots'], bytes=mb(wire.since(mark, ('cross', 'amp'))))
        else:
            page.locator('section.board-block').first.wait_for(timeout=args.timeout * 1000)
            keys = page.eval_on_selector_all('section.board-block', 'els=>els.map(e=>e.dataset.board)')
            boards = []
            for j, key in enumerate(keys):
                sel = f'section.board-block[data-board="{key}"]'
                if j:
                    page.eval_on_selector(sel, 'e=>e.scrollIntoView({block:"start"})')
                def done():
                    s = page.evaluate(PANELS, sel)
                    return s and s['complete'] and s['plots'] > 0 and s['full'] == s['plots'] and s
                state = wait_for(page, done, args.timeout)
                boards.append(dict(board=key, seconds=since(), panels=state['plots'], **{k: v for k, v in mb(wire.since(mark, ('cross', 'amp'))).items()
                                                                                       if k in ('total', 'strips', 'strip_requests', 'tables')}))
                if args.shots and j in (0, len(keys) // 2, len(keys) - 1):
                    page.screenshot(path=str(Path(args.shots) / f'boards-{key}.png'))
            result['boards'] = boards
            result['first_board_s'] = boards[0]['seconds']
            result['all_boards_s'] = boards[-1]['seconds']
            result['bytes'] = mb(wire.since(mark, ('cross', 'amp')))
            page.wait_for_timeout(1000)
            result['heap'] = heap(cdp, profile)
            if args.shots:
                page.evaluate('()=>window.scrollTo(0,0)')
                page.wait_for_timeout(500)
                page.screenshot(path=str(Path(args.shots) / 'boards-top.png'))
                page.screenshot(path=str(Path(args.shots) / 'boards-full.png'), full_page=True)
        result.setdefault('heap', heap(cdp, profile))
        result['errors'] = errors
        context.close()
        shutil.rmtree(profile, ignore_errors=True)
    text = json.dumps(result, indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
