"""Time to the first full screen of Visibilities waterfalls over a throttled link.

Read-only; run against a separate instance, never the production workspace.
Headless Chromium at 1600 x 1200 opens the app with the default (beamforming)
selection, optionally throttled by the DevTools protocol
(Network.emulateNetworkConditions: --rate MB/s both ways, --latency ms per
request), then clicks a view and records, from the click:

  screen_coloured  every panel in the viewport shows colours (its newest 2 h held)
  screen_full      every panel in the viewport has no loading shade left
  all_coloured     the same for every panel on the page
  all_full         every panel complete
  settled          the page reports no work and no "Loading waterfalls"

A panel is complete when one canvas row (channel 1536) has no pixel of the
loading shade: missing strips shade whole columns. Wire bytes and request
counts come from encodedDataLength per request, as in
check_strip_waterfalls_browser.py.

--start /observation opens another page first and waits until no strip has
finished for --early-quiet seconds (the early prefetch), then follows the
Visibilities link. With --server-pid the server's CPU seconds over the early
download (first to last of its requests) and its peak RSS (VmHWM) are reported;
--baseline S then measures the start page's own polling cost over S seconds
afterwards and subtracts it. --profile DIR keeps the browser profile (HTTP cache) between
runs; --reload reloads /vis once the view is complete and measures the view
again from the cache.

    python scripts/measure_strip_first_screen.py --url URL --view cross|autos [--rate 1.4] [--latency 80]
        [--start /vis|/observation] [--early-quiet 90] [--server-pid PID] [--baseline S] [--profile DIR] [--reload] [--out FILE]
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_strip_waterfalls_browser import Wire, mb  # noqa: E402

MONITOR = '''(button)=>{
  const start=performance.now(),marks={},log=[];
  const state=()=>{
    const H=innerHeight,W=innerWidth,out={screen:0,screen_coloured:0,screen_full:0,all:0,all_coloured:0,all_full:0};
    for(const a of document.querySelectorAll('.array-results .antenna-plot')){
      const r=a.getBoundingClientRect(),on=r.bottom>0&&r.top<H&&r.right>0&&r.left<W;
      const c=a.querySelector('.dynamic-raster > canvas'),label=a.querySelector('.tile-scale-bar div span')?.textContent;
      const coloured=!!c&&!!label&&label!=='N/A';
      let full=false;
      if(coloured&&c.width){
        const d=c.getContext('2d').getImageData(0,c.height>>1,c.width,1).data;full=true;
        for(let i=0;i<d.length;i+=4)if(d[i]===206&&d[i+1]===211&&d[i+2]===218){full=false;break;}
      }
      out.all++;out.all_coloured+=coloured;out.all_full+=full;
      if(on){out.screen++;out.screen_coloured+=coloured;out.screen_full+=full;}
    }
    const r=document.querySelector('.array-results');
    out.settled=!!r&&r.getAttribute('aria-busy')==='false'&&!/Loading waterfalls/.test(document.querySelector('.refresh-status')?.textContent??'');
    return out;
  };
  const poll=()=>{
    const s=state(),t=Math.round(performance.now()-start)/1000;
    const hit=(k,ok)=>{if(ok&&!(k in marks))marks[k]=t;};
    hit('screen_coloured',s.screen>0&&s.screen_coloured===s.screen);
    hit('screen_full',s.screen>0&&s.screen_full===s.screen);
    hit('all_coloured',s.all>0&&s.all_coloured===s.all);
    hit('all_full',s.all>0&&s.all_full===s.all);
    hit('settled',s.settled&&s.all>0&&s.all_full===s.all);
    if(log.length<4000)log.push([t,s.screen,s.screen_full,s.all,s.all_full]);
    if(!('settled' in marks))setTimeout(poll,100);
  };
  window.__firstScreen={marks,log,state};
  button.click();setTimeout(poll,0);
}'''


class Server:
    """CPU seconds and memory of the server process, sampled about once a second."""

    def __init__(self, pid):
        self.pid, self.samples = pid, []
        self.tick = os.sysconf('SC_CLK_TCK')

    def sample(self):
        if not self.pid:
            return
        fields = Path(f'/proc/{self.pid}/stat').read_text().rsplit(')', 1)[1].split()
        status = dict(line.split(':', 1) for line in Path(f'/proc/{self.pid}/status').read_text().splitlines() if ':' in line)
        kib = lambda k: int(status[k].split()[0])
        self.samples.append((time.monotonic(), (int(fields[11]) + int(fields[12])) / self.tick, kib('VmRSS'), kib('VmHWM')))

    def cpu_at(self, t):
        """CPU seconds at time t, interpolated between samples."""
        rows = self.samples
        for (ta, ca, *_), (tb, cb, *_) in zip(rows, rows[1:]):
            if ta <= t <= tb:
                return ca + (cb - ca) * (t - ta) / max(tb - ta, 1e-9)
        return rows[0][1] if t < rows[0][0] else rows[-1][1]


def wait_quiet(page, wire, quiet, strips_only=False, server=None):
    """Wait until no request (or no strip) has finished for `quiet` seconds, counted from now at the latest."""
    begin = time.monotonic()
    while True:
        if server:
            server.sample()
        done = [t for t, url, _ in wire.done if not strips_only or '/array/strip?' in url]
        if time.monotonic() - max(done[-1] if done else begin, begin) > quiet:
            return
        page.wait_for_timeout(1000)


class Timeline:
    """Start and finish (monotonic s) of every request, for the timeline of a view."""

    def __init__(self, cdp):
        self.rows = {}
        cdp.on('Network.requestWillBeSent', lambda e: self.rows.setdefault(e['requestId'], dict(url=e['request']['url'], start=time.monotonic())))
        cdp.on('Network.loadingFinished', lambda e: self.rows.get(e['requestId'], {}).update(end=time.monotonic(), size=e['encodedDataLength']))

    def since(self, t0):
        out = []
        for r in self.rows.values():
            if r['start'] < t0 or 'end' not in r or '/api/science/array' not in r['url']:
                continue
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(r['url']).query)
            kind = 'table' if '/array/strips?' in r['url'] else 'strip' if '/array/strip?' in r['url'] else 'snapshot'
            out.append(dict(kind=kind, start=round(r['start'] - t0, 3), end=round(r['end'] - t0, 3), size=r['size'],
                            inputs=len(q.get('inputs', [''])[0].split(',')) if kind != 'snapshot' else 0,
                            t1=float(q['t1'][0]) if kind == 'strip' else None))
        return sorted(out, key=lambda r: r['start'])


def measure_view(page, wire, view, timeout_s, timeline=None):
    """Click the view's button and wait until every panel is complete."""
    name = 'Cross-correlations' if view == 'cross' else 'Dynamic spectrum'
    foreground = ('cross', 'amp') if view == 'cross' else ('auto', 'power')
    mark, start = wire.mark(), time.monotonic()
    page.get_by_role('button', name=name, exact=True).evaluate(MONITOR)
    page.wait_for_function('()=>window.__firstScreen&&"settled" in window.__firstScreen.marks', timeout=timeout_s*1000, polling=200)
    marks = page.evaluate('()=>window.__firstScreen.marks')
    state = page.evaluate('()=>window.__firstScreen.state()')
    out = dict(marks=marks, panels=dict(screen=state['screen'], all=state['all']), harness_s=round(time.monotonic()-start, 2),
               bytes=mb(wire.since(mark, foreground)), newest_2h=wire.newest(mark, foreground, 7200))
    tables = [u for _, u, _ in wire.done[mark:] if '/array/strips?' in u]
    out['table_requests'] = len(tables)
    if timeline is not None:
        out['timeline'] = timeline.since(start)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8075')
    p.add_argument('--view', default='cross', choices=('cross', 'autos'))
    p.add_argument('--rate', type=float, default=0., help='MB/s each way; 0 leaves the link unthrottled')
    p.add_argument('--latency', type=float, default=80.)
    p.add_argument('--start', default='/vis')
    p.add_argument('--early-quiet', type=float, default=90.)
    p.add_argument('--profile', default='')
    p.add_argument('--reload', action='store_true')
    p.add_argument('--timeout', type=float, default=900.)
    p.add_argument('--server-pid', type=int, default=0, help='sample this server process during the early download')
    p.add_argument('--baseline', type=float, default=0., help='seconds on the start page after the early download, for its own polling cost')
    p.add_argument('--out', default='')
    args = p.parse_args()
    result, errors = dict(args=vars(args)), []
    with sync_playwright() as pw:
        size = {'width': 1600, 'height': 1200}
        if args.profile:
            context = pw.chromium.launch_persistent_context(args.profile, headless=True, viewport=size)
            page = context.pages[0] if context.pages else context.new_page()
        else:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(viewport=size)
            page = context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        cdp = context.new_cdp_session(page)
        wire, timeline = Wire(cdp), Timeline(cdp)
        if args.rate:
            rate = args.rate * 1e6
            cdp.send('Network.emulateNetworkConditions', dict(offline=False, latency=args.latency,
                                                              downloadThroughput=rate, uploadThroughput=rate))
        start = time.monotonic()
        page.goto(args.url + args.start, wait_until='domcontentloaded')
        if args.start != '/vis':
            server = Server(args.server_pid)
            server.sample()
            page.locator('.diagnostic-nav').wait_for(timeout=120000)
            wait_quiet(page, wire, args.early_quiet, strips_only=True, server=server)
            result['early'] = dict(seconds=round(time.monotonic() - start, 1), **mb(wire.since(0, ('none', 'none'))),
                                   pace=wire.prefetch_pace(0, ('none', 'none')))
            # The early download's own requests: the array snapshot, strip tables and strips.
            rows = [r for r in timeline.since(start) if r['kind'] in ('snapshot', 'table', 'strip')]
            if rows:
                first, last = rows[0]['start'] + start, max(r['end'] for r in rows) + start
                result['early'].update(first_request_s=round(first - start, 1), last_finish_s=round(last - start, 1),
                                       requests=len(rows), kinds={k: sum(r['kind'] == k for r in rows) for k in ('snapshot', 'table', 'strip')})
                peak = max(sum(r['size'] for r in rows if t <= r['end'] < t + 60) for t in [x['end'] for x in rows])
                result['early']['peak_mb_per_60s'] = round(peak / 1e6, 3)
                if args.server_pid:
                    if args.baseline:
                        b0 = time.monotonic()
                        while time.monotonic() - b0 < args.baseline:
                            server.sample()
                            page.wait_for_timeout(1000)
                    server.sample()
                    cpu = server.cpu_at(last) - server.cpu_at(first)
                    out = dict(cpu_s_window=round(cpu, 2), window_s=round(last - first, 1), peak_rss_mib=round(max(x[3] for x in server.samples) / 1024),
                               rss_mib_before=round(server.samples[0][2] / 1024), rss_mib_after=round(server.samples[-1][2] / 1024))
                    if args.baseline:
                        rate = (server.cpu_at(time.monotonic()) - server.cpu_at(b0)) / (time.monotonic() - b0)
                        out.update(baseline_cpu_s_per_s=round(rate, 4), cpu_s_net=round(cpu - rate * (last - first), 2))
                    result['early']['server'] = out
            if args.out:
                Path(args.out).write_text(json.dumps(result, indent=1))
            mark = wire.mark()
            open_start = time.monotonic()
            page.get_by_role('link', name='Visibilities', exact=True).click()
        else:
            mark, open_start = 0, start
        page.locator('.array-results .antenna-plot').first.wait_for(timeout=args.timeout*1000)
        result['open'] = dict(seconds=round(time.monotonic() - open_start, 2), **mb(wire.since(mark, ('none', 'none'))))
        result['chosen'] = page.locator('.array-layout-panel .section-heading span').inner_text()
        wait_quiet(page, wire, 3)
        result['view'] = measure_view(page, wire, args.view, args.timeout, timeline)
        if args.reload:
            mark = wire.mark()
            page.reload(wait_until='domcontentloaded')
            page.locator('.array-results .antenna-plot').first.wait_for(timeout=args.timeout*1000)
            wait_quiet(page, wire, 3)
            result['reload'] = measure_view(page, wire, args.view, args.timeout, timeline)
            result['reload']['including_page'] = mb(wire.since(mark, ('cross', 'amp') if args.view == 'cross' else ('auto', 'power')))
        result['errors'] = errors
        context.close()
    text = json.dumps(result, indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
