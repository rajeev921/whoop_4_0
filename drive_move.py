"""Move the encrypted archive to a Drive folder made with the script's access.

    python drive_move.py copy       upload what the new folder lacks, read every upload back
    python drive_move.py package    put a recovery package for the new folder into it
    python drive_move.py switch     let the backup use the new folder
    python drive_move.py late       collect phone files that still reached the old folder
    python drive_move.py back       let the backup use the old folder again

Uploads come from the local copy made by drive_copy.py. Nothing is ever deleted,
replaced or renamed in Drive. `copy` and `package` leave the running backup alone.
`switch` and `back` finish all their checks before they change one small file, the
saved folders in Vault/drive-folders.json, which decides what the backup uses. They
add a mark to both folders, so a recovery never takes the one that was left.

The backup job runs `late` by itself for a week after a switch.
"""
from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time

import drive_api
import drive_copy
import pixel_drive
import vault

BINDING = 'drive-folders.json'
LATE_EVERY, LATE_FILES = 6*3600, 16
# Everything but the recovery package, which names the folders it belongs to.
WANTED = {'Mac': vault.BLOB, 'Pixel': pixel_drive.FILE}


def _side(base, name):
    root = base/'Vault/move'
    for path in (root, root/name):
        path.mkdir(mode=0o700, exist_ok=True)
        drive_copy._private(path)
    return root/name


def _session(base, root):
    return drive_api.background_session(root, scheduled=False, login=base/'Vault')


@contextmanager
def _backup_paused(base):
    """The backup job skips its run while another process holds its lock."""
    with (base/'Vault/job.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('The backup is running. Try again in a few minutes') from None
        yield


@contextmanager
def _alone(base):
    """Two runs could upload the same name twice, which only the owner could undo."""
    with (_side(base, 'new').parent/'.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another run of drive_move.py is still working') from None
        yield


def _wanted(entries, folder):
    return {item['name']: item for item in entries if WANTED[folder].fullmatch(item['name'])}


def carry(drive, copy, pending, *, report=print):
    """Add what Drive lacks. An upload counts once it was read back unchanged.

    `pending` names the one upload whose readback is still open, so an
    interrupted run repeats it.
    """
    open_name = pending.read_text() if pending.is_file() else ''
    added = 0
    for folder in WANTED:
        there = _wanted(drive.files(folder), folder)
        mine = _wanted(copy.files(folder), folder)
        for name in mine.keys() & there.keys():
            vault.check(there[name].get('sha256Checksum') == mine[name]['sha256Checksum'],
                        f'{name} differs between Drive and the copy')
        # Any prefix of the Mac's chain is complete in itself. Phone files keep their order.
        order = sorted(mine, key=(lambda n: n) if folder == 'Mac' else (lambda n: (mine[n]['createdTime'], n)))
        todo = [name for name in order if name not in there or name == open_name]
        for number, name in enumerate(todo, 1):
            data = copy.get(folder, name)
            vault.check(vault.digest(data) == mine[name]['sha256Checksum'], 'The copy changed')
            drive_copy._write(pending, name.encode())
            if name not in there:
                drive.put(folder, name, data)
                added += 1
            vault.check(drive.get(folder, name) == data, 'Drive readback differs')
            if number % 25 == 0 or number == len(todo):
                report(f'{time.strftime("%H:%M:%S")} {folder} {number} of {len(todo)}')
        pending.unlink(missing_ok=True)
        there = _wanted(drive.files(folder), folder)
        vault.check(mine.keys() <= there.keys() and all(
            there[n].get('sha256Checksum') == mine[n]['sha256Checksum'] for n in mine), 'Files are missing in Drive')
    return added


def _receipts(base):
    with closing(sqlite3.connect((base/'strap.sqlite').as_uri()+'?mode=ro', uri=True)) as db:
        return vault.receipts(db)


def copy(base, root, *, report=print):
    new = _side(base, 'new')
    vault.check(not drive_api.scripted(base/'Vault'), 'The backup already uses the new folder')
    vault.check(drive_api.scripted(new, base/'Vault'), 'Run drive_grant.py fingerprint first')
    with _session(base, new) as drive:
        drive.setup()
        return dict(added=carry(drive, drive_copy.Folder(root), new/'pending', report=report))


def package(base, share):
    """recover.create on a stand-in for this installation that has the new folders."""
    import recover
    vault.check(share.is_file(), 'Missing private GitHub share')
    new = _side(base, 'new')
    with _session(base, new) as drive:
        drive.check()
        present = vault.inventory(drive)
    rows = [row for row in _receipts(base) if row[0] in present]
    vault.check(rows, 'Run copy first')
    for left in (base/'Vault/move').glob('.stage-*'):
        shutil.rmtree(left)  # Links to secrets, from a run that was killed.
    # On the same disk, so secrets are linked and never written a second time.
    with tempfile.TemporaryDirectory(dir=base/'Vault/move', prefix='.stage-') as temp:
        stage = Path(temp)
        for directory in ('Vault', 'Phone'):
            (stage/directory).mkdir(mode=0o700)
        for name in (*recover.FILES, 'Vault/seal', 'Vault/drive-grant.key', 'Vault/phone-script.json'):
            os.link(new/BINDING if name == 'Vault/'+BINDING else base/name, stage/name, follow_symlinks=False)
        with closing(sqlite3.connect((base/'strap.sqlite').as_uri()+'?mode=ro', uri=True)) as live, \
                closing(sqlite3.connect(stage/'strap.sqlite')) as db, db:
            db.execute('CREATE TABLE meta(k TEXT PRIMARY KEY,v)')
            db.executemany('INSERT INTO meta VALUES(?,?)', live.execute(
                "SELECT k,v FROM meta WHERE k IN ('device','collect_since','vault_key_check')"))
            db.execute('CREATE TABLE vault_receipts(n INTEGER PRIMARY KEY,name,hi,aux,stamp,stage)')
            db.executemany('INSERT INTO vault_receipts VALUES(?,?,?,?,?,?)', rows)
        (stage/'strap.sqlite').chmod(0o600)
        recover.create(stage, share)


def _independent(base):
    """Links from this Mac lead into the folder it uses now, for up to six days."""
    with closing(pixel_drive._cache(base)) as cache:
        waiting = cache.execute("""SELECT count(*) FROM paired p WHERE NOT EXISTS
            (SELECT 1 FROM phone_drive d WHERE d.source=p.source AND d.autonomous=1)""").fetchone()[0]
        vault.check(not waiting, 'The phone still needs links from this Mac. Check its own Drive backup first')
        with cache:
            cache.execute('DELETE FROM slots')


def _change(base, root, target, *, report, fresh):
    """Everything the backup relies on must be in the target before it is used."""
    vault_dir = base/'Vault'
    if not fresh:
        with _session(base, vault_dir) as drive:
            drive.check()
            drive_copy.sync(drive, root, report=report)
    with _session(base, target) as drive:
        drive.check()
        added = carry(drive, drive_copy.Folder(root), target/'pending', report=report)
        rows = _receipts(base)
        vault.check(rows, 'Missing verified Drive receipts')
        vault.match_receipts(vault.inventory(drive), rows)
    return added


def _mark(drive, word, number):
    name = f'{word}-{number:06d}.slm'
    drive.put('Mac', name, f'Strap Lab {name}\n'.encode())


def _state(base):
    path = base/'Vault/move/state.json'
    return path, json.loads(path.read_text()) if path.is_file() else {}


def _finish(base, root, *, report):
    """After the backup uses the target: say so in Drive, and refresh the copy.
    Until this is done a recovery refuses both folders rather than take an old one."""
    path, state = _state(base)
    with _session(base, base/'Vault') as drive:
        drive.check()
        _mark(drive, 'used', state['number'])
        drive_copy.sync(drive, root, report=report)
    drive_copy._write(path, json.dumps(dict(state, open=False)).encode())


def _go(base, root, target, saved, *, report, share=None, ended=False):
    with _backup_paused(base):
        path, state = _state(base)
        here = (base/'Vault'/BINDING).read_bytes()
        if state.get('open') and here == (target/BINDING).read_bytes():
            _finish(base, root, report=report)
            return dict(added=0)
        added = _change(base, root, target, report=report, fresh=ended)
        if share is not None:
            # Creates it if missing. Otherwise it is read and compared again.
            package(base, share)
        _independent(base)
        with _session(base, target) as drive:
            number = max((n for n, _ in drive_api.marks(drive.files('Mac'))), default=0)
        drive_copy._write(saved/BINDING, here)
        if ended:
            drive_copy._write(path, json.dumps(dict(number=number+1, time=int(time.time()), open=True)).encode())
        else:
            with _session(base, base/'Vault') as drive:
                number = max([number, *(n for n, _ in drive_api.marks(drive.files('Mac')))])
                drive_copy._write(path, json.dumps(dict(number=number+1, time=int(time.time()), open=True)).encode())
                _mark(drive, 'left', number+1)
        data = (target/BINDING).read_bytes()
        drive_copy._write(base/'Vault'/BINDING, data)
        _finish(base, root, report=report)
    return dict(added=added)


def switch(base, root, share, *, report=print, ended=False):
    """`ended` skips the old folder, for the day its access has ended."""
    new, old = _side(base, 'new'), _side(base, 'old')
    vault.check(not drive_api.scripted(base/'Vault') or _state(base)[1].get('open'),
                'The backup already uses the new folder')
    vault.check(drive_api.scripted(new, base/'Vault') and (new/BINDING).is_file(), 'Run copy first')
    return _go(base, root, new, old, report=report, share=share, ended=ended)


def back(base, root, *, report=print):
    new, old = _side(base, 'new'), _side(base, 'old')
    vault.check(drive_api.scripted(base/'Vault') or _state(base)[1].get('open'),
                'The backup already uses the old folder')
    vault.check((old/BINDING).is_file() and not drive_api.scripted(old), 'No saved old folder')
    return _go(base, root, old, new, report=report)


class _Held:
    """Files on their way from the old folder to the new one."""
    def __init__(self, files):
        self._files = files

    def files(self, folder):
        return [item for item, _ in self._files] if folder == 'Pixel' else []

    def get(self, folder, name):
        return next(data for item, data in self._files if item['name'] == name)


def late(base, *, report=print):
    """Links issued before the switch stay valid for some days, on the phone too."""
    old = _side(base, 'old')
    vault.check(drive_api.scripted(base/'Vault') and (old/BINDING).is_file(), 'Only after a switch')
    ends = _state(base)[1]['time'] + pixel_drive.LIFETIME
    with _backup_paused(base):
        with _session(base, base/'Vault') as drive:
            drive.check()
            there = _wanted(drive.files('Pixel'), 'Pixel')
        pending = old/'pending-late'
        repeat = pending.read_text() if pending.is_file() else ''
        with _session(base, old) as drive:
            drive.check()
            missing = [item for name, item in _wanted(drive.files('Pixel'), 'Pixel').items()
                       if name not in there or name == repeat]
            held = [(item, drive.get('Pixel', item['name'])) for item in missing[:LATE_FILES]]
        added = 0
        if held:
            with _session(base, base/'Vault') as drive:
                drive.check()
                added = carry(drive, _Held(held), pending, report=report)
    done = time.time() >= ends and len(held) == len(missing)
    return dict(found=len(missing), added=added,
                repeatAfter=None if done else time.strftime('%Y-%m-%d %H:%M', time.localtime(ends)))


def follow_up(base):
    """For the backup job, after its own work. None if there is nothing to do."""
    path, state = _state(base)
    now = time.time()
    if (not state or state.get('open') or state.get('collected') or not drive_api.scripted(base/'Vault')
            or 0 <= now - state.get('late', 0) < LATE_EVERY):
        return None
    with _alone(base):
        # Noted first, so a refused access is not asked again every few minutes.
        state['late'] = int(now)
        drive_copy._write(path, json.dumps(state).encode())
        result, given_up = {}, now >= state['time'] + pixel_drive.LIFETIME + 86400
        try:
            result = late(base, report=lambda line: None)
        finally:
            if given_up or result and result['repeatAfter'] is None:
                drive_copy._write(path, json.dumps(dict(state, collected=True)).encode())
        return result


def main(args):
    import recover
    import station
    os.umask(0o077)
    base, root = station.BASE, drive_copy.default(station.BASE)
    say = lambda line: print(line, flush=True)
    actions = {
        ('copy',): lambda: copy(base, root, report=say),
        ('package',): lambda: package(base, recover.DEFAULT_SHARE),
        ('switch',): lambda: switch(base, root, recover.DEFAULT_SHARE, report=say),
        ('switch', '--old-access-ended'): lambda: switch(base, root, recover.DEFAULT_SHARE, report=say, ended=True),
        ('late',): lambda: late(base, report=say),
        ('back',): lambda: back(base, root, report=say),
    }
    if tuple(args) not in actions:
        raise SystemExit(__doc__)
    try:
        with _alone(base):
            print(actions[tuple(args)]() or 'Done.')
    except (OSError, ValueError, sqlite3.Error) as failure:
        folder = drive_api.SCRIPT_ROOT if drive_api.scripted(base/'Vault') else drive_api.ROOT_NAME
        raise SystemExit(f'Stopped. {failure}. The backup uses "{folder}". Run the same command again to continue.')


if __name__ == '__main__':
    main(sys.argv[1:])
