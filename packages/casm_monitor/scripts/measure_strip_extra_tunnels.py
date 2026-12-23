"""Visibilities waterfalls over extra SSH tunnels, on a local model of a per-connection cap.

Read-only; run against a separate instance, never the production workspace.
A stand-in is a TCP proxy that limits the SUM of its connections to --rate
MB/s towards the browser and adds --latency ms per round trip (half each way),
as one SSH connection with its own throughput cap does. The page opens through
the main stand-in (--main-port, default 18061); the extra stand-ins listen on
the page's own extra ports (STRIP_EXTRA_PORTS, 18062 up) and all forward to
--target. Headless Chromium at 1600 x 1200 opens /vis with the default
selection, waits until the page shows the extra connections (when any), then
clicks the view and records, from the click (see measure_strip_first_screen.py):
first full screen, complete view, settled, wire bytes, strip requests and bytes
per origin, failed requests (refused probes, aborted strips) and console errors.
Each run starts fresh stand-ins and an empty browser cache.

--reload keeps the profile and reloads /vis once the view is complete, then
measures the same view from the HTTP cache (strips taken from the network).
--kill-after S kills the first extra stand-in (SIGKILL) S seconds after the
click, as an SSH tunnel that dies mid-load. --requests stores every request.
--host 127.0.0.N puts the stand-ins on that loopback address and opens the
page at http://localhost:<main-port>/vis with Chromium resolving localhost to
it, so several runs with the same ports can share one machine
(measure_strip_multi_client.py). --click-at T waits until Unix time T before
the click.

    python scripts/measure_strip_extra_tunnels.py --target 8078 --extra 0,1,2,3,4 --views cross,autos --runs 3 [--out FILE]
    python scripts/measure_strip_extra_tunnels.py proxy --listen 18062 --target 8078 [--rate 1.8] [--latency 80]

The model leaves out TCP congestion control and loss on the real path, SSH
channel windows and encryption cost, the jump host's own limits, and a shared
bottleneck (the laptop's link) that extra connections would compete for.
"""
import argparse
import asyncio
import json
import os
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

CHUNK = 16384  # bytes per read and per write through the shaped link
QUEUE = 64  # chunks buffered per direction of one connection


class Link:
    """One shared rate for every connection of a stand-in: a virtual clock, first come first served."""

    def __init__(self, rate):
        self.rate, self.free = rate, 0.

    async def take(self, n):
        now = asyncio.get_running_loop().time()
        self.free = max(self.free, now) + n / self.rate
        await asyncio.sleep(self.free - now)


async def pipe(reader, writer, delay, link):
    """Copy one direction with `delay` seconds added, through `link` when given."""
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(QUEUE)

    async def receive():
        try:
            while True:
                data = await reader.read(CHUNK)
                await queue.put((loop.time() + delay, data))
                if not data:
                    return
        except (OSError, asyncio.IncompleteReadError):
            await queue.put((loop.time(), b''))

    task = asyncio.create_task(receive())
    try:
        while True:
            due, data = await queue.get()
            if due > loop.time():
                await asyncio.sleep(due - loop.time())
            if not data:
                if writer.can_write_eof():
                    writer.write_eof()
                return
            if link:
                await link.take(len(data))
            writer.write(data)
            await writer.drain()
    finally:
        task.cancel()


async def serve(listen, target, rate, latency, host='127.0.0.1'):
    link, delay = Link(rate * 1e6), latency / 2000

    async def handle(creader, cwriter):
        try:
            sreader, swriter = await asyncio.open_connection('127.0.0.1', target)
        except OSError:
            cwriter.close()
            return
        await asyncio.gather(pipe(creader, swriter, delay, None), pipe(sreader, cwriter, delay, link), return_exceptions=True)
        for w in (cwriter, swriter):
            w.close()
    server = await asyncio.start_server(handle, host, listen)
    async with server:
        await server.serve_forever()


def proxy_main(argv):
    p = argparse.ArgumentParser(prog='measure_strip_extra_tunnels.py proxy')
    p.add_argument('--listen', type=int, required=True)
    p.add_argument('--target', type=int, required=True)
    p.add_argument('--rate', type=float, default=1.8, help='MB/s towards the browser, summed over connections')
    p.add_argument('--latency', type=float, default=80., help='ms per round trip, half each way')
    p.add_argument('--host', default='127.0.0.1', help='loopback address to listen on')
    a = p.parse_args(argv)
    asyncio.run(serve(a.listen, a.target, a.rate, a.latency, a.host))


class StandIns:
    """Proxy processes of one run; stopped by their own PIDs."""

    def __init__(self, ports, target, rate, latency, host='127.0.0.1'):
        self.procs = {}
        for port in ports:
            self.procs[port] = subprocess.Popen([sys.executable, '-I', __file__, 'proxy', '--listen', str(port), '--target', str(target),
                                                 '--rate', str(rate), '--latency', str(latency), '--host', host])
        for port in ports:
            for _ in range(100):
                try:
                    socket.create_connection((host, port), timeout=.2).close()
                    break
                except OSError:
                    time.sleep(.05)
            else:
                raise RuntimeError(f'stand-in {port} did not start')

    def kill(self, port):
        self.procs[port].send_signal(signal.SIGKILL)
        self.procs[port].wait()

    def stop(self):
        for p in self.procs.values():
            if p.poll() is None:
                p.terminate()
        for p in self.procs.values():
            p.wait(5)


def origin_of(url):
    return urllib.parse.urlsplit(url).port


def run_once(pw, args, extra, view, profile=None):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check_strip_waterfalls_browser import Wire, mb
    from measure_strip_first_screen import MONITOR, wait_quiet
    ports = [args.main_port] + [args.first_extra + k for k in range(extra)]
    stand = StandIns(ports, args.target, args.rate, args.latency, args.host)
    errors, console, failed = [], [], []
    shared = args.host != '127.0.0.1'
    flags = [f'--host-resolver-rules=MAP localhost {args.host}'] if shared else []
    try:
        size = {'width': 1600, 'height': 1200}
        if profile:
            context = pw.chromium.launch_persistent_context(profile, headless=True, viewport=size, args=flags)
            page = context.pages[0] if context.pages else context.new_page()
        else:
            browser = pw.chromium.launch(headless=True, args=flags)
            context = browser.new_context(viewport=size)
            page = context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('console', lambda m: console.append(m.text) if m.type == 'error' else None)
        cdp = context.new_cdp_session(page)
        wire = Wire(cdp)
        requests = {}
        cdp.on('Network.requestWillBeSent', lambda e: requests.setdefault(e['requestId'], dict(url=e['request']['url'], method=e['request']['method'])))
        cdp.on('Network.responseReceived', lambda e: requests.get(e['requestId'], {}).update(
            status=e['response']['status'], cache=bool(e['response'].get('fromDiskCache') or e['response'].get('fromPrefetchCache'))))
        cdp.on('Network.loadingFailed', lambda e: failed.append(dict(url=requests.get(e['requestId'], {}).get('url', ''), error=e.get('errorText'),
                                                                     canceled=e.get('canceled', False))))

        def view_run(label):
            # Requests from the page load on: after a reload the remembered view loads before the click.
            start, load_mark, load_reqs = time.monotonic(), wire.mark(), set(requests)
            # No panels within 2 min: no default selection (membership unknown) or a broken page.
            page.locator('.array-results .antenna-plot').first.wait_for(timeout=120000)
            out = dict(open_s=round(time.monotonic() - start, 2))
            if extra:
                page.wait_for_function('(n)=>document.querySelector(".extra-connections")?.textContent.startsWith(n+" extra")', arg=extra,
                                       timeout=20000, polling=100)
                out['found_extra_s'] = round(time.monotonic() - start, 2)
            wait_quiet(page, wire, 3)
            out['extra_shown'] = page.evaluate('()=>document.querySelector(".extra-connections")?.textContent??""')
            name = 'Cross-correlations' if view == 'cross' else 'Dynamic spectrum'
            foreground = ('cross', 'amp') if view == 'cross' else ('auto', 'power')
            if args.click_at and label == 'view':
                time.sleep(max(0., args.click_at - time.time()))
            mark, failed0 = wire.mark(), len(failed)
            click = time.monotonic()
            out['click_epoch'] = round(time.time(), 3)
            page.get_by_role('button', name=name, exact=True).evaluate(MONITOR)
            if args.kill_after and extra and label == 'view':
                page.wait_for_timeout(args.kill_after * 1000)
                stand.kill(args.first_extra)
                out['killed'] = dict(port=args.first_extra, at_s=round(time.monotonic() - click, 2))
            page.wait_for_function('()=>window.__firstScreen&&"settled" in window.__firstScreen.marks', timeout=args.timeout * 1000, polling=200)
            out['marks'] = page.evaluate('()=>window.__firstScreen.marks')
            state = page.evaluate('()=>window.__firstScreen.state()')
            out['panels'] = dict(screen=state['screen'], all=state['all'])
            out['bytes'] = mb(wire.since(mark, foreground))
            rows = wire.done[mark:]
            strips = [(u, s) for _, u, s in rows if '/array/strip?' in u]
            per = {}
            for u, s in strips:
                k = str(origin_of(u))
                per.setdefault(k, dict(requests=0, mb=0.))
                per[k]['requests'] += 1
                per[k]['mb'] += s / 1e6
            out['strips_by_port'] = {k: dict(requests=v['requests'], mb=round(v['mb'], 3)) for k, v in sorted(per.items())}
            out['table_requests'] = sum('/array/strips?' in u for _, u, _ in rows)
            out['bytes_since_load'] = mb(wire.since(load_mark, foreground))
            new = [r for k, r in requests.items() if k not in load_reqs]
            out['strips_from_network'] = sum(1 for r in new if '/array/strip?' in r['url'] and 'status' in r and not r.get('cache'))
            out['strips_from_cache'] = sum(1 for r in new if '/array/strip?' in r['url'] and r.get('cache'))
            out['preflights'] = sum(1 for r in new if r['method'] == 'OPTIONS')
            out['failed'] = [dict(port=origin_of(f['url']), path=urllib.parse.urlsplit(f['url']).path, error=f['error'], canceled=f['canceled'])
                             for f in failed[failed0:]]
            if args.requests:
                out['requests'] = [dict(url=urllib.parse.urlsplit(u)._replace(scheme='', netloc='').geturl(), port=origin_of(u), size=s) for _, u, s in rows]
            return out

        page.goto(f"http://{'localhost' if shared else '127.0.0.1'}:{args.main_port}/vis", wait_until='domcontentloaded')
        result = dict(extra=extra, view=view, view_run=view_run('view'))
        result['chosen'] = page.locator('.array-layout-panel .section-heading span').inner_text()
        if profile and args.reload:
            page.reload(wait_until='domcontentloaded')
            result['reload'] = view_run('reload')
        result['probes_failed'] = sum(1 for f in failed if f['url'].endswith('/api/instance'))
        result['console_errors'] = console
        result['errors'] = errors
        context.close()
        return result
    finally:
        stand.stop()


def summary(runs):
    """Medians per (extra, view)."""
    out = {}
    for r in runs:
        v = r['view_run']
        key = f"{r['extra']}/{r['view']}"
        out.setdefault(key, []).append(v)
    table = {}
    for key, vs in out.items():
        med = lambda f: round(statistics.median(f(v) for v in vs), 2)
        table[key] = dict(runs=len(vs), screen_full=med(lambda v: v['marks'].get('screen_full', float('nan'))),
                          all_full=med(lambda v: v['marks'].get('all_full', float('nan'))), settled=med(lambda v: v['marks'].get('settled', float('nan'))),
                          total_mb=med(lambda v: v['bytes']['total']), strip_mb=med(lambda v: v['bytes']['strips']),
                          strip_requests=med(lambda v: v['bytes']['strip_requests']), tables=med(lambda v: v['table_requests']),
                          by_port=vs[0]['strips_by_port'])
    return table


def main():
    if len(sys.argv) > 1 and sys.argv[1] == 'proxy':
        return proxy_main(sys.argv[2:])
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--target', type=int, default=8078, help='port of the read-only test instance')
    p.add_argument('--main-port', type=int, default=18061)
    p.add_argument('--first-extra', type=int, default=18062)
    p.add_argument('--extra', default='0,1,2,3,4', help='numbers of extra stand-ins, comma separated')
    p.add_argument('--views', default='cross,autos')
    p.add_argument('--runs', type=int, default=3)
    p.add_argument('--rate', type=float, default=1.8)
    p.add_argument('--latency', type=float, default=80.)
    p.add_argument('--reload', action='store_true')
    p.add_argument('--kill-after', type=float, default=0.)
    p.add_argument('--requests', action='store_true')
    p.add_argument('--timeout', type=float, default=600.)
    p.add_argument('--host', default='127.0.0.1', help='loopback address of the stand-ins (see above)')
    p.add_argument('--click-at', type=float, default=0., help='Unix time of the first click')
    p.add_argument('--out', default='')
    args = p.parse_args()
    from playwright.sync_api import sync_playwright
    runs = []
    with sync_playwright() as pw:
        for k in range(args.runs):
            for extra in map(int, args.extra.split(',')):
                for view in args.views.split(','):
                    profile = tempfile.mkdtemp(prefix='profile-', dir=os.environ.get('TMPDIR')) if args.reload else None
                    r = run_once(pw, args, extra, view, profile)
                    r['round'] = k
                    runs.append(r)
                    v = r['view_run']
                    print(json.dumps(dict(round=k, extra=extra, view=view, marks=v['marks'], mb=v['bytes']['total'], by_port=v['strips_by_port'],
                                          tables=v['table_requests'], reload=r.get('reload', {}).get('strips_from_network'),
                                          killed=v.get('killed'), failed=len(v['failed']))), flush=True)
                    if args.out:
                        Path(args.out).write_text(json.dumps(dict(args=vars(args), runs=runs, summary=summary(runs)), indent=1))
    text = json.dumps(summary(runs), indent=1)
    print(text)


if __name__ == '__main__':
    main()
