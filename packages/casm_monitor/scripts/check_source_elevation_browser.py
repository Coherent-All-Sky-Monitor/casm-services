"""Screenshots and checks of the source elevation strip under the Visibilities dynamic spectra.

Read-only; run against your own instance, never the production workspace.
Headless Chromium at 1600 x 1200. Saves into --shots DIR with captions.json:
cross Phase over 24 h in Compact panels, the Station grid's compact panels,
the expanded panel over 24 h and box-zoomed to 3 h around the Sun transit, an
All pairs cell zoom, the hover readouts, the page with the toggle off and
after a failed read, and device-scale-2 crops of one normal and one compact
panel (raster bottom, strip, time axis) and of the legend line. Checks,
written to the captions:

  geometry    each strip sits on its raster's bottom edge with the raster's
              left, width and plotted time range (box zoom included)
  heights     panel and figure heights with the strip on and off, normal and
              compact panels; the strip's own height in each layout
  hover       the raster readout's elevation line; the strip's readout
  requests    sky-event requests: one per page with the toggle on, none off
  off_dom     no strip, legend or strip class anywhere with the toggle off
  failure     a failed read: the notice, strips of unchanged height, no curve
  render_ms   off to on (strips drawn) and on to off, 15 and 24 panels

    python scripts/check_source_elevation_browser.py --url http://127.0.0.1:8088 --shots DIR
"""
import argparse
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_night_mean_browser import MATRIX_DONE, own, settle, stamp  # noqa: E402

# Strip against its raster, per figure: largest edge mismatch in CSS px and any range mismatch.
GEOMETRY = '''(root)=>{
  const out=[];
  for(const fig of document.querySelectorAll(root+' .array-dynamic')){
    const raster=fig.querySelector('.dynamic-raster'),strip=fig.querySelector('.elevation-strip');if(!raster||!strip)continue;
    const r=raster.getBoundingClientRect(),s=strip.getBoundingClientRect(),legend=fig.querySelector('.elevation-legend').getBoundingClientRect();
    out.push({px:Math.max(Math.abs(r.left-s.left),Math.abs(r.width-s.width),Math.abs(r.bottom-legend.top),Math.abs(legend.bottom-s.top)),
      range:raster.dataset.xMin===strip.dataset.xMin&&raster.dataset.xMax===strip.dataset.xMax,height:+s.height.toFixed(2),
      curves:strip.querySelectorAll('.elevation-curve').length,text:strip.textContent.length});
  }
  return {strips:out.length,max_px:out.length?Math.max(...out.map(o=>o.px)):null,ranges_equal:out.every(o=>o.range),
    heights:[...new Set(out.map(o=>o.height))],curves:out.reduce((n,o)=>n+o.curves,0),text_in_strips:out.reduce((n,o)=>n+o.text,0)};
}'''
HEIGHTS = '''()=>{const a=document.querySelector('.array-results .antenna-plot');
  return {panel:+a.getBoundingClientRect().height.toFixed(2),figure:+a.querySelector('.dynamic-figure').getBoundingClientRect().height.toFixed(2)};}'''
# Toggle time to the second frame after the click (React commit, layout, paint), ms.
TOGGLE = '''async(on)=>{const box=document.querySelector('.array-sky-toggle input');
  if(box.checked===on)box.click();
  await new Promise(r=>setTimeout(r,400));
  const t=performance.now();box.click();
  await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
  return performance.now()-t;}'''
OFF_DOM = '()=>document.querySelectorAll(".elevation-strip,.elevation-legend,.elevation-on,.elevation-axis").length'


def shots(pw, args):
    out = Path(args.shots)
    out.mkdir(parents=True, exist_ok=True)
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1200}, device_scale_factor=1)
    page = context.new_page()
    errors, sky_requests = [], []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.on('request', lambda r: sky_requests.append(r.url) if '/api/science/sky-events' in r.url else None)
    now = datetime.now(timezone.utc)
    pt, utc = now.astimezone(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m-%d %H:%M PT'), now.strftime('%H:%M UTC')
    captions, checks = {}, {}

    def take(name, title, clip=None, full=True, on=None, page_clip=False):
        on = on or page
        path = out / f'{name}.png'
        if clip:
            # page_clip: the clip is in page coordinates and may extend past the viewport.
            on.screenshot(path=str(path), clip=clip, full_page=page_clip)
        else:
            on.screenshot(path=str(path), full_page=full)
        captions[path.name] = dict(caption=f'{title} · taken {pt} ({utc}) · {stamp(on)}',
                                   legend=on.evaluate('()=>document.querySelector(".elevation-legend")?.textContent??""'),
                                   notice=on.evaluate('()=>document.querySelector(".sky-notice")?.textContent??""'))

    page.goto(args.url + '/vis', wait_until='domcontentloaded')
    page.locator('.array-results .antenna-plot').first.wait_for(timeout=300000)
    page.get_by_role('button', name='Cross-correlations', exact=True).click()
    settle(page)
    page.get_by_role('button', name='Phase', exact=True).click()
    settle(page)
    page.locator('.elevation-strip path').first.wait_for(state='attached', timeout=60000)
    page.wait_for_timeout(800)
    take('cross-phase-24h', 'Cross Phase, raw, 24 h, Compact panels at 1600 px, source elevation on')
    checks['geometry_normal'] = page.evaluate(GEOMETRY, '.array-results')
    checks['legend'] = page.evaluate('()=>document.querySelector(".elevation-legend")?.textContent??""')
    heights = {'normal_on': page.evaluate(HEIGHTS)}
    # Hover: the raster readout's elevation line, then the strip's own readout.
    raster = page.locator('.array-results .dynamic-raster').first.bounding_box()
    page.mouse.move(raster['x'] + raster['width'] * .6, raster['y'] + raster['height'] * .5)
    page.wait_for_timeout(1500)
    checks['hover_raster'] = page.evaluate('()=>document.querySelector(".dynamic-hover-readout")?.innerText??""')
    strip = page.locator('.array-results .elevation-strip').first.bounding_box()
    page.mouse.move(strip['x'] + strip['width'] * .6, strip['y'] + strip['height'] * .5)
    page.wait_for_timeout(300)
    checks['hover_strip'] = page.evaluate('()=>document.querySelector(".dynamic-hover-readout")?.innerText??""')
    hover = page.locator('.array-results .antenna-plot').first.bounding_box()
    take('hover-readout', 'Pointer on the elevation strip: time and the four elevations',
         clip=dict(x=hover['x'] - 8, y=hover['y'] + hover['height'] * .45, width=hover['width'] + 320, height=hover['height'] * .6))
    page.mouse.move(5, 5)
    # Render cost with 15 panels (Beamforming preset), then 24 (All wired).
    render = {}
    for label, button in (('15', None), ('24', 'All wired')):
        if button:
            page.get_by_role('button', name=button, exact=True).click()
            settle(page)
            page.wait_for_timeout(800)
        count = page.locator('.array-results .antenna-plot').count()
        on_ms = [page.evaluate(TOGGLE, True) for _ in range(5)]
        off_ms = [page.evaluate(TOGGLE, False) for _ in range(5)]
        page.evaluate('()=>{const b=document.querySelector(".array-sky-toggle input");if(!b.checked)b.click();}')
        render[label] = dict(panels=count, off_to_on_ms=round(statistics.median(on_ms), 1), on_to_off_ms=round(statistics.median(off_ms), 1),
                             on_runs=[round(v, 1) for v in on_ms], off_runs=[round(v, 1) for v in off_ms])
    checks['render_ms'] = render
    page.get_by_role('button', name='Beamforming · 15', exact=False).click()
    settle(page)
    page.wait_for_timeout(800)
    # Compact panels: the Station grid.
    page.get_by_role('button', name='Station grid', exact=True).click()
    page.wait_for_timeout(1500)
    checks['geometry_compact'] = page.evaluate(GEOMETRY, '.array-results')
    heights['compact_on'] = page.evaluate(HEIGHTS)
    top, height = page.evaluate('()=>{const r=document.querySelector(".array-results .antenna-plot").getBoundingClientRect();return [r.top+scrollY,r.height];}')
    take('compact-panels', 'Station grid (compact panels, 60 px strip), cross Phase, first two rows',
         clip=dict(x=0, y=top - 40, width=1600, height=2 * height + 80), page_clip=True)
    page.locator('.array-sky-toggle input').uncheck()
    page.wait_for_timeout(600)
    heights['compact_off'] = page.evaluate(HEIGHTS)
    page.get_by_role('button', name='Compact panels', exact=True).click()
    page.wait_for_timeout(1200)
    heights['normal_off'] = page.evaluate(HEIGHTS)
    page.locator('.array-sky-toggle input').check()
    page.wait_for_timeout(800)
    checks['heights'] = heights
    # Expanded panel, 24 h, then box zoom to 3 h around the Sun transit.
    page.locator('.array-results .antenna-plot').filter(has_not_text='Reference auto').first.locator('footer button').click()
    modal = page.locator('.figure-modal')
    modal.first.wait_for(timeout=60000)
    page.wait_for_timeout(2000)
    checks['geometry_expanded'] = page.evaluate(GEOMETRY, '.figure-modal')
    take('expanded-24h', 'Expanded cross Phase, 24 h, 90 px strip', full=False)
    x0, x1 = map(float, modal.locator('.dynamic-raster').evaluate('e=>[e.dataset.xMin,e.dataset.xMax]'))
    from casm_monitor.web import sky_events
    transits = [e['time'] for e in sky_events.events(x0, x1)['events'] if (e['source'], e['kind']) == ('sun', 'transit')]
    sun = transits[-1]
    box = modal.locator('.dynamic-raster').bounding_box()
    modal.get_by_role('button', name='Box zoom', exact=True).click()
    a, b = (sun - 5400 - x0) / (x1 - x0), (sun + 5400 - x0) / (x1 - x0)
    page.mouse.move(box['x'] + box['width'] * a, box['y'] + 4)
    page.mouse.down()
    page.mouse.move(box['x'] + box['width'] * (a + b) / 2, box['y'] + box['height'] / 2, steps=5)
    page.mouse.move(box['x'] + box['width'] * b, box['y'] + box['height'] - 4, steps=5)
    page.mouse.up()
    page.wait_for_timeout(1200)
    checks['zoom_range_h'] = round(float(modal.locator('.dynamic-raster').evaluate('e=>e.dataset.xMax-e.dataset.xMin')) / 3600, 2)
    checks['geometry_zoom'] = page.evaluate(GEOMETRY, '.figure-modal')
    take('expanded-zoom-sun-transit', 'Expanded cross Phase, box zoom to 3 h around the Sun transit', full=False)
    page.get_by_role('button', name='Close ×').click()
    page.wait_for_timeout(500)
    # All pairs: no strip in thumbnails; the cell zoom has it.
    page.get_by_role('button', name='All pairs', exact=True).click()
    page.wait_for_function(MATRIX_DONE, timeout=900000, polling=500)
    page.wait_for_timeout(1000)
    checks['thumbnail_strips'] = page.evaluate('()=>document.querySelectorAll(".array-matrix .elevation-strip").length')
    page.locator('.array-matrix td button:not(.matrix-auto)').first.click()
    modal.first.wait_for(timeout=60000)
    page.wait_for_timeout(1500)
    checks['geometry_pair_zoom'] = page.evaluate(GEOMETRY, '.figure-modal')
    take('all-pairs-cell-zoom', 'All pairs cell zoom, Phase, with the elevation strip', full=False)
    page.get_by_role('button', name='Close ×').click()
    page.wait_for_timeout(300)
    page.get_by_role('button', name='Dynamic spectrum', exact=True).click()
    settle(page)
    checks['requests_on'] = list(sky_requests)
    # Spectrum view: no strip, the toggle disabled with its reason.
    page.get_by_role('button', name='Spectrum', exact=True).click()
    page.wait_for_timeout(1500)
    checks['spectrum_view'] = dict(strips=page.evaluate(OFF_DOM), toggle=page.locator('.array-sky-toggle').inner_text())
    page.get_by_role('button', name='Dynamic spectrum', exact=True).click()
    settle(page)
    # Toggle off: no strip, legend or class; no further request.
    page.locator('.array-sky-toggle input').uncheck()
    page.wait_for_timeout(800)
    sky_requests.clear()
    page.get_by_role('button', name='|V|', exact=True).click()
    settle(page)
    page.get_by_role('button', name='Phase', exact=True).click()
    settle(page)
    page.wait_for_timeout(800)
    checks['off_dom'] = page.evaluate(OFF_DOM)
    take('toggle-off', 'Cross Phase, raw, 24 h, source elevation off (as on main)')
    checks['requests_off'] = list(sky_requests)
    page.locator('.array-sky-toggle input').check()
    page.wait_for_timeout(300)
    checks['errors'] = list(errors)
    context.close()

    # A failed read: the strip keeps its height and draws nothing; one notice line.
    context = browser.new_context(viewport={'width': 1600, 'height': 1200}, device_scale_factor=1)
    page = context.new_page()
    page.route('**/api/science/sky-events*', lambda route: route.fulfill(status=503, body='unavailable'))
    page.goto(args.url + '/vis', wait_until='domcontentloaded')
    page.locator('.array-results .antenna-plot').first.wait_for(timeout=300000)
    page.get_by_role('button', name='Cross-correlations', exact=True).click()
    settle(page)
    page.get_by_role('button', name='Phase', exact=True).click()
    settle(page)
    page.locator('.sky-notice').wait_for(timeout=60000)
    page.wait_for_timeout(800)
    checks['failure'] = dict(notice=page.locator('.sky-notice').inner_text(), geometry=page.evaluate(GEOMETRY, '.array-results'),
                             heights=page.evaluate(HEIGHTS))
    take('read-failure', 'Elevation read refused (503 injected in the browser): strip height kept, nothing drawn, one notice')
    context.close()

    # Device scale 2 crops: raster bottom, strip and time axis of a normal and a compact panel.
    context = browser.new_context(viewport={'width': 1600, 'height': 1200}, device_scale_factor=2)
    page = context.new_page()
    page.goto(args.url + '/vis', wait_until='domcontentloaded')
    page.locator('.array-results .antenna-plot').first.wait_for(timeout=300000)
    page.get_by_role('button', name='Cross-correlations', exact=True).click()
    settle(page)
    page.get_by_role('button', name='Phase', exact=True).click()
    settle(page)
    page.locator('.elevation-strip path').first.wait_for(state='attached', timeout=60000)
    page.wait_for_timeout(800)
    for name, arrangement in (('crop-normal-2x', 'Compact panels'), ('crop-compact-2x', 'Station grid')):
        page.get_by_role('button', name=arrangement, exact=True).click()
        page.wait_for_timeout(1500)
        fig = page.locator('.array-results .array-dynamic').first
        r = fig.locator('.dynamic-raster').bounding_box()
        t = fig.locator('.dynamic-x-label').bounding_box()
        f = fig.bounding_box()
        take(name, f'{arrangement} panel at device scale 2: raster bottom, elevation strip, time axis', on=page,
             clip=dict(x=f['x'], y=r['y'] + r['height'] - 50, width=f['width'], height=t['y'] + t['height'] - (r['y'] + r['height'] - 50) + 4))
        checks[f'{name}_ticks'] = fig.locator('.dynamic-time > span').all_inner_texts()
    x0, y0, x1, y1 = page.evaluate('''()=>{const s=[...document.querySelector('.elevation-legend').querySelectorAll('span')].map(e=>e.getBoundingClientRect());
      return [Math.min(...s.map(r=>r.left)),Math.min(...s.map(r=>r.top)),Math.max(...s.map(r=>r.right)),Math.max(...s.map(r=>r.bottom))];}''')
    take('legend-2x', 'Panel legend at device scale 2', on=page, clip=dict(x=x0 - 6, y=y0 - 6, width=x1 - x0 + 12, height=y1 - y0 + 12))
    context.close()
    browser.close()
    captions['checks'] = checks
    (out / 'captions.json').write_text(json.dumps(captions, indent=1))
    print(json.dumps(captions, indent=1))


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8088')
    p.add_argument('--shots', required=True)
    args = p.parse_args()
    own(args.url)
    with sync_playwright() as pw:
        shots(pw, args)


if __name__ == '__main__':
    main()
