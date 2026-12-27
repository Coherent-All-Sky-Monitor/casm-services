"""Read-only range-zoom acceptance and timing checks on saved monitor data.

Local assets can overlay 8061 without starting another application lifespan.
All POST/PUT/DELETE requests are refused. Screenshots contain real saved data.
"""
import argparse
import bisect
import gzip
import json
import math
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import sync_playwright, expect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8061')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--local-build', action='store_true')
    parser.add_argument('--baseline', action='store_true')
    parser.add_argument('--history', action='store_true')
    parser.add_argument('--detailed-source', type=Path, help='Replay this existing science product locally, without a server render request')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    static = Path(__file__).resolve().parents[1]/'casm_monitor/web/static'
    opener = build_opener(ProxyHandler({}))
    with opener.open(args.base_url+'/api/t1', timeout=90) as response:
        search = json.load(response)
    if args.local_build:
        from casm_monitor.web.t1 import render_t1
        hover = {}
        render_t1(search, hover=hover)
        search['plot_hover'] = dict(hover, plot_url=search['plot_url'])
    (args.output/'search-evidence.json').write_text(json.dumps(search))
    report = dict(checks=[],errors=[],writes=[],page_ready_ms={},release_ms=[],requests=[],local=args.local_build,complete=False)
    detail = None
    if args.detailed_source:
        import numpy as np
        import matplotlib.pyplot as plt
        from casm_monitor.web.science import ScienceRequest, draw_views
        from casm_monitor.web.figure_ranges import figure_ranges
        original=json.loads((args.detailed_source/'metadata.json').read_text())
        with np.load(args.detailed_source/'data.npz',allow_pickle=False) as saved:
            z,stamps,freq=saved['vis'],saved['time_unix'],saved['freq_mhz']
        detail={**original,'images':[],'warnings':['Offline browser replay of real saved data. No new acquisition or server job.']}
        for kind in ('amplitude_waterfall','phase_spectrum'):
            req=ScienceRequest(**{**original['selection'],'kind':kind})
            labels=original['provenance']['baseline_labels']
            for n,fig in enumerate(draw_views(req,z,stamps,freq,labels)):
                name=f'detail-{kind}-{n}'
                nav=figure_ranges(fig,time_tz=req.time_tz,time_origin=float(stamps[0]))
                fig.savefig(args.output/(name+'.png'),dpi=130,bbox_inches='tight',facecolor='#ffffff')
                plt.close(fig)
                url='/api/local-range-check/'+name+'.png'
                nav['plot_url']=url
                (args.output/(name+'.json')).write_text(json.dumps(nav))
                detail['images'].append(dict(url=url,range_url='/api/local-range-check/'+name+'.json',label=f'{kind} · saved {original["id"]}'))
        report['detail_source']=str(args.detailed_source)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1500,height=1100))
        page.on('pageerror',lambda e: report['errors'].append(str(e)))
        array_url=None

        def route_request(route):
            nonlocal array_url
            path = urlsplit(route.request.url).path
            if path=='/api/science/array':array_url=route.request.url
            if detail and path=='/api/science/render':
                # This response is an offline replay, not a network POST.
                route.fulfill(json=detail)
            elif path.startswith('/api/local-range-check/'):
                file=args.output/Path(path).name
                route.fulfill(path=str(file),content_type='application/json' if file.suffix=='.json' else 'image/png')
            elif route.request.method not in ('GET','HEAD'):
                report['writes'].append(path)
                route.abort()
            elif path == '/api/t1':
                report['requests'].append(path)
                route.fulfill(json=search)
            elif args.local_build and not path.startswith('/api/') and path != '/ws':
                file = static/(path.lstrip('/') if path.startswith('/assets/') else 'index.html')
                if file.is_file() and file.resolve().is_relative_to(static.resolve()):
                    route.fulfill(path=str(file))
                else:
                    route.continue_()
            else:
                if path.startswith('/api/'):
                    report['requests'].append(path)
                route.continue_()

        page.route('**/*', route_request)

        def ready(path,selector):
            start=time.monotonic()
            page.goto(args.base_url+path,wait_until='domcontentloaded')
            expect(page.locator(selector).first).to_be_visible(timeout=120000)
            report['page_ready_ms'][path]=round((time.monotonic()-start)*1000,1)

        def click(button):
            button.evaluate('(e)=>e.click()')

        def frame():
            page.evaluate('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')

        def limits(plot):
            return [float(plot.get_attribute('data-'+k)) for k in ('x-min','x-max','y-min','y-max')]

        def coordinates(plot,region):
            plot.scroll_into_view_if_needed()
            frame()
            r=plot.bounding_box()
            l,t,w,h=region
            return dict(x=r['x']+l*r['width'],y=r['y']+t*r['height'],width=w*r['width'],height=h*r['height'])

        def drag(plot,region,a=(.2,.25),b=(.8,.75),cancel=False):
            r=coordinates(plot,region)
            page.mouse.move(r['x']+a[0]*r['width'],r['y']+a[1]*r['height'])
            page.mouse.down()
            assert page.locator('.figure-modal [role="tooltip"]').count()==0,'drag must clear hover'
            page.mouse.move(r['x']+b[0]*r['width'],r['y']+b[1]*r['height'],steps=6)
            if cancel:
                page.keyboard.press('Escape')
            page.evaluate('window.rangeReleased=performance.now()')
            page.mouse.up()
            frame()
            report['release_ms'].append(round(page.evaluate('performance.now()-window.rangeReleased'),1))

        def check_range(plot,region,label,download=False):
            dialog=page.locator('.figure-modal').last
            if label.endswith('history'):
                # Saved playback may still be filling its existing lookahead.
                page.wait_for_load_state('networkidle',timeout=30000)
            if 'waterfall' in label:
                r=coordinates(plot,region)
                page.mouse.move(r['x']+r['width']*.5,r['y']+r['height']*.5)
                page.wait_for_function('''()=>{const e=document.querySelector('.figure-modal [role="tooltip"]');return e&&!/Loading/.test(e.textContent);}''')
                page.mouse.move(1,1)
            original=limits(plot)
            before=len(report['requests'])
            click(dialog.get_by_role('button',name='Box zoom',exact=True))
            drag(plot,region,cancel=True)
            assert limits(plot)==original, (label,'cancel')
            assert dialog.is_visible()
            drag(plot,region)
            zoomed=limits(plot)
            assert original[0]<zoomed[0]<zoomed[1]<original[1], (label,original,zoomed)
            assert original[2]<zoomed[2]<zoomed[3]<original[3], (label,original,zoomed)
            click(dialog.get_by_role('button',name='Pan',exact=True))
            drag(plot,region,a=(.5,.5),b=(.65,.6))
            panned=limits(plot)
            assert panned!=zoomed,(label,'pan')
            click(dialog.get_by_role('button',name='Back',exact=True))
            assert limits(plot)==zoomed,(label,'back')
            click(dialog.get_by_role('button',name='Inspect',exact=True))
            frame()
            background=[path for path in report['requests'][before:] if label.endswith('history') and path in ('/api/science/array/strip','/api/science/array/strip-group','/api/science/array/history-strips','/api/snap-workspace/spectra-playback-frames')]
            unexpected=[path for path in report['requests'][before:] if path not in background]
            assert not unexpected,(label,'zoom fetched data',unexpected)
            if background:report.setdefault('continued_prefetch',[]).append(dict(plot=label,requests=len(background)))
            plot.screenshot(path=str(args.output/(label+'.png')))
            if download:
                with page.expect_download() as event:
                    click(dialog.get_by_role('button',name='Download',exact=True))
                event.value.save_as(args.output/(label+'-download.png'))
            if label.startswith('search-'):
                # Check values independently against the saved bins after zoom.
                r=coordinates(plot,region)
                page.mouse.move(r['x']+.55*r['width'],r['y']+.45*r['height'])
                kind=label.removeprefix('search-')
                px=zoomed[0]+.55*(zoomed[1]-zoomed[0])
                py=zoomed[2]+.55*(zoomed[3]-zoomed[2])
                if kind=='dm_time':py=math.exp(math.log(zoomed[2])+.55*math.log(zoomed[3]/zoomed[2]))
                if kind=='dm_hist':px=math.exp(math.log(zoomed[0])+.55*math.log(zoomed[1]/zoomed[0]))
                ti=bisect.bisect_right(search['time_edges_unix'],px)-1
                if kind=='stream':count=search['activity']['cands'][ti][math.floor(py)]
                elif kind=='beam':count=search['beam_time_counts'][ti][math.floor(py)]
                elif kind=='dm_time':count=search['dm_time_counts'][ti][bisect.bisect_right(search['dm_edges'],py)-1]
                elif kind=='width':count=search['width_counts'][math.floor(px+.5)]
                else:count=search['dm_counts'][bisect.bisect_right(search['dm_edges'],px)-1]
                expect(dialog.get_by_role('tooltip')).to_contain_text(f'Candidates: {count:,}')
                report['checks'].append(label+': post-zoom hover matches saved bin')
            click(dialog.get_by_role('button',name='Reset ranges',exact=True))
            assert limits(plot)==original,(label,'reset')
            click(dialog.get_by_role('button',name='Box zoom',exact=True))
            drag(plot,region,a=(.8,.75),b=(.2,.25))
            assert all(math.isclose(a,b,rel_tol=1e-8) for a,b in zip(limits(plot),zoomed)),(label,'reverse')
            click(dialog.get_by_role('button',name='Reset ranges',exact=True))
            report['checks'].append(label+': ranges, cancel, pan, back, reset, reverse; no range fetch')
            (args.output/'report.json').write_text(json.dumps(report,indent=2))

        ready('/search','.search-hover-image')
        if not args.baseline:
            click(page.get_by_role('button',name='Enlarge Search (T1) plots'))
            for kind in ('stream','beam','dm_time','width','dm_hist'):
                plot=page.locator('.figure-modal .search-range-panel[data-panel="'+kind+'"]')
                check_range(plot,(0,0,1,1),'search-'+kind,download=kind=='dm_time')
            click(page.locator('.figure-modal').get_by_role('button',name='Close ×',exact=True))

        ready('/vis','.antenna-plot svg')
        if not args.baseline:
            click(page.locator('.antenna-plot .inline-expand').first)
            check_range(page.locator('.figure-modal .array-spectrum svg'),(64/324,12/192,244/324,137/192),'visibility-spectrum',True)
            # Explicit synthetic refresh test. No fixture screenshots are saved.
            old=page.locator('.figure-modal .array-spectrum svg path').get_attribute('d')
            background=page.locator('.antenna-plot:not(.expanded) .array-spectrum svg path').first
            prior=background.get_attribute('d')
            with opener.open(array_url,timeout=60) as response:
                raw=response.read()
                changed=json.loads(gzip.decompress(raw) if raw.startswith(b'\x1f\x8b') else raw)
            for panel in changed['panels']:
                values=panel['spectra']['real']['latest']
                i=next(i for i,v in enumerate(values) if v is not None and v>0)
                values[i]*=10000
            def refreshed(route):route.fulfill(json=changed)
            page.route('**/api/science/array?*',refreshed)
            click(page.get_by_role('button',name='Refresh',exact=True))
            expect(background).not_to_have_attribute('d',prior)
            assert page.locator('.figure-modal .array-spectrum svg path').get_attribute('d')==old
            page.unroute('**/api/science/array?*',refreshed)
            report['checks'].append('synthetic live refresh updates background but keeps expanded visibility pinned; no fixture screenshots')
            click(page.locator('.figure-modal').get_by_role('button',name='Close ×',exact=True))
            click(page.get_by_role('button',name='Cross-correlations',exact=True))
            expect(page.locator('.dynamic-raster').first).to_be_visible(timeout=90000)
            click(page.locator('.antenna-plot .inline-expand').first)
            check_range(page.locator('.figure-modal .dynamic-raster'),(0,0,1,1),'visibility-waterfall',True)
            click(page.locator('.figure-modal').get_by_role('button',name='Close ×',exact=True))
            if args.history:
                click(page.get_by_role('button',name='Clear',exact=True))
                click(page.locator('.map-antenna').first)
                click(page.get_by_role('button',name='History',exact=True))
                expect(page.locator('.vis-movie .snap-movie-stage')).to_have_attribute('aria-busy','false',timeout=120000)
                click(page.locator('.vis-movie-trigger').first)
                plot=page.locator('.figure-modal .vis-movie-dynamic')
                w,h=plot.evaluate('(e)=>[e.clientWidth,e.clientHeight]')
                large=w>=600 and h>=260
                l,r,t,b=(76,20,12,93) if large else (50,12,12,64)
                check_range(plot,(l/w,t/h,(w-l-r)/w,(h-t-b)/h),'visibility-history',True)
                dialog=page.locator('.figure-modal')
                click(dialog.get_by_role('button',name='Play baseline playback',exact=True))
                drag(plot,(l/w,t/h,(w-l-r)/w,(h-t-b)/h))
                expect(dialog.get_by_role('button',name='Play baseline playback',exact=True)).to_be_visible()
                report['checks'].append('visibility range drag pauses playback')
                click(page.locator('.figure-modal').get_by_role('button',name='Close ×',exact=True))
                click(page.get_by_role('button',name='Close visibility playback',exact=True))

        ready('/snaps','.snap-spectrum-card svg')
        if not args.baseline:
            click(page.locator('.snap-spectrum-card .inline-expand').first)
            expect(page.locator('.figure-modal .snap-trend svg')).to_be_visible(timeout=30000)
            for trend,label in ((False,'snap-spectrum'),(True,'snap-trend')):
                plot=page.locator('.figure-modal .snap-trend svg' if trend else '.figure-modal .snap-plot:not(.snap-trend) svg')
                _,_,w,h=map(float,plot.get_attribute('viewBox').split())
                check_range(plot,(57/w,16/h,(w-16-57)/w,(h-48-16)/h),label,download=not trend)
            page.set_viewport_size(dict(width=390,height=844))
            plot=page.locator('.figure-modal .snap-plot:not(.snap-trend) svg')
            frame()
            _,_,w,h=map(float,plot.get_attribute('viewBox').split())
            check_range(plot,(57/w,16/h,(w-16-57)/w,(h-48-16)/h),'snap-mobile')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            click(page.locator('.figure-modal').get_by_role('button',name='Close ×',exact=True))
            page.set_viewport_size(dict(width=1500,height=1100))
            if args.history:
                click(page.get_by_role('button',name='History',exact=True))
                expect(page.locator('.snap-movie-stage')).to_have_attribute('aria-busy','false',timeout=120000)
                click(page.locator('.snap-movie .snap-plot-trigger').first)
                plot=page.locator('.figure-modal .snap-plot svg')
                _,_,w,h=map(float,plot.get_attribute('viewBox').split())
                check_range(plot,(57/w,16/h,(w-16-57)/w,(h-48-16)/h),'snap-history',True)
                click(page.locator('.figure-modal').get_by_role('button',name='Close ×',exact=True))
                click(page.get_by_role('button',name='Close playback',exact=True))
            if detail:
                selection=detail['selection']
                # Date strings are needed for the inspector's input fields.
                from datetime import datetime,timezone
                query=urlencode(dict(view='detail',pairs=';'.join(','.join(map(str,p)) for p in selection['pairs']),
                                     t0=datetime.fromtimestamp(selection['t0'],timezone.utc).isoformat().replace('+00:00','Z'),
                                     t1=datetime.fromtimestamp(selection['t1'],timezone.utc).isoformat().replace('+00:00','Z')))
                page.goto(args.base_url+'/vis?'+query)
                expect(page.locator('.product-plots .plot-image-trigger').first).to_be_visible(timeout=30000)
                for i in range(len(detail['images'])):
                    click(page.locator('.product-plots .plot-image-trigger').nth(i))
                    expect(page.locator('.figure-modal .saved-range-panel').first).to_be_visible(timeout=30000)
                    for j in range(page.locator('.figure-modal .saved-range-panel').count()):
                        check_range(page.locator('.figure-modal .saved-range-panel').nth(j),(0,0,1,1),f'detailed-{i}-{j}',True)
                    click(page.locator('.figure-modal').get_by_role('button',name='Close ×',exact=True))
        assert not report['errors'] and not report['writes'], report
        report['complete']=True
        browser.close()
    (args.output/'report.json').write_text(json.dumps(report,indent=2))
    print(json.dumps({k:v for k,v in report.items() if k!='requests'},indent=2))


if __name__=='__main__':
    main()
