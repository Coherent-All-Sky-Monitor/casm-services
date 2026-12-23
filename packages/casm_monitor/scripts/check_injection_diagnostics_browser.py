"""Read-only browser acceptance for rolling injection plots, hover and zoom."""
import json
import sys
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright
from casm_io.site import site_path

URL = 'http://127.0.0.1:8061'
OUT = site_path('preview_dir') / 'injection-diagnostics-check'


def check_reasons(data):
    assert [(r['code'], r['label']) for r in data['miss_reasons']['t1']['categories']] == [
        ('t1_cap_nearby', 'Candidate-cap warning'),
        ('t1_window_model', 'Pulse exceeds one gulp'),
        ('t1_unclassified', 'Unclassified')]
    for stage in ('t1', 't2'):
        group = data['miss_reasons'][stage]
        trials = [r for r in data['trials'] if r['outcome'] == 'missed_'+stage]
        assert sum(r['count'] for r in group['categories']) == group['total'] == len(trials)
        assert group['recorded'] == sum(
            r['miss_reason'].get('saved_code', r['miss_reason']['code']) != 'not_recorded' for r in trials)
        for category in group['categories']:
            assert category['count'] == sum(r['miss_reason']['code'] == category['code'] for r in trials)


def main():
    dom_only = '--dom-only' in sys.argv
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=['--disable-gpu'])
        page = browser.new_page(viewport=dict(width=1500, height=1100))
        page.clock.install()
        page.set_default_timeout(15000)
        errors, writes, payloads, requests = [], [], [], []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('request', lambda r: requests.append(r.url))

        def click(locator):
            if dom_only:
                locator.evaluate('(e)=>e.dispatchEvent(new MouseEvent("click",{bubbles:true,cancelable:true}))')
            else:
                locator.click()

        def guard(route):
            if route.request.method not in ('GET', 'HEAD'):
                writes.append(route.request.url)
                route.abort()
            else:
                route.continue_()

        def record(response):
            if '/injections/diagnostics?' in response.url and response.ok:
                payloads.append(response.json())

        page.route('**/api/**', guard)
        page.on('response', record)
        page.goto(URL+'/injections', wait_until='domcontentloaded')
        page.locator('.inj-stat-grid').wait_for()
        assert page.locator('.inj-plot-card').count() == 9
        assert page.locator('.inj-plot-card h3').all_text_contents() == [
            'Injected S/N', 'Dispersion measure', 'Injected width', 'Injected vs recovered S/N',
            'Expected vs injected width', 'S/N ratio', 'DM error', 'T1 misses', 'T2 misses']
        assert not page.get_by_text('Injection timeline', exact=True).count()
        assert not page.get_by_text('DM and width', exact=True).count()
        assert page.locator('.inj-plot-card svg').first.get_attribute('data-range').split(',')[0] == '10'
        initial = payloads[-1]
        assert initial['status'] == 'ok' and initial['window']['hours'] == 24
        assert (datetime.fromisoformat(initial['window']['end_utc'])-
                datetime.fromisoformat(initial['window']['start_utc'])).total_seconds() == 86400
        assert initial['counts']['completed_fired'] == sum(t['eligible'] for t in initial['trials'])
        assert initial['curves']['inject_snr']['edges'][:2] == [8,10]
        check_reasons(initial)
        for i, stage in enumerate(('t1','t2'), start=7):
            group=initial['miss_reasons'][stage]
            assert sum(r['count'] for r in group['categories']) == initial['counts']['missed_'+stage]
            values=page.locator('.inj-plot-card').nth(i).locator('[data-reason-count]').all_text_contents()
            assert values == [str(r['count']) for r in group['categories']]
        assert not page.locator('input[type=date]').count()
        assert page.get_by_role('tab',name='24 h',exact=True).get_attribute('aria-selected') == 'true'
        unconfirmed = [r for r in initial['trials'] if r['outcome'] == 'unconfirmed']
        counts = initial['counts']
        unresolved = counts['pending']+counts['unknown']+counts.get('unconfirmed', 0)
        assert page.locator('.inj-stat-grid article').nth(3).locator('strong').inner_text() == str(unresolved)
        page.get_by_label('Injection outcome filter', exact=True).select_option('unresolved')
        assert page.locator('.inj-outcome.unconfirmed').count() == min(len(unconfirmed), 30)
        if unconfirmed:
            assert page.locator('.inj-outcome.unconfirmed').first.inner_text() == 'Unconfirmed'
            trial = unconfirmed[0]
            assert not trial['eligible'] and trial['miss_reason'] is None
            click(page.get_by_role('button', name='Inspect injection '+trial['file_id'], exact=True))
            assert page.locator('.inj-shot h3').inner_text() == 'Unconfirmed'
            assert trial['fail_reason'] in page.locator('.inj-shot').inner_text()
            click(page.get_by_role('button', name='Close ×', exact=True))
        page.get_by_label('Injection outcome filter', exact=True).select_option('misses')

        # Recovery is an observed percentage bar, never an uncertainty whisker.
        rate = page.locator('.inj-plot-card').first
        recovery = rate.locator('svg').nth(1)
        labels = recovery.locator('text').all_text_contents()
        assert 'Injected S/N' in labels
        assert not any('not HELLA-reported' in label for label in labels)
        bins = [b for b in initial['curves']['inject_snr']['bins'] if b['completed_fired'] and b['lo'] >= 10]
        assert recovery.locator('[data-recovery-bar]').count() == len(bins)
        assert recovery.locator('[data-inj-mark] path, [data-inj-mark] circle').count() == 0
        assert '95% interval' not in page.locator('.injections-page').inner_text()
        assert 'Wilson' not in page.locator('.injections-page').inner_text()
        for i, b in enumerate(bins):
            assert recovery.locator('[data-recovery-count]').nth(i).text_content() == f"{b['recovered']}/{b['completed_fired']}"
            assert abs(float(recovery.locator('[data-recovery-bar]').nth(i).get_attribute('height'))-183*b['fraction']*100/115) < .001
        if not dom_only:
            rate.screenshot(path=str(OUT/'recovery-bars.png'), timeout=10000)

        # Each plot has instantaneous numeric hover, including heatmap cells.
        reads = len([u for u in requests if '/injections/diagnostics?' in u])
        cards = page.locator('.inj-plot-card')
        charts = page.locator('.inj-plot-card svg')
        assert charts.count() == 12
        for i in range(charts.count()):
            chart = charts.nth(i)
            mark = chart.locator('[data-inj-mark]').first
            if mark.count():
                if dom_only:
                    mark.evaluate('''e=>{const r=e.getBoundingClientRect();e.dispatchEvent(new PointerEvent('pointermove',
                      {bubbles:true,clientX:r.x+r.width/2,clientY:r.y+r.height/2}));}''')
                else:
                    mark.hover(force=True)
                tip = page.get_by_role('tooltip')
                tip.wait_for(state='attached')
                assert len(tip.inner_text()) > 20
                assert 'Cursor position' not in tip.inner_text()
            chart.dispatch_event('pointerleave')
        assert len([u for u in requests if '/injections/diagnostics?' in u]) == reads
        print('Hover passed on all twelve plots', flush=True)

        # Each parameter pair uses the same ledger bins; new plots do not fetch.
        for i,field in enumerate(('inject_snr','dm','injected_fwhm_ms')):
            shown=[b for b in initial['curves'][field]['bins'] if b['completed_fired'] and (field!='inject_snr' or b['lo']>=10)]
            pair=cards.nth(i).locator('svg')
            assert pair.nth(0).locator('[data-recovery-count]').all_text_contents() == [str(b['completed_fired']) for b in shown]
            assert pair.nth(1).locator('[data-recovery-count]').all_text_contents() == [f"{b['recovered']}/{b['completed_fired']}" for b in shown]
        assert cards.nth(2).locator('svg').first.get_attribute('data-x-scale') == 'log'
        for i,key in ((5,'snr_ratio'),(6,'dm_error')):
            measured=[t for t in initial['trials'] if t['outcome']=='recovered' and
                      (t.get('rec_dm') is not None and t.get('dm') is not None if key=='dm_error' else
                       t.get('rec_snr') is not None and t.get('inject_snr') is not None and t['inject_snr']>0)]
            assert sum(int(v) for v in cards.nth(i).locator('[data-recovery-count]').all_text_contents()) == len(measured)
            click(cards.nth(i).get_by_role('button',name='Inspect',exact=True))
            mark=cards.nth(i).locator('[data-inj-mark]').first
            if mark.count():
                expected=mark.locator('[data-recovery-count]').text_content()
                click(mark)
                assert f"{expected} records" in page.locator('.inj-trials').inner_text()
                assert page.locator('.inj-outcome').all_text_contents() == ['Recovered']*min(int(expected),30)
                click(page.get_by_role('button', name='Clear selection ×', exact=True))

        for i,stage in enumerate(('t1','t2'),start=7):
            reason_card=cards.nth(i)
            if not dom_only:
                reason_card.screenshot(path=str(OUT/f'{stage}-reasons.png'),timeout=10000)
            click(reason_card.get_by_role('button',name='Inspect',exact=True))
            cats=initial['miss_reasons'][stage]['categories']
            for hit in (j for j,r in enumerate(cats) if r['count']):
                click(reason_card.locator('[data-inj-mark]').nth(hit))
                assert f"{cats[hit]['count']} records" in page.locator('.inj-trials').inner_text()
                click(page.get_by_role('button', name='Clear selection ×', exact=True))

        # Real pointer rectangle: ranges/ticks change, then Reset returns live.
        card = cards.first
        chart = card.locator('svg').first
        original = chart.get_attribute('data-range')
        if not dom_only:
            chart.scroll_into_view_if_needed()
            r = chart.bounding_box()
            page.mouse.move(r['x']+r['width']*.25, r['y']+r['height']*.2)
            page.mouse.down()
            page.mouse.move(r['x']+r['width']*.75, r['y']+r['height']*.6, steps=5)
            page.mouse.up()
            page.wait_for_function('(v)=>document.querySelector(".inj-plot-card svg").dataset.range!==v', arg=original)
            assert card.locator('.inline-plot').get_attribute('data-pinned') == 'true'
            with page.expect_response(lambda r: '/injections/diagnostics?' in r.url):
                click(page.get_by_role('button', name='Refresh', exact=True))
            assert chart.get_attribute('data-range') != original
            click(card.get_by_role('button', name='Reset ranges', exact=True))
            page.wait_for_function('()=>document.querySelector(".inj-plot-card .inline-plot").dataset.pinned==="false"')
        # Log-width and measurement axes also use real box gestures and redraw ticks.
        if not dom_only:
            for i in (2,5,6):
                plot=cards.nth(i)
                click(plot.get_by_role('button',name='Box zoom',exact=True))
                chart=plot.locator('svg').first
                chart.scroll_into_view_if_needed()
                original=chart.get_attribute('data-range')
                r=chart.bounding_box()
                page.mouse.move(r['x']+r['width']*.3,r['y']+r['height']*.25)
                page.mouse.down()
                page.mouse.move(r['x']+r['width']*.7,r['y']+r['height']*.6,steps=5)
                page.mouse.up()
                assert chart.get_attribute('data-range') != original
                assert plot.locator('.inline-plot').get_attribute('data-pinned') == 'true'
                click(plot.get_by_role('button',name='Reset ranges',exact=True))
                assert chart.get_attribute('data-range') == original
        # Timer callback uses a fresh moving endpoint; no browser-only timestamp slicing.
        before = len(payloads)
        with page.expect_response(lambda r: '/injections/diagnostics?' in r.url):
            page.clock.fast_forward(61000)
        page.wait_for_function('()=>!document.querySelector(".inj-updated").textContent.includes("Updating…")')
        assert len(payloads) > before
        assert payloads[-1]['window']['end_utc'] > initial['window']['end_utc']

        for label, hours in [('48 h',48),('Week',168),('Month',720)]:
            with page.expect_response(lambda r: '/injections/diagnostics?' in r.url and f'hours={hours}&' in r.url):
                click(page.get_by_role('tab',name=label,exact=True))
            page.locator('.inj-stat-grid').wait_for()
            assert payloads[-1]['window']['hours'] == hours
            check_reasons(payloads[-1])
            assert page.locator('.inj-plot-card svg').first.get_attribute('data-range').split(',')[0] == '10'
            if not dom_only and hours==168:
                page.screenshot(path=str(OUT/'injections-week.png'),full_page=True,timeout=15000)
            assert (datetime.fromisoformat(payloads[-1]['window']['end_utc'])-
                    datetime.fromisoformat(payloads[-1]['window']['start_utc'])).total_seconds() == hours*3600
        # A recently viewed tab can return from the browser cache without a read.
        click(page.get_by_role('tab',name='24 h',exact=True))
        with page.expect_response(lambda r: '/injections/diagnostics?' in r.url and 'hours=24&' in r.url):
            click(page.get_by_role('button',name='Refresh',exact=True))

        rate = cards.first
        click(rate.get_by_role('button', name='Inspect', exact=True))
        point = rate.locator('[data-inj-mark]').first
        if point.count():
            click(point)
            assert 'Selected trials' in page.locator('.inj-trials').inner_text()
            click(page.get_by_role('button', name='Clear selection ×', exact=True))
        page.get_by_label('Injection outcome filter', exact=True).select_option('all')
        if page.locator('.inj-table-scroll button').count():
            click(page.locator('.inj-table-scroll button').first)
            assert 'Expected kernel FWHM' in page.locator('.figure-modal').inner_text()
            click(page.get_by_role('button', name='Close ×', exact=True))
        page.get_by_label('Width comparison mode', exact=True).select_option('measured')
        assert cards.nth(4).locator('svg').get_attribute('aria-label') == 'Recovered versus injected width'
        page.get_by_label('Width comparison mode', exact=True).select_option('expected')
        click(card.get_by_role('button', name='Expand plot', exact=True))
        page.locator('.figure-modal svg').first.wait_for()
        if not dom_only:
            with page.expect_download() as event:
                click(page.locator('.figure-modal .figure-zoom-controls button').last)
            download = event.value
            target = OUT/('injection-recovery'+Path(download.suggested_filename).suffix)
            download.save_as(str(target))
            assert target.stat().st_size > 1000
        click(page.get_by_role('button', name='Close ×', exact=True))

        with page.expect_response(lambda r: '/injections/diagnostics?' in r.url and 'time_tz=UTC' in r.url):
            click(page.get_by_role('button', name='UTC', exact=True))
        assert payloads[-1]['window']['hours'] == 24
        if not dom_only:
            page.screenshot(path=str(OUT/'injections-desktop.png'), full_page=True, timeout=10000)
        page.set_viewport_size(dict(width=390, height=900))
        page.evaluate('window.scrollTo(0,0)')
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        if not dom_only:
            page.screenshot(path=str(OUT/'injections-mobile.png'), full_page=True, timeout=10000)
        assert not errors, errors
        assert not writes, writes
        print(json.dumps(dict(result='passed', real_pointer_zoom=not dom_only, screenshots=not dom_only,
                              trials=initial['counts']['completed_fired'], recovered=initial['counts']['recovered'],
                              page_errors=errors, non_get_requests=writes), indent=2))
        browser.close()


if __name__ == '__main__':
    main()
