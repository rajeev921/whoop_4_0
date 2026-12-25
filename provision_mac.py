"""Rebuild Strap Lab software without copying credentials or starting a recorder.

prepare creates a new, private installation. After recovering the separate
identity and archive, check validates them locally. bind is optional on a
replacement Mac. Only register contacts Drive and starts login agents.
"""
import argparse
from contextlib import closing
import getpass
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import secrets
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import uuid

import drive_api
import station
import vault


SRC = Path(__file__).resolve().parent
APP = 'app-0.7'
RUNTIMES = (
    ('runtime', '3.14', 'requirements-mac.txt'),
    ('sleep-runtime', '3.12', 'requirements-mac-sleep.txt'),
)
APP_FILES = """
    station.py continuous.py pixel_sync.py pixel_drive.py phone_drive.py drive_grant.py drive_copy.py drive_move.py vault.py vault_service.py
    drive_api.py retention.py live.py monitor.py monitor.html archive.py lab.py
    ble_recorder.py ownership.py history4.py evidence.py sleep_worker.py collector.py
    patterns.py patterns.html insights.js protocol.py logbook.py phone.py pocket.html
    exchange.py localzone.py dashboard.html PROJECT-GOAL.md coach.py coach.html coach.js staging.py
    sleepmodel.py stages.json alarm4.py channels.html NOTICE.md mobile/power_report.py
""".split()
PHONE_FILES = 'bridge.py discover.py outbound.py pair_page.py setup_phone.py'.split()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def tool(name):
    result = shutil.which(name)
    require(result, f'Missing required executable {name}')
    return result


def files(base):
    for name in APP_FILES:
        yield SRC/name, base/APP/name
    for name in PHONE_FILES:
        yield SRC/'mobile'/name, base/'Phone'/name


def verify_software(base):
    for src, dst in files(base):
        require(not dst.is_symlink() and dst.read_bytes() == src.read_bytes(),
                f'Installed source differs from checkout at {dst.name}')
    # Do not let a model framework write settings outside this verification.
    with tempfile.TemporaryDirectory() as work:
        env = dict(os.environ, MPLCONFIGDIR=work, KERAS_HOME=work,
                   TF_CPP_MIN_LOG_LEVEL='2')
        subprocess.run([base/'runtime/bin/python', '-I', '-B', '-c',
                        'import sys; sys.path[:0]=sys.argv[1:]; '
                        'from bleak import BleakClient, BleakScanner; '
                        'import station, bridge, outbound, discover, vault_service, pixel_drive; '
                        'from mobile import power_report',
                        base/APP, base/'Phone'], check=True, env=env)
        subprocess.run([base/'sleep-runtime/bin/python3', '-I', '-B', '-c',
                        'import sleepecg; sleepecg.load_classifier("wrn-gru-mesa", "SleepECG")'],
                       check=True, env=env)
    key, test = secrets.token_bytes(32), secrets.token_bytes(48)
    wire = vault.crypt(base/'Vault', 'seal', key, test)
    require(vault.crypt(base/'Vault', 'open', key, wire) == test,
            'Local encryption self-test failed')


def prepare(base):
    """Use a disposable sibling for builds. Never replace a partial or live tree."""
    require(not os.path.lexists(base), 'Strap Lab is already installed here. Nothing overwritten. See ./setup.sh status')
    uv, swift = tool('uv'), tool('swiftc')
    base.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base.parent, prefix='.strap-build-') as tmp:
        stage = Path(tmp)
        for folder in (APP, APP+'/mobile', 'Vault', 'Phone'):
            (stage/folder).mkdir(mode=0o700)
        for src, dst in files(stage):
            shutil.copyfile(src, dst)
            dst.chmod(0o600)
        subprocess.run([swift, '-O', SRC/'mobile/Seal.swift', '-o', stage/'Vault/seal'],
                       check=True)
        for folder, version, manifest in RUNTIMES:
            path = stage/folder
            python = path/'bin/python'
            subprocess.run([uv, 'venv', '--no-project', '--python', version,
                            '--relocatable', path], check=True)
            subprocess.run([uv, 'pip', 'install', '--python', python, '--strict',
                            '-r', SRC/manifest], check=True)
            subprocess.run([uv, 'pip', 'check', '--python', python], check=True)
        verify_software(stage)
        base.mkdir(mode=0o700)
        for child in list(stage.iterdir()):
            child.rename(base/child.name)
    print('Prepared two isolated runtimes, recorder, Pixel bridge and encryption helper.')
    print('No services started. Next: ./setup.sh strap for a new installation, or RECOVERY.md to restore one.')


def private(path, directory=False):
    require(not path.is_symlink() and (path.is_dir() if directory else path.is_file()),
            f'Missing or linked private item {path.name}')
    info = path.stat()
    require(info.st_uid == os.getuid() and not info.st_mode & 0o077,
            f'Expected owner-only access for {path.name}')


def validate_archive(base, *, phone_started=None):
    private(base, directory=True)
    for name in ('selected-whoop.sha256', 'collection-start', 'strap.sqlite'):
        private(base/name)
    require(not any(os.path.lexists(base/n) for n in ('running.json', 'stop', 'collector.lock')),
            'Expected an offline recovery before first launch')
    pin, since = vault.expected(base)
    require(since <= time.time(), 'Collection start is in the future')
    with closing(sqlite3.connect((base/'strap.sqlite').as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
                and vault.ident(db) == (pin, since), 'Archive integrity or identity mismatch')
        require(not db.execute("""SELECT 1 FROM meta WHERE k='history4'
                   OR k GLOB 'pending_*' LIMIT 1""").fetchone(),
                'Recover with previous history and pending commands quarantined')
        if 'pixel_lease' in vault.tables(db):
            if db.execute('SELECT 1 FROM pixel_lease LIMIT 1').fetchone():
                # Only a checked registration that already loaded the phone
                # bridge could have acquired a new lease before the retry.
                require(phone_started is not None, 'Unexpected old Pixel lease')
                require(not db.execute("""SELECT 1 FROM pixel_lease
                    WHERE slot IS NOT 1 OR updated IS NULL OR updated NOT BETWEEN ? AND ?
                    OR NOT EXISTS (SELECT 1 FROM pixel_sources WHERE source=pixel_lease.source)
                    LIMIT 1""", (phone_started, time.time())).fetchone(),
                    'Unexpected old Pixel lease')
        for table in ('packets', 'history_aux'):
            if table in vault.tables(db):
                require(not db.execute(f"""SELECT 1 FROM {table}
                       WHERE t IS NULL OR received IS NULL OR t<? OR received<? LIMIT 1""",
                        (since, since)).fetchone(), 'Archive contains out-of-bound readings')
        receipts = vault.receipts(db)
        require(receipts, 'Missing verified Drive receipts')
        key = vault.recovery_key(base/'Vault')
        meta = dict(db.execute("""SELECT k,v FROM meta
                         WHERE k IN ('vault_key_check','mac_verified_packet_id')"""))
        require(meta.get('vault_key_check') == vault.key_check(key, receipts[0][1]),
                'Drive recovery key does not match the archive')
        require(meta.get('mac_verified_packet_id') == str(receipts[-1][2]),
                'Unexpected Drive verification boundary')
    station.radio_pin(base, pin)
    return receipts


def validate_phone(root, *, offline_recovery=False):
    private(root, directory=True)
    for name in ('server.pem', 'server.key', 'strap-ca.pem', 'hosts.txt',
                 'paired.sha256', 'signing.p12', 'signing.pass'):
        private(root/name)
        require((root/name).stat().st_size, f'Empty phone file {name}')
    require(re.fullmatch(rb'[a-f0-9]{64}', (root/'paired.sha256').read_bytes()),
            'Missing or invalid phone enrollment')
    names = re.findall(r'^https://([\w-]+\.local):[0-9]+$', (root/'hosts.txt').read_text(),
                       re.MULTILINE | re.ASCII)
    require(len(names) == 1, 'Expected exactly one certificate hostname')
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(root/'server.pem', root/'server.key')
    # An expired certificate must not lock the owner out of archived data.
    # check() and register() always require current validity.
    flags = ['-no_check_time'] if offline_recovery else []
    subprocess.run([tool('openssl'), 'verify', *flags, '-CAfile', root/'strap-ca.pem',
                    '-verify_hostname', names[0], root/'server.pem'], check=True,
                   capture_output=True)


def check(base, *, phone_started=None):
    rows = validate_archive(base, phone_started=phone_started)
    private(base/'Vault', directory=True)
    private(base/'Vault/drive-folders.json')
    folders = json.loads((base/'Vault/drive-folders.json').read_bytes())
    require(all(folders.get(name, {}).get('id') for name in ('Root', 'Mac', 'Pixel')),
            'Incomplete Drive binding')
    validate_phone(base/'Phone')
    verify_software(base)
    print('Local software, paired phone, archive and recovery key checks passed.')
    return rows


def bind(base, confirmed):
    """Accept an owner-supplied UUID. Never search, connect, pair or write to BLE."""
    require(confirmed, 'Confirm the same physical strap with --same-physical-strap')
    path = base/'mac-radio.json'
    require(not os.path.lexists(path), 'Existing local radio binding preserved')
    validate_archive(base)
    value = getpass.getpass('CoreBluetooth UUID of your confirmed strap on this Mac > ').strip()
    require(re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', value)
            and uuid.UUID(value).int, 'Invalid CoreBluetooth UUID')
    radio = hashlib.sha256(value.casefold().encode('ascii')).hexdigest()
    pin, _ = vault.expected(base)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
        json.dump({'archive': pin, 'radio': radio}, stream)
    print('Saved a Mac-local radio selection. The archive identity is unchanged.')


def agents(base):
    python = str(base/'runtime/bin/python')
    def job(suffix, path, *args, **config):
        return dict(Label='local.straplab.'+suffix,
                    ProgramArguments=[python, '-I', '-B', str(base/path), *args],
                    WorkingDirectory=str(base/'Phone' if suffix == 'phone' else base),
                    RunAtLoad=True, ProcessType='Background', **config)

    # Start the recorder last. An interrupted registration can therefore
    # repeat all offline checks before attempting to open a Bluetooth link.
    return [
        job('vault', APP+'/vault_service.py', 'sync', StartInterval=900,
            LowPriorityIO=True, Umask=0o077),
        job('phone', 'Phone/bridge.py', KeepAlive=True, ThrottleInterval=20, Umask=0o077),
        job('recorder', APP+'/station.py', '--worker', KeepAlive={'SuccessfulExit': False},
            ThrottleInterval=90, StandardErrorPath=str(base/'errors.log')),
    ]


def publish_new(path, contents):
    """Publish a complete file exclusively, even if a write fails halfway."""
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(contents)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)


def registration_id(base, specs):
    archive = (base/'strap.sqlite').stat()
    identity = [archive.st_dev, archive.st_ino, *vault.expected(base)]
    return hashlib.sha256(plistlib.dumps([identity, specs])).digest()


def matching_plist(path, job):
    private(path)
    require(path.read_bytes() == plistlib.dumps(job),
            f'Login file differs for {job["Label"]}. Existing registration preserved.')


def loaded(launchctl, domain, path, job):
    state = subprocess.run([launchctl, 'print', domain+'/'+job['Label']], capture_output=True)
    if state.returncode == 113:  # launchctl: service not found
        return False
    state.check_returncode()
    matching_plist(path, job)
    lines = [line.strip() for line in os.fsdecode(state.stdout).splitlines()]
    args = job['ProgramArguments']
    start = lines.index('arguments = {') + 1 if 'arguments = {' in lines else 0
    require(f'path = {path}' in lines and start
            and lines[start:start+len(args)+1] == args + ['}'],
            f'Loaded service differs for {job["Label"]}. Existing registration preserved.')
    return True


def register(*, resume=False, allow_vendor_controls=False):
    """Only for a restored Mac. Never replace a plist, stop a job or register a test path."""
    require(allow_vendor_controls is True, 'Registration requires --allow-vendor-controls')
    base = station.BASE
    launchctl = tool('launchctl')
    domain = f'gui/{os.getuid()}'
    plist_dir = Path.home()/'Library/LaunchAgents'
    require(not plist_dir.is_symlink(), 'Refusing linked LaunchAgents directory')
    specs = agents(base)
    plans = [(plist_dir/(job['Label']+'.plist'), job) for job in specs]
    pending = base/'registration.pending'
    if not resume:
        require(not os.path.lexists(pending),
                'Registration interrupted. See register --resume in RECOVERY.md.')
    for path, job in plans:
        if os.path.lexists(path):
            require(resume, f'Login file already exists for {job["Label"]}')
            matching_plist(path, job)
    if resume:
        private(pending)
        require(pending.read_bytes() == registration_id(base, specs),
                'Pending registration does not match this installation')
    subprocess.run([launchctl, 'print', domain], check=True, capture_output=True)
    active = {job['Label'] for path, job in plans if loaded(launchctl, domain, path, job)}
    require(resume or not active, 'Login service already loaded')
    if len(active) == len(plans):
        # A previous launch succeeded but the final status check was interrupted.
        pending.unlink()
        print('All matching login services are already loaded. No services changed.')
        return
    if not drive_api.scripted(base/'Vault'):
        tool(drive_api.RCLONE)
    started = pending.stat().st_mtime if 'local.straplab.phone' in active else None
    rows = check(base, phone_started=started)
    drive = drive_api.Drive(base/'Vault')
    drive.check()
    current = vault.inventory(drive)
    vault.match_receipts(current, rows)
    require(len(current) == len(rows), 'Drive changed after recovery. Reconcile before starting.')
    plist_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not resume:
        publish_new(pending, registration_id(base, specs))
    # Resume rechecks the same installation before renewing this local choice.
    station.authorize_controls(base)
    for path, spec in plans:
        if spec['Label'] in active:
            print('Already loaded', spec['Label'])
            continue
        if not (resume and os.path.lexists(path)):
            publish_new(path, plistlib.dumps(spec))
        matching_plist(path, spec)
        subprocess.run([launchctl, 'bootstrap', domain, path], check=True)
        subprocess.run([launchctl, 'print', domain+'/'+spec['Label']], check=True,
                       capture_output=True)
        print('Loaded', spec['Label'])
    pending.unlink()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    for action in ('prepare', 'check', 'bind'):
        sub = commands.add_parser(action, allow_abbrev=False)
        sub.add_argument('--base', type=Path, default=station.BASE)
        if action == 'bind':
            sub.add_argument('--same-physical-strap', action='store_true')
    registration = commands.add_parser('register', allow_abbrev=False)
    registration.add_argument(
        '--allow-vendor-controls', action='store_true', required=True,
        help='Allow background strap controls on the selected device. Enrollment '
             'can enable high-rate streams and verified history receipts that '
             'release strap records. The paired phone and Drive jobs also start.')
    registration.add_argument('--resume', action='store_true',
                              help='Finish an interrupted, checked registration only')
    args = parser.parse_args()
    require(sys.platform == 'darwin' and platform.machine() == 'arm64',
            'Use this installer on an Apple Silicon Mac')
    if args.action == 'register':
        register(resume=args.resume, allow_vendor_controls=args.allow_vendor_controls)
    elif args.action == 'bind':
        bind(args.base, args.same_physical_strap)
    elif args.action == 'check':
        check(args.base)
    else:
        prepare(args.base)


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f'Command failed: {Path(error.cmd[0]).name} (exit {error.returncode})')
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as error:
        raise SystemExit('Provisioning stopped. ' + str(error))
