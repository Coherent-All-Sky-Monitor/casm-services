"""Screenshots and checks of the delay model control on the Visibilities page.

Read-only; run against your own instance, never the production workspace.
Headless Chromium at 1600 x 1200. Cross Phase, Sun fringe-stopped, with the
delay model Off, Linear and Per-channel phasor, then All pairs with Linear;
screenshots of the processing bar, its operator lines and the first panels go
to --shots DIR with captions-delay.json. Checks, written to the captions:

  control    the delay select is disabled with its reason while Fringe-stop is
             Off, enabled with a source
  titles     heading detail, panel label and colour bar per model
  line       the fit window operator line
  requests   strip and table requests carrying delay_model: none before a model
             is chosen, none for |V| with a model chosen, some for Phase
  quality    with Linear: the panels marked for a doubtful fit, the counts in
             the operator line, the reference auto footer, the hover and zoom
             lines (delay and r_squared), the All pairs marks and a marked
             cell's zoom line; delay-low-quality-*.png show them
  clear      no antennas selected: the notice only, no arrangement row

    python scripts/check_delay_model_browser.py --url http://127.0.0.1:8088 --shots DIR
"""
import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_night_mean_browser import MATRIX_DONE, own, settle  # noqa: E402

TEXTS = '''()=>{
  const cross=[...document.querySelectorAll('.array-results .antenna-plot')].find(a=>!/^Reference auto/.test(a.querySelector('footer span:nth-child(2)')?.textContent??''));
  const select=document.querySelector('select[aria-label="Subtract delay model"]');
  return {heading:document.querySelector('.array-results-heading h3')?.textContent??'',
    detail:document.querySelector('.array-results-heading > span')?.textContent??'',
    panel:cross?.querySelector('footer span:nth-child(2)')?.textContent??'',
    scale:cross?.querySelector('.tile-scale')?.textContent??'',
    delay_line:document.querySelector('.array-processing-notes .array-delay-line')?.textContent??'',
    reference_line:document.querySelector('.array-processing-notes .array-reference-line')?.textContent??'',
    control:{value:select?.value,disabled:select?.disabled,reason:select?.parentElement?.querySelector('small')?.textContent??''},
    matrix:document.querySelector('.matrix-window')?.textContent??''};
}'''


QUALITY = '''()=>{
  const plots=[...document.querySelectorAll('.array-results .antenna-plot')];
  return {flags:plots.map(a=>a.querySelector('.delay-flag')?.textContent.trim()??'').filter(Boolean),
    panels:plots.length,
    auto_footer:plots.map(a=>a.querySelector('footer span:nth-child(2)')?.textContent??'').find(t=>t.startsWith('Reference auto'))??'',
    delay_line:document.querySelector('.array-processing-notes .array-delay-line')?.textContent??''};
}'''


def clip(page, path):
    top = page.evaluate('()=>document.querySelector(".array-results").getBoundingClientRect().top+scrollY')
    page.screenshot(path=str(path), clip=dict(x=0, y=max(0, top - 8), width=1600, height=760), full_page=True)


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--url', default='http://127.0.0.1:8088')
    p.add_argument('--shots', required=True)
    args = p.parse_args()
    own(args.url)
    out = Path(args.shots)
    out.mkdir(parents=True, exist_ok=True)
    captions, checks, requests, errors = {}, {}, [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_context(viewport={'width': 1600, 'height': 1200}, device_scale_factor=1).new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('request', lambda r: requests.append(r.url) if '/api/science/array/strip' in r.url or '/api/science/array/pairs' in r.url else None)
        page.goto(args.url + '/vis', wait_until='domcontentloaded')
        page.locator('.array-results .antenna-plot').first.wait_for(timeout=300000)
        page.get_by_role('button', name='Cross-correlations', exact=True).click()
        settle(page)
        page.locator('select[aria-label="Fringe-stop source"]').select_option('raw')
        page.wait_for_timeout(1000)
        checks['control_off'] = page.evaluate(TEXTS)['control']
        page.get_by_role('button', name='Phase', exact=True).click()
        page.locator('select[aria-label="Fringe-stop source"]').select_option('sun')
        page.wait_for_function('()=>document.querySelector(".array-results-heading > span")?.textContent.startsWith("Sun fringe-stopped")', timeout=300000)
        settle(page)
        page.wait_for_timeout(1500)
        checks['requests_before_model'] = sum('delay_model=' in u for u in requests)
        texts = page.evaluate(TEXTS)
        checks['control_sun'] = texts['control']
        clip(page, out / 'delay-cross-phase-sun-off.png')
        captions['delay-cross-phase-sun-off.png'] = dict(caption='Cross Phase, Sun fringe-stopped, delay model Off', **texts)
        for model, name, label in (('linear', 'delay-cross-phase-sun-linear.png', 'linear delay model subtracted'),
                                   ('phasor', 'delay-cross-phase-sun-phasor.png', 'per-channel phasor subtracted')):
            page.locator('select[aria-label="Subtract delay model"]').select_option(model)
            page.wait_for_function('(l)=>document.querySelector(".array-results-heading > span")?.textContent.includes(l)', arg=label, timeout=300000)
            settle(page)
            page.locator('.array-processing-notes .array-delay-line').wait_for(timeout=120000)
            page.wait_for_timeout(1500)
            texts = page.evaluate(TEXTS)
            clip(page, out / name)
            captions[name] = dict(caption=f'Cross Phase, Sun fringe-stopped, {label}', **texts)
        checks['requests_phase_with_model'] = sum('delay_model=' in u for u in requests)
        # Linear again: marks on doubtful fits, hover and zoom lines.
        page.locator('select[aria-label="Subtract delay model"]').select_option('linear')
        page.wait_for_function('()=>document.querySelector(".array-results-heading > span")?.textContent.includes("linear delay model")', timeout=300000)
        settle(page)
        page.locator('.array-processing-notes .array-delay-line').wait_for(timeout=120000)
        page.wait_for_timeout(1500)
        checks['quality'] = page.evaluate(QUALITY)
        clip(page, out / 'delay-low-quality-sun-linear.png')
        raster = page.locator('.array-results .antenna-plot:has(.delay-flag) .dynamic-raster').first
        raster.hover()
        page.locator('.dynamic-hover-readout .dynamic-hover-note').wait_for(timeout=60000)
        checks['quality']['hover'] = page.locator('.dynamic-hover-readout').inner_text()
        clip(page, out / 'delay-low-quality-hover.png')
        page.mouse.move(0, 0)
        page.locator('.array-results .antenna-plot:has(.delay-flag) footer button').first.click()
        page.locator('dialog .array-delay-baseline').wait_for(timeout=60000)
        page.wait_for_timeout(1500)
        checks['quality']['zoom'] = page.locator('dialog .array-delay-baseline').inner_text()
        page.locator('dialog').screenshot(path=str(out / 'delay-low-quality-zoom.png'))
        page.keyboard.press('Escape')
        page.wait_for_timeout(500)
        captions['delay-low-quality-sun-linear.png'] = dict(caption='Cross Phase, Sun fringe-stopped, linear delay model: panels with a doubtful fit marked', **checks['quality'])
        # No antennas: the notice only.
        page.get_by_role('button', name='Clear', exact=True).click()
        page.wait_for_timeout(800)
        checks['clear'] = page.evaluate('()=>({arrangement:document.querySelectorAll(".array-arrangement").length,'
                                        'notice:document.querySelector(".array-results")?.textContent.includes("Select antennas on the layout map")})')
        page.locator('.array-preset-buttons button').first.click()
        settle(page)
        # |V| with a model chosen: the strips without it, and the line saying so.
        before = len(requests)
        page.get_by_role('button', name='|V|', exact=True).click()
        settle(page)
        page.wait_for_timeout(1500)
        texts = page.evaluate(TEXTS)
        checks['amp'] = dict(requests_with_model=sum('delay_model=' in u for u in requests[before:]), line=texts['delay_line'],
                             detail=texts['detail'])
        page.get_by_role('button', name='Phase', exact=True).click()
        page.locator('select[aria-label="Subtract delay model"]').select_option('linear')
        page.get_by_role('button', name='All pairs', exact=True).click()
        page.wait_for_function(MATRIX_DONE, timeout=900000, polling=500)
        page.wait_for_function('()=>document.querySelector(".matrix-window")?.textContent.includes("linear delay model subtracted")', timeout=300000)
        page.wait_for_timeout(1500)
        texts = page.evaluate(TEXTS)
        clip(page, out / 'delay-all-pairs-phase-sun-linear.png')
        captions['delay-all-pairs-phase-sun-linear.png'] = dict(caption='All pairs, Phase, Sun fringe-stopped, linear delay model subtracted', **texts)
        # A marked cell's zoom: its delay and r_squared.
        checks['quality']['matrix_marked'] = page.locator('.pair-dynamics td button .matrix-flag').count()
        page.locator('.pair-dynamics td button:has(.matrix-flag)').first.click()
        page.locator('dialog .array-delay-baseline').wait_for(timeout=60000)
        checks['quality']['matrix_zoom'] = page.locator('dialog .array-delay-baseline').inner_text()
        page.keyboard.press('Escape')
        page.wait_for_timeout(500)
        # Back to Off: the processing bar's state is kept per tab, so leave it off.
        page.locator('select[aria-label="Subtract delay model"]').select_option('off')
        page.wait_for_timeout(500)
        browser.close()
    checks['page_errors'] = errors
    captions['checks'] = checks
    (out / 'captions-delay.json').write_text(json.dumps(captions, indent=1))
    print(json.dumps(captions, indent=1))


if __name__ == '__main__':
    main()
