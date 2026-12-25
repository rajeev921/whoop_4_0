"""Install or manage the user's local collector. Uses existing Python and Bleak only."""
import argparse,asyncio,fcntl,json,os,plistlib,re,secrets,shutil,signal,subprocess,sys,sysconfig,threading,time,venv
from pathlib import Path
from contextlib import suppress
SRC=Path(__file__).resolve().parent
sys.path.insert(0,str(SRC))
import archive,continuous,lab,ownership,pixel_sync
from ownership import controls_allowed

HOME=Path.home()
OLD=HOME/'Downloads'/'Strap-Check'
BASE=HOME/'Library'/'Application Support'/'Strap Lab'
LABEL='local.straplab.recorder'
AGENT=HOME/'Library'/'LaunchAgents'/(LABEL+'.plist')
DOMAIN='gui/'+str(os.getuid())
LIVE=BASE/'running.json'
STOP=BASE/'stop'
PYTHON=BASE/'runtime'/'bin'/'python'
APP=BASE/'app-0.7'
PIN=BASE/'selected-whoop.sha256'
LOCK=BASE/'collector.lock'
DB=BASE/'strap.sqlite'

def atomic(path,data):
    temp=path.with_name(path.name+'.tmp-'+secrets.token_hex(4))
    with temp.open('xb') as f:
        f.write(data)
    temp.replace(path)

def locked():
    with LOCK.open('a') as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def radio_pin(base, archive_pin):
    """A replacement Mac can assign a new CoreBluetooth UUID to the same strap."""
    path = base / 'mac-radio.json'
    if not os.path.lexists(path):
        return archive_pin
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError('Unsafe local radio binding')
    binding = json.loads(path.read_text())
    if (not isinstance(binding, dict) or binding.get('archive') != archive_pin
            or not isinstance(binding.get('radio'), str)
            or not re.fullmatch('[a-f0-9]{64}', binding['radio'])):
        raise ValueError('Local radio binding does not match the archive')
    return binding['radio']

def authorize_controls(base):
    """Grant background controls only for this archive and collection start."""
    pin = (base/'selected-whoop.sha256').read_text().strip()
    start = ownership.authorized_start(float((base/'collection-start').read_text()))
    if not re.fullmatch('[a-f0-9]{64}', pin):
        raise ValueError('Invalid strap selection')
    atomic(base/'vendor-controls.json', json.dumps([pin, start]).encode())


def install():
    if not (BASE/'collection-start').is_file():
        raise SystemExit('Missing collection start. Use the standalone recorder or restore enrollment.')
    start = ownership.authorized_start(float((BASE/'collection-start').read_text()))
    if not PIN.exists():
        if not (OLD/PIN.name).exists():
            raise SystemExit('Missing the saved strap selection in Downloads/Strap-Check. Restore that folder from your first run.')
        value=(OLD/PIN.name).read_text().strip()
        if not re.fullmatch('[a-f0-9]{64}',value):
            raise SystemExit('Invalid strap selection. No connection attempted.')
        atomic(PIN,value.encode())
    pin=PIN.read_text().strip()
    if not PYTHON.exists():
        venv.EnvBuilder(with_pip=False,symlinks=True).create(BASE/'runtime')
    site=Path(subprocess.check_output([str(PYTHON),'-I','-c',"import sysconfig;print(sysconfig.get_path('purelib'))"],text=True).strip())
    origin=Path(sysconfig.get_path('purelib'))
    if site.resolve()!=origin.resolve():
        if sys.prefix==sys.base_prefix:
            raise SystemExit('Start from the isolated Strap-Check environment.')
        shutil.copytree(origin,site,dirs_exist_ok=True,ignore=shutil.ignore_patterns('pip','pip-*','__pycache__'))
    subprocess.run([str(PYTHON),'-I','-c','from bleak import BleakClient,BleakScanner'],check=True)
    APP.mkdir(exist_ok=True)
    (APP/'mobile').mkdir(exist_ok=True)
    atomic(APP/'mobile/power_report.py', (SRC/'mobile/power_report.py').read_bytes())
    for name in ('station.py','continuous.py','pixel_sync.py','pixel_drive.py','phone_drive.py','drive_grant.py','drive_copy.py','drive_move.py','vault.py','vault_service.py','drive_api.py','retention.py',
                 'live.py','monitor.py','monitor.html','archive.py','lab.py','ble_recorder.py','ownership.py','history4.py','evidence.py','sleep_worker.py',
                 'collector.py','patterns.py','patterns.html','insights.js','protocol.py','logbook.py','phone.py',
                 'pocket.html','exchange.py','localzone.py','dashboard.html','PROJECT-GOAL.md',
                 'coach.py','coach.html','coach.js','staging.py','sleepmodel.py','stages.json','alarm4.py','NOTICE.md'):
        atomic(APP/name,(SRC/name).read_bytes())
    db=archive.Archive(DB,pin,pinned=True,compact=True)
    try:
        if db.since is None:
            ownership.initialize(db.db, start)
        elif db.since != start:
            raise SystemExit('Collection boundary mismatch')
    finally:
        db.close()

def command():
    return [str(PYTHON),'-I','-B',str(APP/'station.py'),'--worker']

def login_spec():
    return dict(Label=LABEL,ProgramArguments=command(),RunAtLoad=True,KeepAlive={'SuccessfulExit':False},
                WorkingDirectory=str(BASE),ThrottleInterval=90,ProcessType='Standard',
                StandardErrorPath=str(BASE/'errors.log'))

def unregister():
    if AGENT.exists():
        if plistlib.loads(AGENT.read_bytes()).get('ProgramArguments')!=command():
            raise SystemExit('Unrecognized launch agent. Left unchanged.')
        subprocess.run(['/bin/launchctl','bootout',DOMAIN,str(AGENT)],check=False,capture_output=True)
        AGENT.unlink()

def stop():
    STOP.touch()
    unregister()
    for _ in range(90):
        if not locked():
            print('Stopped. Local data retained.')
            return
        time.sleep(.25)
    raise SystemExit('Collector is still shutting down.')


async def update_sleep(store, status):
    runtime = BASE/'sleep-runtime'/'bin'/'python3'
    if not runtime.is_file():
        status['sleepStatus'] = 'Model unavailable'
        return
    while True:
        try:
            # Keep numerical work off the BLE loop. This child only reads the DB.
            job = await asyncio.to_thread(
                subprocess.run, [str(runtime), '-I', '-B', str(APP/'sleep_worker.py'), str(DB)],
                capture_output=True, check=True, timeout=100, text=True)
            data = json.loads(job.stdout)
            with store.db:
                store.db.execute("INSERT OR REPLACE INTO meta VALUES ('sleep_estimate',?)",
                                 (json.dumps(data,allow_nan=False),))
            status['sleepStatus'] = 'Estimate available' if data['stages'] else 'Waiting for night RR'
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
            status['sleepStatus'] = 'Unavailable · ' + type(exc).__name__
        await asyncio.sleep(900)


def diagnostic(status):
    keys = ('state','version','firmware','connections','drops','invalid','peakQueue',
            'raw','pulseTransport','transportTailBytes','historyStatus','historyProgress',
            'recoveryRetries','sleepStatus')
    row = {k:status[k] for k in keys if k in status}
    row['time'] = int(time.time())
    try:
        with (BASE/'recorder-trace.jsonl').open('a') as log:
            log.write(json.dumps(row)+'\n')
    except OSError:
        status['traceError'] = True


async def worker():
    with LOCK.open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if STOP.exists():
            return
        pin=PIN.read_text().strip()
        try:
            start = ownership.authorized_start(float((BASE/'collection-start').read_text()))
        except (OSError, ValueError) as exc:
            raise SystemExit('Missing or invalid collection start. Recording stopped.') from exc
        store=archive.Archive(DB,pin,pinned=True,compact=True)
        if store.since != start:
            store.close()
            raise SystemExit('Missing or inconsistent collection start. Recording stopped.')
        controls = controls_allowed(BASE, pin, store.since)
        status={'station':True, 'version':'1.0', 'vendorControls':controls}
        handoff = pixel_sync.Handoff(store.db)
        recorder=continuous.Recorder(store,radio_pin(BASE,pin),status,raw=controls,
                                     handoff=handoff)
        token=secrets.token_urlsafe(32)
        server=lab.server(DB,status,0,token,feed=recorder.feed,alarm=recorder.alarm if controls else None)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        loop=asyncio.get_running_loop()
        done=asyncio.Event()
        for sig in (signal.SIGINT,signal.SIGTERM):
            loop.add_signal_handler(sig,done.set)
        job=asyncio.create_task(recorder.run())
        staging = asyncio.create_task(update_sleep(store, status))
        try:
            atomic(LIVE,json.dumps(dict(port=server.server_port,token=token)).encode())
            next_trace = 0
            previous = None
            while not done.is_set() and not STOP.exists():
                change = (status['state'],status.get('historyStatus'))
                if time.monotonic() >= next_trace or previous != change:
                    diagnostic(status)
                    previous = change
                    next_trace = time.monotonic()+60
                if job.done():
                    await job
                    break
                await asyncio.sleep(.5)
        finally:
            LIVE.unlink(missing_ok=True)
            staging.cancel()
            job.cancel()
            try:
                with suppress(asyncio.CancelledError):
                    await staging
                with suppress(asyncio.CancelledError):
                    await job
            finally:
                server.shutdown()
                server.server_close()
                store.close()

def launch(login):
    STOP.unlink(missing_ok=True)
    LIVE.unlink(missing_ok=True)
    unregister()
    if login:
        AGENT.parent.mkdir(parents=True,exist_ok=True)
        atomic(AGENT,plistlib.dumps(login_spec()))
        if subprocess.run(['/bin/launchctl','bootstrap',DOMAIN,str(AGENT)]).returncode==0:
            return
        AGENT.unlink(missing_ok=True)
        print('Login registration failed. Starting for this session.')
    with (BASE/'errors.log').open('ab') as log:
        subprocess.Popen(command(),cwd=BASE,start_new_session=True,stdin=subprocess.DEVNULL,stdout=log,stderr=log)

def show():
    for _ in range(80):
        if locked() and LIVE.exists():
            info=json.loads(LIVE.read_text())
            url='http://127.0.0.1:'+str(int(info['port']))+'/monitor#'+info['token']
            subprocess.run(['/usr/bin/open',url],check=True)
            print('Dashboard opened. Use the same command to reopen it.')
            return
        time.sleep(.25)
    raise SystemExit('No running collector found. Check Bluetooth permission and '+str(BASE/'errors.log'))

def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(allow_abbrev=False)
    opts=parser.add_mutually_exclusive_group()
    for flag in ('login','stop','worker','standard'):
        opts.add_argument('--'+flag,action='store_true')
    opts.add_argument('--full',action='store_true',
                      help='Authorize background vendor stream controls and enrolled history operations for the selected strap')
    args=parser.parse_args()
    BASE.mkdir(parents=True,exist_ok=True,mode=0o700)
    if args.worker:
        return asyncio.run(worker())
    if sys.platform!='darwin':
        raise SystemExit('Use this manager on your Mac.')
    if args.stop:
        return stop()
    login=args.login or AGENT.exists()
    if args.standard or args.full or (args.login and not AGENT.exists()):
        stop()
    if args.standard:
        (BASE/'standard-only').touch()
        (BASE/'vendor-controls.json').unlink(missing_ok=True)
    if args.full:
        authorize_controls(BASE)
        (BASE/'standard-only').unlink(missing_ok=True)
    if not locked():
        install()
        launch(login)
    show()
if __name__=='__main__':
    main()
