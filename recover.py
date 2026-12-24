"""Recover a Strap Lab installation using a private share and the original Drive.

No Git operations, service changes, enrollment writes or radio access on restore.
"""
import argparse
import base64
from contextlib import closing
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import tempfile
import zipfile
from xml.etree import ElementTree

import drive_api
import provision_mac as mac
import recovery_db
import station
import vault
from vault import check

DEFAULT_SHARE = station.BASE.parent/'Strap Lab Recovery'/'github.share'
GIT_HEADER = b'SLG1\0'
DRIVE_HEADER = b'SLK1\0'
IDENTITY = (
    'collection-start', 'selected-whoop.sha256', 'Vault/recovery.key',
    'Vault/drive-folders.json', 'Phone/paired.sha256', 'Phone/server.pem',
    'Phone/server.key', 'Phone/strap-ca.pem', 'Phone/hosts.txt', 'Phone/signing.p12',
    'Phone/signing.pass',
)
APK = 'Phone/Strap-Lab.apk'
RELEASE = re.compile(r'Phone/Strap-Lab-Pixel-[0-9]{1,4}\.[0-9]{1,4}\.zip')


def current_files():
    from mobile.pair_page import RELEASE as bundle
    return IDENTITY + (APK, 'Phone/' + bundle)


FILES = current_files()


def check_files(files):
    """Only the ZIP basename varies between old and new enrollments."""
    fixed = set(IDENTITY) | {APK}
    extra = set(files) - fixed
    check(fixed <= set(files) and len(extra) == 1 and RELEASE.fullmatch(next(iter(extra))),
          'Unexpected recovery file list')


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
    check_files(inputs)
    files = {path: base64.b64encode(raw).decode('ascii') for path, raw in inputs.items()}
    payload = json.dumps(dict(anchor=anchor, files=files), sort_keys=True).encode()
    return DRIVE_HEADER + second + vault.crypt(root, 'seal', wrapping_key(share, second), payload)


def unpack(root, share, wire, folders):
    start = len(DRIVE_HEADER)
    check(wire.startswith(DRIVE_HEADER) and len(wire) > start + 32 + 28,
          'Invalid recovery package')
    key = wrapping_key(share, wire[start:start+32])
    payload = json.loads(vault.crypt(root, 'open', key, wire[start+32:]))
    check(set(payload) == {'anchor', 'files'} and isinstance(payload['files'], dict),
          'Unexpected recovery file list')
    check_files(payload['files'])
    inputs = {path: base64.b64decode(raw, validate=True) for path, raw in payload['files'].items()}
    check(all(inputs.values()) and len(inputs['Vault/recovery.key']) == 32)
    if folders is not None:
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
    mac.validate_phone(base/'Phone')
    mac.private(base/'strap.sqlite')
    with closing(sqlite3.connect((base/'strap.sqlite').as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        rows = vault.receipts(db)
        check(rows and vault.ident(db) == vault.expected(base), 'No matching verified archive')
        proof = vault.key_check(vault.recovery_key(base/'Vault'), rows[0][1])
        check(db.execute("SELECT v FROM meta WHERE k='vault_key_check'").fetchone() == (proof,),
              'The installed key does not match the verified archive')
    root = base/'Vault'
    drive = drive_api.Drive(root)
    drive.check()
    vault.match_receipts(vault.inventory(drive), rows)
    objects = {item['name'] for item in drive.files('Mac') if item['name'].endswith('.slk')}
    inputs = None
    if not os.path.lexists(path):
        check(not objects, 'Existing recovery package. Retrieve its private share first.')
        inputs = source_files(base)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        mac.private(path.parent, directory=True)
        write_new(path, GIT_HEADER + secrets.token_bytes(32))
    share = read_share(path)
    name = object_name(share)
    if name not in objects:
        check(not objects, 'A different recovery package already exists')
        inputs = inputs or source_files(base)
        wire = pack(root, share, inputs, rows[-1][1])
        check(source_files(base) == inputs, 'Enrollment changed during backup')
        drive.put('Mac', name, wire)
    saved, anchor = fetch(base, path, rehearsal=True)
    if name not in objects:
        check(saved == inputs == source_files(base), 'Recovery material differs from this installation')
    else:
        # A software upgrade must never replace a working split recovery pair.
        for field in IDENTITY:
            mac.private(base/field)
            check(saved[field] == (base/field).read_bytes(),
                  'Recovery material differs from this installation')
    check(anchor in {row[1] for row in rows}, 'Unrecognized archive checkpoint')
    print('Encrypted Drive package authenticated and matched the original identity.')


def release_apk(drive, version):
    """Fetch only the checkout's exact release, from the bound account."""
    check(re.fullmatch(r'[0-9]{1,4}\.[0-9]{1,4}', version), 'Invalid release')
    drive.check()
    folder = drive.installers()
    name = f'Strap-Lab-Pixel-{version}.apk'
    entries = drive._list(folder['id'], name)
    check(len(entries) == 1, 'Expected exactly one private APK for this checkout')
    item = entries[0]
    check(item.get('mimeType') in (drive_api.BINARY, 'application/vnd.android.package-archive')
          and 0 < int(item['size']) <= 32 * 1024**2, 'Unexpected installer metadata')
    data = drive._request('GET', drive_api.FILES + '/' + item['id'] + '?alt=media')[0]
    check(len(data) == int(item['size']) and vault.digest(data) == item['sha256Checksum'],
          'Installer download mismatch')
    return data


def same_bundle(path, candidate):
    """Compare contents, ignoring the ZIP creation timestamps."""
    if not path.exists() or path.stat().st_size > 2 * candidate.stat().st_size:
        return False
    try:
        with zipfile.ZipFile(path) as old, zipfile.ZipFile(candidate) as new:
            return (old.namelist() == new.namelist() and
                    all(old.getinfo(f).file_size == new.getinfo(f).file_size and
                        old.read(f) == new.read(f) for f in new.namelist()))
    except zipfile.BadZipFile:
        return False


def promote(base, apk, tools):
    """Verify before touching the local distributor. Keep the enrollment immutable."""
    from mobile import rebuild
    phone = base/'Phone'
    mac.private(phone, directory=True)
    current = phone/'Strap-Lab.apk'
    mac.private(current)
    host = rebuild.check_tls(phone)
    expected = ElementTree.parse(mac.SRC/'mobile/android/AndroidManifest.xml').getroot()
    namespace = '{http://schemas.android.com/apk/res/android}'
    version = expected.get(namespace+'versionName')
    check(version == rebuild.setup_phone.VERSION, 'Pairing page differs from manifest')
    before = current.read_bytes()
    with tempfile.TemporaryDirectory(dir=phone) as tmp:
        work = Path(tmp)
        candidate = work/current.name
        write_new(candidate, apk)
        signer, code = rebuild.identity(candidate, tools)
        original, previous = rebuild.identity(current, tools)
        check(signer == original and code == int(expected.get(namespace+'versionCode'))
              and (code > previous or (code == previous and before == apk)),
              'Unexpected installer signer, version or conflicting build')
        badging = subprocess.check_output([tools/'aapt2', 'dump', 'badging', candidate], text=True)
        check(f"versionName='{version}'" in badging.splitlines()[0], 'Installer label mismatch')
        cutoff = math.ceil(float((base/'collection-start').read_text()) * 1000)
        with zipfile.ZipFile(candidate) as app:
            check(int(app.read('assets/cutoff.txt')) == cutoff, 'Collection boundary mismatch')
            check(app.read('assets/hosts.txt').decode().splitlines() ==
                  [f'https://{host}:{rebuild.bridge.TLS_PORT}'], 'Installer host mismatch')
        write_new(work/'strap-ca.pem', (phone/'strap-ca.pem').read_bytes())
        digest = rebuild.setup_phone.package(work)
        check(digest == vault.digest(apk), 'Installer packaging failed')
        bundle = rebuild.setup_phone.RELEASE
        helper = mac.SRC/'mobile/pair_page.py'
        replacements = [(bundle, (work/bundle).read_bytes()),
                        ('pair_page.py', helper.read_bytes()), (current.name, apk)]
        for name, _ in replacements:
            if os.path.lexists(phone/name):
                mac.private(phone/name)
        if (current.read_bytes() == before == apk and (phone/'pair_page.py').exists()
                and (phone/'pair_page.py').read_bytes() == helper.read_bytes()
                and same_bundle(phone/bundle, work/bundle)):
            print('Local installer and ZIP already verified', version, 'build', code)
            return
        backup = base/'restore-points'
        backup.mkdir(mode=0o700, exist_ok=True)
        mac.private(backup, directory=True)
        saved = Path(tempfile.mkdtemp(dir=backup, prefix='installer-'))
        for name, _ in replacements:
            if (phone/name).exists():
                body = (phone/name).read_bytes()
                write_new(saved/name, body)
                check((saved/name).read_bytes() == body, 'Installer backup mismatch')
        check(current.read_bytes() == before, 'Installer changed during validation')
        updated = []
        try:
            for name, data in replacements:
                rebuild.bridge.atomic(phone/name, data)
                updated.append(name)
                check((phone/name).read_bytes() == data, 'Installer publication mismatch')
        except BaseException:
            for name in reversed(updated):
                if (saved/name).exists():
                    rebuild.bridge.atomic(phone/name, (saved/name).read_bytes())
                else:
                    (phone/name).unlink()
            raise
    print('Verified local installer and ZIP', version, 'build', code, 'SHA-256', digest)


def fetch(base, path, copy=None, *, rehearsal=False):
    root = base/'Vault'
    share = read_share(path)
    if copy is not None:
        # The package authenticates itself. A local copy has no folder IDs.
        inputs, anchor = unpack(root, share, copy.get('Mac', object_name(share)), None)
        check_anchor(vault.inventory(copy), anchor)
        return inputs, anchor
    drive = drive_api.Drive(root)
    folders, wire = drive.recovery_object(object_name(share))
    inputs, anchor = unpack(root, share, wire, folders)
    # Bind the ordinary Drive client only to IDs authenticated inside the capsule.
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        folder = Path(tmp)
        write_new(folder/'drive-folders.json', inputs['Vault/drive-folders.json'])
        bound = drive_api.Drive(folder, login=root)
        bound.check()
        check_anchor(vault.inventory(bound), anchor)
        check(rehearsal or bound.in_use(),
              'The backup does not use this Drive folder, so it may be out of date. See RECOVERY.md')
    return inputs, anchor


def require_empty(base):
    for directory in (base, base/'Phone', base/'Vault'):
        mac.private(directory, directory=True)
    disallowed = FILES + ('running.json', 'collector.lock', 'stop', 'mac-radio.json',
                          'strap.sqlite', 'strap.sqlite-wal', 'strap.sqlite-shm',
                          'strap.sqlite-journal', 'Vault/pixel-grants.sqlite')
    check(not any(os.path.lexists(base/name) for name in disallowed)
          and not any((base/'Phone').glob('Strap-Lab-Pixel-*.zip')),
          'Restore requires a newly prepared, offline installation')


def restore(base, path, copy=None, *, rehearsal=False):
    require_empty(base)
    mac.verify_software(base)
    inputs, anchor = fetch(base, path, copy, rehearsal=rehearsal)
    with tempfile.TemporaryDirectory(dir=base, prefix='.recovery-') as tmp:
        stage = Path(tmp)
        for directory in ('Vault', 'Phone'):
            (stage/directory).mkdir(mode=0o700)
        os.link(base/'Vault/seal', stage/'Vault/seal')
        for name in inputs:
            write_new(stage/name, inputs[name])
        mac.validate_phone(stage/'Phone', offline_recovery=True)
        drive = copy
        if drive is None:
            drive = drive_api.Drive(stage/'Vault', login=base/'Vault')
            drive.check()
        result = recovery_db.rebuild(stage, drive, vault.recovery_key(stage/'Vault'),
                                     stage/'strap.sqlite')
        rows = mac.validate_archive(stage)
        check_anchor(dict((n, name) for n, name, *_ in rows), anchor)
        require_empty(base)
        # Exclusive links protect existing paths. Publish the verified database last.
        published = []
        try:
            for name in (*inputs, 'strap.sqlite'):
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
    parser.add_argument('action', choices=('create', 'verify', 'restore', 'installer'))
    parser.add_argument('--archives', type=Path, help='Pinned Android SDK ZIP directory for installer')
    parser.add_argument('--base', type=Path, default=station.BASE)
    parser.add_argument('--share', type=Path, default=DEFAULT_SHARE)
    parser.add_argument('--copy', type=Path, help='Verify or restore from a local copy, without Google')
    parser.add_argument('--rehearsal', action='store_true',
                        help='Accept a Drive folder that the backup does not use')
    args = parser.parse_args()
    if (args.copy or args.rehearsal) and args.action not in ('verify', 'restore'):
        parser.error('--copy and --rehearsal only work with verify and restore')
    if args.rehearsal and args.base.expanduser().absolute() == station.BASE:
        parser.error('--rehearsal needs a separate --base')
    copy = None
    if args.copy:
        import drive_copy
        copy = drive_copy.Folder(args.copy.expanduser().absolute())
    base = args.base.expanduser().absolute()
    path = args.share.expanduser().absolute()
    if args.action == 'create':
        create(base, path)
    elif args.action == 'installer':
        from mobile import rebuild
        apk = release_apk(drive_api.Drive(base/'Vault'), rebuild.setup_phone.VERSION)
        with tempfile.TemporaryDirectory() as work:
            sdk = rebuild.sdk_files(Path(work), args.archives)
            promote(base, apk, next((sdk/'build-tools').glob('*/aapt2')).parent)
    elif args.action == 'restore':
        restore(base, path, copy, rehearsal=args.rehearsal)
    else:
        fetch(base, path, copy, rehearsal=args.rehearsal)
        print('Recovery package and archive checkpoint verified' +
              (' in the local copy.' if copy else ', original Drive folders too.'))


if __name__ == '__main__':
    try:
        main()
    except (OSError, sqlite3.Error, subprocess.SubprocessError, KeyError, TypeError,
            ValueError, zipfile.BadZipFile) as err:
        reason = str(err) if type(err) in (ValueError, drive_api.DriveError) else type(err).__name__
        raise SystemExit('Recovery stopped. ' + reason) from None
