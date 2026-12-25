"""A new owner's whole setup, with a simulated radio, app build, launchd and Drive."""
import asyncio
import base64
from contextlib import closing
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import continuous
import drive_api
import drive_grant
import first_run
from google_drive import Google
import ownership
import phone_drive
import pixel_sync
import recover
import test_recover
import vault


class FirstRun(unittest.TestCase):
    setUpClass = classmethod(test_recover.Recovery.setUpClass.__func__)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.base = self.home/'Strap Lab'
        for name in (first_run.mac.APP, 'Phone', 'Vault', 'runtime/bin'):
            (self.base/name).mkdir(mode=0o700, parents=True)
        self.base.chmod(0o700)
        (self.base/first_run.mac.APP/'station.py').touch()
        (self.base/'runtime/bin/python').touch()
        shutil.copy2(self.seal, self.base/'Vault/seal')
        self.answers, self.device = [], SimpleNamespace(address='AB-12', name='WHOOP 4A')
        for obj, name, value in ((first_run.station, 'BASE', self.base), (first_run.Path, 'home', lambda: self.home),
                                 (first_run.recover, 'DEFAULT_SHARE', self.home/'private/github.share'),
                                 (first_run, 'ask', lambda text: self.answers.pop(0))):
            self.swap(obj, name, value)
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)

    def swap(self, obj, name, value):
        active = patch.object(obj, name, value)
        active.start()
        self.addCleanup(active.stop)

    def run_step(self, step, *args, answers=(), **more):
        self.answers[:] = answers
        with redirect_stdout(io.StringIO()) as out:
            step(self.base, *args, **more)
        self.assertEqual(self.answers, [])
        return out.getvalue()

    def choose(self, day=''):
        async def found(seconds):
            return [(-40, 'WHOOP 4A', self.device), (-70, 'WHOOP other', SimpleNamespace(address='x'))]
        self.swap(first_run, 'nearby', found)
        self.run_step(first_run.strap, answers=['1', 'yes', day])
        return first_run.vault.expected(self.base)

    def launchd(self):
        self.started = []

        def run(cmd, **more):
            cmd = [str(c) for c in cmd]
            if cmd[1] == 'print':
                return SimpleNamespace(returncode=113)
            if cmd[1] == 'bootstrap':
                self.assertFalse(getattr(self, 'closing', 0))  # the old recorder is gone
                self.started.append(Path(cmd[3]).stem.rpartition('.')[2])
            return SimpleNamespace(returncode=0)
        self.swap(first_run, 'subprocess', SimpleNamespace(run=run, CalledProcessError=subprocess.CalledProcessError))
        self.swap(first_run.mac, 'tool', lambda name: '/bin/' + name)
        self.swap(first_run.mac, 'loaded', lambda ctl, domain, path, job:
                  job['Label'].rpartition('.')[2] in self.started)

    def steps(self):
        return dict(first_run.state(self.base))

    def test_strap_selection_is_private_and_final(self):
        self.assertIn('Next: ./setup.sh strap', self.run_step(first_run.status))
        pin, since = self.choose('2024-05-01')
        self.assertEqual(pin, continuous.identity(self.device))
        self.assertEqual(time.strftime('%Y', time.localtime(since)), '2024')
        for name in first_run.IDENTITY:
            self.assertEqual((self.base/name).stat().st_mode & 0o777, 0o600)
        with first_run.readonly(self.base) as db:
            self.assertEqual(vault.ident(db), (pin, since))
        self.assertFalse(list(self.base.glob('.enroll-*')))
        with self.assertRaisesRegex(ValueError, 'already has a strap'):
            self.run_step(first_run.strap)
        self.assertEqual(vault.expected(self.base), (pin, since))
        # The worker opens it the same way.
        store = first_run.archive.Archive(self.base/'strap.sqlite', pin, pinned=True, compact=True)
        self.addCleanup(store.close)
        self.assertEqual(store.since, since)

    def test_no_strap_without_a_clear_choice(self):
        async def found(seconds):
            return [(-40, 'WHOOP 4A', self.device)]
        self.swap(first_run, 'nearby', found)
        for answers in (['2'], ['0'], ['x'], ['1', 'no'], ['1', 'yes', '01.05.2024'], ['1', 'yes', '2999-01-01']):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                self.run_step(first_run.strap, answers=answers)
            self.assertFalse(first_run.chosen(self.base))
            self.assertEqual([n for n in first_run.IDENTITY if (self.base/n).exists()], [])

    def test_steps_need_their_predecessor(self):
        for step in (first_run.phone, first_run.start, first_run.pair, first_run.drive, first_run.history):
            with self.assertRaisesRegex(ValueError, 'Choose your strap first'):
                self.run_step(step)

    def test_phone_keys_are_made_once(self):
        self.choose()
        import rebuild

        def build(base, output, *, archives, fresh):
            self.assertTrue(fresh and (base/'collection-start').is_file())
            self.assertFalse(output.is_relative_to(base))  # as the real builder demands
            (output/'Private').mkdir(parents=True)
            for name in rebuild.TLS + rebuild.SIGNING:
                (output/'Private'/name).write_text(name)
            for name in (rebuild.bridge.APK, rebuild.setup_phone.RELEASE):
                (output/name).write_text(name)
            return 'sum'
        self.swap(rebuild, 'rebuild', build)
        self.swap(first_run, 'tools', lambda: None)
        self.run_step(first_run.phone)
        self.assertEqual((self.base/'Phone/signing.p12').read_text(), 'signing.p12')
        self.assertTrue(self.steps()['phone'] and not list(self.home.glob('.strap-phone-*')))
        with self.assertRaisesRegex(ValueError, 'keys already exist'):
            self.run_step(first_run.phone)

    def test_start_asks_once_and_never_replaces_a_service(self):
        pin, since = self.choose()
        self.launchd()
        self.run_step(first_run.start, answers=['no'])
        self.assertEqual(self.started, ['recorder'])
        self.assertFalse(ownership.controls_allowed(self.base, pin, since))
        (self.base/'Phone/server.pem').touch()
        self.run_step(first_run.start)
        self.assertEqual(self.started, ['recorder', 'phone'])
        path = self.home/'Library/LaunchAgents/local.straplab.phone.plist'
        path.write_bytes(b'other')
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.run_step(first_run.start)
        self.assertEqual(path.read_bytes(), b'other')

    def test_full_mode_needs_a_yes(self):
        pin, since = self.choose()
        self.launchd()
        self.run_step(first_run.start, answers=['yes'])
        self.assertTrue(ownership.controls_allowed(self.base, pin, since))

    def test_drive_from_nothing_to_a_recovery_file(self):
        self.choose('2024-05-01')
        self.launchd()
        google, source = Google(), 'a'*32
        uploads = google.make('script', dict(name=drive_api.PHONE_ROOTS[0], mimeType=drive_api.FOLDER))[1]['id']
        for obj, name, value in ((drive_api.http.client, 'HTTPSConnection', google.connection),
                                 (drive_grant, 'borrow', lambda base, found=None: ('script', 3600)),
                                 (drive_api.time, 'sleep', lambda s: None),
                                 (recover.mac, 'validate_phone', lambda root, **more: None),
                                 (phone_drive, 'claim', lambda url: 'c'*64),
                                 (phone_drive, 'ask', lambda url, key, names=(), **more: dict(folder=uploads))):
            self.swap(obj, name, value)
        guide = self.run_step(first_run.drive)
        self.assertIn(drive_grant.fingerprint(self.base), guide)
        address = 'https://script.google.com/macros/s/' + 'x'*30 + '/exec'
        self.assertIn('no readings', self.run_step(first_run.drive, address))
        key = vault.recovery_key(self.base/'Vault')
        self.assertFalse(self.steps()['drive'])
        now = int(time.time())
        pixel_sync.sync(self.base, dict(v=1, mode='off', source=source, after=0, rows=[
            [i, (now-20+i)*1000, 'hr', base64.b64encode(bytes([0, 60+i])).decode()] for i in range(1, 6)]))
        self.assertIn('after pairing', self.run_step(first_run.drive, address))
        for name in recover.FILES:
            if not (self.base/name).exists():
                recover.write_new(self.base/name, b'x')
        self.assertIn('Keep a copy', self.run_step(first_run.drive, address))
        self.assertEqual(self.started, ['vault'])
        self.assertEqual(vault.recovery_key(self.base/'Vault'), key)
        self.assertTrue(self.steps()['drive'])
        # Another Mac must not start a second archive with a new key there.
        os.unlink(self.base/'Vault/recovery.key')
        with self.assertRaisesRegex(ValueError, 'already holds'):
            self.run_step(first_run.drive, address)
        self.assertFalse((self.base/'Vault/recovery.key').exists())

    def test_history_needs_consent_the_mac_and_one_phone(self):
        pin, since = self.choose('2024-05-01')
        with self.assertRaisesRegex(ValueError, 'full mode'):
            self.run_step(first_run.history)
        first_run.station.authorize_controls(self.base)
        with self.assertRaisesRegex(ValueError, 'stays off'):
            self.run_step(first_run.history, answers=['no'])
        self.assertIn('Requested', self.run_step(first_run.history, answers=['yes']))
        self.assertIn('Requested', self.run_step(first_run.history))
        plan = dict(since=since, limit=9, cursor=10, wrap=3, pending=None, cleared=0, backedUp=0, archive_after=True)
        store = lambda: self.write("INSERT OR REPLACE INTO meta VALUES('history4',?)", json.dumps(plan))
        store()
        self.assertIn('not saved a first batch', self.run_step(first_run.history))
        plan['backedUp'] = 20
        store()
        self.assertIn('after the phone has synced', self.run_step(first_run.history))
        source = 'a'*32
        pixel_sync.sync(self.base, dict(v=1, mode='off', source=source, after=0, rows=[
            [1, int(time.time()-9)*1000, 'hr', base64.b64encode(bytes([0, 60])).decode()]]))
        self.assertIn('Mac and the phone', self.run_step(first_run.history))
        with first_run.readonly(self.base) as db:
            grant = pixel_sync._history_grant(self.base, db, pin, since, source)
        self.assertEqual(grant, dict(limit=9, cursor=10, pending=0, wrap=3))

    def test_history_off_for_older_readings_can_be_asked_again(self):
        _, since = self.choose()
        first_run.station.authorize_controls(self.base)
        self.write("INSERT INTO meta VALUES('history4',?)", json.dumps(
            dict(since=since, limit=9, cursor=10, finished=True, older=True, backedUp=0)))
        self.assertIn('before your start date', self.run_step(first_run.history, answers=['no']))
        self.assertIn('Requested', self.run_step(first_run.history, answers=['yes']))
        with first_run.readonly(self.base) as db:
            self.assertFalse(db.execute("SELECT 1 FROM meta WHERE k='history4'").fetchone())
            self.assertEqual(db.execute("SELECT v FROM meta WHERE k='history_enroll'").fetchone(), (str(since),))

    def test_interrupted_selection_names_the_leftovers(self):
        (self.base/'collection-start').write_text('1')
        with self.assertRaisesRegex(ValueError, 'Found only collection-start'):
            self.run_step(first_run.strap)
        self.assertEqual((self.base/'collection-start').read_text(), '1')

    def updating(self):
        self.choose()
        self.launchd()
        import rebuild
        self.release = rebuild.setup_phone.RELEASE
        for _, dst in first_run.mac.files(self.base):
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text('old')
        os.unlink(self.base/first_run.mac.APP/'localzone.py')
        for name in ('signing.p12', rebuild.bridge.APK):
            (self.base/'Phone'/name).write_text('mine')
        self.log, agent = [], self.home/'recorder.plist'
        agent.write_bytes(b'login')

        def stop():
            self.log.append('stop')
            agent.unlink()

        self.closing = 0

        def locked():
            self.closing = max(0, self.closing-1)
            return self.closing > 0

        def build(base, output, *, archives, fresh=False):
            self.assertFalse(fresh)
            self.log.append('build')
            output.mkdir()
            for name in (rebuild.bridge.APK, self.release):
                (output/name).write_text('new app')
        for obj, name, value in ((first_run.station, 'AGENT', agent), (first_run.station, 'STOP', self.base/'stop'),
                                 (first_run.station, 'stop', stop), (first_run.station, 'locked', locked),
                                 (first_run.time, 'sleep', lambda s: None), (rebuild, 'rebuild', build),
                                 (first_run, 'tools', lambda: None), (first_run, 'packages', lambda base: None),
                                 (first_run.mac, 'verify_software', lambda base: self.log.append('verify'))):
            self.swap(obj, name, value)
        return agent

    def test_update_switches_mac_and_app_together(self):
        agent = self.updating()
        self.assertIn('choose Update', self.run_step(first_run.update))
        self.assertEqual(self.log, ['build', 'stop', 'verify'])
        self.assertEqual((agent.read_bytes(), self.started), (b'login', ['recorder']))
        for src, dst in first_run.mac.files(self.base):
            self.assertEqual(dst.read_bytes(), src.read_bytes())
        self.assertEqual((self.base/'Phone'/self.release).read_text(), 'new app')
        self.assertEqual((self.base/'Phone/signing.p12').read_text(), 'mine')
        saved, = (self.base/'restore-points').iterdir()
        self.assertEqual((saved/'Phone/Strap-Lab.apk').read_text(), 'mine')
        self.assertIn('up to date', self.run_step(first_run.update))
        self.assertEqual(len(self.log), 3)

    def test_failed_update_restores_and_restarts(self):
        agent = self.updating()

        def broken(base):
            raise ValueError('Installed source differs')
        self.swap(first_run.mac, 'verify_software', broken)
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.run_step(first_run.update)
        app = self.base/first_run.mac.APP
        self.assertEqual({dst.read_text() for _, dst in first_run.mac.files(self.base) if dst.exists()}, {'old'})
        self.assertFalse((app/'localzone.py').exists() or (self.base/'Phone'/self.release).exists())
        self.assertEqual((self.base/'Phone/Strap-Lab.apk').read_text(), 'mine')
        self.assertEqual((agent.read_bytes(), self.started), (b'login', ['recorder']))

    def test_slow_old_recorder_is_awaited_and_replaced(self):
        agent = self.updating()

        def slow():
            agent.unlink()
            self.closing = 50
            raise SystemExit('Collector is still shutting down.')
        self.swap(first_run.station, 'stop', slow)
        with self.assertRaisesRegex(SystemExit, 'still shutting down'):
            self.run_step(first_run.update)
        self.assertEqual((agent.read_bytes(), self.started), (b'login', ['recorder']))
        self.assertFalse((self.base/'stop').exists())
        self.assertEqual({dst.read_text() for _, dst in first_run.mac.files(self.base) if dst.exists()}, {'old'})

    def test_update_waits_for_packages(self):
        self.updating()
        self.swap(first_run, 'packages', lambda base: 'uv pip install')
        with self.assertRaisesRegex(ValueError, 'uv pip install'):
            self.run_step(first_run.update)
        self.assertEqual(self.log, [])

    def write(self, sql, *values):
        with closing(sqlite3.connect(self.base/'strap.sqlite')) as db, db:
            db.execute(sql, values)


if __name__ == '__main__':
    unittest.main()
