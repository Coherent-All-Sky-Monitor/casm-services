"""Time the Visibilities cross waterfalls without the night template and with its mean and median, and take screenshots.

Read-only; run against your own instance, never the production workspace.
Headless Chromium at 1600 x 1200, optionally throttled through the DevTools
protocol (Network.emulateNetworkConditions: --rate MB/s both ways, --latency ms
per request). Each run opens /vis in a new browser context (empty HTTP cache),
clicks Cross-correlations, waits until the view is complete, ticks "Subtract
night template" (and picks Median) for a subtracted variant and waits again, then changes the
reference antenna (from the page's default to --to) and records from that change, as
measure_strip_first_screen.py does from a click:

  first_colours  every panel in the viewport shows colours
  complete       every panel on the page has no loading shade left, the page settled

with wire bytes per kind (encodedDataLength). All variants are measured the
same way. "cold": the server process is restarted just before the change
(--server-pidfile names my instance's PID, --server-start restarts it), so the
change finds no cached rows, cubes, templates or replies; the OS page cache is
not dropped. "warm": a new browser context against the server as the cold run
left it. --all-pairs instead times All pairs from a cold server (click to every
cell final) and reads the server's VmHWM and VmRSS. --shots DIR saves
screenshots instead of timing, with the page's titles in captions.json;
with --sources, the Cyg A and Cas A references in captions-sources.json; with
--hold, All pairs during a Mean to Median switch (the median tables held back,
so the mean matrix stays drawn) and after it, in captions-hold.json.

    python scripts/measure_night_mean_browser.py --url http://127.0.0.1:8088 --rate 1.4 --server-pidfile F --server-start S --out FILE
    python scripts/measure_night_mean_browser.py --url http://127.0.0.1:8088 --all-pairs --server-pidfile F --server-start S --out FILE
    python scripts/measure_night_mean_browser.py --url http://127.0.0.1:8088 --shots DIR [--sources | --hold]
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_strip_waterfalls_browser import Wire, mb  # noqa: E402

PRODUCTION_PORT = 8061
# Fringe-stop source select: bar above the plots, or the older Processing row.
FRINGE = 'select[aria-label="Fringe-stop source"], select[aria-label="Processing"]'
STATE = '''()=>{
  const H=innerHeight,W=innerWidth,out={screen:0,screen_coloured:0,all:0,all_full:0};
  for(const a of document.querySelectorAll('.array-results .antenna-plot')){
    const r=a.getBoundingClientRect(),on=r.bottom>0&&r.top<H&&r.right>0&&r.left<W;
    const c=a.querySelector('.dynamic-raster > canvas'),label=a.querySelector('.tile-scale-bar div span')?.textContent;
    const coloured=!!c&&!!label&&label!=='N/A';
    let full=false;
    if(coloured&&c.width){
      const d=c.getContext('2d').getImageData(0,c.height>>1,c.width,1).data;full=true;
      for(let i=0;i<d.length;i+=4)if(d[i]===206&&d[i+1]===211&&d[i+2]===218){full=false;break;}
    }
    out.all++;out.all_full+=full;
    if(on){out.screen++;out.screen_coloured+=coloured;}
  }
  const r=document.querySelector('.array-results');
  out.settled=!!r&&r.getAttribute('aria-busy')==='false'&&!/Loading waterfalls/.test(document.querySelector('.refresh-status')?.textContent??'');
  out.night=document.querySelector('.array-night input')?.checked??null;
  out.heading=document.querySelector('.array-results-heading h3')?.textContent??'';
  out.detail=document.querySelector('.array-results-heading > span')?.textContent??'';
  return out;
}'''
# Change the reference antenna and record when the new view shows colours and completes.
MONITOR = '''([to,label])=>{
  const state=('''+STATE+''');
  const start=performance.now(),marks={};
  const sel=document.querySelector('select[aria-label="Reference antenna"]');
  const setter=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set;
  setter.call(sel,String(to));sel.dispatchEvent(new Event('change',{bubbles:true}));
  const poll=()=>{
    const s=state(),t=Math.round(performance.now()-start)/1000;
    const hit=(k,ok)=>{if(ok&&!(k in marks))marks[k]=t;};
    // The new view: its heading names the new reference's baselines and the variant's quantity label.
    const fresh=s.heading.includes(window.__toStation)&&(label?s.heading.includes(label):!s.heading.includes('night'));
    hit('first_colours',fresh&&s.screen>0&&s.screen_coloured===s.screen);
    hit('complete',fresh&&s.settled&&s.all>0&&s.all_full===s.all);
    if(!('complete' in marks))setTimeout(poll,100);
  };
  window.__night={marks,state};setTimeout(poll,0);
}'''


def own(url):
    split = urllib.parse.urlsplit(url)
    assert split.hostname in ('127.0.0.1', 'localhost') and split.port not in (None, PRODUCTION_PORT), f'refusing {url}'
    return url


def restart(pidfile, start):
    """Stop my instance by the exact PID in `pidfile` (checked to be the monitor on its port), start it again."""
    pid = int(Path(pidfile).read_text())
    cmd = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode()
    assert 'casm_monitor.web.app' in cmd and '--port 8088' in cmd, cmd
    os.kill(pid, signal.SIGTERM)
    for _ in range(200):
        if not Path(f'/proc/{pid}').exists():
            break
        time.sleep(.1)
    subprocess.run([start], check=True)


def settle(page, timeout=900):
    page.wait_for_function(f'()=>{{const s=({STATE})();return s.settled&&s.all>0&&s.all_full===s.all;}}', timeout=timeout*1000, polling=250)


def label_of(night):
    """Heading text of a variant: '' (plain), 'night mean' or 'night median'."""
    return f'night {night}' if night else ''


def subtract(page, night):
    """Tick the control and pick the statistic; wait for the heading to name it and the view to settle."""
    if not page.locator('.array-night input').is_checked():
        page.locator('.array-night input').check()
    page.get_by_role('button', name=night.capitalize(), exact=True).click()
    page.wait_for_function('(l)=>document.querySelector(".array-results-heading h3")?.textContent.includes(l)', arg=label_of(night), timeout=300000)
    settle(page)


def open_cross(page, url, night):
    page.goto(url + '/vis', wait_until='domcontentloaded')
    page.locator('.array-results .antenna-plot').first.wait_for(timeout=300000)
    page.get_by_role('button', name='Cross-correlations', exact=True).click()
    settle(page)
    if night:
        subtract(page, night)


def station_of(page, packet):
    return page.evaluate('(p)=>[...document.querySelectorAll("select[aria-label=\\"Reference antenna\\"] option")].find(o=>o.value===String(p))?.textContent.split(" · ")[0]', packet)


def run(pw, args, night, cold):
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1200})
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    cdp = context.new_cdp_session(page)
    wire = Wire(cdp)
    if args.rate:
        rate = args.rate * 1e6
        cdp.send('Network.emulateNetworkConditions', dict(offline=False, latency=args.latency, downloadThroughput=rate, uploadThroughput=rate))
    open_cross(page, args.url, night)
    if cold:
        restart(args.server_pidfile, args.server_start)
    page.evaluate('(s)=>{window.__toStation=s;}', station_of(page, args.to))
    mark, start = wire.mark(), time.monotonic()
    page.evaluate(MONITOR, [args.to, label_of(night)])
    page.wait_for_function('()=>window.__night&&"complete" in window.__night.marks', timeout=args.timeout*1000, polling=200)
    marks = page.evaluate('()=>window.__night.marks')
    page.wait_for_timeout(500)
    out = dict(variant=night or 'plain', cold=cold, marks=marks, harness_s=round(time.monotonic() - start, 2),
               bytes=mb(wire.since(mark, ('cross', 'amp'))), errors=errors)
    out['tables'] = sum('/array/strips?' in u for _, u, _ in wire.done[mark:])
    out['night_tables'] = sum('/array/strips?' in u and f'night=auto&night_estimator={night}' in u for _, u, _ in wire.done[mark:])
    out['night_strips'] = sum('/array/strip?' in u and 'night=' in u for _, u, _ in wire.done[mark:])
    context.close()
    browser.close()
    return out


MATRIX_DONE = ('()=>{const t=document.querySelector(".matrix-status")?.textContent??"";'
               'const m=/(\\d+) \\/ (\\d+) dynamic spectra ready/.exec(t);return !!m&&m[1]===m[2]&&!/Updating/.test(t);}')


def server_memory(pidfile):
    """VmHWM and VmRSS (MiB) of my instance."""
    pid = int(Path(pidfile).read_text())
    status = dict(line.split(':', 1) for line in Path(f'/proc/{pid}/status').read_text().splitlines() if ':' in line)
    return {k: round(int(status[k].split()[0]) / 1024, 1) for k in ('VmHWM', 'VmRSS')}


def run_matrix(pw, args, night):
    """All pairs from a cold server: time from the click to every cell final, wire bytes, server peak memory."""
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1200})
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    cdp = context.new_cdp_session(page)
    wire = Wire(cdp)
    if args.rate:
        rate = args.rate * 1e6
        cdp.send('Network.emulateNetworkConditions', dict(offline=False, latency=args.latency, downloadThroughput=rate, uploadThroughput=rate))
    open_cross(page, args.url, night)
    restart(args.server_pidfile, args.server_start)
    before = server_memory(args.server_pidfile)
    mark, start = wire.mark(), time.monotonic()
    page.get_by_role('button', name='All pairs', exact=True).click()
    page.wait_for_function(MATRIX_DONE, timeout=args.timeout*1000, polling=250)
    complete = round(time.monotonic() - start, 2)
    page.wait_for_timeout(500)
    line = page.evaluate('()=>document.querySelector(".array-night-line")?.textContent??""')
    out = dict(variant=night or 'plain', complete_s=complete, server_before=before,
               server_after=server_memory(args.server_pidfile), bytes=mb(wire.since(mark, ('cross', 'amp'))),
               night_line=line, errors=errors)
    out['night_strips'] = sum('/array/strip?' in u and 'night=' in u for _, u, _ in wire.done[mark:])
    out['strips'] = sum('/array/strip?' in u for _, u, _ in wire.done[mark:])
    context.close()
    browser.close()
    return out


# Every title that names what is plotted; panel and scale of the first cross panel (not the reference auto).
TITLES = '''()=>{
  const cross=[...document.querySelectorAll('.array-results .antenna-plot')].find(a=>!/^Reference auto/.test(a.querySelector('footer span:nth-child(2)')?.textContent??''));
  return {heading:document.querySelector('.array-results-heading h3')?.textContent??'',
  detail:document.querySelector('.array-results-heading > span')?.textContent??'',
  options:document.querySelector('.array-options summary')?.textContent??'',
  operator:document.querySelector('.array-night-line')?.textContent??'',
  reference:document.querySelector('.array-reference-line')?.textContent??'',
  choices:[...document.querySelectorAll('select[aria-label="Fringe-stop source"] option, select[aria-label="Processing"] option')].map(o=>o.textContent),
  panel:cross?.querySelector('footer span:nth-child(2)')?.textContent??'',
  scale:cross?.querySelector('.tile-scale')?.textContent??'',
  zoom:document.querySelector('.figure-modal h3')?.textContent??'',
  matrix:document.querySelector('.matrix-window')?.textContent??''};}'''


def stamp(page):
    t = page.evaluate('()=>[...document.querySelectorAll(".array-status span")].map(s=>s.textContent).join(" ")')
    return t


def shots(pw, args):
    out_dir = Path(args.shots)
    out_dir.mkdir(parents=True, exist_ok=True)
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1200}, device_scale_factor=1)
    page = context.new_page()
    open_cross(page, args.url, False)
    now = datetime.now(timezone.utc)
    pt, utc = now.astimezone(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m-%d %H:%M PT'), now.strftime('%H:%M UTC')
    captions = {}

    def take(name, title):
        path = out_dir / f'{name}.png'
        page.screenshot(path=str(path), full_page=True)
        captions[path.name] = dict(caption=f'{title} · taken {pt} ({utc}) · {stamp(page)}', titles=page.evaluate(TITLES))

    take('cross-amp-plain', 'Cross |V|, raw, reference packet 8, 24 h')
    subtract(page, 'mean')
    take('cross-amp-night-mean', 'Cross |V - night mean|, raw, reference packet 8, 24 h')
    subtract(page, 'median')
    take('cross-amp-night-median', 'Cross |V - night median|, raw, reference packet 8, 24 h')
    subtract(page, 'mean')
    page.get_by_role('button', name='Phase', exact=True).click()
    settle(page)
    take('cross-phase-night-mean', 'Cross Phase(V - night mean), raw, reference packet 8, 24 h')
    page.locator('.array-night input').uncheck()
    settle(page)
    take('cross-phase-plain', 'Cross Phase, raw, reference packet 8, 24 h')
    page.get_by_role('button', name='|V|', exact=True).click()
    subtract(page, 'mean')
    page.locator(FRINGE).select_option('sun')
    page.wait_for_function('()=>document.querySelector(".array-results-heading > span")?.textContent.startsWith("Night mean subtracted · Sun")', timeout=300000)
    settle(page)
    take('cross-amp-night-mean-sun', 'Cross |V - night mean|, Sun fringe-stopped, reference packet 8, 24 h')
    for name, auto in (('expanded-night-mean-sun', False), ('expanded-reference-auto', True)):
        panels = page.locator('.array-results .antenna-plot').filter(has_text='Reference auto')
        target = panels.first if auto else page.locator('.array-results .antenna-plot').filter(has_not_text='Reference auto').first
        target.locator('footer button').click()
        page.locator('.figure-modal').first.wait_for(timeout=60000)
        page.wait_for_timeout(1500)
        take(name, 'Expanded reference autocorrelation, not subtracted' if auto else 'Expanded cross panel, |V - night mean|, Sun fringe-stopped')
        page.get_by_role('button', name='Close ×').click()
        page.wait_for_timeout(500)
    page.locator(FRINGE).select_option('raw')
    page.get_by_role('button', name='All pairs', exact=True).click()
    page.wait_for_function(MATRIX_DONE, timeout=900000, polling=500)
    page.wait_for_timeout(1500)
    take('all-pairs-amp-night-mean', 'All pairs |V - night mean|, raw, 24 h')
    context.close()
    browser.close()
    (out_dir / 'captions.json').write_text(json.dumps(captions, indent=1))
    print(json.dumps(captions, indent=1))


def reference(page, value, label):
    """Choose a fringe-stop source; wait for the heading detail to name it and the view to settle."""
    page.locator(FRINGE).select_option(value)
    page.wait_for_function('(l)=>document.querySelector(".array-results-heading > span")?.textContent.includes(l)', arg=label, timeout=300000)
    settle(page)


def source_shots(pw, args):
    """Screenshots of the Cyg A and Cas A references, with and without the night mean, in captions-sources.json."""
    out_dir = Path(args.shots)
    out_dir.mkdir(parents=True, exist_ok=True)
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1200}, device_scale_factor=1)
    page = context.new_page()
    open_cross(page, args.url, False)
    now = datetime.now(timezone.utc)
    pt, utc = now.astimezone(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m-%d %H:%M PT'), now.strftime('%H:%M UTC')
    captions = {}

    def take(name, title):
        path = out_dir / f'{name}.png'
        page.screenshot(path=str(path), full_page=True)
        captions[path.name] = dict(caption=f'{title} · taken {pt} ({utc}) · {stamp(page)}', titles=page.evaluate(TITLES))

    page.get_by_role('button', name='Phase', exact=True).click()
    settle(page)
    take('cross-phase-raw', 'Cross Phase, raw, reference packet 8, 24 h')
    reference(page, 'cyg-a', 'Cyg A fringe-stopped')
    take('cross-phase-cyg-a', 'Cross Phase, Cyg A fringe-stopped, reference packet 8, 24 h')
    reference(page, 'cas-a', 'Cas A fringe-stopped')
    take('cross-phase-cas-a', 'Cross Phase, Cas A fringe-stopped, reference packet 8, 24 h')
    subtract(page, 'mean')
    take('cross-phase-night-mean-cas-a', 'Cross Phase(V - night mean), Cas A fringe-stopped, reference packet 8, 24 h')
    page.locator('.array-results .antenna-plot').filter(has_not_text='Reference auto').first.locator('footer button').click()
    page.locator('.figure-modal').first.wait_for(timeout=60000)
    page.wait_for_timeout(1500)
    take('expanded-night-mean-cas-a', 'Expanded cross panel, Phase(V - night mean), Cas A fringe-stopped')
    page.get_by_role('button', name='Close ×').click()
    page.wait_for_timeout(500)
    reference(page, 'cyg-a', 'Cyg A fringe-stopped')
    page.get_by_role('button', name='All pairs', exact=True).click()
    page.wait_for_function(MATRIX_DONE, timeout=900000, polling=500)
    page.wait_for_timeout(1500)
    take('all-pairs-phase-night-mean-cyg-a', 'All pairs Phase(V - night mean), Cyg A fringe-stopped, 24 h')
    context.close()
    browser.close()
    (out_dir / 'captions-sources.json').write_text(json.dumps(captions, indent=1))
    print(json.dumps(captions, indent=1))


def hold_shots(pw, args):
    """All pairs with the night mean, then Median with its tables held back: the heading must name the drawn (mean) matrix."""
    out_dir = Path(args.shots)
    out_dir.mkdir(parents=True, exist_ok=True)
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1200}, device_scale_factor=1)
    page = context.new_page()
    held = []
    page.route('**/api/science/array/strips?*night_estimator=median*', lambda route: held.append(route))
    open_cross(page, args.url, 'mean')
    page.get_by_role('button', name='All pairs', exact=True).click()
    page.wait_for_function(MATRIX_DONE, timeout=900000, polling=500)
    page.wait_for_timeout(1500)
    now = datetime.now(timezone.utc)
    pt, utc = now.astimezone(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m-%d %H:%M PT'), now.strftime('%H:%M UTC')
    captions = {}

    def take(name, title):
        path = out_dir / f'{name}.png'
        page.screenshot(path=str(path), full_page=True)
        titles = page.evaluate(TITLES)
        titles['median_pressed'] = page.get_by_role('button', name='Median', exact=True).get_attribute('aria-pressed')
        captions[path.name] = dict(caption=f'{title} · taken {pt} ({utc}) · {stamp(page)}', titles=titles)
        return titles

    page.get_by_role('button', name='Median', exact=True).click()
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(100)
    page.wait_for_timeout(1500)
    during = take('all-pairs-hold-mean-drawn', f'All pairs, Median chosen, {len(held)} median tables held back: the mean matrix is drawn')
    for route in held:
        route.continue_()
    page.unroute('**/api/science/array/strips?*night_estimator=median*')
    page.wait_for_function('()=>document.querySelector(".array-results-heading h3")?.textContent.includes("median")', timeout=900000, polling=250)
    page.wait_for_function(MATRIX_DONE, timeout=900000, polling=500)
    page.wait_for_timeout(1500)
    after = take('all-pairs-hold-median-drawn', 'All pairs, Median chosen and drawn')
    context.close()
    browser.close()
    captions['held_tables'] = len(held)
    captions['heading_matches_matrix'] = all(t['matrix'].startswith(t['heading'].removeprefix('All baselines · ')) for t in (during, after))
    (out_dir / 'captions-hold.json').write_text(json.dumps(captions, indent=1))
    print(json.dumps(captions, indent=1))


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8088')
    p.add_argument('--rate', type=float, default=0., help='MB/s each way; 0 leaves the link unthrottled')
    p.add_argument('--latency', type=float, default=80.)
    p.add_argument('--to', type=int, default=25)
    p.add_argument('--server-pidfile', default='')
    p.add_argument('--server-start', default='')
    p.add_argument('--timeout', type=float, default=900.)
    p.add_argument('--shots', default='')
    p.add_argument('--sources', action='store_true', help='with --shots: the Cyg A and Cas A references instead')
    p.add_argument('--hold', action='store_true', help='with --shots: All pairs during and after a Mean to Median switch instead')
    p.add_argument('--all-pairs', action='store_true', help='time All pairs from a cold server instead, with server memory')
    p.add_argument('--out', default='')
    args = p.parse_args()
    own(args.url)
    with sync_playwright() as pw:
        if args.shots:
            (hold_shots if args.hold else source_shots if args.sources else shots)(pw, args)
            return
        results = []
        if args.all_pairs:
            for night in (None, 'mean', 'median'):
                results.append(run_matrix(pw, args, night))
                print(json.dumps({k: results[-1][k] for k in ('variant', 'complete_s', 'server_after', 'bytes')}), flush=True)
        for night in (None, 'mean', 'median') if not args.all_pairs else ():
            for cold in (True, False):
                results.append(run(pw, args, night, cold))
                print(json.dumps({k: results[-1][k] for k in ('variant', 'cold', 'marks', 'bytes')}), flush=True)
    text = json.dumps(dict(args=vars(args), runs=results), indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
