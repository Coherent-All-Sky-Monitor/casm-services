"""The processing bar above the Visibilities plots: layout, focus order, views, page text against a base instance.

Read-only; run against your own instances, never the production workspace.
Headless Chromium. For 1280 and 1600 px wide windows, in cross Dynamic spectrum
(compact panels), All pairs and the Spectrum view, checks that no two controls
of the bar overlap, that the bar sits above its operator lines and the plots,
and that Tab walks the bar in reading order. Screenshots go to --shots DIR with
captions-bar.json, including the bar above cross Dynamic spectrum with the
night template, Cas A and source elevation on, and the bar above All pairs. With
--base URL (an instance of the base revision) it compares the page text of
both, all processing off and source elevation off, line by line.

    python scripts/check_processing_bar_browser.py --url http://127.0.0.1:8088 --shots DIR [--base http://127.0.0.1:8089]
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_night_mean_browser import MATRIX_DONE, own, settle  # noqa: E402

LAYOUT = '''()=>{
  const bar=document.querySelector('.array-processing-bar');if(!bar)return {bar:false};
  const items=[...bar.querySelectorAll('input,button,select,.processing-group-label,.array-night small,.array-sky-toggle small,.array-night-window')]
    .filter(e=>e.offsetParent!==null).map(e=>({e,r:e.getBoundingClientRect()}));
  const overlaps=[];
  for(let i=0;i<items.length;i++)for(let j=i+1;j<items.length;j++){
    const a=items[i],b=items[j];if(a.e.contains(b.e)||b.e.contains(a.e))continue;
    const x=Math.min(a.r.right,b.r.right)-Math.max(a.r.left,b.r.left),y=Math.min(a.r.bottom,b.r.bottom)-Math.max(a.r.top,b.r.top);
    if(x>.5&&y>.5)overlaps.push([a.e.outerHTML.slice(0,60),b.e.outerHTML.slice(0,60)]);
  }
  const b=bar.getBoundingClientRect(),notes=document.querySelector('.array-processing-notes')?.getBoundingClientRect();
  const plot=document.querySelector('.array-results .antenna-plot, .array-results .array-matrix')?.getBoundingClientRect();
  const outside=items.filter(({r})=>r.left<b.left-.5||r.right>b.right+.5).length;
  return {bar:true,controls:items.length,overlaps,outside,rows:new Set(items.map(({r})=>Math.round((r.top+r.bottom)/40))).size,
    above_notes:!notes||b.bottom<=notes.top+.5,above_plot:!plot||b.bottom<=plot.top+.5&&(!notes||notes.bottom<=plot.top+.5),
    groups:[...bar.querySelectorAll('.processing-group')].map(g=>g.getAttribute('aria-label')),
    text:bar.innerText.replace(/\\s+/g,' ').trim()};
}'''


def focus_order(page):
    """Tab from just before the bar through it; positions of the focused controls inside the bar."""
    page.locator('.array-processing-bar').evaluate('b=>{const s=document.createElement("button");s.id="bar-start";b.before(s);s.focus();}')
    seen = []
    for _ in range(30):
        page.keyboard.press('Tab')
        r = page.evaluate('()=>{const a=document.activeElement;if(!a||!a.closest(".array-processing-bar"))return null;const r=a.getBoundingClientRect();return [(r.top+r.bottom)/2,r.left,a.outerHTML.slice(0,50)];}')
        if r is None:
            break
        seen.append(r)
    page.evaluate('()=>document.getElementById("bar-start")?.remove()')
    # Same row when the vertical centres lie within 10 px; then left to right.
    ordered = all((b[0] > a[0] + 10) or (abs(b[0] - a[0]) <= 10 and b[1] >= a[1]) for a, b in zip(seen, seen[1:]))
    return dict(stops=len(seen), reading_order=ordered, controls=[s[2] for s in seen])


def open_page(browser, url, width):
    context = browser.new_context(viewport={'width': width, 'height': 1100}, device_scale_factor=1)
    page = context.new_page()
    page.goto(url + '/vis', wait_until='domcontentloaded')
    page.locator('.array-results .antenna-plot').first.wait_for(timeout=300000)
    return context, page


def clip_bar(page, path):
    top = page.evaluate('()=>document.querySelector(".array-results").getBoundingClientRect().top+scrollY')
    plot = page.evaluate('()=>{const p=document.querySelector(".array-results .antenna-plot, .array-results .array-matrix");return p?p.getBoundingClientRect().top+scrollY:0;}')
    width = page.viewport_size['width']
    page.screenshot(path=str(path), clip=dict(x=0, y=max(0, top - 8), width=width, height=max(120, plot - top + 260)), full_page=True)


def page_lines(page):
    text = page.evaluate('()=>document.querySelector(".workspace-page").innerText')
    return [line.strip() for line in text.splitlines() if line.strip() and 'min ago' not in line and 'Updating' not in line]


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8088')
    p.add_argument('--base', default='')
    p.add_argument('--shots', required=True)
    args = p.parse_args()
    own(args.url)
    if args.base:
        own(args.base)
    out = Path(args.shots)
    out.mkdir(parents=True, exist_ok=True)
    result = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for width in (1280, 1600):
            context, page = open_page(browser, args.url, width)
            page.get_by_role('button', name='Cross-correlations', exact=True).click()
            settle(page)
            page.wait_for_timeout(800)
            r = dict(cross=page.evaluate(LAYOUT), focus=focus_order(page))
            clip_bar(page, out / f'bar-cross-{width}.png')
            page.get_by_role('button', name='All pairs', exact=True).click()
            page.wait_for_function(MATRIX_DONE, timeout=900000, polling=500)
            page.wait_for_timeout(800)
            r['matrix'] = page.evaluate(LAYOUT)
            clip_bar(page, out / f'bar-all-pairs-{width}.png')
            page.get_by_role('button', name='Spectrum', exact=True).click()
            page.wait_for_timeout(3000)
            r['spectrum'] = page.evaluate(LAYOUT)
            r['spectrum_states'] = page.evaluate('''()=>({night:document.querySelector('.array-night input')?.disabled,
              fringe:document.querySelector('select[aria-label="Fringe-stop source"]')?.disabled,sky:document.querySelector('.array-sky-toggle input')?.disabled})''')
            clip_bar(page, out / f'bar-spectrum-{width}.png')
            result[str(width)] = r
            context.close()
        # The bar with the night template, Cas A and source elevation on, above cross Dynamic spectrum; then above All pairs.
        context, page = open_page(browser, args.url, 1600)
        page.get_by_role('button', name='Cross-correlations', exact=True).click()
        settle(page)
        page.locator('.array-night input').check()
        page.locator('select[aria-label="Fringe-stop source"]').select_option('cas-a')
        page.wait_for_function('()=>document.querySelector(".array-results-heading > span")?.textContent.startsWith("Night mean subtracted · Cas A")', timeout=300000)
        settle(page)
        page.locator('.array-night-line').wait_for(timeout=120000)
        page.wait_for_timeout(1000)
        result['night_cas_a'] = page.evaluate(LAYOUT)
        result['night_cas_a_notes'] = page.evaluate('()=>[...document.querySelectorAll(".array-processing-notes > *")].map(e=>e.className+": "+e.textContent)')
        result['night_cas_a_focus'] = focus_order(page)
        clip_bar(page, out / 'bar-cross-night-cas-a-markers.png')
        page.set_viewport_size({'width': 1280, 'height': 1100})
        page.wait_for_timeout(800)
        result['night_cas_a_1280'] = page.evaluate(LAYOUT)
        clip_bar(page, out / 'bar-cross-night-cas-a-markers-1280.png')
        page.set_viewport_size({'width': 1600, 'height': 1100})
        page.wait_for_timeout(800)
        page.get_by_role('button', name='All pairs', exact=True).click()
        page.wait_for_function(MATRIX_DONE, timeout=900000, polling=500)
        page.wait_for_timeout(1500)
        clip_bar(page, out / 'bar-all-pairs-night-cas-a-markers.png')
        context.close()
        if args.base:
            # Page text, all processing off and source elevation off, in three views: base against this branch.
            texts = {}
            for name, url in (('base', args.base), ('branch', args.url)):
                context, page = open_page(browser, url, 1600)
                views = {}
                views['auto-spectrum'] = page_lines(page)
                page.get_by_role('button', name='Cross-correlations', exact=True).click()
                settle(page)
                # The toggle is disabled in the Spectrum view; switch it off where it applies.
                if page.locator('.array-sky-toggle input').count():
                    page.locator('.array-sky-toggle input').uncheck()
                    page.wait_for_timeout(500)
                views['cross-dynamic'] = page_lines(page)
                page.get_by_role('button', name='All pairs', exact=True).click()
                page.wait_for_function(MATRIX_DONE, timeout=900000, polling=500)
                views['all-pairs'] = page_lines(page)
                texts[name] = views
                context.close()
            diff = {}
            for view in texts['base']:
                a, b = Counter(texts['base'][view]), Counter(texts['branch'][view])
                diff[view] = dict(only_base=sorted((a - b).elements()), only_branch=sorted((b - a).elements()),
                                  same_order=[x for x in texts['base'][view] if x in b] == [x for x in texts['branch'][view] if x in a])
            result['page_text'] = diff
        browser.close()
    (out / 'captions-bar.json').write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))


if __name__ == '__main__':
    main()
