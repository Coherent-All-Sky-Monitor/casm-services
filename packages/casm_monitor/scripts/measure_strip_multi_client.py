"""Several browsers open the 24 h cross-correlation waterfalls at once while light routes are polled.

Read-only; run against a separate instance (restart it first for a cold
server), never the production workspace. Light routes are polled directly
(no stand-in) every --interval seconds each, one thread per route: first for
--baseline seconds with nothing else running, then while --clients runs of
measure_strip_extra_tunnels.py (each its own Chromium, --extra stand-ins on
its own loopback address 127.0.0.2, .3, ...) open /vis and all click the cross
view at the same Unix time. Reports per route the latency p50/p95/max for the
baseline and for the load window (first click to the last client's complete
view), the server's RSS (VmRSS sampled, VmHWM at the end) and CPU seconds in
each window, and every client's marks.

    python scripts/measure_strip_multi_client.py --target 8078 --pid PID [--clients 3] [--extra 4] [--out FILE]
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path


def proc_status(pid, field):
    for line in Path(f'/proc/{pid}/status').read_text().splitlines():
        if line.startswith(field + ':'):
            return int(line.split()[1]) * 1024
    return 0


def cpu_seconds(pid):
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')


def poll(url, interval, stop, rows):
    """GET url every interval seconds (from the previous start) until stop; rows get (start, seconds, status)."""
    nxt = time.time()
    while not stop.is_set():
        start = time.time()
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                r.read()
                status = r.status
        except Exception as exc:  # timeouts and errors are kept as rows
            status = repr(exc)[:80]
        rows.append((start, time.time() - start, status))
        nxt += interval
        stop.wait(max(0., nxt - time.time()))


def sample(pid, interval, stop, rows):
    while not stop.is_set():
        rows.append((time.time(), proc_status(pid, 'VmRSS'), cpu_seconds(pid)))
        stop.wait(interval)


def stats(rows, t0, t1):
    xs = sorted(s for start, s, status in rows if t0 <= start < t1)
    bad = sum(1 for start, s, status in rows if t0 <= start < t1 and status != 200)
    if not xs:
        return dict(n=0)
    p95 = xs[min(len(xs) - 1, int(round(.95 * (len(xs) - 1))))]
    return dict(n=len(xs), p50=round(statistics.median(xs), 3), p95=round(p95, 3), max=round(xs[-1], 3), errors=bad)


def window(samples, t0, t1):
    inside = [s for s in samples if t0 <= s[0] <= t1]
    if len(inside) < 2:
        return {}
    return dict(rss_max_mb=round(max(s[1] for s in inside) / 1e6, 1), cpu_s=round(inside[-1][2] - inside[0][2], 2),
                seconds=round(inside[-1][0] - inside[0][0], 1))


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--target', type=int, default=8078, help='port of the read-only test instance')
    p.add_argument('--pid', type=int, required=True, help='its server process, for RSS and CPU')
    p.add_argument('--clients', type=int, default=3)
    p.add_argument('--extra', type=int, default=4, help='extra stand-ins per client')
    p.add_argument('--routes', default='/api/observation,/api/health', help='light routes, comma separated')
    p.add_argument('--interval', type=float, default=.5)
    p.add_argument('--baseline', type=float, default=30.)
    p.add_argument('--lead', type=float, default=60., help='seconds from starting the clients to their common click')
    p.add_argument('--tail', type=float, default=5., help='seconds of polling after the last client completes')
    p.add_argument('--rate', type=float, default=1.8)
    p.add_argument('--latency', type=float, default=80.)
    p.add_argument('--out', default='')
    args = p.parse_args()
    here = Path(__file__).resolve().parent
    stop, polls, samples = threading.Event(), {r: [] for r in args.routes.split(',')}, []
    threads = [threading.Thread(target=poll, args=(f'http://127.0.0.1:{args.target}{r}', args.interval, stop, rows), daemon=True)
               for r, rows in polls.items()]
    threads.append(threading.Thread(target=sample, args=(args.pid, .5, stop, samples), daemon=True))
    hwm0 = proc_status(args.pid, 'VmHWM')
    t0 = time.time()
    for t in threads:
        t.start()
    time.sleep(args.baseline)
    t_base = time.time()
    click_at = t_base + args.lead
    tmp = Path(tempfile.mkdtemp(prefix='multi-', dir=os.environ.get('TMPDIR')))
    procs = []
    for k in range(args.clients):
        out = tmp / f'client{k}.json'
        cmd = [sys.executable, '-u', str(here / 'measure_strip_extra_tunnels.py'), '--target', str(args.target), '--extra', str(args.extra),
               '--views', 'cross', '--runs', '1', '--host', f'127.0.0.{2 + k}', '--click-at', str(click_at), '--rate', str(args.rate),
               '--latency', str(args.latency), '--out', str(out)]
        procs.append((out, subprocess.Popen(cmd, stdout=open(tmp / f'client{k}.log', 'w'), stderr=subprocess.STDOUT)))
    codes = [proc.wait() for _, proc in procs]
    clients = []
    for (out, _), code in zip(procs, codes):
        run = json.loads(out.read_text())['runs'][0]['view_run'] if out.exists() else {}
        clients.append(dict(exit=code, click=run.get('click_epoch'), marks=run.get('marks'), mb=run.get('bytes', {}).get('total'),
                            strips_by_port=run.get('strips_by_port'), failed=len(run.get('failed', [])), opened_s=run.get('open_s')))
    clicks = [c['click'] for c in clients if c['click']]
    ends = [c['click'] + c['marks']['all_full'] for c in clients if c['click'] and c.get('marks', {}).get('all_full') is not None]
    t_click, t_end = (min(clicks) if clicks else click_at), (max(ends) if ends else time.time())
    time.sleep(max(0., t_end + args.tail - time.time()))
    stop.set()
    for t in threads:
        t.join(35)
    result = dict(args=vars(args), clients=clients, logs=str(tmp),
                  click_spread_s=round(max(clicks) - min(clicks), 3) if clicks else None,
                  load_window_s=round(t_end - t_click, 2),
                  baseline={r: stats(rows, t0, t_base) for r, rows in polls.items()},
                  opening={r: stats(rows, t_base, t_click) for r, rows in polls.items()},
                  load={r: stats(rows, t_click, t_end) for r, rows in polls.items()},
                  load_rows={r: [(round(start - t_click, 2), round(sec, 3)) for start, sec, _ in rows if t_click <= start < t_end] for r, rows in polls.items()},
                  rss_rows=[(round(t - t_click, 1), round(rss / 1e6)) for t, rss, _ in samples if t_click <= t <= t_end],
                  server=dict(hwm_before_mb=round(hwm0 / 1e6, 1), hwm_after_mb=round(proc_status(args.pid, 'VmHWM') / 1e6, 1),
                              baseline=window(samples, t0, t_base), opening=window(samples, t_base, t_click), load=window(samples, t_click, t_end)))
    text = json.dumps(result, indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
