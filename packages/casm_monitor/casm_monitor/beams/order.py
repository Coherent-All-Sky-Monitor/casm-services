"""Display metadata only. Solar schedules remain owned by the recording service."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from zoneinfo import ZoneInfo
import numpy as np
from .cache import key
from .solar import predict_today


def current_sun(now):
    """Cached display coordinates using the existing OVRO registry helper."""
    try:
        from astropy.utils import iers
        from casm_t2.weights_registry import sun_altaz
        with iers.conf.set_temp('auto_download',False), iers.conf.set_temp('auto_max_age',None):
            alt,az=sun_altaz(datetime.fromtimestamp(now,timezone.utc))
        return dict(checked=now,alt_deg=alt,az_deg=az)
    except (OSError,ValueError,ImportError):
        return None


def order_series(cfg, snapshots, now):
    day = datetime.fromtimestamp(now,ZoneInfo('America/Los_Angeles')).date().isoformat()
    plans = {}
    for p in cfg.campaign_root.glob('*/**/plan.json'):
        try:
            raw=p.read_bytes(); plans[hashlib.sha256(raw).hexdigest()]=json.loads(raw)
        except (OSError,ValueError):
            continue
    bound = {}
    for p in cfg.campaign_root.glob('*/state-*/binding.json'):
        try:
            b=json.loads(p.read_text()); match=plans.get(b['plan_sha256'])
            if match and match.get('weights_product')==b.get('weights_product'):
                bound[b['utc_start']]=match
        except (OSError,ValueError,KeyError):
            continue
    out={}
    try:
        from casm_t2.weights_registry import Registry
        registry=Registry(cfg.registry_root)
    except (OSError,ImportError):
        registry=None
    products={}; prediction_products={}
    for host,snap in snapshots.items():
        for writer in snap.get('writers',[]):
            h=writer.get('header')
            if not h: continue
            obs=datetime.strptime(h['observation'],'%Y-%m-%d-%H:%M:%S').replace(tzinfo=timezone.utc)
            epoch=float(h.get('t0',obs.timestamp()))
            if epoch not in products:
                try:
                    products[epoch]=registry.product_at(datetime.fromtimestamp(epoch,timezone.utc))[0] if registry else None
                except (OSError,ValueError,KeyError):
                    products[epoch]=None
            product=products[epoch]
            plan=bound.get(h['observation'],{})
            jobs=plan.get('jobs',[])
            for beam in h['beams']:
                ident=key(host,h['observation'],h['family'],beam)
                matching=[j for j in jobs if j.get('local_date')==day and j.get('beam')==beam]
                window=[matching[0]['keep_start_utc'],matching[-1]['keep_end_utc']] if matching else None
                out[ident]=dict(beam=str(beam),host=host,observation=h['observation'],family=h['family'],
                               window=window,sort_time=None,order_basis=None,latest_mtime=writer.get('latest_mtime'),
                               solar_passages=[],dt=h['dt'],frequency=[h['fch1'],h['fch1']+(h['channels']-1)*h['foff']])
                if beam!='IB' and product:
                    try:
                        a,z=float(product['alt_deg'][int(beam)]),float(product['az_deg'][int(beam)])
                        if np.isfinite(a+z) and -90<=a<=90 and 0<=z<=360:
                            out[ident].update(alt_deg=a,az_deg=z,pointing_at=epoch,pointing_product=product['product_id'])
                            prediction_products[product['product_id']]=product
                    except (KeyError,IndexError,TypeError,ValueError):
                        pass
                if window:
                    out[ident]['sort_time']=sum(datetime.fromisoformat(s.replace('Z','+00:00')).timestamp() for s in window)/2
                    out[ident]['order_basis']='solar keep-window order'
    # Predict every dumped CB on today's date, including beams omitted by the
    # retention planner. Selected handoff intervals do not define solar transits.
    for product_id,product in prediction_products.items():
        members=[v for v in out.values() if v.get('pointing_product')==product_id]
        try:
            predictions=predict_today(cfg,product,[v['beam'] for v in members],day)
            for v in members:
                v.update(predictions.get(v['beam'],{}))
                if v['solar_passages']:
                    v['sort_time']=v['solar_passages'][0]['peak']
                    v['order_basis']='current-day array-factor Sun peak'
        except (OSError,ValueError,KeyError,IndexError,ImportError):
            pass  # unavailable is safer than yesterday's or a retention window
    # If neither the model nor schedule supplies an order, closest pointing to
    # the daytime Sun supplies display order, never a transit or keep window.
    missing=[(k,v) for k,v in out.items() if v['beam']!='IB' and v['sort_time'] is None and v.get('alt_deg') is not None]
    if missing:
        try:
            from casm_t2.weights_registry import OVRO_LAT_DEG, OVRO_LON_DEG, OVRO_ALT_M
            from astropy.coordinates import EarthLocation, AltAz, get_sun
            from astropy.time import Time
            from astropy.utils import iers
            import astropy.units as u
            iers.conf.auto_download=False
            iers.conf.auto_max_age=None  # coarse display order, never a retention certificate
            start=datetime.fromisoformat(day).replace(tzinfo=ZoneInfo('America/Los_Angeles'))
            times=np.arange(start.timestamp(),(start+timedelta(days=1)).timestamp(),120)
            loc=EarthLocation(lat=OVRO_LAT_DEG*u.deg,lon=OVRO_LON_DEG*u.deg,height=OVRO_ALT_M*u.m)
            sun=get_sun(Time(times,format='unix')).transform_to(AltAz(obstime=Time(times,format='unix'),location=loc))
            alt,az=np.deg2rad(sun.alt.deg),np.deg2rad(sun.az.deg)
            for ident,v in missing:
                a,z=np.deg2rad([v['alt_deg'],v['az_deg']])
                separation=np.sin(alt)*np.sin(a)+np.cos(alt)*np.cos(a)*np.cos(az-z)
                separation[alt<0]=-np.inf
                v['sort_time']=float(times[np.argmax(separation)])
                v['order_basis']='nearest daytime Sun pointing (order only)'
        except (OSError,ValueError,KeyError,IndexError,ImportError):
            pass
    return out
