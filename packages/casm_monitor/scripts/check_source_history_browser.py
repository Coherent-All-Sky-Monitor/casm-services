"""Read-only preview checks for the pulsar galleries and saved-plot zoom.

Usage: check_source_history_browser.py [--url http://127.0.0.1:8061]
"""
import argparse

from playwright.sync_api import sync_playwright
from casm_io.site import site_path

OUT = site_path('preview_dir') / 'screenshots'


def dates_of(page, url, name):
    """Dates that the page has to show for a pulsar: with a detection, and all."""
    source = page.request.get(f'{url}/api/sources?q={name}').json()['sources'][0]
    states = [(row['date'][:10], row['status']) for row in source['attempts']]
    return {date for date, status in states if status == 'detection'}, {date for date, _ in states}


def main(url):
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1500, 'height': 1100})
        shown = page.locator('.source-history-page > section:not([hidden])')  # Visited sources stay in the page.
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        detections, everything = dates_of(page, url, 'B0329')
        page.goto(url + '/sources')
        shown.locator('.history-entry').first.wait_for(timeout=30000)
        assert page.get_by_label('Show', exact=True).input_value() == 'detections'
        assert shown.locator('.history-entry').count() == len(detections)
        assert page.locator('.history-notes[open]').count() == 0
        dates = shown.locator('.history-entry h3').all_text_contents()
        assert dates == sorted(set(dates), reverse=True)
        assert '2026-12-23' in dates  # A reviewed row without the plain status word.
        assert not {'2026-12-24', '2026-12-27'} & set(dates)  # Single pulses, not folds.
        assert 'S/N 302.5 in 6.8 h' in shown.locator('.history-entry').first.inner_text()
        assert '2026-05-28' in dates  # Missing plot does not erase detection date.
        assert '2026-09-01' not in dates  # Noise fit, not a detection.
        aug4 = shown.locator('.history-entry').filter(has=page.get_by_role('heading', name='2026-08-04', exact=True))
        assert 'clfd_DMlocked.png' in aug4.locator('> .history-image img').get_attribute('alt')
        may25 = shown.locator('.history-entry').filter(has=page.get_by_role('heading', name='2026-05-25', exact=True))
        assert may25.locator('> .history-image').count() == 0  # Available PNGs do not show the at-par result.
        visible = page.locator('body').inner_text().lower()
        assert 'provenance' not in visible and 'canonical' not in visible
        page.wait_for_function('document.querySelector(".history-image img").naturalWidth>0')
        page.screenshot(path=str(OUT / 'source-history-detections.png'))
        page.locator('.history-image').first.click()
        assert page.get_by_role('dialog').count() == 1
        page.get_by_role('button', name='Zoom in', exact=True).click()
        assert page.get_by_label('Display zoom').inner_text() == '150%'
        page.keyboard.press('Escape')
        page.get_by_label('Show', exact=True).select_option('all')
        assert shown.locator('.history-entry').count() == len(everything)
        sept2 = shown.locator('.history-entry').filter(has=page.get_by_role('heading', name='2026-09-02', exact=True))
        sept2.locator('summary').click()
        assert 'withdrawn claim' in sept2.inner_text()
        page.get_by_label('Source', exact=True).fill('unknown')
        page.get_by_role('button', name='Search', exact=True).click()
        page.get_by_text('No saved history for this source.').wait_for()
        assert shown.locator('.history-entry').count() == 0
        page.get_by_label('Source', exact=True).fill('B0329')
        page.get_by_role('button', name='Search', exact=True).click()
        shown.locator('.history-entry').first.wait_for()
        page.get_by_label('Show', exact=True).select_option('detections')
        for button, name in (('Crab pulsar', 'Crab'), ('B1133+16', 'B1133')):
            page.get_by_role('button', name=button, exact=True).click()
            shown.locator('.history-entry').first.wait_for()
            assert shown.locator('.history-entry').count() == len(dates_of(page, url, name)[0])
        page.set_viewport_size({'width': 390, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
        page.screenshot(path=str(OUT / 'source-history-mobile.png'))
        assert not errors, errors
        browser.close()
    print(f'Source history: {len(detections)} B0329 detection dates, {len(everything)} observation dates, Crab, B1133, '
          'notes, zoom, search and mobile passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8061')
    main(parser.parse_args().url)
