"""Offline split recovery tests with a real CryptoKit helper and synthetic keys."""
import json
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import archive
import drive_api
import ownership
import recover
import vault


class Remote:
    def __init__(self):
        self.items = {}
        self.folders = {name: {'id': name} for name in ('Root', 'Mac', 'Pixel')}

    def files(self, folder):
        if folder == 'Pixel':
            return []
        return [dict(name=k, sha256Checksum=vault.digest(v), size=len(v))
                for k, v in self.items.items()]

    def get(self, folder, name):
        return self.items[name]

    def put(self, folder, name, data):
        if folder != 'Mac' or name in self.items:
            raise AssertionError('Unexpected write')
        self.items[name] = data

    def check(self):
        return self.folders

    def recovery_object(self, name):
        return self.folders, self.items[name]


class Recovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.seal = Path(temp.name)/'seal'
        subprocess.run(['swiftc', '-module-cache-path', cls.seal.parent/'cache',
                        Path(__file__).resolve().parents[1]/'mobile/Seal.swift', '-o', cls.seal],
                       check=True)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        parent = Path(temp.name)
        self.share = parent/'private/github.share'
        self.src, self.dest = parent/'source', parent/'replacement'
        self.drive = Remote()
        for base in (self.src, self.dest):
            base.mkdir(mode=0o700)
            for name in ('Vault', 'Phone'):
                (base/name).mkdir(mode=0o700)
            shutil.copy2(self.seal, base/'Vault/seal')
        for name in recover.FILES:
            recover.write_new(self.src/name, secrets.token_bytes(32))
        (self.src/'Vault/drive-folders.json').write_text(json.dumps(self.drive.folders))
        (self.src/'collection-start').write_text('1700000000')
        (self.src/'selected-whoop.sha256').write_text('b'*64)
        self.key = vault.recovery_key(self.src/'Vault')
        store = archive.Archive(self.src/'strap.sqlite', 'b'*64, pinned=True, compact=True)
        self.addCleanup(store.close)
        (self.src/'strap.sqlite').chmod(0o600)
        ownership.initialize(store.db, 1700000000)
        with store.db:
            store.db.execute('CREATE TABLE history_aux(fingerprint BLOB PRIMARY KEY,t,received,raw)')
            store.db.execute('INSERT INTO history_aux VALUES(?,?,?,?)',
                             (b'dummy', 1700000001, 1700000001, b'aux'))
        vault.cycle(self.src, self.drive, self.key, reclaim=False)
        for obj, func, value in [(drive_api, 'Drive', self.drive),
                                 (recover.mac, 'validate_phone', None),
                                 (recover.mac, 'verify_software', None)]:
            active = patch.object(obj, func, return_value=value)
            active.start()
            self.addCleanup(active.stop)

    def enroll(self):
        recover.create(self.src, self.share)
        return recover.object_name(self.share.read_bytes())

    def test_roundtrip_ignores_extra_files_and_preserves_live_state(self):
        (self.src/'Phone/grants').write_bytes(b'excluded')
        name = self.enroll()
        share = self.share.read_bytes()
        wire = self.drive.items[name]
        self.assertNotIn(self.key, share)
        self.assertNotIn(self.key, wire)
        self.assertNotIn(share[len(recover.GIT_HEADER):], wire)
        self.assertEqual(self.enroll(), name)
        self.assertEqual(self.drive.items[name], wire)
        self.assertEqual(recover.restore(self.dest, self.share)['auxiliary'], 1)
        self.assertEqual(recover.source_files(self.src), recover.source_files(self.dest))
        self.assertFalse((self.dest/'Phone/grants').exists())
        with self.assertRaises(ValueError):
            recover.restore(self.dest, self.share)

    def test_both_shares_and_intact_ciphertext_required(self):
        name = self.enroll()
        wire = self.drive.items[name]
        share = self.share.read_bytes()
        with self.assertRaises(ValueError):
            recover.unpack(self.dest/'Vault', recover.GIT_HEADER + bytes(32), wire,
                           self.drive.folders)
        for position in (0, len(recover.DRIVE_HEADER), -1):
            corrupt = bytearray(wire)
            corrupt[position] ^= 1
            self.drive.items[name] = bytes(corrupt)
            with self.assertRaises(ValueError):
                recover.restore(self.dest, self.share)
            self.assertFalse((self.dest/'Vault/recovery.key').exists())
        self.assertEqual(self.share.read_bytes(), share)

    def test_wrong_account_and_truncated_chain(self):
        self.enroll()
        self.drive.folders['Pixel']['id'] = 'other'
        with self.assertRaisesRegex(ValueError, 'original account'):
            recover.fetch(self.dest, self.share)
        self.drive.folders['Pixel']['id'] = 'Pixel'
        self.drive.items.pop(next(k for k in self.drive.items if k.endswith('.slv')))
        with self.assertRaisesRegex(ValueError, 'checkpoint'):
            recover.restore(self.dest, self.share)

    def test_stale_pairing_and_lost_share_cannot_overwrite(self):
        self.enroll()
        initial = self.drive.items.copy()
        (self.src/'Phone/paired.sha256').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.enroll()
        missing = self.share.with_name('new.share')
        with self.assertRaisesRegex(ValueError, 'Existing recovery'):
            recover.create(self.src, missing)
        self.assertFalse(missing.exists())
        self.assertEqual(self.drive.items, initial)

    def test_unavailable_or_incomplete_restore_keeps_destination_empty(self):
        self.enroll()
        with patch.object(recover.recovery_db, 'rebuild', side_effect=ValueError('bad replay')):
            with self.assertRaisesRegex(ValueError, 'bad replay'):
                recover.restore(self.dest, self.share)
        self.assertFalse(any((self.dest/name).exists() for name in recover.FILES))
        (self.dest/'collector.lock').touch()
        with self.assertRaisesRegex(ValueError, 'offline'):
            recover.restore(self.dest, self.share)

    def test_public_checkout_and_linked_share_refused(self):
        with self.assertRaisesRegex(ValueError, 'outside'):
            recover.create(self.src, recover.mac.SRC/'github.share')
        self.share.parent.mkdir(mode=0o700)
        self.share.symlink_to(self.src/'collection-start')
        with self.assertRaises(ValueError):
            self.enroll()


if __name__ == '__main__':
    unittest.main()
