"""Export an approved-model proposal for review. Does not bind or arm cleanup.

Run after independent response validation. This is a format adapter, not a
solar ephemeris/beam-response calculator. All dates are explicit inputs.
"""
import argparse
import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from casm_io.site import site_path

from casm_t3.solar_janitor import atomic_json, load_plan


def iso(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat().replace('+00:00','Z')


def prepare(source, horizon, destination, bind_start, bind_end):
    validated=json.loads(source.read_text());v=validated['horizons'][horizon]
    if v['minimum_response']<.25:raise ValueError('Response floor below requirement')
    tz=ZoneInfo('America/Los_Angeles');days=v['days'];jobs=[]
    destination.mkdir(parents=True,exist_ok=True)
    for day in days:
        noon=(day['start_unix']+day['end_unix'])/2;rows=[]
        hs={h['from']:h for h in day['handovers']}
        for w in day['windows']+[{'beam':'IB','start':day['ib_unix'][0],'end':day['ib_unix'][1]}]:
            b=w['beam'];a,z=w['start'],w['end'];ka,kz=a,z
            if b!='IB':
                morning=(a+z)/2<noon
                ka-=300 if morning else 900;kz+=900 if morning else 300
            label='IB' if b=='IB' else f'CB_{b:04d}'
            job={'id':day['date'].replace('-','')+'_'+label,'beam':b,'local_date':day['date'],
                 'keep_start_utc':iso(ka),'keep_end_utc':iso(kz)}
            jobs.append(job)
            row={'beam':label,'status':'PROPOSAL_NOT_RECORDED','local_timezone':'America/Los_Angeles',
                 'local_abbreviation':datetime.fromtimestamp(a,tz).tzname()}
            for key,t in [('nominal_start',a),('nominal_end',z),('keep_start',ka),('keep_end',kz),
                          ('handover',hs[b]['utc_unix'] if b in hs else None)]:
                row[key+'_utc']=iso(t) if t is not None else ''
                row[key+'_local']=datetime.fromtimestamp(t,tz).isoformat() if t is not None else ''
            row['handover_to']=f"CB_{hs[b]['to']:04d}" if b in hs else ''
            row['alt_deg']=w.get('alt_deg','');row['az_deg']=w.get('az_deg','')
            row['predicted_peak_response']=w.get('peak','')
            rows.append(row)
        out=destination/day['date']/'manifests';out.mkdir(parents=True,exist_ok=True)
        # Never overwrite an approved or archived schedule on a re-run.
        with (out/'beam_schedule.csv').open('x',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
        atomic_json(out/'beam_schedule.json',{'schema':1,'local_date':day['date'],'weights_product':validated['product_id'],
            'status':'PROPOSAL_NOT_RECORDED','coverage':'CB Sun altitude >=25deg; IB dawn-dusk with +/-15min guards.',
            'nominal_vs_keep':'Nominal windows have 5min handoffs. Keep windows add asymmetric 5/15min timing guards. These are predictions, not measured or acquired coverage.',
            'rows':rows})
    start=datetime.fromisoformat(days[0]['date']).replace(tzinfo=tz)
    stop=datetime.fromisoformat(days[-1]['date']).replace(tzinfo=tz)+timedelta(days=1)
    plan={'schema':1,'kind':'solar_raw_janitor','approval_status':'pending_operator_review',
          'weights_product':validated['product_id'],'dump_beams':v['fixed_beams'],
          'valid_from_utc':iso(start.timestamp()),'valid_until_utc':iso(stop.timestamp()),
          'bind_utc_start_range':[bind_start,bind_end],'settle_seconds':60,'protect_newest':3,
          'hard_free_GB':300,'warning_free_GB':750,'filterbank_root':str(site_path('solar_filterbanks')),
          'science_domain':'CB Sun altitude >=25 degrees; IB geometric horizon +/-15min.',
          'response_evidence':str(source),'minimum_modeled_band_mean_power':v['minimum_response'],
          'automatic_renewal':False,'jobs':jobs,
          'limitations':['No conversion/transfer worker is launched by this plan.',
                         'No writer-inhibit mechanism is supplied by the janitor. Low-space alarms do not enforce the 300GB floor.',
                         'No observation/weights changes while armed. Rebind after any restart or changed plan.',
                         'No visibility or candidate tree is a cleanup target.']}
    atomic_json(destination/'plan.json',plan)
    checked=load_plan(destination/'plan.json')
    settings={'status':'PROPOSED_ONLY_DO_NOT_APPLY_WITHOUT_APPROVAL',
              'BEAM_DUMP_LIST':','.join(map(str,v['fixed_beams']))}
    for prefix in ['BEAM_DUMP','INCOH_BEAM_DUMP']:
        settings.update({prefix+'_ENABLED':True,prefix+'_DOWNSAMP':1,prefix+'_SAMPS_PER_DUMP':512,
                         prefix+'_DUMPS_PER_FILE':512,prefix+'_OUT_NBIT':32})
    atomic_json(destination/'recording-settings.json',settings)
    print(json.dumps({'plan':str(destination/'plan.json'),'plan_sha256':checked['_sha256'],
                      'beams':v['fixed_beams'],'status':'prepared_not_bound_not_armed'}))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--validated-plan',type=Path,required=True)
    p.add_argument('--horizon',required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--bind-start-utc',required=True)
    p.add_argument('--bind-end-utc',required=True)
    a=p.parse_args()
    prepare(a.validated_plan,a.horizon,a.out,a.bind_start_utc,a.bind_end_utc)
