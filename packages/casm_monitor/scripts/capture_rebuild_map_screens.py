"""Screenshots of the SNAPs and Visibilities pages on a provisional map.

Runs against a scratch instance only (port 8088 or 8089) with a fixture
store. Every non-GET API request and every acquisition request is aborted,
so no board is read. Writes PNGs and captions.json to OUT.

    python scripts/capture_rebuild_map_screens.py --port 8088 --out DIR
"""
import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

PORTS = (8088, 8089)


def guard(route):
    request = route.request
    if request.method != 'GET' or 'acquire' in request.url or 'board-read' in request.url:
        route.abort()
    else:
        route.continue_()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    assert args.port in PORTS, 'scratch instances only'
    url = f'http://127.0.0.1:{args.port}'
    args.out.mkdir(parents=True, exist_ok=True)
    captions, errors = {}, []

    def shot(target, name, caption, **kw):
        path = args.out / name
        target.screenshot(path=str(path), **kw)
        captions[name] = caption
        print('wrote', path, flush=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1500, 'height': 1100})
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.route('**/api/**', guard)

        # -- Overview -------------------------------------------------------
        page.goto(url + '/observation')
        page.get_by_text('core SNAPs', exact=False).first.wait_for(timeout=120000)
        page.wait_for_timeout(5000)
        shot(page, 'overview.png', 'Overview: SNAP streaming tile names the core boards read (6, slots A to F), '
             'PPS timing graded per board against the accepted baseline, array panel from the board map.',
             full_page=True)

        # -- SNAPs --------------------------------------------------------
        page.goto(url + '/snaps')
        page.locator('.snap-spectrum-card').first.wait_for(timeout=120000)
        page.wait_for_timeout(3000)
        shot(page, 'snap-overview.png', 'SNAPs page: streaming cards of boards A to F, J spectra only '
             '(not graded), and the board key.',
             clip={'x': 0, 'y': 0, 'width': 1500, 'height': 1000})
        shot(page.locator('details.snap-layout-key'), 'snap-boards-not-read.png',
             'Board key: A to F read; J read, spectra only (three named inputs); H and I standby, not polled; '
             'G, K not up; outrigger not polled.')
        groups = page.locator('section.snap-panel-group')
        shot(groups.first, 'snap-plank-board-A.png', 'Slot A, plank N21: all 12 ADC inputs labelled '
             '"A · N21E<k> P<1|2> · ADC n" from the rough ADC-order map; antenna position not assigned.')
        shot(groups.nth(1), 'snap-plank-board-B.png', 'Slot B, plank N20 (F-engine 1): saved reads from the '
             'live reader on the current map.')
        page.locator('.snap-spectrum-card').first.get_by_role('button', name='Expand plot').click()
        page.locator('dialog[open]').get_by_text('saved reads', exact=False).first.wait_for(timeout=120000)
        page.wait_for_timeout(1500)
        shot(page, 'snap-trend-from-origin.png', 'Enlarged input A · N21E1 P1 · ADC 0: band-power history starts '
             'at the monitor origin (F-engine ID change, 2026-12-18 22:22 PST, 2026-12-19 06:22 UTC).')
        page.keyboard.press('Escape')
        page.wait_for_timeout(800)

        # -- Visibilities ---------------------------------------------------
        page.goto(url + '/vis')
        page.locator('.antenna-plot').first.wait_for(timeout=180000)
        page.wait_for_timeout(4000)
        shot(page, 'vis-autos.png', 'Visibilities, autocorrelations: all 72 correlated inputs by board and ADC '
             'with rough element and pol names, selection and positions notes, polarization selector, '
             'fringe-stop fixed to Off.',
             clip={'x': 0, 'y': 0, 'width': 1500, 'height': 1500})
        page.get_by_role('group', name='Polarization').get_by_role('button', name='P1 only').click()
        page.wait_for_timeout(3000)
        page.get_by_role('button', name='All pairs', exact=True).click()
        page.locator('.array-board-page').wait_for(timeout=60000)
        page.locator('table button:not([disabled])').nth(1).wait_for(timeout=240000)
        page.wait_for_timeout(5000)
        results = page.locator('section.array-results')
        shot(results, 'vis-all-pairs-board-A-P1.png', 'All pairs, P1 only: board A drawn alone, 6 inputs and '
             '21 pairs with autos (native 30.52 kHz channels); board buttons switch the page.')
        page.locator('table button:not([disabled])').nth(1).click()
        page.wait_for_timeout(3000)
        shot(page, 'vis-cross-pair.png', 'One cross pair enlarged from All pairs: input labels and SNAP wiring, '
             'no antenna number, no baseline length.')
        page.goto(url + '/vis')
        page.locator('.antenna-plot').first.wait_for(timeout=180000)
        page.get_by_role('button', name='Spectrum', exact=True).click()
        page.wait_for_timeout(3000)
        page.get_by_role('button', name='History', exact=True).first.click()
        page.locator('.vis-movie .array-rebuilt-notes').wait_for(timeout=240000)
        page.get_by_text('fully buffered', exact=False).first.wait_for(timeout=240000)
        page.wait_for_timeout(4000)
        shot(page, 'vis-history.png', 'Visibility history for board A (the paged board): notes name the input '
             'selection and the missing positions; the rolling window starts at the layout change and says so.')

        # -- Calibration ------------------------------------------------------
        page.goto(url + '/cal')
        page.get_by_text('Windows after the rebuild', exact=False).first.wait_for(timeout=120000)
        page.wait_for_timeout(2000)
        shot(page, 'calibration-notice.png', 'Calibration: notice that windows after the rebuild are refused and '
             'that its antennas and calibrations belong to the array before the rebuild.',
             clip={'x': 0, 'y': 0, 'width': 1500, 'height': 900})
        browser.close()

    (args.out / 'captions.json').write_text(json.dumps(captions, indent=2) + '\n')
    print('page errors:', errors)


if __name__ == '__main__':
    main()
