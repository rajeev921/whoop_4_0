"""Recover a Strap Lab installation using a private share and the original Drive.

No Git operations, service changes, enrollment writes or radio access on restore.
"""
import argparse
import base64
from contextlib import closing
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tempfile

import drive_api
import provision_mac as mac
import recovery_db
import station
import vault
from vault import check

DEFAULT_SHARE = station.BASE.parent/'Strap Lab Recovery'/'github.share'
GIT_HEADER = b'SLG1\0'
DRIVE_HEADER = b'SLK1\0'
FILES = (
    'collection-start', 'selected-whoop.sha256', 'Vault/recovery.key',
    'Vault/drive-folders.json', 'Phone/paired.sha256', 'Phone/server.pem',
    'Phone/server.key', 'Phone/strap-ca.pem', 'Phone/hosts.txt', 'Phone/signing.p12',
    'Phone/signing.pass', 'Phone/Strap-Lab.apk', 'Phone/Strap-Lab-Pixel-1.2.zip',
)


def write_new(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def read_share(path):
    check(not path.is_symlink() and path.is_file(), 'Missing private GitHub share')
    # A Git checkout may have mode 0644 inside a private directory.
    check(path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o022,
          'Unsafe private share owner or permissions')
    if path.stat().st_mode & 0o077:
        mac.private(path.parent, directory=True)
    raw = path.read_bytes()
    check(raw.startswith(GIT_HEADER) and len(raw) == len(GIT_HEADER) + 32,
          'Invalid private GitHub share')
    return raw


def object_name(share):
    return 'recovery-' + vault.digest(share) + '.slk'


def wrapping_key(share, second):
    check(len(second) == 32)
    return hmac.digest(share[len(GIT_HEADER):], b'Strap Lab recovery v1\0' + second, 'sha256')


def pack(root, share, inputs, anchor):
    second = secrets.token_bytes(32)
    files = {path: base64.b64encode(inputs[path]).decode('ascii') for path in FILES}
    payload = json.dumps(dict(anchor=anchor, files=files), sort_keys=True).encode()
    return DRIVE_HEADER + second + vault.crypt(root, 'seal', wrapping_key(share, second), payload)


def unpack(root, share, wire, folders):
    start = len(DRIVE_HEADER)
    check(wire.startswith(DRIVE_HEADER) and len(wire) > start + 32 + 28,
          'Invalid recovery package')
    key = wrapping_key(share, wire[start:start+32])
    payload = json.loads(vault.crypt(root, 'open', key, wire[start+32:]))
    check(set(payload) == {'anchor', 'files'} and set(payload['files']) == set(FILES),
          'Unexpected recovery file list')
    inputs = {path: base64.b64decode(payload['files'][path], validate=True) for path in FILES}
    check(all(inputs.values()) and len(inputs['Vault/recovery.key']) == 32)
    saved = json.loads(inputs['Vault/drive-folders.json'])
    check(all(saved[k]['id'] == folders[k]['id'] for k in ('Root', 'Mac', 'Pixel')),
          'Recovery folders do not match the original account')
    anchor = payload['anchor']
    check(vault.BLOB.fullmatch(anchor), 'Invalid archive checkpoint')
    return inputs, anchor


def check_anchor(files, anchor):
    check(files.get(int(anchor[:12])) == anchor, 'Archive predates the recovery checkpoint')


def source_files(base):
    for directory in (base, base/'Phone', base/'Vault'):
        mac.private(directory, directory=True)
    for name in FILES:
        mac.private(base/name)
    return {name: (base/name).read_bytes() for name in FILES}


def create(base, path):
    """One immutable enrollment. Retrying never replaces a share or cloud object."""
    check(not path.resolve().is_relative_to(mac.SRC), 'Keep the private share outside the source tree')
    inputs = source_files(base)
    mac.validate_phone(base/'Phone')
    mac.private(base/'strap.sqlite')
    with closing(sqlite3.connect((base/'strap.sqlite').as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        rows = vault.receipts(db)
        check(rows and vault.ident(db) == vault.expected(base), 'No matching verified archive')
        proof = vault.key_check(inputs['Vault/recovery.key'], rows[0][1])
        check(db.execute("SELECT v FROM meta WHERE k='vault_key_check'").fetchone() == (proof,),
              'The installed key does not match the verified archive')
    root = base/'Vault'
    drive = drive_api.Drive(root)
    drive.check()
    vault.match_receipts(vault.inventory(drive), rows)
    objects = {item['name'] for item in drive.files('Mac') if item['name'].endswith('.slk')}
    if not os.path.lexists(path):
        check(not objects, 'Existing recovery package. Retrieve its private share first.')
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        mac.private(path.parent, directory=True)
        write_new(path, GIT_HEADER + secrets.token_bytes(32))
    share = read_share(path)
    name = object_name(share)
    if name not in objects:
        check(not objects, 'A different recovery package already exists')
        wire = pack(root, share, inputs, rows[-1][1])
        check(source_files(base) == inputs, 'Enrollment changed during backup')
        drive.put('Mac', name, wire)
    saved, anchor = fetch(base, path)
    check(saved == inputs == source_files(base), 'Recovery material differs from this installation')
    check(anchor in {row[1] for row in rows}, 'Unrecognized archive checkpoint')
    print('Encrypted Drive package downloaded and matched all private files.')


def fetch(base, path):
    root = base/'Vault'
    share = read_share(path)
    drive = drive_api.Drive(root)
    folders, wire = drive.recovery_object(object_name(share))
    inputs, anchor = unpack(root, share, wire, folders)
    # Bind the ordinary Drive client only to IDs authenticated inside the capsule.
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        folder = Path(tmp)
        write_new(folder/'drive-folders.json', inputs['Vault/drive-folders.json'])
        bound = drive_api.Drive(folder)
        bound.check()
        check_anchor(vault.inventory(bound), anchor)
    return inputs, anchor


def require_empty(base):
    for directory in (base, base/'Phone', base/'Vault'):
        mac.private(directory, directory=True)
    disallowed = FILES + ('running.json', 'collector.lock', 'stop', 'mac-radio.json',
                          'strap.sqlite', 'strap.sqlite-wal', 'strap.sqlite-shm',
                          'strap.sqlite-journal', 'Vault/pixel-grants.sqlite')
    check(not any(os.path.lexists(base/name) for name in disallowed),
          'Restore requires a newly prepared, offline installation')


def restore(base, path):
    require_empty(base)
    mac.verify_software(base)
    inputs, anchor = fetch(base, path)
    with tempfile.TemporaryDirectory(dir=base, prefix='.recovery-') as tmp:
        stage = Path(tmp)
        for directory in ('Vault', 'Phone'):
            (stage/directory).mkdir(mode=0o700)
        os.link(base/'Vault/seal', stage/'Vault/seal')
        for name in FILES:
            write_new(stage/name, inputs[name])
        mac.validate_phone(stage/'Phone', offline_recovery=True)
        drive = drive_api.Drive(stage/'Vault')
        drive.check()
        result = recovery_db.rebuild(stage, drive, vault.recovery_key(stage/'Vault'),
                                     stage/'strap.sqlite')
        rows = mac.validate_archive(stage)
        check_anchor(dict((n, name) for n, name, *_ in rows), anchor)
        require_empty(base)
        # Exclusive links protect existing paths. Publish the verified database last.
        published = []
        try:
            for name in FILES + ('strap.sqlite',):
                os.link(stage/name, base/name)
                published.append(name)
        except BaseException:
            for name in reversed(published):
                if (base/name).samefile(stage/name):
                    (base/name).unlink()
            raise
    print('Offline recovery complete. No services started.', result)
    return result


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('create', 'verify', 'restore'))
    parser.add_argument('--base', type=Path, default=station.BASE)
    parser.add_argument('--share', type=Path, default=DEFAULT_SHARE)
    args = parser.parse_args()
    base = args.base.expanduser().absolute()
    path = args.share.expanduser().absolute()
    if args.action == 'create':
        create(base, path)
    elif args.action == 'restore':
        restore(base, path)
    else:
        fetch(base, path)
        print('Recovery package, original Drive folders and archive checkpoint verified.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, sqlite3.Error, subprocess.SubprocessError, KeyError, TypeError, ValueError) as err:
        reason = str(err) if type(err) in (ValueError, drive_api.DriveError) else type(err).__name__
        raise SystemExit('Recovery stopped. ' + reason) from None
