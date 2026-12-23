"""Read-only check of auto-power history axis choices using saved visibility data."""
import json

from playwright.sync_api import expect, sync_playwright
from casm_io.site import site_path

OUT = site_path('preview_dir') / 'screenshots/visibility-auto-ranges-20261026'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    errors, writes, manifests = [], [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1500, 'height': 1100})
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: manifests.append(request.url)
                if '/api/science/array/playback?' in request.url else None)
        def guard(route):
            if route.request.method not in ('GET', 'HEAD'):
                writes.append(route.request.url)
                route.abort()
            else:
                route.continue_()
        page.route('**/api/**', guard)
        page.goto('http://127.0.0.1:8061/vis', wait_until='domcontentloaded')
        page.locator('.antenna-plot').first.wait_for(timeout=60000)
        page.get_by_role('button', name='History', exact=True).click()
        def ready():
            page.wait_for_function('document.querySelector(".vis-movie .snap-movie-stage")?.getAttribute("aria-busy")==="false"', timeout=120000)
        ready()
        movie = page.get_by_role('dialog', name='Visibility history playback')
        slider = page.get_by_label('Visibility saved time', exact=True)
        slider.fill(slider.get_attribute('max'))
        ready()
        controls = movie.get_by_role('group', name='Auto power Y-axis range')
        axes = movie.locator('.vis-movie-card .array-spectrum svg')
        def ranges():
            return axes.evaluate_all('(els)=>els.map(e=>[Number(e.dataset.yMin),Number(e.dataset.yMax)])')
        def stamp():
            return movie.locator('.snap-clock-row').get_attribute('data-timestamp')
        count, timestamp = len(manifests), stamp()
        expect(controls.get_by_role('button', name='Fixed through history')).to_have_attribute('aria-pressed', 'true')
        fixed = ranges()
        controls.get_by_role('button', name='Fit each antenna').click()
        fitted = ranges()
        assert len(set(map(tuple, fitted))) > 1
        assert all(a <= b for a, b in fitted)
        assert any(b-a < d-c for (a,b),(c,d) in zip(fitted, fixed))
        assert stamp() == timestamp
        page.screenshot(path=str(OUT / 'fit-each-antenna.png'))
        controls.get_by_role('button', name='Shared across antennas').click()
        shared = ranges()
        assert len(set(map(tuple, shared))) == 1
        assert all(shared[0][0] <= a and b <= shared[0][1] for a,b in fixed)
        assert stamp() == timestamp
        page.screenshot(path=str(OUT / 'shared-across-antennas.png'))
        # Shared limits also stay fixed after a saved-frame step.
        page.get_by_role('button', name='Previous visibility frame', exact=True).click()
        ready()
        assert ranges() == shared
        movie.get_by_role('button', name='Linear', exact=True).click()
        ready()
        assert len(set(map(tuple, ranges()))) == 1
        movie.get_by_role('button', name='Power (dB)', exact=True).click()
        controls.get_by_role('button', name='Fixed through history').click()
        assert ranges() == fixed
        assert len(manifests) == count, 'Display choices must reuse the loaded sequence'
        # Enlarged view shares the choice, timestamp and exported axes.
        movie.locator('.vis-movie-trigger').first.click()
        zoom = page.locator('.figure-modal')
        zoom_controls = zoom.get_by_role('group', name='Auto power Y-axis range')
        before = zoom.locator('.snap-clock-row').get_attribute('data-timestamp')
        zoom_controls.get_by_role('button', name='Fit each antenna').click()
        assert zoom.locator('.snap-clock-row').get_attribute('data-timestamp') == before
        with page.expect_download() as event:
            zoom.get_by_role('button', name='Download', exact=True).click()
        event.value.save_as(str(OUT / 'fitted-antenna.png'))
        page.keyboard.press('Escape')
        expect(controls.get_by_role('button', name='Fit each antenna')).to_have_attribute('aria-pressed', 'true')
        page.set_viewport_size({'width': 390, 'height': 950})
        controls.scroll_into_view_if_needed()
        box = controls.bounding_box()
        assert box and box['x'] >= 0 and box['x'] + box['width'] <= 391
        page.screenshot(path=str(OUT / 'mobile-controls.png'))
        page.get_by_role('button', name='Close visibility playback', exact=True).click()
        page.get_by_role('button', name='History', exact=True).click()
        expect(page.get_by_role('group', name='Auto power Y-axis range').get_by_role('button', name='Fit each antenna')).to_have_attribute('aria-pressed', 'true')
        assert not errors and not writes, (errors, writes)
        result = dict(fixed=fixed, fitted=fitted, shared=shared, page_errors=errors,
                      writes=writes, display_changes_requested_new_manifest=False)
        (OUT / 'result.json').write_text(json.dumps(result, indent=2))
        print(json.dumps({'antennas': len(fitted), 'page_errors': errors, 'writes': writes,
                          'display_changes_requested_new_manifest': False, 'evidence': str(OUT)}))
        browser.close()


if __name__ == '__main__':
    main()
