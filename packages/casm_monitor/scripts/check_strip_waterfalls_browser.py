"""Measure the Visibilities page waterfalls in a headless browser: bytes per step, paint, hover.

Read-only. Run against a separate instance (default 127.0.0.1:8074), never the
production workspace. Wire bytes are Chrome's encodedDataLength per request;
browser cache hits transfer nothing. Strips of the view on screen count as
`strips`; idle prefetch of the other mode counts as `prefetch`. Steps follow the
strip acceptance table:

  a  first view (cross |V|, or autos with --first-view autos): total, and bytes
     until every panel shows colours (newest 2 h held, provisional limits)
  b  refresh after one new integration
  c  cross -> autos (dynamic spectrum) -> cross
  d  |V| -> phase -> |V|
  e  change of reference antenna

Each step waits for its own result: the panels' headers, scale labels or
footers change, every panel has colours and the page is settled. A step served
from the browser cache therefore reports its own time. `panels` lists what the
first view draws, for comparison with a build using PAGE_WATERFALLS='tiles'.

    python scripts/check_strip_waterfalls_browser.py [--url URL] [--selection custom|default|all-wired]
        [--inputs 31,8,...] [--first-view cross|autos] [--first-only] [--prefetch-wait S] [--out DIR]
"""
import argparse
import json
import os
import re
import time
import urllib.parse
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

DEFAULT_INPUTS = '31,8,9,35,25,14,23,22,21,18,44,43,41,39,37'


class Wire:
    """Encoded bytes per request from the DevTools protocol."""

    def __init__(self, cdp):
        self.urls, self.done = {}, []
        cdp.send('Network.enable')
        cdp.on('Network.requestWillBeSent', lambda e: self.urls.__setitem__(e['requestId'], e['request']['url']))
        cdp.on('Network.loadingFinished', lambda e: self.done.append((time.monotonic(), self.urls.get(e['requestId'], ''),
                                                                     e['encodedDataLength'])))

    def mark(self):
        return len(self.done)

    @staticmethod
    def kind(url, foreground):
        if '/array/strip?' in url:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if q['encoding'][0] == 'hover':
                return 'hover'
            return 'strips' if (q['mode'][0], q['encoding'][0]) == foreground else 'prefetch'
        if '/array/strips?' in url:
            return 'tables'
        if '/api/science/array?' in url:
            return 'snapshot'
        return 'other'

    def since(self, mark, foreground):
        """Bytes per kind; strips of (mode, encoding) other than `foreground` count as prefetch."""
        out = dict(total=0, snapshot=0, tables=0, strips=0, prefetch=0, hover=0, other=0, strip_requests=0,
                   prefetch_requests=0)
        for _, url, size in self.done[mark:]:
            kind = self.kind(url, foreground)
            out['total'] += size
            out[kind] += size
            if kind in ('strips', 'prefetch'):
                out[kind[:-1] + '_requests' if kind == 'strips' else 'prefetch_requests'] += 1
        return out

    def prefetch_pace(self, mark, foreground):
        """Prefetch work (the other mode's strips and its table): largest bytes finished
        in any 60 s, first-to-last time, and idle time before the first."""
        def other_table(url):
            return '/array/strips?' in url and urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)['mode'][0] != foreground[0]
        rows = [(t, size) for t, url, size in self.done[mark:] if self.kind(url, foreground) == 'prefetch' or other_table(url)]
        if not rows:
            return dict(requests=0)
        fore = [t for t, url, _ in self.done[mark:]
                if self.kind(url, foreground) in ('strips', 'snapshot', 'tables') and not other_table(url)]
        peak = max(sum(s for u, s in rows if t <= u < t + 60) for t, _ in rows)
        return dict(requests=len(rows), mb=round(sum(s for _, s in rows) / 1e6, 3), peak_mb_per_60s=round(peak / 1e6, 3),
                    span_s=round(rows[-1][0] - rows[0][0], 1),
                    first_after_foreground_s=round(rows[0][0] - max([t for t in fore if t <= rows[0][0]], default=rows[0][0]), 1))

    def newest(self, mark, foreground, span_s):
        """Bytes of the `foreground` strips within `span_s` of the newest strip end."""
        rows = []
        for _, url, size in self.done[mark:]:
            if self.kind(url, foreground) == 'strips':
                rows.append((float(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)['t1'][0]), size))
        if not rows:
            return dict(span_h=span_s / 3600, strips=0, mb=0)
        end = max(t for t, _ in rows)
        held = [size for t, size in rows if t > end - span_s]
        return dict(span_h=span_s / 3600, strips=len(held), mb=round(sum(held) / 1e6, 3))


def mb(d):
    return {k: (round(v/1e6, 3) if not k.endswith('requests') else v) for k, v in d.items()}


SETTLED = '''(()=>{const r=document.querySelector('.array-results');
  return !!r&&r.getAttribute('aria-busy')==='false'&&!/Loading waterfalls/.test(document.querySelector('.refresh-status')?.textContent??'');})()'''
# Every panel has colour limits: its newest strips (or its tile) are painted.
COLOURED = '''(()=>{const plots=document.querySelectorAll('.antenna-plot'),bars=[...document.querySelectorAll('.antenna-plot .tile-scale-bar')];
  return plots.length>0&&bars.length===plots.length&&bars.every(b=>{const t=b.querySelector('div span')?.textContent;return !!t&&t!=='N/A';});})()'''
SIGNATURE = '''(()=>[...document.querySelectorAll('.antenna-plot')].map(a=>[a.dataset.packet,a.querySelector('header > span')?.textContent,
  [...a.querySelectorAll('.tile-scale-bar span')].map(s=>s.textContent).join('/'),a.querySelector('footer')?.textContent,
  a.querySelector('.dynamic-raster')?.getAttribute('aria-label')].join('|')).join('\\n'))()'''


def signature(page):
    return page.evaluate(SIGNATURE)


def settled(page, timeout=600000):
    page.wait_for_function(SETTLED, timeout=timeout, polling=50)


def coloured(page, timeout=600000):
    page.wait_for_function(COLOURED, timeout=timeout, polling=50)


def step(page, action, colours=True, timeout=600000):
    """Run `action`; wait until the panels change, every panel has colours (unless `colours` is false) and the page is settled."""
    before = signature(page)
    start = time.monotonic()
    action()
    page.wait_for_function(f'(before)=>{SIGNATURE}!==before&&{COLOURED if colours else "true"}&&{SETTLED}', arg=before,
                           timeout=timeout, polling=50)
    return round(time.monotonic() - start, 2)


def latest(page):
    m = re.search(r'Latest (.*?) ·', page.locator('.array-status').inner_text())
    return m.group(1) if m else ''


def idle(page, wire, quiet=8., strips_only=False):
    """Wait until no request (or no strip request: the page polls its snapshot
    every minute) has finished for `quiet` seconds, prefetch included.
    Waiting through the page lets Playwright deliver the DevTools events meanwhile."""
    while True:
        done = [t for t, url, _ in wire.done if not strips_only or '/array/strip?' in url]
        if time.monotonic() - (done[-1] if done else 0) > quiet:
            return
        page.wait_for_timeout(1000)


def panels(page):
    """Panels the page draws: packet, header, footer text and the waterfall element."""
    return page.evaluate('''()=>[...document.querySelectorAll('.antenna-plot')].map(a=>({packet:+a.dataset.packet,
      title:a.querySelector('.plot-title')?.textContent,pair:a.querySelector('header > span')?.textContent,
      footer:a.querySelector('footer span:nth-of-type(2)')?.textContent,
      raster:a.querySelector('.dynamic-raster canvas')?'canvas':a.querySelector('.dynamic-raster img')?'img':null}))''')


def hover(page, canvases, pattern):
    box = canvases.first.bounding_box()
    page.mouse.move(box['x'] + box['width']*.9, box['y'] + box['height']*.5)
    page.wait_for_function('(p)=>new RegExp(p).test(document.querySelector(".dynamic-hover-readout")?.textContent??"")',
                           arg=pattern, timeout=30000)
    text = page.locator('.dynamic-hover-readout').inner_text()
    page.mouse.move(5, 5)
    return text


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8074')
    p.add_argument('--selection', default='custom', choices=('custom', 'default', 'all-wired'))
    p.add_argument('--inputs', default=DEFAULT_INPUTS, help='antennas for --selection custom')
    p.add_argument('--first-view', default='cross', choices=('cross', 'autos'))
    p.add_argument('--first-only', action='store_true', help='stop after the first view and its prefetch')
    p.add_argument('--prefetch-wait', type=float, default=75., help='quiet seconds that end the prefetch wait; '
                   'longer than the pacing minute; 0 skips it')
    p.add_argument('--out', default=os.path.join(os.environ.get('TMPDIR', '.'), 'strip-browser'))
    p.add_argument('--skip-refresh', action='store_true', help='do not wait for a new integration (step b)')
    args = p.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results, errors = dict(selection=args.selection, first_view=args.first_view), []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1600, 'height': 1200})
        page = context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        cdp = context.new_cdp_session(page)
        wire = Wire(cdp)
        page.goto(args.url + '/vis', wait_until='domcontentloaded')
        page.locator('.array-layout-panel .map-antenna').first.wait_for(timeout=120000)
        presets = page.locator('.array-preset-buttons')
        if args.selection == 'custom':
            snapshot = page.request.get(args.url + '/api/science/array?resolution=full&statistic=latest&mode=auto&images=none').json()
            label = {a['packet_idx']: f"{a['station']}, antenna {a['antenna']}" for a in snapshot['inputs']}
            presets.get_by_role('button', name='Clear', exact=True).click()
            for packet in map(int, args.inputs.split(',')):
                page.get_by_role('button', name=label[packet], exact=True).click()
        elif args.selection == 'all-wired':
            presets.get_by_role('button', name='All wired', exact=True).click()
        idle(page, wire, 3)
        chosen = page.locator('.array-layout-panel .section-heading span').inner_text()
        results['chosen'] = chosen
        if chosen.startswith('0 /'):
            # Unknown beamforming membership leaves the default preset empty: no panels to draw.
            results.update(panels=[], errors=errors)
            browser.close()
            (out / 'result.json').write_text(json.dumps(results, indent=1))
            print(json.dumps(results, indent=1))
            return

        # a: first view.
        amp, phase_key, power = ('cross', 'amp'), ('cross', 'phase'), ('auto', 'power')
        first = amp if args.first_view == 'cross' else power
        mark, start = wire.mark(), time.monotonic()
        if args.first_view == 'cross':
            page.get_by_role('button', name='Cross-correlations', exact=True).click()
        else:
            page.get_by_role('button', name='Autocorrelations', exact=True).click()
            page.get_by_role('button', name='Dynamic spectrum', exact=True).click()
        coloured(page)
        first_paint = dict(seconds=round(time.monotonic() - start, 2), **mb(wire.since(mark, first)))
        settled(page)
        results['a'] = dict(newest_painted=first_paint,
                            complete=dict(seconds=round(time.monotonic() - start, 2), **mb(wire.since(mark, first))),
                            newest_2h=wire.newest(mark, first, 7200))
        results['panels'] = panels(page)
        canvases = page.locator('.antenna-plot .dynamic-raster canvas')
        # Strip canvases, or tile images with PAGE_WATERFALLS='tiles'.
        rasters = page.locator('.antenna-plot .dynamic-raster > canvas, .antenna-plot .dynamic-raster > img')
        results['canvas'] = dict(count=canvases.count(), size=canvases.first.evaluate('c=>[c.width,c.height]') if canvases.count() else None)
        page.screenshot(path=str(out / f'{args.first_view}-first.png'))
        if rasters.count():
            results['hover_first'] = hover(page, rasters, r'(\|V\||[Pp]ower).*: (-?\d|No data)')
        if not args.first_only and canvases.count():
            # Zoom viewer: the panel's canvas again at native size; Download exports it.
            page.locator('.antenna-plot footer button[aria-label^="Expand "]').first.click()
            zoomed = page.locator('dialog.figure-modal .dynamic-raster canvas').first
            zoomed.wait_for(timeout=30000)
            page.wait_for_timeout(1500)  # paint queue
            painted = zoomed.evaluate('''c=>{const d=c.getContext('2d').getImageData(0,0,c.width,c.height).data;let n=0;
              for(let i=0;i<d.length;i+=4)if(!(d[i]===206&&d[i+1]===211&&d[i+2]===218)&&d[i+3]>0)n++;return n/(c.width*c.height);}''')
            with page.expect_download(timeout=60000) as download:
                page.locator('dialog.figure-modal').get_by_role('button', name='Download', exact=True).click()
            path = out / 'zoom-download.png'
            download.value.save_as(str(path))
            results['zoom'] = dict(canvas=zoomed.evaluate('c=>[c.width,c.height]'), painted_fraction=round(painted, 4),
                                   download=dict(bytes=path.stat().st_size, size=list(Image.open(path).size)))
            page.locator('dialog.figure-modal').get_by_role('button', name='Close ×').click()
        if args.prefetch_wait > 0:
            idle(page, wire, args.prefetch_wait, strips_only=True)
            results['a']['with_prefetch'] = mb(wire.since(mark, first))
            results['a']['prefetch_pace'] = wire.prefetch_pace(mark, first)
        heap = cdp.send('Runtime.getHeapUsage')
        results['js_heap_mb'] = round(heap['usedSize']/1e6, 1)
        if args.first_only or args.first_view != 'cross':
            results['errors'] = errors
            browser.close()
            (out / 'result.json').write_text(json.dumps(results, indent=1))
            print(json.dumps(results, indent=1))
            return

        # b: refresh after one new integration.
        if not args.skip_refresh:
            history = lambda: page.request.get(args.url + '/api/science/array/history?resolution=full').json()['end']
            before, shown = history(), latest(page)
            while history() == before:
                page.wait_for_timeout(5000)
            mark, start = wire.mark(), time.monotonic()
            page.get_by_role('button', name='Refresh', exact=True).click()
            page.wait_for_function('(s)=>!document.querySelector(".array-status")?.textContent.includes("Latest "+s+" ·")',
                                   arg=shown, timeout=120000)
            settled(page)
            results['b'] = dict(seconds=round(time.monotonic() - start, 2), latest=[shown, latest(page)],
                                **mb(wire.since(mark, amp)))
            idle(page, wire)
            results['b']['with_prefetch'] = mb(wire.since(mark, amp))

        # c: cross -> autos -> cross. The autos button opens spectra; their waterfalls need Dynamic spectrum.
        mark = wire.mark()
        spectra = step(page, lambda: page.get_by_role('button', name='Autocorrelations', exact=True).click(), colours=False)
        dynamic = step(page, lambda: page.get_by_role('button', name='Dynamic spectrum', exact=True).click())
        results['c_autos'] = dict(seconds=round(spectra + dynamic, 2), spectra_s=spectra, waterfalls_s=dynamic,
                                  **mb(wire.since(mark, power)))
        page.screenshot(path=str(out / 'auto-power.png'))
        mark = wire.mark()
        seconds = step(page, lambda: page.get_by_role('button', name='Cross-correlations', exact=True).click())
        results['c_back'] = dict(seconds=seconds, **mb(wire.since(mark, amp)))

        # d: |V| -> phase -> |V|.
        mark = wire.mark()
        seconds = step(page, lambda: page.get_by_role('button', name='Phase', exact=True).click())
        results['d_phase'] = dict(seconds=seconds, **mb(wire.since(mark, phase_key)))
        page.screenshot(path=str(out / 'cross-phase.png'))
        results['hover_phase'] = hover(page, rasters, r'Phase \(rad\): (-?\d|No data)')
        mark = wire.mark()
        seconds = step(page, lambda: page.get_by_role('button', name='|V|', exact=True).click())
        results['d_back'] = dict(seconds=seconds, **mb(wire.since(mark, amp)))
        results['hover_amp_after'] = hover(page, rasters, r'\|V\|.*: (\d|No data)')
        idle(page, wire)

        # e: another reference antenna.
        mark = wire.mark()
        target = results['panels'][2]['packet']
        seconds = step(page, lambda: page.get_by_label('Reference antenna').select_option(str(target)))
        results['e'] = dict(seconds=seconds, reference=target, **mb(wire.since(mark, amp)))
        page.screenshot(path=str(out / 'cross-amp-reference.png'))
        results['errors'] = errors
        browser.close()
    (out / 'result.json').write_text(json.dumps(results, indent=1))
    print(json.dumps(results, indent=1))


if __name__ == '__main__':
    main()
