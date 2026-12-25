"""Guided setup of a new Strap Lab installation, for your own strap.

    ./setup.sh           prepare the software (first)
    ./setup.sh strap     choose your strap and the start of your recordings
    ./setup.sh phone     build your own Android app
    ./setup.sh start     start the Mac recorder and the phone link
    ./setup.sh pair      show the installer and the pairing code
    ./setup.sh drive     connect your Google Drive for encrypted backups
    ./setup.sh history   also read what the strap saved while nothing was connected
    ./setup.sh status    show what is done and what comes next
    ./setup.sh update    after git pull, bring the Mac and the app to the new version

Every step can be repeated. None replaces a strap selection, key, certificate,
app or archive that exists. To move an existing installation see RECOVERY.md.
"""
import argparse
import asyncio
from contextlib import closing
from datetime import date, datetime
import fcntl
import json
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

import archive
import ble_recorder
import continuous
import drive_api
import drive_grant
import localzone
import ownership
import phone_drive
import provision_mac as mac
import recover
import station
import vault
import vault_service

SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC/'mobile'))

IDENTITY = ('collection-start', 'strap.sqlite', 'selected-whoop.sha256')
CONTROLS = """
Full mode lets this Mac send proprietary commands to your strap in the background.
They switch the motion and optical streams on and off and read charge and firmware.
That costs strap battery and can interrupt another app that uses the strap.
Standard mode only listens to Bluetooth heart rate and battery."""
HISTORY = """
The strap keeps readings from times when nothing was connected. Strap Lab can read
them, but it must confirm each batch, and the strap may then discard its copy.
Another app, such as the maker's, will not get those readings afterwards.
Each batch is first saved here and read back. Only firmware 41.17.4.0 is supported."""
SCRIPT = """
Backups go to a private folder in your own Google Drive, through a small script
in your own Google account. No Google Cloud project is needed.

 1. Open https://script.google.com with the Google account you want to use and
    create a new project.
 2. Project Settings: turn on "Show appsscript.json manifest file in editor".
 3. Replace both files with mobile/drive/Code.gs and mobile/drive/appsscript.json.
 4. In Code.gs change the line  const MAC = '';  to

    const MAC = '{fingerprint}';

    This is a fingerprint and no secret. It lets only this Mac use the folder.
 5. Deploy > New deployment > Web app. Execute as: Me. Who has access: Anyone.
    Allow the requested access. It covers only files the script itself creates.
 6. Copy the web app address ending in /exec and run right away

    ./setup.sh drive ADDRESS
"""


def say(*text):
    print(*text, flush=True)


def ask(question):
    return input(question + ' > ').strip()


def agree(question):
    return ask(question + ' Type yes to agree').casefold() == 'yes'


def prepared(base):
    mac.require((base/mac.APP/'station.py').is_file() and (base/'runtime/bin/python').exists(),
                'Run ./setup.sh first')


def chosen(base):
    return all((base/name).is_file() for name in IDENTITY)


def vacant(base):
    there = [name for name in IDENTITY if os.path.lexists(base/name)]
    mac.require(len(there) < len(IDENTITY), 'This installation already has a strap. Nothing changed')
    mac.require(not there, 'Setup was interrupted before or a file is missing. Found only ' + ', '.join(there)
                + f' in {base}. Without recordings of your own there, move them away and repeat')


def selected(base):
    prepared(base)
    mac.require(chosen(base), 'Choose your strap first with ./setup.sh strap')
    return vault.expected(base)


def readonly(base):
    return closing(sqlite3.connect((base/'strap.sqlite').as_uri() + '?mode=ro', uri=True))


# Strap

async def nearby(seconds):
    _, scanner = ble_recorder.bleak_api()
    hits = await scanner.discover(timeout=seconds, return_adv=True)
    rows = []
    for device, adv in hits.values():
        name = adv.local_name or device.name or ''
        if 'whoop' in name.casefold() or any(u.lower().startswith('61080001-') for u in adv.service_uuids):
            rows.append((adv.rssi, name or '(unnamed)', device))
    return sorted(rows, key=lambda row: row[0], reverse=True)


def parse_start(text, now):
    """A date is the start of that day here. Empty means from now on."""
    if not text:
        return float(int(now))
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise ValueError('Write the date as YYYY-MM-DD') from None
    return ownership.authorized_start(datetime(day.year, day.month, day.day, tzinfo=localzone.ZONE).timestamp())


def enroll(base, pin, start):
    """Create the empty archive aside, then publish it. The selection comes last."""
    vacant(base)
    with tempfile.TemporaryDirectory(dir=base, prefix='.enroll-') as folder:
        work = Path(folder)
        store = archive.Archive(work/'strap.sqlite', pin, pinned=True, compact=True)
        try:
            ownership.initialize(store.db, start)
        finally:
            store.close()
        with closing(sqlite3.connect(work/'strap.sqlite')) as db:
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        (work/'collection-start').write_text(str(start))
        (work/'selected-whoop.sha256').write_text(pin)
        for name in IDENTITY:
            (work/name).chmod(0o600)
            os.link(work/name, base/name)


def strap(base, *, seconds=12):
    prepared(base)
    vacant(base)
    say('Wear the charged strap, close other apps that use it and keep other straps away.')
    say('Searching. macOS may ask for Bluetooth access.')
    rows = asyncio.run(nearby(seconds))
    mac.require(rows, 'No strap found. Wear it, turn Bluetooth off on phones that use it and repeat')
    for i, (rssi, name, _) in enumerate(rows, 1):
        say(f'  {i}  {name}  signal {rssi} dBm')
    choice = ask('Number of your own strap')
    mac.require(choice.isascii() and choice.isdigit() and 1 <= int(choice) <= len(rows), 'No strap chosen')
    _, name, device = rows[int(choice) - 1]
    mac.require(agree(f'Is {name} yours, and may Strap Lab record it?'), 'No strap chosen')
    say('\nReadings before the start date are never stored. It cannot be changed later.')
    say('Choose the day since when only you have worn this strap. To read what the strap')
    say('already saved, the date must be before its oldest saved reading.')
    start = parse_start(ask('Start date YYYY-MM-DD, or Enter for now'), time.time())
    enroll(base, continuous.identity(device), start)
    say('Saved. Recording has not started.')


# Phone app

def tools():
    missing = [t for t in ('java', 'javac', 'keytool', 'openssl', 'gradle') if not shutil.which(t)]
    # macOS has stand-ins for java and an older LibreSSL under the same names.
    for name, args, text in (('java', ['-version'], ''), ('openssl', ['version'], 'OpenSSL 3')):
        if name not in missing:
            found = subprocess.run([shutil.which(name), *args], capture_output=True, text=True)
            if found.returncode or text not in found.stdout:
                missing.append(name)
    mac.require(not missing, 'Missing ' + ', '.join(missing) + '. Repeat step 1 of INSTALL.md in this window')


def phone(base, *, archives=None):
    selected(base)
    import rebuild
    root = base/'Phone'
    made = [name for name in rebuild.SIGNING + rebuild.TLS if os.path.lexists(root/name)]
    mac.require(not made, 'Your app keys already exist. Update the app with mobile/rebuild.py, see ANDROID-REBUILD.md')
    tools()
    say('Building your own signed app. The first build downloads the Android tools and takes several minutes.')
    # The builder refuses to write inside the installation. Links need the same disk.
    with tempfile.TemporaryDirectory(dir=base.parent, prefix='.strap-phone-') as folder:
        output = Path(folder)/'build'
        checksum = rebuild.rebuild(base, output, archives=archives, fresh=True)
        for path in sorted((output/'Private').iterdir()):
            os.link(path, root/path.name)
        for name in (rebuild.bridge.APK, rebuild.setup_phone.RELEASE):
            os.link(output/name, root/name)
    say('Built', rebuild.setup_phone.RELEASE, 'APK SHA-256', checksum)
    say('Keep a private copy of', str(root) + '. Updates need the same signing key.')


# Services

def jobs(base, *names):
    return [job for job in mac.agents(base) if job['Label'].rpartition('.')[2] in names]


def load(specs):
    """Add login services. An existing file must be identical."""
    launchctl, domain = mac.tool('launchctl'), f'gui/{os.getuid()}'
    folder = Path.home()/'Library/LaunchAgents'
    mac.require(not folder.is_symlink(), 'Refusing linked LaunchAgents directory')
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for job in specs:
        path = folder/(job['Label'] + '.plist')
        if os.path.lexists(path):
            mac.matching_plist(path, job)
        else:
            mac.publish_new(path, plistlib.dumps(job))
        if mac.loaded(launchctl, domain, path, job):
            say('Already running', job['Label'])
            continue
        subprocess.run([launchctl, 'bootstrap', domain, path], check=True)
        say('Started', job['Label'])


def packages(base):
    """The first runtime whose pinned packages differ from this source, or None."""
    for folder, _, manifest in mac.RUNTIMES:
        python = base/folder/'bin/python'
        wanted = [line.strip() for line in (SRC/manifest).read_text().splitlines()
                  if line.strip() and not line.startswith('#')]
        found = subprocess.run([python, '-I', '-c', 'from importlib.metadata import distributions as d\n'
                                'print(*(f"{x.name}=={x.version}" for x in d()), sep="\\n")'],
                               check=True, capture_output=True, text=True).stdout
        plain = lambda text: text.casefold().replace('_', '-').replace('.', '-')
        if {plain(w) for w in wanted} - {plain(f) for f in found.split()}:
            return f'uv pip install --python "{python}" -r {manifest}'
    return None


def put(dst, data):
    """Replace one file completely or not at all."""
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, dst)


def switch(base, changed):
    """Put new files in place with the services stopped. Any failure restores the old ones."""
    saved = base/'restore-points'/time.strftime('before-update-%Y%m%d-%H%M%S')
    saved.mkdir(mode=0o700, parents=True)
    old = {dst: dst.read_bytes() if dst.is_file() else None for dst in changed}
    for dst, data in old.items():
        if data is not None:
            (saved/dst.relative_to(base)).parent.mkdir(parents=True, exist_ok=True)
            put(saved/dst.relative_to(base), data)
    login = station.AGENT.read_bytes() if station.AGENT.is_file() else None
    try:
        if login:
            station.stop()
        try:
            for dst, data in changed.items():
                dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                put(dst, data)
            mac.verify_software(base)
        except BaseException:
            for dst, data in old.items():
                put(dst, data) if data is not None else dst.unlink(missing_ok=True)
            say('The old files are back in place.')
            raise
    finally:
        if login:
            launchctl = mac.tool('launchctl')
            put(station.AGENT, login)
            # A second recorder ends at once while the old one still closes, and
            # launchd would not start it again before the next login.
            for _ in range(240):
                if not station.locked():
                    break
                time.sleep(.5)
            else:
                station.STOP.unlink(missing_ok=True)
                raise ValueError('The old recorder does not close. Restart this Mac, it then starts by itself')
            station.STOP.unlink(missing_ok=True)
            job = station.DOMAIN + '/' + station.LABEL
            known = not subprocess.run([launchctl, 'print', job], capture_output=True).returncode
            subprocess.run([launchctl, 'kickstart', job] if known else
                           [launchctl, 'bootstrap', station.DOMAIN, station.AGENT], check=True)
            link = station.DOMAIN + '/local.straplab.phone'
            if not subprocess.run([launchctl, 'print', link], capture_output=True).returncode:
                subprocess.run([launchctl, 'kickstart', '-k', link], check=True)
    return saved


def update(base, *, archives=None):
    selected(base)
    live_only(base)
    needed = packages(base)
    mac.require(not needed, 'This version needs other Python packages. Stop, run this and repeat:\n' + str(needed))
    changed = {dst: src.read_bytes() for src, dst in mac.files(base)
               if not dst.is_file() or dst.read_bytes() != src.read_bytes()}
    import rebuild
    root, release = base/'Phone', rebuild.setup_phone.RELEASE
    app = (root/'signing.p12').is_file() and not (root/release).is_file()
    if not changed and not app:
        say('Already up to date.')
        return
    with tempfile.TemporaryDirectory(dir=base.parent, prefix='.strap-phone-') as folder:
        if app:
            tools()
            say('Building the new app with your existing key.')
            output = Path(folder)/'build'
            rebuild.rebuild(base, output, archives=archives)
            changed |= {root/name: (output/name).read_bytes() for name in (rebuild.bridge.APK, release)}
        # The backup job reads these files too. Wait until it is done.
        with (base/'Vault/job.lock').open('a') as lock:
            for _ in range(60):
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(2)
            else:
                raise ValueError('A backup is running. Repeat this in a few minutes')
            saved = switch(base, changed)
    say('The Mac is up to date. The previous files are in', str(saved))
    if app:
        say(f'Now copy {release} from {root} to the phone, open Strap-Lab.apk and choose Update.')


def live_only(base):
    mac.require(base == station.BASE, 'Services can only run from ' + str(station.BASE))


def start(base):
    pin, since = selected(base)
    live_only(base)
    marker, grant = base/'standard-only', base/'vendor-controls.json'
    if not os.path.lexists(marker) and not os.path.lexists(grant):
        say(CONTROLS)
        if agree('Allow full mode for this strap?'):
            station.authorize_controls(base)
        else:
            marker.touch(mode=0o600)
            say('Standard mode.')
    (base/'stop').unlink(missing_ok=True)
    wanted = ['recorder']
    if (base/'Phone/server.pem').is_file():
        wanted.append('phone')
    else:
        say('No phone app yet. Repeat ./setup.sh start after ./setup.sh phone.')
    load(jobs(base, *wanted))
    mode = 'full' if ownership.controls_allowed(base, pin, since) else 'standard'
    say(f'Recording in {mode} mode. Open the dashboard with ./start.sh and allow Bluetooth if macOS asks.')


def pair(base):
    selected(base)
    live_only(base)
    mac.require((base/'Phone/server.pem').is_file(), 'Build the app first with ./setup.sh phone')
    subprocess.run([base/'runtime/bin/python', '-I', '-B', base/'Phone/setup_phone.py', 'pair'], check=True)


# Drive

def drive(base, address=None):
    selected(base)
    root = base/'Vault'
    if (root/'drive-folders.json').is_file():
        mac.require(drive_api.scripted(root), 'This installation uses another Drive access. See BACKUPS.md')
    if address is None:
        mark = drive_grant.fingerprint(base)
        say(SCRIPT.format(fingerprint=mark))
        return
    drive_grant.fingerprint(base)
    phone_drive.connect(base, address)
    say('The script answered.')
    if not (root/'recovery.key').exists():
        # A key made here could never open an archive that is already there.
        with drive_api.background_session(root, scheduled=False) as remote:
            remote.setup()
            mac.require(not remote.files('Mac') and not remote.files('Pixel'),
                        'This Drive already holds a Strap Lab archive. To continue it follow RECOVERY.md')
        vault.recovery_key(root, initialize=True)
    first_backup(base)


def first_backup(base):
    with readonly(base) as db:
        if not db.execute('SELECT 1 FROM packets LIMIT 1').fetchone():
            say('Connected. There are no readings to back up yet. Repeat this command after recording some.')
            return False
    try:
        vault_service.run(base)
    except BlockingIOError:
        raise ValueError('A backup is already running. Repeat this in a few minutes') from None
    with readonly(base) as db:
        verified = len(vault.receipts(db))
    mac.require(verified, 'The first backup is not verified yet. Repeat this command')
    say('The first encrypted backup was uploaded, downloaded again and compared.')
    share = recover.DEFAULT_SHARE
    if (base/'Phone/paired.sha256').is_file():
        recover.create(base, share)
        say('\nKeep a copy of this file away from this Mac and away from Google Drive:')
        say('   ', share)
        say('Without it nobody, including you, can open the backups after this Mac is lost.')
    else:
        say('Repeat this command after pairing the phone. It then makes your recovery file.')
    if base == station.BASE:
        load(jobs(base, 'vault'))
    return True


# Strap history

def paired_source(base):
    """The one phone that has already sent readings, or None."""
    with readonly(base) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pixel_sources'").fetchone():
            return None
        rows = db.execute('SELECT source FROM pixel_sources WHERE ack>0').fetchall()
    mac.require(len(rows) < 2, 'More than one phone has sent readings. History stays with the Mac')
    return rows[0][0] if rows else None


def history(base):
    pin, since = selected(base)
    mac.require(ownership.controls_allowed(base, pin, since),
                'Strap history needs full mode. See Permission to control the strap in RUN-OFFLINE.md')
    with readonly(base) as db:
        plan = db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
        wish = db.execute("SELECT 1 FROM meta WHERE k='history_enroll'").fetchone()
    saved = json.loads(plan[0]) if plan else {}
    if saved.get('older') and not saved.get('backedUp'):
        say('Strap history is off. The strap holds readings from before your start date. They stay on the')
        say('strap, nothing was confirmed. A new try only helps after another app has read them.')
        if not agree('Try again?'):
            return
        with closing(sqlite3.connect(base/'strap.sqlite', timeout=20)) as db, db:
            db.execute("DELETE FROM meta WHERE k='history4' AND v=?", plan)
            db.execute("INSERT OR IGNORE INTO meta VALUES('history_enroll',?)", (str(since),))
        plan, wish = None, True
    if not plan and not wish:
        say(HISTORY)
        mac.require(agree('Read the strap history and confirm saved batches?'), 'History stays off')
        with closing(sqlite3.connect(base/'strap.sqlite', timeout=20)) as db, db:
            db.execute("INSERT OR IGNORE INTO meta VALUES('history_enroll',?)", (str(since),))
        wish = True
    if wish and not plan:
        say('Requested. The Mac must make the first read itself: tap Stop on the phone, keep the')
        say('strap near this Mac for a few minutes, then run ./setup.sh history again.')
        return
    grant = base/'pixel-history.json'
    if os.path.lexists(grant):
        say('Strap history is on for the Mac and the phone.')
        return
    if not saved.get('backedUp'):
        say('The Mac has not saved a first batch yet. The dashboard shows the state under history.')
        return
    source = paired_source(base)
    if source is None:
        say('Strap history is on for the Mac. Repeat this after the phone has synced once.')
        return
    mac.publish_new(grant, json.dumps([pin, since, source]).encode())
    say('Strap history is on for the Mac and the phone. The phone learns it at its next sync.')


# Overview

def state(base):
    """(step, done) in order."""
    if not (base/mac.APP/'station.py').is_file():
        return [('prepare', False)]
    steps = [('prepare', True), ('strap', chosen(base)), ('phone', (base/'Phone/server.pem').is_file()),
             ('start', any(os.path.lexists(base/n) for n in ('standard-only', 'vendor-controls.json'))
              and (Path.home()/'Library/LaunchAgents/local.straplab.phone.plist').is_file()),
             ('pair', (base/'Phone/paired.sha256').is_file())]
    backup = (base/'Vault/drive-folders.json').is_file()
    if backup and chosen(base):
        with readonly(base) as db:
            backup = bool(vault.receipts(db)) and recover.DEFAULT_SHARE.is_file()
    return steps + [('drive', backup), ('history', os.path.lexists(base/'pixel-history.json'))]


def status(base):
    steps = state(base)
    for name, done in steps:
        say('  done ' if done else '  open ', name)
    following = next((name for name, done in steps if not done), None)
    if following:
        say('Next: ./setup.sh' + ('' if following == 'prepare' else ' ' + following)
            + ('   (optional)' if following in ('drive', 'history') else ''))
    else:
        say('Everything is set up. Open the dashboard with ./start.sh.')


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog='./setup.sh', description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='step', required=True)
    for name in ('strap', 'phone', 'start', 'pair', 'drive', 'history', 'status', 'update'):
        step = commands.add_parser(name, allow_abbrev=False)
        step.add_argument('--base', type=Path, default=station.BASE, help=argparse.SUPPRESS)
        if name == 'drive':
            step.add_argument('address', nargs='?', help='web app address ending in /exec')
        elif name in ('phone', 'update'):
            step.add_argument('--archives', type=Path, help='folder with the two Android SDK ZIPs')
    options = vars(parser.parse_args())
    globals()[options.pop('step')](options.pop('base'), **options)


if __name__ == '__main__':
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        raise SystemExit('\nStopped. Nothing more was changed.')
    except subprocess.CalledProcessError as error:
        raise SystemExit(f'Command failed: {Path(str(error.cmd[0])).name} (exit {error.returncode})')
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, sqlite3.Error) as error:
        raise SystemExit('Setup stopped. ' + (str(error) or type(error).__name__))
