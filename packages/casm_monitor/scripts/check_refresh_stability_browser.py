"""Browser-only refresh fixtures: delays, image failures and health expiry.

All API requests are intercepted. No scientific render, hardware query, upload,
annotation or production write reaches the server. Only built frontend assets
are read from 8061. Fixture figures do not represent telescope data.
"""
import asyncio
import argparse
import base64
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect
from casm_io.site import site_path

BASE = 'http://127.0.0.1:8061'
OUTPUT = site_path('preview_dir') / 'refresh-stability-20261008'
RECOVERY = False
EXPECT_STUCK = False
PIXEL = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWQAAAABJRU5ErkJggg==')
IMAGE = 'data:image/png;base64,' + base64.b64encode(PIXEL).decode()


async def main():
    output = OUTPUT
    output.mkdir(parents=True, exist_ok=True)
    errors, blocked, checks = [], [], []
    gates, failures, hits = {}, set(), {}
    epoch = datetime.now(timezone.utc).timestamp()
    iso = lambda ts: datetime.fromtimestamp(ts, timezone.utc).isoformat()
    inputs = [dict(packet_idx=8+i, antenna=9+i, station=f'N0{i+1}E1',
                   position_enu_m=[0,i,0], snap=0, slot='A', adc=i, beamforming=True)
              for i in range(3)]
    freq = [390.625,410,440,460,484.375]
    tile = dict(src=IMAGE, scale=IMAGE, min=0, max=10, log=False, width=1, height=1)
    t1_version = 0
    snap_version = 0

    def snapshot(q):
        ref = int(q.get('reference_input',['8'])[0]); mode=q.get('mode',['auto'])[0]
        return dict(inputs=inputs, default_inputs=[8,9,10], membership={'status':'complete'},
                    reference_input=ref, reference=q.get('reference',['raw'])[0], mode=mode,
                    freq_mhz=freq, t0=epoch-86400, t1=epoch, samples=10, integration_s=137,
                    provenance={}, matrix={}, panels=[dict(input=a['packet_idx'], pair=[a['packet_idx'],ref],
                    is_auto=mode=='auto' or a['packet_idx']==ref, valid_fraction=1,
                    spectra={k:dict(latest=[1,2,3,2,1],mean=[1,2,3,2,1]) for k in ('real','imag','amp','phase')},
                    images={k:tile for k in ('real','imag','amp','phase')}, power_images={'db':tile,'linear':tile}) for a in inputs])

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=['--disable-dev-shm-usage'])
        context = await browser.new_context(viewport=dict(width=1440,height=1000))
        page = await context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        await page.clock.install()

        async def route_api(route):
            nonlocal t1_version, snap_version
            request=route.request; url=urlsplit(request.url); path=url.path; q=parse_qs(url.query)
            hits[path]=hits.get(path,0)+1
            # Render POST is fulfilled locally too; no action is forwarded.
            if request.method not in ('GET','HEAD') and path!='/api/science/render':
                blocked.append(path); await route.abort(); return
            key=path
            if path=='/api/science/array': key+=':'+q.get('reference_input',['8'])[0]
            if key in gates: await gates[key].wait()
            if path in failures:
                await route.fulfill(status=503,json={'detail':'Synthetic refresh failure'}); return
            if path.startswith('/api/fixture-plot'):
                await route.fulfill(content_type='image/png',body=PIXEL); return
            streams=[dict(stream=i,node='fixture',status='ok',last_gulp_age_s=1) for i in range(8)]
            if path=='/api/science/array': data=snapshot(q)
            elif path=='/api/science/array/pairs':
                pairs=[[int(i) for i in pair.split(':')] for pair in q['pairs'][0].split(',')]
                data=dict(t0=float(q['t0'][0]),t1=float(q['t1'][0]),quantity=q['quantity'][0],freq_mhz=freq,
                          panels=[dict(pair=pair,stored_pair=sorted(pair),tile=tile,valid_fraction=1) for pair in pairs])
            elif path=='/api/t1/status': data=dict(streams=streams,ledger=dict(last_tick_unix=epoch))
            elif path=='/api/t1':
                data=dict(t0=q['t0'][0],t1=q['t1'][0],time_tz=q['time_tz'][0],streams=streams,ledger={},
                          plot_url=f'/api/fixture-plot-{t1_version}.png',activity_plot_url=f'/api/fixture-plot-{t1_version}.png')
            elif path=='/api/snap-workspace/acquisition':
                data=dict(configured_interval_s=3600,latest_job=dict(finished=str(snap_version)),manual_enabled=False)
            elif path=='/api/snap-workspace/health':
                ok=dict(state='ok',ts=epoch,detail='Fixture',delta_ticks=-1)
                data=dict(boards=[dict(ip='fixture',feng_id=0,slot='A',streaming=ok,pps_status=ok,timing_status=ok)],
                          streaming=dict(state='ok',ok=1,total=1),timing=dict(state='ok',ok=1,total=1),pps=dict(state='ok',ok=1,total=1))
            elif path=='/api/snap-workspace/beamforming':
                data=dict(status='complete',inputs=[dict(ip='fixture',adc=i,antenna=9+i,beamforming=True) for i in range(3)])
            elif path=='/api/snap-workspace/spectra':
                data=dict(freq_mhz=freq,configured_interval_s=3600,boards=[dict(ip='fixture',feng_id=0,slot='A',ts=epoch+snap_version,
                          spectra_db=[[1,2,3,2,1]]*3,inputs=[dict(adc=i,antenna=9+i,station=f'N0{i+1}E1',functional=True,packet_idx=8+i) for i in range(3)])])
            elif path=='/api/science/catalog':
                data=dict(current_layout='fixture',layouts=[],inputs=inputs,inspection_inputs=[8,9,10],
                          baselines=[dict(i=8,j=9,length_m=1,orientation='N-S')])
            elif path=='/api/science/render':
                data=dict(images=[dict(url=f'/api/fixture-plot-{t1_version}.png')])
            elif path=='/api/observation':
                data=dict(clock=dict(utc=iso(epoch),lst='12:00:00'),observation=dict(id='fixture',state=dict(value='running',observed_at=iso(epoch)),vis_age=dict(value=0,observed_at=iso(epoch))),
                          deployment=dict(inspection_state='complete'),layout=dict(points=[dict(packet_idx=i,deployed=True) for i in (8,9,10)]))
            elif path=='/api/observation/injections':
                data=dict(status='ok',counts_complete=True,counts=dict(recovered=1,completed_fired=1),window_start_utc=q['t0'][0],window_end_utc=q['t1'][0],trials=[])
            else: data={}
            await route.fulfill(json=data)

        await context.route('**/api/**',route_api)
        async def visit(path):
            await page.goto(BASE+path,wait_until='domcontentloaded')
        async def ready():
            await expect(page.locator('.array-results')).to_have_attribute('aria-busy','false')
        async def hold(key, action):
            event=asyncio.Event(); gates[key]=event
            await action()
            await page.wait_for_timeout(650)
            return event
        async def release(key,event):
            del gates[key]; event.set()

        if RECOVERY:
            # Deliberately ignore AbortSignal, as a stalled body or transport can.
            # Neither the hung attempt nor its retry reaches a production API.
            await page.add_init_script('''
              window.fixtureReads=[]; window.fixtureRenders=0; window.blockReads=false; window.fixtureLoadId=Math.random();
              const mode=new URL(location.href).searchParams.get('fixture_fault');
              const realFetch=window.fetch.bind(window);
              window.fetch=async (url,options)=>{
                if(String(url)==='/api/science/render' && mode==='render' && ++window.fixtureRenders===1)
                  return new Response(JSON.stringify({detail:'Synthetic plot render failure'}),{status:503});
                if(String(url).startsWith('/api/t1?')){
                  window.fixtureReads.push({url:String(url),signal:options?.signal});
                  const first=window.fixtureReads.length===1;
                  if(window.blockReads || first && mode==='fetch')return new Promise(()=>{});
                  if(first && mode==='body')return {ok:true,json:()=>new Promise(()=>{})};
                }
                return realFetch(url,options);
              };
              const decode=HTMLImageElement.prototype.decode;
              let firstImage=true;
              HTMLImageElement.prototype.decode=function(){
                if(firstImage && ['image-fail','image-hang'].includes(mode)){
                  firstImage=false;
                  return mode==='image-hang'?new Promise(()=>{}):Promise.reject(new Error('fixture decode failure'));
                }
                return decode.call(this);
              };
            ''')
            for mode in ('fetch','body','image-fail','image-hang'):
                t1_version=0
                await visit('/search?fixture_fault='+mode+'&t0=2026-10-28T00:00:00Z&t1=2026-10-29T00:00:00Z')
                await page.wait_for_function('window.fixtureReads.length===1')
                document_id=await page.evaluate('window.fixtureLoadId')
                plot=page.locator('.plot-surface img')
                if EXPECT_STUCK:
                    await page.clock.fast_forward(37000)
                    await expect(page.get_by_role('button',name='Inspect interval',exact=True)).to_be_disabled()
                    await page.wait_for_timeout(200)
                    assert await plot.count()==0
                    assert await page.evaluate('window.fixtureReads.length')==1
                    checks.append('old build: hung read remains pending after 37 seconds; Inspect disabled; no plot')
                    break
                if mode in ('fetch','body'):
                    await page.clock.fast_forward(31000)
                    await expect(page.get_by_text('Data request timed out',exact=False)).to_be_visible()
                    assert await page.evaluate('window.fixtureReads[0].signal.aborted')
                elif mode=='image-hang':
                    await page.clock.fast_forward(61000)
                    await expect(page.get_by_text('Plot image timed out',exact=False)).to_be_visible()
                else:
                    await expect(page.get_by_text('Plot image could not be decoded',exact=False)).to_be_visible()
                await page.clock.fast_forward(6000)
                await expect(plot).to_have_attribute('src','/api/fixture-plot-0.png')
                assert await page.evaluate('window.fixtureLoadId')==document_id
                assert await page.evaluate('window.fixtureReads.length')==(2 if mode in ('fetch','body') else 1)
                checks.append(mode+': first plot recovers automatically without reload or selection change')

            if not EXPECT_STUCK:
                caption=await page.locator('.plot-surface figcaption').inner_text()
                await page.evaluate('window.blockReads=true')
                await page.get_by_role('button',name='Inspect interval',exact=True).click()
                await page.wait_for_function('window.fixtureReads.length===2')
                await page.clock.fast_forward(31000)
                await expect(page.get_by_text('Data request timed out',exact=False)).to_be_visible()
                assert await plot.get_attribute('src')=='/api/fixture-plot-0.png'
                assert await page.locator('.plot-surface figcaption').inner_text()==caption
                t1_version=1
                await page.evaluate('window.blockReads=false')
                await page.clock.fast_forward(6000)
                await expect(plot).to_have_attribute('src','/api/fixture-plot-1.png')
                checks.append('failed refresh retains complete previous plot, then recovers automatically')
                # Leave a failed interval before its retry. Its loop must stop.
                await page.evaluate('window.blockReads=true')
                await page.get_by_role('button',name='Inspect interval',exact=True).click()
                await page.wait_for_function('window.fixtureReads.length===4')
                await page.clock.fast_forward(31000)
                await expect(page.get_by_text('Data request timed out',exact=False)).to_be_visible()
                await page.locator('.diagnostic-nav').get_by_role('link',name='SNAPs',exact=True).click()
                await expect(page.locator('.snap-spectrum-card')).to_have_count(3)
                await page.clock.fast_forward(60000)
                assert await page.evaluate('window.fixtureReads.length')==4
                checks.append('leaving Search stops retries; SNAPs still loads')
                await visit('/observation?fixture_fault=render')
                await expect(page.get_by_text('Synthetic plot render failure',exact=True)).to_be_visible()
                await page.clock.fast_forward(6000)
                await expect(page.locator('.overview-visibility .overview-image img')).to_have_attribute('src','/api/fixture-plot-1.png')
                assert await page.evaluate('window.fixtureRenders')==2
                checks.append('Overview retries read-only rendering after a transient failure')
            assert not errors,errors
            assert not blocked,blocked
            result=dict(passed=True,fixture_only=True,expected_old_failure=EXPECT_STUCK,checks=checks,errors=errors,blocked_writes=blocked)
            (output/'result.json').write_text(json.dumps(result,indent=2)+'\n')
            print(json.dumps(result,indent=2),flush=True)
            await browser.close()
            return

        await visit('/vis'); await ready()
        plots=page.locator('.array-results')
        old=await plots.inner_html()
        event=await hold('/api/science/array:8',lambda:page.get_by_role('button',name='Refresh',exact=True).click())
        await expect(plots).to_have_attribute('aria-busy','true')
        assert await plots.evaluate('e=>getComputedStyle(e).opacity')=='1'
        assert await plots.evaluate('e=>getComputedStyle(e).pointerEvents')!='none'
        assert await plots.inner_html()==old
        await expect(page.locator('.array-status .refresh-status')).to_have_text('Updating…')
        await page.locator('.antenna-plot .inline-expand').first.click()
        await page.get_by_role('button',name='Zoom in',exact=True).click()
        await release('/api/science/array:8',event); await ready()
        await expect(page.get_by_label('Display zoom')).to_have_text('150%')
        await page.keyboard.press('Escape')
        checks.append('refresh keeps full opacity, clickable plots and zoom')

        await page.get_by_role('button',name='Cross-correlations',exact=True).click(); await ready()
        await expect(page.locator('.array-results-heading')).to_contain_text('Baselines to N01E1')
        old_title=await page.locator('.array-results-heading').inner_text()
        event=await hold('/api/science/array:9',lambda:page.get_by_label('Reference antenna').select_option('9'))
        assert await page.locator('.array-results-heading').inner_text()==old_title
        await page.get_by_label('Reference antenna').select_option('10'); await ready()
        await expect(page.locator('.array-results-heading')).to_contain_text('N03E1')
        await release('/api/science/array:9',event); await page.wait_for_timeout(200)
        await expect(page.locator('.array-results-heading')).to_contain_text('N03E1')
        checks.append('reference identity remains paired; late response cannot replace new reference')
        await page.get_by_role('button',name='All pairs',exact=True).click()
        await expect(page.locator('.pair-dynamics td img')).to_have_count(6)
        matrix_before=await page.locator('.pair-dynamics table').inner_html()
        event=await hold('/api/science/array/pairs',lambda:page.get_by_role('button',name='Phase',exact=True).click())
        assert await page.locator('.pair-dynamics table').inner_html()==matrix_before
        await page.locator('.pair-dynamics td button').first.click()
        await expect(page.get_by_role('dialog')).to_contain_text('|V|')
        await page.keyboard.press('Escape')
        await release('/api/science/array/pairs',event)
        await expect(page.locator('.pair-dynamics')).to_contain_text('Phase (rad)')
        checks.append('upper triangle keeps previous complete matrix and correct zoom labels')

        await visit('/search')
        img=page.locator('.plot-surface img'); await expect(img).to_have_attribute('src','/api/fixture-plot-0.png')
        old_caption=await page.locator('.plot-surface figcaption').inner_text()
        t1_version=1
        event=await hold('/api/fixture-plot-1.png',lambda:page.get_by_role('button',name='Live · rolling 24 h',exact=True).click())
        # Force a different rolling endpoint after the first cached interval.
        await page.clock.fast_forward(301000)
        await page.wait_for_timeout(150)
        assert await img.get_attribute('src')=='/api/fixture-plot-0.png'
        assert await page.locator('.plot-surface figcaption').inner_text()==old_caption
        await page.get_by_role('button',name='Enlarge Search (T1) plots',exact=True).click()
        await page.get_by_role('button',name='Zoom in',exact=True).click()
        await release('/api/fixture-plot-1.png',event)
        await expect(img).to_have_attribute('src','/api/fixture-plot-1.png')
        await expect(page.get_by_label('Display zoom')).to_have_text('150%')
        await expect(page.get_by_role('dialog').locator('img')).to_have_attribute('src','/api/fixture-plot-0.png')
        await page.keyboard.press('Escape')
        t1_version=2; failures.add('/api/fixture-plot-2.png')
        await page.clock.fast_forward(301000)
        await expect(page.get_by_text('Plot image could not be decoded',exact=False)).to_be_visible()
        assert await img.get_attribute('src')=='/api/fixture-plot-1.png'
        failures.clear()
        checks.append('Search commits decoded images and dates together; failed image keeps last plot; open zoom stays pinned')

        await visit('/snaps')
        await expect(page.locator('.snap-spectrum-card')).to_have_count(3)
        await expect(page.locator('.snap-health-badge.ok')).to_have_count(2)
        event=asyncio.Event(); gates['/api/snap-workspace/health']=event
        member_event=asyncio.Event(); gates['/api/snap-workspace/beamforming']=member_event
        await page.clock.fast_forward(31000); await page.wait_for_timeout(150)
        await expect(page.locator('.snap-health-badge.ok')).to_have_count(2)
        await expect(page.locator('.snap-spectrum-card.in-beamforming')).to_have_count(3)
        failures.add('/api/snap-workspace/health')
        await release('/api/snap-workspace/health',event)
        await release('/api/snap-workspace/beamforming',member_event)
        await expect(page.get_by_text('Status refresh failed. Current state is unknown.',exact=True)).to_be_visible()
        await expect(page.locator('.snap-health-badge.ok')).to_have_count(0)
        failures.clear(); await page.clock.fast_forward(31000)
        await expect(page.locator('.snap-health-badge.ok')).to_have_count(2)
        snap_version=1
        event=asyncio.Event(); gates['/api/snap-workspace/spectra']=event
        await page.clock.fast_forward(11000); await page.wait_for_timeout(150)
        await expect(page.locator('.snap-spectrum-card')).to_have_count(3)
        await release('/api/snap-workspace/spectra',event)
        event=asyncio.Event(); gates['/api/snap-workspace/health']=event
        await page.clock.fast_forward(121000); await page.wait_for_timeout(150)
        await expect(page.locator('.snap-health-badge.ok')).to_have_count(0)
        await expect(page.get_by_text('Status refresh is overdue. Current state is unknown.',exact=True)).to_be_visible()
        await release('/api/snap-workspace/health',event)
        checks.append('SNAP refresh keeps health/membership and hourly spectra; failures and hard expiry remove green')

        await visit('/observation')
        preview=page.locator('.overview-visibility')
        await expect(preview.locator('.overview-image img')).to_have_attribute('src','/api/fixture-plot-2.png')
        t1_version=3
        event=await hold('/api/fixture-plot-3.png',lambda:preview.get_by_role('button',name='Phase',exact=True).click())
        await expect(preview.locator('.overview-image img')).to_have_attribute('src','/api/fixture-plot-2.png')
        await preview.get_by_role('button',name='Enlarge Reference baseline dynamic spectrum',exact=True).click()
        await page.get_by_role('button',name='Zoom in',exact=True).click()
        await release('/api/fixture-plot-3.png',event)
        await expect(preview.locator('.overview-image img')).to_have_attribute('src','/api/fixture-plot-3.png')
        await expect(page.get_by_role('dialog').locator('img')).to_have_attribute('src','/api/fixture-plot-2.png')
        await expect(page.get_by_label('Display zoom')).to_have_text('150%')
        await page.keyboard.press('Escape')
        checks.append('Overview replacement decodes off-screen and existing zoom remains open and pinned')

        assert not errors,errors
        assert not blocked,blocked
        result=dict(passed=True,fixture_only=True,checks=checks,errors=errors,blocked_writes=blocked,requests=hits)
        (output/'result.json').write_text(json.dumps(result,indent=2)+'\n')
        print(json.dumps(result,indent=2),flush=True)
        await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--url',default=BASE)
    parser.add_argument('--output',type=Path,default=OUTPUT)
    parser.add_argument('--recovery-only',action='store_true')
    parser.add_argument('--expect-stuck',action='store_true')
    args=parser.parse_args()
    BASE,OUTPUT,RECOVERY,EXPECT_STUCK=args.url,args.output,args.recovery_only,args.expect_stuck
    asyncio.run(main())
