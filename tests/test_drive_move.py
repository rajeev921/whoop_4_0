import base64
from contextlib import closing
import fcntl
import gzip
import hmac
import json
from pathlib import Path
import secrets
import shutil
import tempfile
import unittest
from unittest.mock import patch

import archive
import drive_api
import drive_copy
import drive_grant
import drive_move
from google_drive import Google, ROOT
import ownership
import pixel_drive
import pixel_sync
import recover
import test_recover
import vault
import vault_service

SINCE = 1700000000


class DriveMoveTests(unittest.TestCase):
    setUpClass = classmethod(test_recover.Recovery.setUpClass.__func__)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        parent = Path(temp.name)
        self.parent, self.base, self.root = parent, parent/'Strap Lab', parent/'copy'
        self.share = parent/'private/github.share'
        for name in ('Vault', 'Phone'):
            (self.base/name).mkdir(mode=0o700, parents=True)
        self.base.chmod(0o700)
        shutil.copy2(self.seal, self.base/'Vault/seal')
        for name in recover.FILES:
            if not name.endswith(drive_move.BINDING):
                recover.write_new(self.base/name, secrets.token_bytes(32))
        (self.base/'collection-start').write_text(str(SINCE))
        (self.base/'selected-whoop.sha256').write_text('b'*64)
        recover.write_new(self.base/'Vault/phone-script.json', b'{}')
        self.key = vault.recovery_key(self.base/'Vault')
        self.google = Google()
        for obj, name, value in ((drive_api.http.client, 'HTTPSConnection', dict(side_effect=self.google.connection)),
                                 (drive_api, '_token', dict(return_value='full')),
                                 (drive_grant, 'borrow', dict(side_effect=self.lend)),
                                 (drive_api.time, 'sleep', {}),
                                 (drive_copy, 'subprocess', {}),
                                 (recover.mac, 'validate_phone', {}), (recover.mac, 'verify_software', {})):
            active = patch.object(obj, name, **value)
            setattr(self, 'patched_' + name, active.start())
            self.addCleanup(active.stop)
        store = archive.Archive(self.base/'strap.sqlite', 'b'*64, pinned=True, compact=True)
        self.addCleanup(store.close)
        (self.base/'strap.sqlite').chmod(0o600)
        self.db = store.db
        ownership.initialize(self.db, SINCE)
        self.source, self.sequence = 'a'*32, 0
        self.live = drive_api.Drive(self.base/'Vault')
        self.live.setup()
        # The script's own folder and one phone file in it, seen by both grants.
        self.uploads = self.google.make('script', dict(name=drive_api.PHONE_ROOTS[0], mimeType=drive_api.FOLDER))[1]['id']
        self.read(4)
        self.phone_file(self.google.find('Pixel', self.google.find(drive_api.ROOT_NAME)), 'full', 1, 2)
        self.phone_file(self.uploads, 'script', 3, 2)
        self.backup()
        recover.create(self.base, self.share)
        with closing(pixel_drive._cache(self.base, create=True)) as cache, cache:
            cache.execute('INSERT INTO paired VALUES(?,?)', (self.source, b'x'*32))
            cache.execute('INSERT INTO phone_drive VALUES(?,?,1)', (self.source, 'f'*64))
            cache.execute("INSERT INTO slots VALUES('s',?,1,'u')", (self.source,))
        drive_grant.fingerprint(self.base)

    def lend(self, base, found=None):
        drive_grant._key(base)  # Fails where the installation's keys are not.
        return 'script', 3600

    def rows(self, first, count):
        return [[i, (SINCE+i)*1000, 'hr', base64.b64encode(bytes([0, 60 + i % 90])).decode()]
                for i in range(first, first+count)]

    def read(self, count):
        """New readings on the Mac."""
        pixel_sync.sync(self.base, dict(v=1, mode='off', source=self.source, after=self.sequence,
                                        rows=self.rows(self.sequence+1, count)))
        self.sequence += count

    def phone_file(self, folder, grant, first, count):
        body = json.dumps(dict(v=1, source=self.source, rows=self.rows(first, count))).encode()
        derived = hmac.digest(self.key, b'pixel-v1:' + self.source.encode(), 'sha256')
        wire = self.source.encode() + vault.crypt(self.base/'Vault', 'seal', derived, gzip.compress(body))
        name = secrets.token_hex(16) + '.slp'
        self.google.make(grant, dict(name=name, mimeType=drive_api.BINARY, parents=[folder]), wire)
        return name

    def drive(self):
        return drive_api.Drive(self.base/'Vault')

    def backup(self):
        return vault.cycle(self.base, self.drive(), self.key, count=2, reclaim=False)

    def sync(self):
        return drive_copy.sync(self.drive(), self.root, report=lambda line: None)

    def move(self, what, *args, **more):
        return getattr(drive_move, what)(self.base, self.root, *args, report=lambda line: None, **more)

    def tree(self, name):
        top = self.google.find(name)
        return {kind: self.google.names(self.google.find(kind, top)) for kind in ('Mac', 'Pixel')}

    def files(self, name):
        return {kind: [n for n in names if not n.endswith('.slm')] for kind, names in self.tree(name).items()}

    def marks(self, name):
        return [n for n in self.tree(name)['Mac'] if n.endswith('.slm')]

    def binding(self):
        return (self.base/'Vault'/drive_move.BINDING).read_bytes()

    def test_move_there_and_back(self):
        self.sync()
        old, before = self.tree(drive_api.ROOT_NAME), self.binding()
        segments = [n for n in old['Mac'] if n.endswith('.slv')]
        self.assertEqual(self.move('copy')['added'], len(segments) + 1)
        self.assertEqual(self.move('copy')['added'], 0)
        self.assertEqual(self.binding(), before)
        new = self.tree(drive_api.SCRIPT_ROOT)
        self.assertEqual(new, dict(Mac=segments, Pixel=old['Pixel']))
        # The running backup keeps working in the old folder, and more arrives there.
        self.read(3)
        self.backup()
        self.phone_file(self.google.find('Pixel', self.google.find(drive_api.ROOT_NAME)), 'full', 5, 3)
        self.assertEqual(self.tree(drive_api.SCRIPT_ROOT), new)

        self.move('switch', self.share)
        self.assertNotEqual(self.binding(), before)
        old, new = self.tree(drive_api.ROOT_NAME), self.tree(drive_api.SCRIPT_ROOT)
        self.assertEqual(self.files(drive_api.SCRIPT_ROOT), self.files(drive_api.ROOT_NAME))
        self.assertEqual(self.marks(drive_api.ROOT_NAME), ['left-000001.slm'])
        self.assertEqual(self.marks(drive_api.SCRIPT_ROOT), ['used-000001.slm'])
        self.assertEqual(self.sync()['added'], 0)  # The switch refreshed the copy.
        with closing(pixel_drive._cache(self.base)) as cache:
            self.assertEqual(cache.execute('SELECT count(*) FROM slots').fetchone(), (0,))
        # From here on nothing needs the full access.
        self.patched__token.side_effect = AssertionError('full access used')
        self.read(2)
        self.assertEqual(self.backup()['uploaded'], 1)
        self.assertEqual(self.drive().owner_stamp(), self.live.owner_stamp())
        self.assertGreater(len(self.tree(drive_api.SCRIPT_ROOT)['Mac']), len(old['Mac']))
        self.assertEqual(self.tree(drive_api.ROOT_NAME), old)
        recover.create(self.base, self.share)
        self.assertEqual(self.sync()['added'], 1)
        self.assertEqual(len(list((self.root/'Mac').glob('replaced-*.slk'))), 1)
        self.assertEqual(self.sync()['added'], 0)
        self.assertEqual(drive_copy.check(self.base, self.root, self.key)['packets'], self.sequence)
        self.patched__token.side_effect = None

        # A link the phone still held leads into the old folder.
        name = self.phone_file(self.google.find('Pixel', self.google.find(drive_api.ROOT_NAME)), 'full', 8, 2)
        shutil.move(self.root, self.parent/'elsewhere')  # It does not need the local copy.
        late = vault_service.after_move(self.base)
        self.assertEqual((late['found'], late['added']), (1, 1))
        self.assertRegex(late['repeatAfter'], '^20')
        self.assertIn(name, self.tree(drive_api.SCRIPT_ROOT)['Pixel'])
        self.assertIsNone(vault_service.after_move(self.base))  # not every few minutes
        now = drive_move.time.time()
        with patch.object(drive_move.time, 'time', return_value=now + 7 * 3600):
            self.patched__token.side_effect = OSError('no access')
            self.assertEqual(vault_service.after_move(self.base), 'OSError')
            self.assertIsNone(vault_service.after_move(self.base))
            self.patched__token.side_effect = None
        with patch.object(drive_move.time, 'time', return_value=now + 7 * 86400):
            self.assertEqual(vault_service.after_move(self.base), dict(found=0, added=0, repeatAfter=None))
        with patch.object(drive_move.time, 'time', return_value=now + 9 * 86400):
            self.assertIsNone(vault_service.after_move(self.base))  # finished for good
        self.assertEqual(self.sync()['onlyHere'], 0)
        shutil.rmtree(self.parent/'elsewhere')

        after = self.binding()
        self.assertEqual(self.move('back')['added'], 1)
        self.assertEqual(self.binding(), before)
        self.read(2)
        self.assertEqual(self.backup()['uploaded'], 1)
        # And once more to the new folder, with what the old one got since.
        self.move('switch', self.share)
        self.assertEqual(self.binding(), after)
        self.assertEqual(vault.verify(self.base, self.drive(), self.key)['packets'], self.sequence)

    def replacement(self, name):
        base = self.parent/name
        for part in ('Vault', 'Phone'):
            (base/part).mkdir(mode=0o700, parents=True)
        base.chmod(0o700)
        shutil.copy2(self.seal, base/'Vault/seal')
        return base

    def test_recovery_after_the_move(self):
        self.sync()
        self.move('copy')
        self.move('switch', self.share)
        self.sync()
        self.patched__token.side_effect = AssertionError('full access used')
        # Through the script on a new Mac that has a key for it.
        fresh = self.replacement('new Mac')
        drive_grant.fingerprint(fresh)
        self.assertEqual(recover.restore(fresh, self.share)['packets'], self.sequence)
        self.assertEqual((fresh/'Vault'/drive_move.BINDING).read_bytes(), self.binding())
        # From the local copy, without Google.
        self.patched_HTTPSConnection.side_effect = AssertionError('Google used')
        offline = self.replacement('offline Mac')
        copy = drive_copy.Folder(self.root)
        self.assertEqual(recover.restore(offline, self.share, copy)['packets'], self.sequence)
        self.assertEqual(recover.source_files(offline), recover.source_files(self.base))
        next((self.root/'Mac').glob('*.slv')).unlink()
        with self.assertRaises(ValueError):
            recover.fetch(self.replacement('third'), self.share, copy)

    def test_recovery_never_takes_the_folder_that_was_left(self):
        def restored(name, *, key, **more):
            fresh = self.replacement(name)
            if key:
                drive_grant.fingerprint(fresh)
            return recover.restore(fresh, self.share, **more)['packets']
        self.sync()
        self.move('copy')
        drive_move.package(self.base, self.share)
        with self.assertRaisesRegex(ValueError, 'does not use'):
            restored('too early', key=True)
        self.assertEqual(restored('rehearsal', key=True, rehearsal=True), self.sequence)
        self.move('switch', self.share)
        self.read(5)
        self.backup()
        with self.assertRaisesRegex(ValueError, 'does not use'):
            restored('rclone after switch', key=False)
        self.assertEqual(restored('script after switch', key=True), self.sequence)
        self.move('back')
        self.read(5)
        self.backup()
        with self.assertRaisesRegex(ValueError, 'does not use'):
            restored('script after back', key=True)
        self.assertEqual(restored('rclone after back', key=False), self.sequence)
        self.sync()
        self.assertEqual(restored('copy after back', key=False, copy=drive_copy.Folder(self.root)), self.sequence)

    def test_the_old_folder_is_refused_even_without_a_mark(self):
        self.sync()
        self.move('copy')
        self.move('switch', self.share, ended=True)
        self.assertEqual(self.marks(drive_api.ROOT_NAME), [])
        with self.assertRaisesRegex(ValueError, 'does not use'):
            recover.restore(self.replacement('found again'), self.share)
        # Going there and back again leaves an older 'used' in the old folder.
        self.move('back')
        self.assertGreater(recover.restore(self.replacement('back'), self.share)['packets'], 0)
        self.move('switch', self.share, ended=True)
        self.assertEqual(self.marks(drive_api.ROOT_NAME)[-1], 'used-000002.slm')
        with self.assertRaisesRegex(ValueError, 'does not use'):
            recover.restore(self.replacement('found twice'), self.share)

    def test_a_switch_stopped_anywhere_can_go_on_or_back(self):
        self.sync()
        self.move('copy')
        drive_move.package(self.base, self.share)
        before = self.binding()
        real = drive_copy._write

        class Killed(BaseException):
            pass

        def count(work, stop):
            seen = [0]

            def step(call):
                def run(*args, **more):
                    seen[0] += 1
                    if seen[0] == stop:
                        raise Killed
                    return call(*args, **more)
                return run
            with patch.object(drive_copy, '_write', step(real)), \
                    patch.object(drive_api.Drive, 'put', step(drive_api.Drive.put)):
                try:
                    work()
                except Killed:
                    pass
                else:
                    return None
            return seen[0]
        for finish in ('switch', 'back'):
            for stop in range(1, 30):
                with self.subTest(finish=finish, stop=stop):
                    self.read(1)
                    self.backup()
                    ended = count(lambda: self.move('switch', self.share), stop) is None
                    # The backup itself must work wherever the switch stopped.
                    self.read(1)
                    self.backup()
                    if finish == 'switch':
                        if not ended:
                            self.move('switch', self.share)
                        self.assertNotEqual(self.binding(), before)
                        self.move('back')
                    elif ended or drive_move._state(self.base)[1].get('open'):
                        self.move('back')
                    self.assertEqual(self.binding(), before)
                    entries = self.live.files('Mac')
                    self.assertTrue(drive_api.in_use(entries, drive_api.ROOT_NAME))
                if ended:
                    break
            self.assertGreater(stop, 5)
        self.assertEqual(vault.verify(self.base, self.drive(), self.key)['packets'], self.sequence)

    def test_only_one_run_at_a_time(self):
        with patch('station.BASE', self.base), patch.object(drive_copy, 'default', return_value=self.root), \
                patch('builtins.print') as shown:
            self.sync()
            with drive_move._alone(self.base):
                for action in ('copy', 'package', 'switch', 'late', 'back'):
                    with self.assertRaisesRegex(SystemExit, 'still working'):
                        drive_move.main([action])
            self.assertFalse((self.base/'Vault/move/new'/drive_move.BINDING).exists())
            drive_move.main(['copy'])
            self.assertGreater(shown.call_args.args[0]['added'], 0)

    def test_leftovers_of_a_killed_package_are_removed(self):
        self.sync()
        self.move('copy')
        left = self.base/'Vault/move/.stage-killed/Vault'
        left.mkdir(parents=True)
        (left/'recovery.key').hardlink_to(self.base/'Vault/recovery.key')
        drive_move.package(self.base, self.share)
        self.assertEqual(list((self.base/'Vault/move').glob('.stage-*')), [])
        self.assertEqual(vault.recovery_key(self.base/'Vault'), self.key)

    def test_a_repeated_first_folder_is_still_one_folder(self):
        # Google makes the folder, answers with an error and lists it late.
        self.sync()
        answer, broken = self.google.answer, [True]

        def flaky(method, url, body, headers):
            result = answer(method, url, body, headers)
            if broken[0] and method == 'POST' and body and b'Strap Lab Archive' in body:
                broken[0] = False
                return 503, {}, None
            return result
        with patch.object(self.google, 'answer', flaky):
            self.move('copy')
        self.assertFalse(broken[0])
        self.assertEqual(self.google.names(ROOT).count(drive_api.SCRIPT_ROOT), 1)

    def test_a_folder_google_lists_late_is_not_made_twice(self):
        self.sync()
        answer, hidden = self.google.answer, [True]

        def late(method, url, body, headers):
            status, reply, location = answer(method, url, body, headers)
            if hidden[0] and status == 200 and isinstance(reply, dict) and 'files' in reply:
                reply = dict(files=[i for i in reply['files'] if i['name'] != drive_api.SCRIPT_ROOT])
            return status, reply, location
        with patch.object(self.google, 'answer', late):
            for _ in range(2):
                with self.assertRaisesRegex(drive_api.DriveError, 'missing'):
                    self.move('copy')
            hidden[0] = False
            self.move('copy')
        self.assertEqual(self.google.names(ROOT).count(drive_api.SCRIPT_ROOT), 1)

    def test_nothing_switches_unless_everything_is_there(self):
        self.sync()
        before = self.binding()

        def refused(text, work):
            with self.assertRaisesRegex((ValueError, OSError), text):
                work()
            self.assertEqual(self.binding(), before)
        switch = lambda **more: self.move('switch', self.share, **more)
        refused('Run copy first', switch)
        refused('old folder', lambda: self.move('back'))
        refused('after a switch', lambda: drive_move.late(self.base))
        self.move('copy')
        with (self.base/'Vault/job.lock').open('a') as busy:
            fcntl.flock(busy, fcntl.LOCK_EX)
            refused('backup is running', switch)
        with closing(pixel_drive._cache(self.base)) as cache, cache:
            cache.execute('UPDATE phone_drive SET autonomous=0')
        refused('phone still needs', switch)
        with closing(pixel_drive._cache(self.base)) as cache, cache:
            self.assertEqual(cache.execute('SELECT count(*) FROM slots').fetchone(), (1,))
            cache.execute('UPDATE phone_drive SET autonomous=1')
        # The old access has ended and the copy misses the last segment.
        self.read(2)
        self.backup()
        self.patched__token.side_effect = drive_api.DriveError('Configured Drive unavailable')
        refused('unavailable', switch)
        refused('missing or changed', lambda: switch(ended=True))
        self.patched__token.side_effect = None
        self.sync()
        self.patched__token.side_effect = drive_api.DriveError('Configured Drive unavailable')
        switch(ended=True)
        self.assertNotEqual(self.binding(), before)

    def test_interrupted_and_damaged_copies(self):
        self.sync()
        # Google accepts an upload, then the readback fails.
        names, refuse = [], [True]

        def fail(method, url, grant):
            if refuse[0] and method == 'GET' and 'alt=media' in url and grant == 'script':
                names.append(url)
                return 404
        self.google.fail = fail
        with self.assertRaises(drive_api.DriveError):
            self.move('copy')
        pending = self.base/'Vault/move/new/pending'
        self.assertIn(pending.read_text(), self.tree(drive_api.SCRIPT_ROOT)['Mac'])
        with self.assertRaises(drive_api.DriveError):
            self.move('copy')
        self.assertEqual(len(names), 2)
        self.assertEqual(len(self.tree(drive_api.SCRIPT_ROOT)['Mac']), 1)
        refuse[0] = False
        self.move('copy')
        self.assertFalse(pending.exists())
        # Google stores something else, but describes it correctly.
        self.read(2)
        self.backup()
        self.sync()
        make = self.google.make
        with patch.object(self.google, 'make', side_effect=lambda grant, meta, data=None:
                          make(grant, meta, data and b'other')), self.assertRaises((ValueError, OSError)):
            self.move('copy')
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.move('copy')
        self.google.items.popitem()
        # Even an answer that fits its own description is compared with the copy.
        get = drive_api.Drive.get
        with patch.object(drive_api.Drive, 'get', lambda *a: get(*a) + b'x'), \
                self.assertRaisesRegex(ValueError, 'readback differs'):
            self.move('copy')
        self.move('copy')
        # A different file under a known name stops everything.
        mac = self.google.find('Mac', self.google.find(drive_api.SCRIPT_ROOT))
        item = next(i for i in self.google.items.values() if i['parents'] == [mac])
        item['sha256Checksum'] = '0'*64
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.move('copy')

    def test_the_binding_decides_the_access(self):
        root = self.parent/'bindings'
        root.mkdir()
        path = root/drive_move.BINDING
        self.assertFalse(drive_api.scripted(root))
        self.assertTrue(drive_api.scripted(root, self.base/'Vault'))
        for name, expected in ((drive_api.ROOT_NAME, False), (drive_api.SCRIPT_ROOT, True), (None, False)):
            path.write_text(json.dumps(dict(Root=dict(name=name))))
            self.assertEqual(drive_api.scripted(root, self.base/'Vault'), expected)
        for broken in ('[]', '{', '{"Root":1}'):
            path.write_text(broken)
            with self.assertRaises(drive_api.DriveError):
                drive_api.scripted(root)

    def test_installers_live_beside_the_archive_that_is_in_use(self):
        self.google.make('full', dict(name=drive_api.INSTALLERS, mimeType=drive_api.FOLDER))
        self.assertEqual(self.drive().installers()['parents'], [ROOT])
        self.sync()
        self.move('copy')
        self.move('switch', self.share)
        with self.assertRaisesRegex(drive_api.DriveError, 'missing'):
            self.drive().installers()
        inside = self.google.find(drive_api.SCRIPT_ROOT)
        self.assertEqual(self.drive().installers(create=True)['parents'], [inside])
        self.assertEqual(self.google.names(inside), ['Mac', 'Pixel', drive_api.INSTALLERS])

    def test_connecting_another_script_must_not_hide_the_archive(self):
        url = 'https://script.google.com/macros/s/' + 'A'*40 + '/exec'
        saved = self.base/'Vault/phone-script.json'
        saved.write_text(json.dumps(dict(url=url, key='ab'*32)))
        self.sync()
        self.move('copy')
        self.move('switch', self.share)
        with patch.object(drive_grant.phone_drive, 'ask', return_value=dict(folder=self.uploads)):
            drive_grant.phone_drive.connect(self.base, url)
            self.patched_borrow.assert_called_with(self.base, dict(url=url, key='ab'*32))
            before = saved.read_bytes()
            for item in self.google.items.values():
                if item['name'] == drive_api.SCRIPT_ROOT:
                    item['maker'] = 'another script'
            with self.assertRaisesRegex(OSError, 'missing'):
                drive_grant.phone_drive.connect(self.base, url)
            self.assertEqual(saved.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, 'Move it back first'):
            drive_grant.phone_drive.disconnect(self.base)
        self.assertEqual(saved.read_bytes(), before)

    def test_lent_access_errors(self):
        busy = drive_grant.phone_drive.Refused('busy')
        for answer, shown in ((drive_grant.phone_drive.Refused('mac'), 'refused: mac'), (OSError('x'), 'no access'),
                              (ValueError('x'), 'no access'), ([busy]*3, 'busy'), ([('t', 60)]*3, 'about to end')):
            self.patched_borrow.side_effect = answer
            with self.subTest(shown=shown), self.assertRaisesRegex(drive_api.DriveError, shown):
                drive_api._lent(self.base, None)
        self.patched_borrow.side_effect = [busy, ('t', 3600)]
        self.assertEqual(drive_api._lent(self.base, None), ('t', 900))
        self.patched_borrow.side_effect = [('t', 60), ('u', 3600)]
        self.assertEqual(drive_api._lent(self.base, None), ('u', 900))
        self.patched_borrow.side_effect = [('t', 500)]
        self.assertEqual(drive_api._lent(self.base, None), ('t', 440))


if __name__ == '__main__':
    unittest.main()
