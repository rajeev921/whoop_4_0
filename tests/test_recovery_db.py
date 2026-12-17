"""Rebuild private synthetic recordings without touching any installed recorder."""
import base64
from contextlib import closing
import gzip
import hmac
import json
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import archive
import ownership
import pixel_sync
import provision_mac
import protocol
import recovery_db
import vault


class Drive:
    def __init__(self):
        self.items = {}
        self.reads = []
        self.change = None

    def files(self, folder):
        suffix = '.slv' if folder == 'Mac' else '.slp'
        rows = [dict(name=k, sha256Checksum=vault.digest(v), size=len(v))
                for k, v in self.items.items() if k.endswith(suffix)]
        if self.change == folder and any(name.endswith(suffix) for name in self.reads):
            rows.pop()
        return iter(rows)

    def get(self, folder, name):
        self.reads.append(name)
        return self.items[name]

    def put(self, folder, name, data):
        if folder != 'Mac' or name in self.items:
            raise ValueError('Unexpected write')
        self.items[name] = data


class RecoveryDBTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kit = tempfile.TemporaryDirectory()
        cls.addClassCleanup(kit.cleanup)
        cls.seal = Path(kit.name)/'seal'
        subprocess.run(['swiftc', '-module-cache-path', cls.seal.parent/'cache',
                        Path(__file__).resolve().parents[1]/'mobile/Seal.swift', '-o', cls.seal],
                       check=True)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.src, self.dest = (Path(temp.name)/name for name in ('original', 'replacement'))
        self.target = self.dest/'strap.sqlite'
        self.when = int(time.time()) - 3600
        self.drive = Drive()
        for root in (self.src, self.dest):
            root.mkdir(mode=0o700)
            (root/'Vault').mkdir(mode=0o700)
            shutil.copy2(self.seal, root/'Vault/seal')
            for name, value in [('collection-start', str(self.when - 1)),
                                ('selected-whoop.sha256', 'b'*64)]:
                (root/name).write_text(value)
                (root/name).chmod(0o600)
        self.key = vault.recovery_key(self.src/'Vault', initialize=True)
        shutil.copy2(self.src/'Vault/recovery.key', self.dest/'Vault/recovery.key')
        store = archive.Archive(self.src/'strap.sqlite', 'b'*64, pinned=True, compact=True)
        self.addCleanup(store.close)
        self.db = store.db
        ownership.initialize(self.db, self.when - 1)
        with self.db:
            self.db.execute('CREATE TABLE history_aux(fingerprint BLOB PRIMARY KEY,t,received,raw)')
            self.db.executemany('INSERT INTO history_aux VALUES(?,?,?,?)',
                                [(bytes([i]), self.when, self.when, b'aux') for i in range(3)])
            self.db.executemany('INSERT INTO meta VALUES(?,?)', [
                ('history4', '{}'), ('pending_3', '1'), ('pending_63', '1'),
                ('last_saved_cursor', 'old'), ('quarantined_history4', 'older')])

    def backup(self, *, pixel=True):
        source = 'a'*32
        rows = [[i, (self.when+i)*1000, 'hr', base64.b64encode(bytes([0, 72])).decode()]
                for i in range(1, 7)]
        if pixel:
            pixel_sync.sync(self.src, dict(v=1, mode='off', source=source, after=0, rows=rows[:5]))
        vault.cycle(self.src, self.drive, self.key, count=2, reclaim=False)
        if pixel:
            body = json.dumps(dict(v=1, source=source, rows=rows[5:])).encode()
            derived = hmac.digest(self.key, b'pixel-v1:' + source.encode(), 'sha256')
            self.drive.items['a'*32+'.slp'] = source.encode() + vault.crypt(
                self.src/'Vault', 'seal', derived, gzip.compress(body))
        self.drive.reads.clear()

    def rebuild(self):
        return recovery_db.rebuild(self.dest, self.drive, self.key, self.target)

    def mac_rows(self, root, start, count):
        with closing(archive.Archive(root/'strap.sqlite', 'b'*64, pinned=True, compact=True)) as store:
            for i in range(start, start+count):
                store.add(protocol.HR, bytes([0, i]), self.when+i)

    def pull(self, after, source='a'*32):
        return pixel_sync.sync(self.dest, dict(v=1, mode='off', source=source, after=after, rows=[]))

    def replace_again(self):
        old = self.dest
        self.dest = old.with_name(old.name + '-again')
        self.dest.mkdir(mode=0o700)
        shutil.copytree(old/'Vault', self.dest/'Vault')
        for name in ('selected-whoop.sha256', 'collection-start'):
            shutil.copy2(old/name, self.dest/name)
        self.target = self.dest/'strap.sqlite'
        self.rebuild()

    def test_phone_ahead_of_restored_mac(self):
        self.mac_rows(self.src, 60, 10)
        vault.cycle(self.src, self.drive, self.key, reclaim=False)
        self.rebuild()
        self.mac_rows(self.dest, 70, 5)
        # A new upload before the phone reconnects must not grant deletion of
        # observations 11..15 that came from the lost Mac.
        vault.cycle(self.dest, self.drive, self.key, reclaim=False)
        reply = self.pull(15)
        self.assertEqual([(r[0], r[2]) for r in reply['rows']], list(zip(range(16, 21), range(70, 75))))
        self.assertEqual((reply['after'], reply['macVerified']), (20, 10))
        self.assertEqual(self.pull(15), reply)
        self.assertEqual(self.pull(20)['rows'], [])
        self.assertEqual(self.pull(10, 'b'*32)['macVerified'], 15)
        self.mac_rows(self.dest, 75, 1)
        vault.cycle(self.dest, self.drive, self.key, reclaim=False)
        next_page = self.pull(20)
        self.assertEqual((next_page['rows'][0][0], next_page['macVerified']), (21, 10))
        # A later disaster can introduce another missing suffix. Do not lose
        # the original deletion cap when the saved cursor gets rebased again.
        self.replace_again()
        self.mac_rows(self.dest, 77, 1)
        again = self.pull(22)
        self.assertEqual((again['rows'][0][0], again['macVerified']), (23, 10))

    def test_tail_skips_and_pagination_use_virtual_cursor(self):
        self.backup()
        self.rebuild()
        self.mac_rows(self.dest, 70, 2)
        # Recovered IDs 1..5 are Mac backed, ID 6 is an isolated Pixel
        # upload. The skipped upload advances after, never macVerified.
        with patch.object(pixel_sync, 'SCAN_ROWS', 1):
            page = self.pull(10)
            self.assertEqual((page['rows'], page['after'], page['more']), ([], 11, True))
            self.assertEqual((page['ack'], page['verified'], page['macVerified']), (6, 5, 5))
            second = self.pull(11)
            self.assertEqual((second['rows'][0][0], second['after'], second['more']), (12, 12, True))
            third = self.pull(12)
            self.assertEqual((third['rows'][0][0], third['after'], third['more']), (13, 13, False))
        vault.cycle(self.dest, self.drive, self.key, reclaim=False)
        done = self.pull(13)
        self.assertEqual((done['verified'], done['macVerified']), (6, 5))

    def test_pending_boundary_survives_loss_before_mapping_is_backed_up(self):
        self.backup(pixel=False)
        self.rebuild()
        self.mac_rows(self.dest, 74, 2)
        vault.cycle(self.dest, self.drive, self.key, reclaim=False)
        with self.assertRaises(ValueError):
            self.pull(pixel_sync.MAX_ID)
        page = self.pull(2)
        self.assertEqual((page['after'], page['macVerified']), (4, 0))
        self.replace_again()
        self.mac_rows(self.dest, 76, 1)
        replay = self.pull(4)
        self.assertEqual([r[2] for r in replay['rows']], [74, 75, 76])
        self.assertEqual((replay['after'], replay['macVerified']), (7, 0))

    def test_receipts_quarantine_tail_and_next_upload(self):
        self.backup()
        self.assertEqual(self.rebuild(), dict(packets=6, auxiliary=3, segments=3, fromPixel=1))
        self.assertCountEqual(self.drive.reads, self.drive.items.keys())
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        original = vault.receipts(self.db)
        self.assertEqual(provision_mac.validate_archive(self.dest), original)
        with closing(sqlite3.connect(self.target)) as db:
            meta = dict(db.execute('SELECT k,v FROM meta'))
            for name in ('pending_3', 'pending_63', 'last_saved_cursor', 'history4'):
                self.assertNotIn(name, meta)
                self.assertIn('quarantined_' + name, meta)
            self.assertEqual(meta['quarantined_quarantined_history4'], '{}')
            self.assertEqual(meta['quarantined_history4'], 'older')
            self.assertEqual(meta['mac_verified_packet_id'], '5')
            self.assertEqual(db.execute('SELECT ack,verified FROM pixel_sources').fetchall(), [(6, 5)])
            for table in ('pixel_lease', 'pixel_local_receipts'):
                self.assertIsNone(db.execute(f'SELECT 1 FROM {table}').fetchone())
            indices = {r[1] for r in db.execute('PRAGMA index_list(packets)')}
            self.assertTrue({'bytime', 'bykind'} <= indices)
            cycle = vault.cycle(self.dest, self.drive, self.key, reclaim=False)
            self.assertEqual((cycle['uploaded'], cycle['through']), (1, 6))
            self.assertEqual(db.execute('SELECT ack,verified FROM pixel_sources').fetchall(), [(6, 6)])
        self.assertEqual(provision_mac.validate_archive(self.dest)[:-1], original)
        self.assertEqual(self.db.execute('SELECT ack FROM pixel_sources').fetchone(), (5,))

    def test_auxiliary_only_archive(self):
        self.backup(pixel=False)
        self.assertEqual(self.rebuild(), dict(packets=0, auxiliary=3, segments=2))
        self.assertEqual(provision_mac.validate_archive(self.dest), vault.receipts(self.db))
        self.assertEqual(vault.cycle(self.dest, self.drive, self.key)['uploaded'], 0)

    def test_phone_history_markers_cross_mac_generations_and_pixel_tail(self):
        source = 'a' * 32
        # A first-generation archive without the new tables must still replay.
        self.mac_rows(self.src, 70, 1)
        vault.cycle(self.src, self.drive, self.key, reclaim=False)
        self.assertNotIn('pixel_history_sources', vault.tables(self.db))
        pixel_sync._schema(self.db)
        binding = (source, self.when - 1, 50, 3)
        with self.db:
            self.db.execute("INSERT INTO pixel_history_sources VALUES(?,?,?,?)", binding)

        rows = []
        def append(channel, data):
            rows.append([len(rows)+1, (self.when+10)*1000, channel, base64.b64encode(data).decode()])

        for i in range(3):
            append('history', protocol.frame(bytes([47,24,0])
                    + struct.pack('<II', i, self.when+i) + bytes(85)))
            append('history-event', protocol.frame(bytes([48,i,3,0])
                    + struct.pack('<I', self.when+i) + bytes(4)))
            end = protocol.frame(bytes([49,1,2]) + bytes(10)
                                 + struct.pack('<II', 101+i, 3) + bytes(3))
            append('history-end', struct.pack('<II', 100+i, 2) + end)
        # Two complete markers plus a partial third batch in the Mac prefix.
        pixel_sync.sync(self.src, dict(v=1, mode='off', source=source, after=0, rows=rows[:7]))
        vault.cycle(self.src, self.drive, self.key, count=2, reclaim=False)
        body = json.dumps(dict(v=1, source=source, rows=rows[7:])).encode()
        derived = hmac.digest(self.key, b'pixel-v1:' + source.encode(), 'sha256')
        self.drive.items['a'*32+'.slp'] = source.encode() + vault.crypt(
            self.src/'Vault', 'seal', derived, gzip.compress(body))
        result = self.rebuild()
        self.assertEqual((result['packets'], result['fromPixel']), (10, 2))
        with closing(sqlite3.connect(self.target)) as db:
            self.assertEqual(db.execute("SELECT * FROM pixel_history_sources").fetchall(), [binding])
            self.assertEqual(db.execute("""SELECT seq,start,stop,wrap,samples
                FROM pixel_history_batches ORDER BY seq""").fetchall(),
                [(3,100,101,3,1), (6,101,102,3,1), (9,102,103,3,1)])
            self.assertEqual(db.execute("SELECT ack,verified FROM pixel_sources").fetchone(), (9, 7))
            self.assertFalse(db.execute("SELECT 1 FROM meta WHERE k='history4'").fetchone())
            self.assertIsNone(pixel_sync._history_grant(self.dest, db, 'b'*64, self.when-1, source))
        self.assertFalse((self.dest/'pixel-history.json').exists())
        self.assertEqual(vault.cycle(self.dest, self.drive, self.key, reclaim=False)['through'], 10)
        self.assertEqual(vault.restore(self.dest, self.drive, self.key)['packets'], 10)

    def test_inventory_changes_block_publication(self):
        self.backup()
        original = set(self.dest.iterdir())
        for folder in ('Pixel', 'Mac'):
            self.drive.reads.clear()
            self.drive.change = folder
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                self.rebuild()
            self.assertEqual(set(self.dest.iterdir()), original)

    def test_offline_guard_and_key(self):
        self.backup()
        with self.assertRaises(ValueError):
            recovery_db.rebuild(self.dest, self.drive, bytes(32), self.target)
        (self.dest/'collector.lock').touch()
        with self.assertRaises(ValueError):
            self.rebuild()
        self.assertEqual(self.drive.reads, [])
        self.assertFalse(self.target.exists())

    def test_existing_database_is_preserved(self):
        self.target.write_bytes(b'original')
        with self.assertRaises(FileExistsError):
            self.rebuild()
        self.assertEqual(self.target.read_bytes(), b'original')

    def test_incomplete_pixel_sequence_cannot_advance_verification(self):
        pixel_sync._schema(self.db)
        with self.db:
            self.db.execute('INSERT INTO pixel_sources VALUES(?,3,0)', ('a'*32,))
            self.db.executemany('INSERT INTO pixel_packets VALUES(?,?,?,?)',
                                [('a'*32, i, i, bytes(32)) for i in (1, 3)])
        with self.assertRaises(ValueError):
            recovery_db._pixel_prefixes(self.db, 3)
        self.assertEqual(self.db.execute('SELECT verified FROM pixel_sources').fetchone(), (0,))
