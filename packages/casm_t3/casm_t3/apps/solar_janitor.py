"""Prepare, bind, review and run the isolated solar raw-part janitor.

No command controls observing or the visibility archive. Apply mode requires
both a live-writer binding and a separate explicit arming record.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

from casm_io.site import site_file, site_path

from casm_t3 import solar_janitor as sj

ALARM_REPEAT_S = 3600        # repeat each alarm kind at most hourly
EXPIRY_WARN_S = 6 * 3600     # warn this long before the plan stops cleanup
STOP = ('Stop the dumps by hand: restart the observation with BEAM_DUMP_ENABLED and '
        'INCOH_BEAM_DUMP_ENABLED false (casm-wiki beam-dumps.md). Never delete visibility '
        'or required science data to make room.')


class Alarms:
    """Operator alarms on stderr and in the janitor log; nothing is posted anywhere.

    The janitor cannot stop the raw writers, so a halt or a filling disk must reach a
    person watching the janitor's output. Never raises.
    """
    def __init__(self, janitor=None):
        self.janitor = janitor
        self.sent = {}

    def send(self, kind: str, text: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if now - self.sent.get(kind, -1e18) < ALARM_REPEAT_S:
            return
        self.sent[kind] = now
        print(json.dumps({'alarm': kind, 'text': text}), file=sys.stderr, flush=True)
        try:
            if self.janitor is not None:
                self.janitor.log('ALARM', kind=kind, text=text)
        except OSError:
            pass


def halted_text(plan: dict, error: str) -> str:
    rate = sj.write_rate(plan)
    try:
        fs = os.statvfs(site_path('beam_dir'))
        left = f'the raw disk full in about {fs.f_bavail * fs.f_frsize / rate / 3600:.1f} h'
    except OSError:
        left = 'the raw disk free space unknown'
    return (f'solar janitor HALTED, no further cleanup: {error}. Raw writers continue at '
            f'{rate * 3600 / 1e9:.0f} GB/h; {left}. {STOP}')


def units(utc_start: str) -> dict[str, list[str]]:
    """Unit names carry the observation, so an old observation's worker can finish after a restart."""
    obs = utc_start.replace('-', '').replace(':', '')
    obs = obs[:8] + 'T' + obs[8:]
    return {f'casm-solar-janitor-{obs}': ['sweep', '--apply', '--allow-converted'],
            f'casm-solar-worker-{obs}': ['work']}


def solar_units() -> list[str]:
    r = subprocess.run(['systemctl', '--user', 'list-units', '--plain', '--no-legend', '--all', 'casm-solar-*'],
                       capture_output=True, text=True)
    return [line.split()[0] for line in (r.stdout or '').splitlines() if line.strip()]


def unit_active(unit: str) -> bool:
    return subprocess.run(['systemctl', '--user', 'is-active', '--quiet', unit]).returncode == 0


def dump_writers() -> dict[int, str]:
    """{pid: observation UTC_START} of casm_beam_dump writers into the solar CB/IB dump directories."""
    found = {}
    for pid in sj.own_processes():
        try:
            argv = sj.process_identity(pid)['argv']
        except (OSError, IndexError):
            continue
        if argv and Path(argv[0]).name == 'casm_beam_dump' and '-p' in argv[:-1]:
            target = argv[argv.index('-p') + 1]
            if any(target.startswith(str(r) + '/') for r in sj.source_roots().values()):
                found[pid] = Path(target).name.rsplit('_', 1)[-1].removesuffix('.dat')
    return found


def control(args, plan: dict) -> int:
    """start / stop / status of the two transient user units; work = the converter loop."""
    if args.command == 'status':
        bound = args.state / 'binding.json'
        rows = {'bound_observation': json.loads(sj.safe_read(bound))['utc_start'] if bound.exists() else None}
        for kind in ('receipts', 'transfers', 'cleaned'):
            d = args.state / kind
            rows[kind] = len(list(d.glob('*.json'))) if d.is_dir() else 0
        free = {}
        for name, path in (('raw', site_path('beam_dir')), ('filterbanks', Path(plan['filterbank_root']).parent)):
            try:
                fs = os.statvfs(path); free[name] = round(fs.f_bavail * fs.f_frsize / 1e12, 3)
            except OSError:
                free[name] = None
        writers = dump_writers()
        live = sorted(set(writers.values()))
        if live and rows['bound_observation'] not in live:
            rows['WARNING'] = (f'live writers belong to observation {live}, not the bound one: Medusa restarted. '
                               'Bind the new observation in a new state directory, then start')
        print(json.dumps({'units': {u: 'active' if unit_active(u) else 'inactive' for u in solar_units()},
                          'dump_writers': writers, 'live_observations': live, 'free_TB': free,
                          'jobs': len(plan['jobs']), **rows}))
        return 0
    if args.command == 'stop':
        writers = dump_writers()
        if writers and not args.force:
            raise sj.Refusal(f'Dump writers {writers} still run at {sj.write_rate(plan) * 3600 / 1e9:.0f} GB/h; '
                             'with cleanup stopped the raw disk fills. Stop the dumps first (observation restart with '
                             'BEAM_DUMP_ENABLED and INCOH_BEAM_DUMP_ENABLED false) or pass --force')
        names = solar_units()
        for unit in names:
            subprocess.run(['systemctl', '--user', 'stop', unit], capture_output=True)
        print(json.dumps({'status': 'stopped', 'units': {u: 'active' if unit_active(u) else 'inactive' for u in names},
                          'dump_writers': writers}))
        return 0
    binding = json.loads(sj.safe_read(args.state / 'binding.json'))
    if args.command == 'work':
        from casm_t3 import solar_worker
        lock = os.open(args.state / 'worker.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        sj.regular(os.fstat(lock)); fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        worker = solar_worker.Worker(plan, binding, args.state)
        while True:
            sj.validate_binding(plan, binding, time.time(), check_processes=False,
                                after_end=keep_deleting(args.state, plan, binding))
            print(json.dumps(worker.step()), flush=True)
            if args.once:
                return 0
            time.sleep(args.interval_seconds)
    # start
    import inspect
    from casm_io.filterbank.beam_dump import convert_beam_dump
    if 'sample_range' not in inspect.signature(convert_beam_dump).parameters:
        raise sj.Refusal('casm_io convert_beam_dump has no sample_range; update casm_io first')
    sj.validate_binding(plan, binding, time.time(), after_end=keep_deleting(args.state, plan, binding))
    arm = json.loads(sj.safe_read(args.state / 'armed.json'))
    if (arm.get('plan_sha256') != plan['_sha256'] or arm.get('utc_start') != binding['utc_start']
            or arm.get('allow_converted') is not True):
        raise sj.Refusal('start needs an arming record for this plan and observation made with --allow-converted')
    mine = units(binding['utc_start'])
    running = [u for u in mine if unit_active(u)]
    if running:
        raise sj.Refusal(f'Already running: {running}')
    repo = str(Path(__file__).resolve().parents[2])      # run exactly this checkout's code
    for unit, cmd in mine.items():
        subprocess.run(['systemd-run', '--user', f'--unit={unit}', '--collect',
                        '--property=Nice=10', '--property=IOSchedulingClass=best-effort',
                        '--property=IOSchedulingPriority=7', f'--setenv=PYTHONPATH={repo}', *site_env(),
                        sys.executable, '-m', 'casm_t3.apps.solar_janitor', '--plan', str(args.plan.resolve()),
                        '--state', str(args.state), *cmd], check=True, capture_output=True)
    print(json.dumps({'status': 'started', 'observation': binding['utc_start'],
                      'units': {u: 'active' if unit_active(u) else 'inactive' for u in mine},
                      'logs': 'journalctl --user -u "casm-solar-*"'}))
    return 0


def site_env() -> list[str]:
    """systemd-run options that give a transient unit the caller's site settings.

    A user unit starts from the systemd user environment, not this shell, so the
    site file and any CASM_<KEY> overrides are passed on explicitly. Overrides go
    by name, so systemd-run copies their values and none appear in a command line.
    """
    names = sorted(key for key in os.environ if key.startswith("CASM_") and key != "CASM_SITE_CONFIG")
    return [f"--setenv=CASM_SITE_CONFIG={site_file().resolve()}", *(f"--setenv={name}" for name in names)]


def private_state(path: Path) -> None:
    if not path.is_absolute() or path.resolve()!=path:
        raise sj.Refusal('State must be an absolute nonsymlink path')
    if path.is_relative_to(site_path('voltage_mount')):
        raise sj.Refusal('Keep the small state/log directory off the raw disk')
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    s=path.stat()
    if s.st_uid!=os.getuid() or stat.S_IMODE(s.st_mode)&0o077:
        raise sj.Refusal('State must be owned by this user with mode 0700')
    receipt_dir=path/'receipts'
    if receipt_dir.is_symlink():raise sj.Refusal('Receipt directory cannot be a symlink')
    receipt_dir.mkdir(mode=0o700,exist_ok=True)
    s=receipt_dir.stat()
    if s.st_uid!=os.getuid() or stat.S_IMODE(s.st_mode)&0o077:
        raise sj.Refusal('Receipt directory must be private')


def keep_deleting(state: Path, plan: dict, binding: dict) -> bool:
    """True when this observation and plan were armed with --keep-deleting-after-plan-ends."""
    try:
        arm = json.loads(sj.safe_read(state / 'armed.json'))
    except (OSError, ValueError, sj.Refusal):
        return False
    return (arm.get('keep_deleting_after_plan_ends') is True and arm.get('plan_sha256') == plan['_sha256']
            and arm.get('utc_start') == binding['utc_start'])


def main(argv=None) -> int:
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--plan',type=Path,required=True)
    ap.add_argument('--state',type=Path)
    sub=ap.add_subparsers(dest='command',required=True)
    sub.add_parser('check-plan',help='Validate metadata only; no source scan')
    b=sub.add_parser('bind',help='After restart: inspect live writers and complete parts; does not arm')
    b.add_argument('--utc-start',required=True)
    b.add_argument('--verified-weights-product',required=True,help='Operator attestation from registry/consumer logs')
    a=sub.add_parser('arm',help='Separate approval gate, never starts the janitor')
    a.add_argument('--confirm-observation',required=True)
    a.add_argument('--confirm-plan-sha256',required=True)
    a.add_argument('--allow-converted',action='store_true')
    a.add_argument('--keep-deleting-after-plan-ends',action='store_true',
                   help='Default: after the plan ends, keep deleting raw outside keep windows until stopped')
    a.add_argument('--halt-at-plan-end',action='store_true',
                   help='Stop all cleanup when the plan ends (raw then fills the raw disk until the dumps stop)')
    c=sub.add_parser('certify',help='Readback-verify a converter receipt, separately from the cleanup loop')
    c.add_argument('--draft-receipt',type=Path,required=True)
    s=sub.add_parser('sweep',help='Dry-run by default; does not alter the observation')
    s.add_argument('--apply',action='store_true')
    s.add_argument('--allow-converted',action='store_true')
    s.add_argument('--once',action='store_true')
    s.add_argument('--interval-seconds',type=float,default=60)
    w=sub.add_parser('work',help='Convert finished windows, certify, copy to the archive server, clean local filterbanks')
    w.add_argument('--once',action='store_true')
    w.add_argument('--interval-seconds',type=float,default=60)
    sub.add_parser('start',help='Start the armed janitor and the worker as transient user units')
    st=sub.add_parser('stop',help='Stop both units; refuses while dump writers run unless --force')
    st.add_argument('--force',action='store_true')
    sub.add_parser('status',help='Units, dump writers, free space and progress')
    args=ap.parse_args(argv)
    lock=None;plan=None;alarms=Alarms()
    try:
        plan=sj.load_plan(args.plan)
        if args.command=='check-plan':
            print(json.dumps({'status':'valid_not_armed','plan_sha256':plan['_sha256'],
                  'dump_beams':plan['dump_beams'],'valid_until_utc':plan['valid_until_utc'],
                  'source_directories':{k:str(v) for k,v in sj.source_roots().items()},
                  'visibility_access':'none','job_count':len(plan['jobs'])}))
            return 0
        if args.state is None:raise sj.Refusal('--state is required')
        private_state(args.state)
        if args.command in ('work','start','stop','status'):
            return control(args,plan)
        lock=os.open(args.state/'janitor.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        sj.regular(os.fstat(lock));fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if args.command=='bind':
            binding=sj.bind(plan,args.utc_start,args.verified_weights_product,time.time())
            sj.atomic_json(args.state/'binding.json',binding)
            print(json.dumps({'status':'bound_not_armed','utc_start':args.utc_start,'plan_sha256':plan['_sha256']}))
            return 0
        binding=json.loads(sj.safe_read(args.state/'binding.json'))
        keep=keep_deleting(args.state,plan,binding)
        sj.validate_binding(plan,binding,time.time(),after_end=keep)
        j=sj.Janitor(plan,binding,args.state)
        if args.command=='arm':
            if args.confirm_observation!=binding['utc_start'] or args.confirm_plan_sha256!=plan['_sha256']:
                raise sj.Refusal('Approval confirmation does not match exact observation/plan')
            arm={'schema':1,'plan_sha256':plan['_sha256'],'utc_start':binding['utc_start'],
                 'outside_windows':True,'allow_converted':args.allow_converted,
                 'keep_deleting_after_plan_ends':not args.halt_at_plan_end,'armed_at_unix':time.time()}
            sj.atomic_json(args.state/'armed.json',arm);j.log('armed',authorization=arm)
            print(json.dumps({'status':'armed_not_running','authorization':arm}))
            return 0
        if args.command=='certify':
            # A large readback must not hold the pruning lock. This command
            # only creates a receipt; it never deletes source/output files.
            fcntl.flock(lock,fcntl.LOCK_UN);os.close(lock);lock=None
            receipt=json.loads(sj.safe_read(args.draft_receipt))
            sj.validate_binding(plan,binding,time.time(),after_end=keep)
            job=sj.certify_receipt(plan,binding,args.state,receipt)
            j.log('conversion_certified',job_id=job['id'],output=receipt['output'])
            print(json.dumps({'status':'conversion_certified','job_id':job['id']}))
            return 0
        if not 1<=args.interval_seconds<=60:raise sj.Refusal('Sweep interval must be 1..60 seconds')
        def check_armed():
            if not args.apply:return
            arm=json.loads(sj.safe_read(args.state/'armed.json'))
            if (arm.get('schema')!=1 or arm.get('plan_sha256')!=plan['_sha256'] or
                arm.get('utc_start')!=binding['utc_start'] or arm.get('outside_windows') is not True or
                (args.allow_converted and arm.get('allow_converted') is not True)):
                raise sj.Refusal('Apply mode requires a matching explicit arming record')
        # Recheck arming immediately before each unlink, not just each sweep.
        alarms.janitor=j
        while True:
            check_armed()
            summary=j.sweep(apply=args.apply,allow_converted=args.allow_converted,authorize=check_armed,
                            keep_deleting_after_end=keep)
            print(json.dumps(summary),flush=True)
            now=time.time()
            if summary['low_space']:
                alarms.send('low_space',f"solar janitor: the raw disk {summary['free_bytes']/1e12:.2f} TB free, "
                            f"{summary['hours_to_full_if_halted']} h of raw writing left. {STOP}",now)
            if plan['_end']-now<EXPIRY_WARN_S and keep:
                alarms.send('expiry',f"solar janitor: plan ends {plan['valid_until_utc']}; armed to keep "
                            f"deleting raw outside keep windows after that, until stopped. New windows need a "
                            f"new plan.",now)
            elif plan['_end']-now<EXPIRY_WARN_S:
                alarms.send('expiry',f"solar janitor: plan expires {plan['valid_until_utc']} "
                            f"({(plan['_end']-now)/3600:.1f} h). After expiry cleanup stops and the raw disk fills in "
                            f"about {summary['hours_to_full_if_halted']} h. Renew the plan or stop the dumps "
                            f"before then. {STOP}",now)
            if args.once:return 0
            time.sleep(args.interval_seconds)
    except (OSError,ValueError,KeyError,TypeError,sj.Refusal) as exc:
        print(json.dumps({'status':'REFUSED_NO_FURTHER_DELETION','error':str(exc)}),file=sys.stderr,flush=True)
        if args.command in ('sweep','work') and plan is not None:
            alarms.send('halt',halted_text(plan,f'{args.command}: {exc}'))
        return 2
    finally:
        if lock is not None:os.close(lock)


if __name__=='__main__':
    raise SystemExit(main())
