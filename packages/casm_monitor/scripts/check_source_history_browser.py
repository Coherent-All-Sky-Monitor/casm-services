"""Read-only preview checks for the pulsar folds, their table and the zoom.

Usage: check_source_history_browser.py [--url http://127.0.0.1:8061]
"""
import argparse

from playwright.sync_api import sync_playwright
from casm_io.site import site_path

OUT = site_path('preview_dir') / 'screenshots'


def dates_of(page, url, name):
    """Dates that the page has to show for a pulsar: large figures, detections, and all."""
    reply = page.request.get(f'{url}/api/sources?q={name}').json()
    rows = [(row['date'][:10], row['status'], bool(row['headline_artifact'])) for row in reply['sources'][0]['attempts']]
    found = {date for date, status, _ in rows if status == 'detection'}
    large = {date for date, status, figure in rows
             if status == 'detection' and figure and date >= (reply['array_since'] or '')}
    return large, found, {date for date, _, _ in rows}


def main(url):
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1500, 'height': 1100})
        shown = page.locator('.source-history-page > section:not([hidden])')  # Visited sources stay in the page.
        cards, lines = shown.locator('.history-entry'), shown.locator('.history-table tbody tr:not(.history-notes)')
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        large, detections, everything = dates_of(page, url, 'B0329')
        page.goto(url + '/sources')
        cards.first.wait_for(timeout=30000)
        assert page.get_by_label('Show', exact=True).input_value() == 'detections'
        assert page.get_by_role('button', name='Search', exact=True).count() == 0
        dates = cards.locator('h3').all_text_contents()
        listed = lines.locator('th').all_text_contents()
        assert set(dates) == large and set(listed) == detections - large
        assert dates == sorted(dates, reverse=True) and listed == sorted(listed, reverse=True)
        assert '2026-12-23' in dates  # A reviewed row without the plain status word.
        assert not {'2026-12-24', '2026-12-27'} & {*dates, *listed}  # Single pulses, not folds.
        assert 'S/N 302.5 in 6.8 h' in cards.filter(has_text='2026-12-23').inner_text()
        assert '2026-09-01' not in listed  # Noise fit, not a detection.
        assert shown.locator('img').count() == len(dates)  # One figure per card, none in the table.
        for date in ('2026-05-28', '2026-05-25'):  # No figure of the result: the line stays, without a button.
            assert lines.filter(has_text=date).get_by_role('button', name='Open the fold').count() == 0
        visible = page.locator('body').inner_text().lower()
        assert 'provenance' not in visible and 'canonical' not in visible
        page.wait_for_function('document.querySelector(".history-image img").naturalWidth>0')
        page.screenshot(path=str(OUT / 'source-history-detections.png'))
        page.locator('.history-image').first.click()
        assert page.get_by_role('dialog').count() == 1
        page.get_by_role('button', name='Zoom in', exact=True).click()
        assert page.get_by_label('Display zoom').inner_text() == '150%'
        page.keyboard.press('Escape')
        page.get_by_role('button', name='Open the fold of 2026-08-04', exact=True).click()
        assert 'clfd_DMlocked.png' in page.get_by_role('dialog').locator('img').get_attribute('alt')
        page.keyboard.press('Escape')
        page.get_by_label('Show', exact=True).select_option('all')
        assert cards.count() + lines.count() == len(everything)
        nulls = lines.filter(has_text='Non-detection')
        assert nulls.count() and nulls.get_by_role('button', name='Open the fold').count() == 0
        page.get_by_role('button', name='Notes of 2026-09-02', exact=True).click()
        notes = shown.locator('tr.history-notes').inner_text()
        assert 'withdrawn claim' in notes and 'saved figures in' in notes and '2026-09-02' in notes
        page.get_by_label('Show', exact=True).select_option('detections')
        for button, name in (('Crab pulsar', 'Crab'), ('B1133+16', 'B1133')):
            page.get_by_role('button', name=button, exact=True).click()
            cards.first.wait_for()
            assert cards.count() == len(dates_of(page, url, name)[0])
        page.get_by_role('button', name='B0329+54', exact=True).click()
        page.set_viewport_size({'width': 390, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
        page.screenshot(path=str(OUT / 'source-history-mobile.png'))
        assert not errors, errors
        browser.close()
    print(f'Source history: B0329 with {len(large)} large folds, {len(detections)} detection dates and '
          f'{len(everything)} observation dates, Crab, B1133, notes, zoom and mobile passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8061')
    main(parser.parse_args().url)
