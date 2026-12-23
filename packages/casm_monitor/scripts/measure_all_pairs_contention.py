"""Cold All pairs loads against other viewers: the cross dynamic view and a light route.

Read-only; run against a separate instance, never the production workspace.

For each count in --matrix (for example 0,1,2): restart the instance (--restart,
a shell command, for a cold server), poll --route every --interval seconds,
start that many browsers loading All pairs (scripts/measure_all_pairs.py,
15 antennas, 24 h), and --lead seconds later open the cross dynamic view in
another fresh browser: from its click, first colours (a coloured strip pixel)
and complete (every panel coloured, no loading shade, not busy). Reports per
count the dynamic view's marks and the route's latency p50/p95/max over the
dynamic view's load, and each All pairs client's marks. Unthrottled.

    python scripts/measure_all_pairs_contention.py --url URL --restart 'sh restart.sh 8084 TREE' [--matrix 0,1,2] --out FILE
"""
import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

PANELS = '''()=>{
  const res=document.querySelector('.array-results');
  const status=document.querySelector('.array-status')?.textContent??'';
  const panels=[...document.querySelectorAll('.array-results .antenna-plot')];
  let coloured=0,shaded=0;
  for(const p of panels){
    if(p.querySelector('.dynamic-loading'))shaded++;
    const c=p.querySelector('.dynamic-raster > canvas');
    if(c&&c.width){const d=c.getContext('2d').getImageData(0,c.height>>1,c.width,1).data;let col=false,sh=false;
      for(let i=0;i<d.length;i+=4){if(d[i+3]===0)continue;if(d[i]===206&&d[i+1]===211&&d[i+2]===218)sh=true;else col=true;}
      if(col)coloured++;if(sh)shaded++;}
  }
  return {busy:res?.getAttribute('aria-busy'),status,panels:panels.length,coloured,shaded};
}'''


def poll(url, interval, stop, rows):
    while not stop.is_set():
        t = time.monotonic()
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                r.read()
            rows.append((t, time.monotonic() - t))
        except Exception:
            rows.append((t, float('nan')))
        stop.wait(max(0., interval - (time.monotonic() - t)))


def stats(rows, t0, t1):
    x = sorted(d for t, d in rows if t0 <= t <= t1 and d == d)
    if not x:
        return {}
    return dict(n=len(x), p50=round(1e3 * statistics.median(x), 1), p95=round(1e3 * x[int(.95 * (len(x) - 1))], 1), max=round(1e3 * x[-1], 1))


def dynamic_view(url, timeout):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_context(viewport={'width': 1600, 'height': 1200}).new_page()
        page.goto(url + '/vis', wait_until='domcontentloaded')
        page.locator('.array-results .antenna-plot').first.wait_for(timeout=180000)
        t = time.monotonic()
        while time.monotonic() - t < 120 and page.evaluate(PANELS)['busy'] != 'false':
            page.wait_for_timeout(250)
        start = time.monotonic()
        page.get_by_role('button', name='Cross-correlations', exact=True).click()
        marks = {}
        while time.monotonic() - start < timeout:
            s = page.evaluate(PANELS)
            t = round(time.monotonic() - start, 2)
            if s['coloured'] and 'first' not in marks:
                marks['first'] = t
            if s['panels'] and s['coloured'] >= s['panels'] and not s['shaded'] and s['busy'] == 'false' \
                    and 'Loading' not in s['status'] and 'Updating' not in s['status']:
                marks['complete'] = t
                break
            page.wait_for_timeout(100)
        browser.close()
    return start, marks


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--url', default='http://127.0.0.1:8084')
    p.add_argument('--restart', required=True, help='shell command that restarts the instance cold')
    p.add_argument('--matrix', default='0,1,2')
    p.add_argument('--route', default='/api/observation')
    p.add_argument('--interval', type=float, default=.5)
    p.add_argument('--lead', type=float, default=5.)
    p.add_argument('--timeout', type=float, default=300.)
    p.add_argument('--out', required=True)
    args = p.parse_args()
    here = Path(__file__).resolve().parent
    result = dict(args=vars(args))
    for count in [int(c) for c in args.matrix.split(',')]:
        subprocess.run(args.restart, shell=True, check=True)
        rows, stop = [], threading.Event()
        poller = threading.Thread(target=poll, args=(args.url + args.route, args.interval, stop, rows), daemon=True)
        poller.start()
        outs = [tempfile.NamedTemporaryFile(suffix='.json', delete=False).name for _ in range(count)]
        clients = [subprocess.Popen([sys.executable, str(here / 'measure_all_pairs.py'), '--url', args.url, '--timeout', str(args.timeout), '--out', out],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for out in outs]
        time.sleep(args.lead)
        start, marks = dynamic_view(args.url, args.timeout)
        end = start + marks.get('complete', args.timeout)
        for c in clients:
            try:
                c.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                c.terminate()
                c.wait()
        stop.set()
        poller.join()
        matrices = []
        for out in outs:
            try:
                matrices.append(json.loads(Path(out).read_text())['first']['marks'])
            except Exception as exc:
                matrices.append(dict(error=str(exc)))
            Path(out).unlink(missing_ok=True)
        result[str(count)] = dict(dynamic=marks, route=stats(rows, start, end), matrices=matrices)
        print(count, json.dumps(result[str(count)]), flush=True)
    Path(args.out).write_text(json.dumps(result, indent=1))


if __name__ == '__main__':
    main()
