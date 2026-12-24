"""A second copy of the encrypted Drive archive in a private folder on this Mac.

    python drive_copy.py sync    download what is missing, compare the rest
    python drive_copy.py check   rebuild the whole archive from the copy alone

Drive is only read. A file in the copy is never replaced or removed. `Folder`
offers the copy to the restore code in place of Drive, with no Google sign-in.
"""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

import drive_api
import vault

FOLDERS = ('Mac', 'Pixel')
INDEX = 'index.json'
SPARE = 5 * 1024**3
TRIES = 12
GROWTH = 6  # rebuilt database compared with its encrypted segments


def _hash(path):
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


def _private(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise ValueError('The copy must be a private folder')


def _write(path, data):
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.part-')
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


class Folder:
    """The read side of drive_api.Drive over local files. Hashes are computed here."""

    def __init__(self, root):
        self.root = Path(root)
        _private(self.root)
        index = self.root/INDEX
        self._created = json.loads(index.read_text()) if index.is_file() else {}
        self._known = {}

    def _path(self, folder, name):
        if folder not in FOLDERS:
            raise ValueError('Invalid archive folder')
        return self.root/folder/drive_api._safe_name(name)

    def files(self, folder):
        entries = []
        for path in sorted(self._path(folder, 'x').parent.iterdir()):
            if path.name.startswith('.'):
                continue
            if path.is_symlink() or not path.is_file():
                raise ValueError('Unexpected item in the copy')
            info = path.stat()
            mark = info.st_size, info.st_mtime_ns
            if self._known.get(path, (None,))[0] != mark:
                self._known[path] = mark, _hash(path)
            entries.append(dict(id=path.name, name=path.name, size=str(info.st_size),
                                sha256Checksum=self._known[path][1],
                                createdTime=self._created.get(path.name, '')))
        return entries

    def get(self, folder, name):
        return self._path(folder, name).read_bytes()


def _download(drive, item):
    """The listing just checked owner and privacy, so one request per file is enough."""
    for attempt in range(TRIES):
        try:
            data = drive._request('GET', f"{drive_api.FILES}/{drive_api._safe_id(item['id'])}?alt=media")[0]
            break
        except drive_api.DriveError as failure:
            # Only refusals and lost connections are worth another try.
            if attempt+1 == TRIES or not (isinstance(failure, drive_api.DriveRateLimit)
                                          or 'interrupted' in str(failure)):
                raise
            time.sleep(min(600, 30 * 2**attempt))
    if len(data) != int(item['size']) or hashlib.sha256(data).hexdigest() != item['sha256Checksum']:
        raise ValueError('Drive download mismatch')
    return data


@contextmanager
def _locked(root):
    """One sync or check at a time. Fails at once when the other is running."""
    _private(root)
    with os.fdopen(os.open(root/'.lock', os.O_CREAT | os.O_WRONLY, 0o600), 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another sync or check of the copy is running') from None
        # Only our own leftovers of a killed run. A check leaves plain readings.
        for left in root.glob('.check-*'):
            shutil.rmtree(left)
        for folder in FOLDERS:
            if (root/folder).exists():
                _private(root/folder)
                for left in (root/folder).glob('.part-*'):
                    left.unlink()
        yield


def _room(root, needed):
    if shutil.disk_usage(root).free < needed + SPARE:
        raise ValueError('Not enough free space for the copy')


def _set_aside(path, digest):
    """A recovery package keeps its name when it is renewed. Keep the old one too."""
    os.replace(path, path.with_name(f'replaced-{digest[:16]}-{path.name}'))


def sync(drive, root, *, report=print, packages=True):
    root = Path(root)
    root.mkdir(mode=0o700, exist_ok=True)
    with _locked(root):
        for folder in FOLDERS:
            (root/folder).mkdir(mode=0o700, exist_ok=True)
            _private(root/folder)
        # Phone files follow on from Mac segments, so list the phone's first.
        listed = {folder: drive.files(folder) for folder in reversed(FOLDERS)}
        copy = Folder(root)
        created = dict(copy._created)
        total = dict(files=0, bytes=0, added=0, onlyHere=0)
        missing, renewed = [], []
        for folder, entries in listed.items():
            local = {item['name']: item for item in copy.files(folder)}
            for item in entries:
                name = drive_api._safe_name(item['name'])
                if name.endswith('.slm'):
                    continue  # Says which Drive folder is in use, not part of the archive.
                if name.endswith('.slk') and not packages:
                    local.pop(name, None)
                    continue
                if not item.get('sha256Checksum'):
                    raise ValueError('Drive file without a checksum')
                created[item['name']] = item.get('createdTime', '')
                mine = local.pop(item['name'], None)
                if mine is None:
                    missing.append((folder, item))
                elif mine['sha256Checksum'] != item['sha256Checksum']:
                    if name.endswith('.slk'):
                        renewed.append((root/folder/name, mine['sha256Checksum']))
                        missing.append((folder, item))
                        total['files'] += 1
                        total['bytes'] += int(item['size'])
                        continue
                    # Never guess which side is right.
                    raise ValueError(f"{item['name']} differs between Drive and the copy")
                total['files'] += 1
                total['bytes'] += int(item['size'])
            total['onlyHere'] += len(local)
        _room(root, sum(int(item['size']) for _, item in missing))
        # From here on a check knows every name that must be present.
        _write(root/INDEX, json.dumps(created).encode())
        for number, (folder, item) in enumerate(missing, 1):
            data = _download(drive, item)
            for path, digest in renewed:
                if path == root/folder/item['name']:
                    _set_aside(path, digest)
            _write(root/folder/item['name'], data)
            if number % 25 == 0 or number == len(missing):
                report(f'{time.strftime("%H:%M:%S")} {number} of {len(missing)}')
        total['added'] = len(missing)
    return total


def check(base, root, key):
    """Decrypt and replay everything into a temporary database, then compare it
    with the readings this Mac still holds in full. Nothing of it is kept."""
    base, root = Path(base), Path(root)
    with _locked(root):
        copy = Folder(root)
        listed = {folder: copy.files(folder) for folder in FOLDERS}
        present = {item['name'] for entries in listed.values() for item in entries}
        vault.check(copy._created.keys() <= present, 'The copy is incomplete. Run sync first.')
        _room(root, GROWTH * sum(int(item['size']) for item in listed['Mac']))
        with tempfile.TemporaryDirectory(dir=root, prefix='.check-') as temp:
            # Best effort: keep the plain rebuild out of a backup made meanwhile.
            subprocess.run(['/usr/bin/tmutil', 'addexclusion', temp], capture_output=True, check=False)
            return _compare(base, copy, key, Path(temp))


def _compare(base, copy, key, bare):
    # An installation without a database, so nothing is taken from the live one.
    (bare/'Vault').mkdir(mode=0o700)
    for name in ('selected-whoop.sha256', 'collection-start', 'Vault/seal'):
        os.symlink((base/name).resolve(), bare/name)
    result = vault.restore(bare, copy, key, bare/'rebuilt.sqlite')
    files = vault.inventory(copy)
    with closing(sqlite3.connect((bare/'rebuilt.sqlite').as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('ATTACH ? AS live', ((base/'strap.sqlite').as_uri()+'?mode=ro',))
        db.execute('BEGIN')  # one state of the live database for every comparison
        rows = db.execute('SELECT n,name,hi,aux FROM live.vault_receipts ORDER BY n').fetchall()
        vault.check(all(files.get(n) == name for n, name, *_ in rows[:len(files)]),
                    'The copy does not match the receipts')
        high, aux = next(((hi, aux) for n, _, hi, aux in reversed(rows) if n in files), (0, 0))
        same = 'a.raw IS b.raw AND a.t IS b.t AND a.kind IS b.kind AND a.received IS b.received'
        equal, other = db.execute(f"""SELECT coalesce(sum({same}),0), coalesce(sum(NOT ({same})),0)
            FROM live.packets b LEFT JOIN main.packets a ON a.id=b.id
            WHERE b.id<=? AND length(b.raw)>0""", (high,)).fetchone()
        only = db.execute("""SELECT count(*) FROM live.packets b JOIN main.packets a ON a.id=b.id
            WHERE b.id<=? AND coalesce(length(b.raw),0)=0 AND length(a.raw)>0""", (high,)).fetchone()[0]
        lost = db.execute("""SELECT count(*) FROM live.packets b LEFT JOIN main.packets a ON a.id=b.id
            WHERE b.id<=? AND a.id IS NULL""", (high,)).fetchone()[0]
        both = vault.tables(db) & vault.tables(db, 'live')
        if 'history_aux' in both:
            lost += db.execute("""SELECT count(*) FROM live.history_aux b LEFT JOIN main.history_aux a
                ON a.fingerprint=b.fingerprint WHERE b.rowid<=? AND a.fingerprint IS NULL""", (aux,)).fetchone()[0]
        behind = max(0, len(rows)-len(files))
        if 'pixel_sources' in vault.tables(db, 'live') and not behind:
            lost += db.execute("""SELECT count(*) FROM live.pixel_sources b LEFT JOIN main.pixel_sources a
                ON a.source=b.source WHERE b.verified>coalesce(a.ack,0)""").fetchone()[0]
    vault.check(not other, 'The copy differs from readings on this Mac')
    vault.check(not lost, 'Readings on this Mac are missing in the copy')
    return dict(result, rebuiltBytes=(bare/'rebuilt.sqlite').stat().st_size, compared=equal, onlyInArchive=only, segmentsBehind=behind)


def default(base):
    return Path(base).parent/'Strap Lab Drive Copy'


def main(args, base=None, root=None):
    import station
    base = base or station.BASE
    root = root or default(base)
    if args == ['sync']:
        with drive_api.background_session(base/'Vault', scheduled=False) as drive:
            drive.check()
            print(sync(drive, root, report=lambda line: print(line, flush=True)))
    elif args == ['check']:
        found = check(base, root, vault.recovery_key(base/'Vault'))
        print(found)
        if found['segmentsBehind']:
            raise SystemExit('Good up to its last segment, but newer ones are missing. Run sync.')
    else:
        raise SystemExit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
