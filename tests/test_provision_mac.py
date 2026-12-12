"""Fresh Mac provisioning must never modify an existing installation or touch BLE."""
import hashlib
import io
from contextlib import redirect_stderr
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import pixel_sync
import provision_mac as pm
import station
import vault


class ProvisionMac(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)/'Strap Lab'

    def file(self, name, data):
        path = self.base/name
        path.write_bytes(data)
        path.chmod(0o600)
        return path

    def state(self):
        self.base.mkdir(mode=0o700)
        (self.base/'Vault').mkdir(mode=0o700)
        (self.base/'Phone').mkdir(mode=0o700)
        pin = 'a' * 64
        self.file('selected-whoop.sha256', pin.encode('ascii'))
        self.file('collection-start', b'1700000000')
        key = b'x'*32
        self.file('Vault/recovery.key', key)
        self.file('Vault/drive-folders.json', json.dumps(
            {k: {'id': k} for k in ('Root', 'Mac', 'Pixel')}).encode())
        db = sqlite3.connect(self.file('strap.sqlite', b''))
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE packets(id INTEGER PRIMARY KEY, t REAL, received REAL);
            INSERT INTO packets VALUES(1,1700000001,1700000001);
            CREATE TABLE vault_receipts(n INTEGER PRIMARY KEY,name TEXT,hi INTEGER,
                                         aux INTEGER,stamp INTEGER,stage INTEGER);
            INSERT INTO vault_receipts VALUES(1,'first',1,0,1700000010,0);
        """)
        db.executemany('INSERT INTO meta VALUES(?,?)', [
            ('device', pin), ('collect_since', '1700000000'),
            ('quarantined_history4','{}'), ('vault_key_check', vault.key_check(key, 'first')),
            ('mac_verified_packet_id', '1')])
        db.commit()
        return db

    def test_existing_tree_or_link_is_never_replaced(self):
        self.state()
        link = self.base.parent/'other'
        link.symlink_to(self.base)
        with patch.object(pm.subprocess, 'run') as command:
            for path in (self.base, link):
                with self.assertRaises(ValueError):
                    pm.prepare(path)
            command.assert_not_called()
        self.assertEqual((self.base/'Vault/recovery.key').read_bytes(), b'x'*32)

    def test_failed_build_leaves_destination_available(self):
        with patch.object(pm,'tool', return_value='tool'), \
                patch.object(pm.subprocess,'run', side_effect=OSError('compiler')):
            with self.assertRaises(OSError):
                pm.prepare(self.base)
        self.assertFalse(self.base.exists())

    def test_prepare_software_only(self):
        with patch.object(pm,'tool', return_value='tool'), \
                patch.object(pm.subprocess, 'run') as command, patch.object(pm, 'verify_software'):
            pm.prepare(self.base)
        self.assertTrue(all(source.read_bytes() == dest.read_bytes()
                            for source, dest in pm.files(self.base)))
        self.assertFalse((self.base/'strap.sqlite').exists())
        self.assertFalse((self.base/'Vault/recovery.key').exists())
        self.assertFalse((self.base/'Phone/server.key').exists())
        self.assertNotIn('bootstrap', repr(command.call_args_list))
        self.assertEqual(len([c for c in command.call_args_list if 'venv' in c.args[0]]), 2)

    def test_reject_stale_history_commands_and_prestart(self):
        db = self.state()
        self.assertEqual(len(pm.validate_archive(self.base)), 1)
        for k in ('pending_63','pending_3','history4'):
            with db:
                db.execute('INSERT INTO meta VALUES(?,?)', (k,'{}'))
            with self.assertRaises(ValueError):
                pm.validate_archive(self.base)
            with db:
                db.execute('DELETE FROM meta WHERE k=?', (k,))
        with db:
            db.execute('UPDATE packets SET t=1')
        with self.assertRaises(ValueError):
            pm.validate_archive(self.base)

    def test_reject_wrong_key_pin_or_active_lease(self):
        db = self.state()
        self.file('Vault/recovery.key', b'y'*32)
        with self.assertRaises(ValueError):
            pm.validate_archive(self.base)
        self.file('Vault/recovery.key', b'x'*32)
        self.file('selected-whoop.sha256', b'b'*64)
        with self.assertRaises(ValueError):
            pm.validate_archive(self.base)
        self.file('selected-whoop.sha256', b'a'*64)
        db.executescript("CREATE TABLE pixel_lease(slot); INSERT INTO pixel_lease VALUES(1);")
        with self.assertRaises(ValueError):
            pm.validate_archive(self.base)

    def test_binding_changes_only_radio_and_requires_confirmation(self):
        self.state()
        pin = 'a'*64
        self.assertEqual(station.radio_pin(self.base, pin), pin)
        address = '11111111-2222-3333-4444-ABCDEF012345'
        with patch.object(pm.getpass, 'getpass', return_value=address) as prompt:
            with self.assertRaises(ValueError):
                pm.bind(self.base, False)
            prompt.assert_not_called()
            pm.bind(self.base, True)
            with self.assertRaises(ValueError):
                pm.bind(self.base, True)
            prompt.assert_called_once()
        expected = hashlib.sha256(address.casefold().encode()).hexdigest()
        self.assertEqual(station.radio_pin(self.base, pin), expected)
        self.assertEqual(vault.expected(self.base)[0], pin)
        self.assertNotIn(address, (self.base/'mac-radio.json').read_text())
        with self.assertRaises(ValueError):
            station.radio_pin(self.base, 'b'*64)
        (self.base/'mac-radio.json').chmod(0o644)
        with self.assertRaises(ValueError):
            station.radio_pin(self.base, pin)

    def test_launch_specs_for_replacement_home(self):
        agents = {job['Label'].split('.')[-1]: job for job in pm.agents(self.base)}
        self.assertEqual(set(agents), {'recorder','phone','vault'})
        self.assertEqual(agents['vault']['StartInterval'], 900)
        self.assertEqual(agents['recorder']['KeepAlive'], {'SuccessfulExit':False})
        for config in agents.values():
            self.assertEqual(plistlib.loads(plistlib.dumps(config)), config)
            self.assertTrue(config['ProgramArguments'][0].startswith(str(self.base)))
            self.assertTrue(config['ProgramArguments'][3].startswith(str(self.base)))
            self.assertTrue(config['WorkingDirectory'].startswith(str(self.base)))

    def test_registration_requires_explicit_vendor_controls(self):
        with patch.object(pm, 'tool') as lookup:
            for resume in (False, True):
                with self.assertRaisesRegex(ValueError, 'allow-vendor-controls'):
                    pm.register(resume=resume)
            lookup.assert_not_called()
        for flags in ([], ['--resume'], ['--allow-vendor']):
            with patch.object(pm.sys, 'argv', ['provision_mac.py', 'register', *flags]), \
                    patch.object(pm, 'register') as start, patch.object(pm.os, 'umask'), \
                    redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit):
                pm.main()
            start.assert_not_called()
            self.assertIn('--allow-vendor-controls', errors.getvalue())

    def test_control_consent_is_bound_to_archive_and_start(self):
        self.state()
        pin = 'a' * 64
        since = 1700000000
        allowed = station.controls_allowed
        self.assertFalse(allowed(self.base, pin, since))
        station.authorize_controls(self.base)
        self.assertTrue(allowed(self.base, pin, since))
        self.assertFalse(allowed(self.base, 'b' * 64, since))
        self.assertFalse(allowed(self.base, pin, since + 1))
        (self.base/'standard-only').touch()
        self.assertFalse(allowed(self.base, pin, since))
        (self.base/'standard-only').unlink()
        (self.base/'vendor-controls.json').write_text('invalid')
        self.assertFalse(allowed(self.base, pin, since))

    def test_existing_plist_prevents_registration_before_drive_access(self):
        home = self.base.parent
        target = home/'Library/LaunchAgents/local.straplab.phone.plist'
        target.parent.mkdir(parents=True)
        target.write_bytes(b'old')
        with patch.object(station, 'BASE', self.base), \
                patch.object(pm.Path,'home', return_value=home), \
                patch.object(pm,'tool',return_value='tool'), \
                patch.object(pm,'check') as check, patch.object(pm.subprocess,'run') as run:
            with self.assertRaises(ValueError):
                pm.register(allow_vendor_controls=True)
            run.assert_not_called()
            check.assert_not_called()
        self.assertEqual(target.read_bytes(), b'old')

    def registration(self):
        self.db = self.state()
        home = self.base.parent
        self.pending = self.base/'registration.pending'
        self.folder = home/'Library/LaunchAgents'
        self.launched = []
        self.active = {}
        self.fail_job = 'local.straplab.phone'
        self.fail_final_check = False
        self.lookup_error = 113

        def fake_launchctl(args, **options):
            self.assertEqual(args[0], 'launchctl')
            self.assertIn(args[1], ('print', 'bootstrap'))
            if args[1] == 'bootstrap':
                path = args[-1]
                job = plistlib.loads(path.read_bytes())
                label = job['Label']
                self.assertNotIn(label, self.active)
                self.launched.append(label)
                if label == self.fail_job:
                    self.fail_job = None
                    raise subprocess.CalledProcessError(5, args)
                lines = [f'path = {path}', 'arguments = {', *job['ProgramArguments'], '}']
                self.active[label] = '\n\t'.join(lines).encode()
            elif args[-1].count('/') == 2:
                body = self.active.get(args[-1].split('/')[-1])
                if body and self.fail_final_check and args[-1].endswith('.recorder'):
                    self.fail_final_check = False
                    raise subprocess.CalledProcessError(5, args)
                return subprocess.CompletedProcess(args, 0 if body else self.lookup_error, body)
            return subprocess.CompletedProcess(args, 0)

        def replace(target, name, *args, **kwargs):
            fake = patch.object(target, name, *args, **kwargs)
            self.addCleanup(fake.stop)
            return fake.start()

        replace(station, 'BASE', self.base)
        replace(pm.Path, 'home', return_value=home)
        replace(pm, 'tool', side_effect=lambda name: name)
        replace(pm.subprocess, 'run', side_effect=fake_launchctl)
        replace(pm.drive_api, 'Drive')
        self.phone = replace(pm, 'validate_phone')
        self.software = replace(pm, 'verify_software')
        self.inventory = replace(vault, 'inventory', return_value={1: 'first'})

    def interrupted(self):
        with self.assertRaises(subprocess.CalledProcessError):
            pm.register(allow_vendor_controls=True)
        self.assertTrue(self.pending.is_file())
        self.launched.clear()

    def test_resume_only_missing_jobs_without_replacing_files(self):
        self.registration()
        self.interrupted()
        self.assertEqual(list(self.active), ['local.straplab.vault'])
        existing = [(f, f.stat().st_ino, f.read_bytes()) for f in self.folder.iterdir()]
        self.assertEqual(len(existing), 2)
        with self.assertRaises(ValueError):
            pm.register(allow_vendor_controls=True)
        pm.register(resume=True, allow_vendor_controls=True)
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.launched, ['local.straplab.phone', 'local.straplab.recorder'])
        for path, inode, data in existing:
            self.assertEqual((path.stat().st_ino, path.read_bytes()), (inode, data))
        for verify in (self.phone, self.software, self.inventory):
            self.assertEqual(verify.call_count, 2)
        with self.assertRaises(ValueError):
            pm.register(resume=True, allow_vendor_controls=True)

    def test_resume_requires_matching_plists_loaded_arguments_and_registration(self):
        self.registration()
        self.interrupted()
        job = 'local.straplab.vault'
        original = self.active[job]
        self.active[job] = original.replace(b'vault_service.py', b'other.py')
        with self.assertRaisesRegex(ValueError, 'Loaded service differs'):
            pm.register(resume=True, allow_vendor_controls=True)
        self.active[job] = original
        self.pending.write_bytes(b'wrong installation')
        with self.assertRaisesRegex(ValueError, 'Pending registration'):
            pm.register(resume=True, allow_vendor_controls=True)
        path = self.folder/'local.straplab.phone.plist'
        path.write_bytes(b'foreign job')
        with self.assertRaisesRegex(ValueError, 'Login file differs'):
            pm.register(resume=True, allow_vendor_controls=True)
        self.assertEqual(path.read_bytes(), b'foreign job')
        self.assertFalse(self.launched)

    def test_resume_rechecks_state_and_drive_before_starting_anything(self):
        self.registration()
        self.interrupted()
        self.inventory.return_value = {1: 'first', 2: 'unexpected'}
        with self.assertRaisesRegex(ValueError, 'Drive changed'):
            pm.register(resume=True, allow_vendor_controls=True)
        self.inventory.return_value = {1: 'first'}
        with self.db:
            self.db.execute("INSERT INTO meta VALUES('pending_63', '1')")
        with self.assertRaisesRegex(ValueError, 'quarantined'):
            pm.register(resume=True, allow_vendor_controls=True)
        self.assertFalse(self.launched)
        self.assertTrue(self.pending.exists())

    def test_resume_allows_only_a_new_lease_from_the_loaded_bridge(self):
        self.registration()
        self.fail_job = 'local.straplab.recorder'
        self.interrupted()
        with self.db:
            pixel_sync._schema(self.db)
            self.db.execute("INSERT INTO pixel_sources(source, ack) VALUES('phone', 0)")
            self.db.execute("""INSERT INTO pixel_lease(slot,source,updated)
                               VALUES(1,'phone',1)""")
        with self.assertRaisesRegex(ValueError, 'old Pixel lease'):
            pm.register(resume=True, allow_vendor_controls=True)
        with self.db:
            self.db.execute('UPDATE pixel_lease SET updated=?', (time.time(),))
        with self.assertRaisesRegex(ValueError, 'old Pixel lease'):
            pm.check(self.base)
        pm.register(resume=True, allow_vendor_controls=True)
        self.assertEqual(self.launched, ['local.straplab.recorder'])

    def test_unavailable_launchctl_is_not_a_missing_service(self):
        self.registration()
        self.lookup_error = 1
        with self.assertRaises(subprocess.CalledProcessError):
            pm.register(allow_vendor_controls=True)
        self.inventory.assert_not_called()
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.pending.exists())

    def test_interrupted_final_confirmation_never_restarts_a_running_recorder(self):
        self.registration()
        self.fail_job = None
        self.fail_final_check = True
        self.interrupted()
        self.assertEqual(len(self.active), 3)
        self.file('collector.lock', b'')
        pm.register(resume=True, allow_vendor_controls=True)
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.launched)
        self.assertTrue((self.base/'collector.lock').exists())

    def test_resume_cannot_create_a_marker_or_start_an_unchecked_installation(self):
        self.registration()
        with self.assertRaisesRegex(ValueError, 'registration.pending'):
            pm.register(resume=True, allow_vendor_controls=True)
        self.inventory.return_value = {}
        with self.assertRaisesRegex(ValueError, 'missing or changed'):
            pm.register(allow_vendor_controls=True)
        self.assertFalse(self.launched)
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.folder.exists())
