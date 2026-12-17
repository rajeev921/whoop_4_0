import base64
from contextlib import closing
import io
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
import monitor
import ownership
import pixel_sync
import protocol
from mobile import bridge, outbound
import vault
import vault_service


class Remote:
    def __init__(self):
        self.items = {}
        self.corrupt = False

    def files(self, folder):
        suffix = '.slv' if folder == 'Mac' else '.slp'
        return [dict(name=k, sha256Checksum=vault.digest(v), size=len(v))
                for k, v in self.items.items() if k.endswith(suffix)]

    def get(self, folder, name):
        return self.items[name] + (b'!' if self.corrupt else b'')

    def put(self, folder, name, data):
        if folder != 'Mac' or name in self.items:
            raise ValueError()
        self.items[name] = data


class VaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kit = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.kit.cleanup)
        cls.seal = Path(cls.kit.name)/'seal'
        subprocess.run(['swiftc', '-module-cache-path', cls.seal.parent/'cache',
                        Path(__file__).resolve().parents[1]/'mobile/Seal.swift', '-o', cls.seal],
                       check=True)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        root = self.base/'Vault'
        root.mkdir(mode=0o700)
        shutil.copy2(self.seal, root/'seal')
        self.key = vault.recovery_key(root, initialize=True)
        self.drive = Remote()
        self.when = int(time.time()) - 31*86400
        (self.base/'collection-start').write_text(str(self.when - 1))
        (self.base/'selected-whoop.sha256').write_text('b'*64)
        self.store = archive.Archive(self.base/'strap.sqlite', 'b'*64, pinned=True, compact=True)
        self.addCleanup(self.store.close)
        self.db = self.store.db
        ownership.initialize(self.db, self.when - 1)
        with self.db:
            self.db.execute('CREATE TABLE history_aux(fingerprint BLOB PRIMARY KEY,t,received,raw)')
            for i in range(3):
                self.db.execute('INSERT INTO history_aux VALUES(?,?,?,?)',
                                (bytes([i]), self.when, self.when, b'auxiliary'))
        self.request = dict(v=1, mode='off', source='a'*32, after=0, rows=[
            [i, (self.when + i)*1000, 'hr', base64.b64encode(bytes([0,72])).decode()]
            for i in range(1,6)])
        pixel_sync.sync(self.base, self.request)

    def run_cycle(self, **kw):
        return vault.cycle(self.base, self.drive, self.key, count=2, **kw)

    def test_lossless(self):
        self.assertEqual(self.run_cycle(max_new=1, reclaim=False)['through'], 2)
        self.assertEqual(self.db.execute('SELECT verified FROM pixel_sources').fetchone(), (2,))
        self.assertEqual(self.run_cycle(reclaim=False)['through'], 5)
        self.assertEqual(self.run_cycle(reclaim=False)['uploaded'], 0)
        self.assertEqual(self.db.execute('SELECT verified FROM pixel_sources').fetchone(), (5,))
        summary = monitor.backup_summary(self.db)
        self.assertEqual((summary['received'], summary['verified'], summary['through']), (5,5,5))
        target = self.base/'recovered.sqlite'
        self.assertEqual(vault.restore(self.base, self.drive, self.key, target),
                         dict(packets=5, auxiliary=3, segments=3))
        with self.assertRaises(FileExistsError):
            vault.restore(self.base, self.drive, self.key, target)
        with self.assertRaises(ValueError):
            vault.restore(self.base, self.drive, bytes(32))
        self.assertEqual(vault.verify(self.base, self.drive, self.key),
                         dict(packets=5, auxiliary=3, segments=3))
        restored = sqlite3.connect(target)
        self.addCleanup(restored.close)
        for t in ('packets', 'history_aux', 'pixel_packets'):
            self.assertEqual(restored.execute('SELECT * FROM '+t).fetchall(),
                             self.db.execute('SELECT * FROM '+t).fetchall())

    def test_aborted_readback_then_recovery(self):
        self.drive.corrupt = True
        with self.assertRaises(ValueError):
            self.run_cycle()
        self.assertEqual(vault.receipts(self.db), [])
        self.assertEqual(self.db.execute('SELECT verified FROM pixel_sources').fetchone(), (0,))
        self.drive.corrupt = False
        self.assertEqual(self.run_cycle()['verified'], 3)
        self.assertEqual(len(self.drive.items), 3)

    def test_key_rotation_and_tail_loss_fail_closed(self):
        self.run_cycle()
        with self.assertRaises(ValueError):
            vault.cycle(self.base, self.drive, bytes(32))
        del self.drive.items[sorted(self.drive.items)[-1]]
        with self.assertRaises(ValueError):
            vault.restore(self.base, self.drive, self.key)

    def test_isolated_pixel_tail_and_missing_sequence(self):
        self.run_cycle()
        source = self.request['source']
        derived = hmac.digest(self.key, b'pixel-v1:' + source.encode(), 'sha256')
        def append(seq):
            row = self.request['rows'][-1].copy()
            row[0] = seq
            row[1] += seq * 1000
            body = json.dumps(dict(v=1, source=source, rows=[row])).encode()
            self.drive.items[f'{seq:032x}.slp'] = source.encode() + vault.crypt(
                self.base/'Vault', 'seal', derived, gzip.compress(body))
        append(7)
        path = self.base/'merged.sqlite'
        with self.assertRaises(ValueError):
            vault.restore(self.base, self.drive, self.key, path)
        self.assertFalse(path.exists())
        self.assertEqual(vault.restore(self.base, self.drive, self.key, include_pixel=False),
                         dict(packets=5, auxiliary=3, segments=3))
        append(6)
        recover = vault.restore(self.base, self.drive, self.key, path)
        self.assertEqual((recover['fromPixel'],recover['packets']), (2,7))
        self.assertEqual(self.db.execute('SELECT ack FROM pixel_sources').fetchone()[0],5)

    def test_no_prune_if_missing_or_corrupt(self):
        self.run_cycle(reclaim=False)
        self.drive.corrupt = True
        with self.assertRaises(ValueError):
            self.run_cycle()
        self.assertEqual(self.db.execute('SELECT count(*) FROM packets').fetchone()[0], 5)
        self.drive.corrupt = False
        del self.drive.items[next(iter(self.drive.items))]
        with self.assertRaises(ValueError):
            self.run_cycle()
        self.assertEqual(self.db.execute('SELECT count(*) FROM packets').fetchone()[0], 5)

    def test_phone_history_source_and_batch_must_match_exported_packets(self):
        source = self.request['source']
        with self.db:
            self.db.execute("INSERT INTO pixel_history_sources VALUES(?,?,?,?)",
                            (source, self.when - 1, 50, 3))
        sample = protocol.frame(bytes([47,24,0]) + struct.pack('<II', 1, self.when) + bytes(85))
        marker = struct.pack('<II', 100, 1) + protocol.frame(
            bytes([49,1,2]) + bytes(10) + struct.pack('<II', 101, 3) + bytes(3))
        rows = [[6, (self.when+1)*1000, 'history', base64.b64encode(sample).decode()],
                [7, (self.when+2)*1000, 'history-end', base64.b64encode(marker).decode()]]
        pixel_sync.sync(self.base, dict(self.request, rows=rows))
        prev = vault.position([])
        with closing(sqlite3.connect(':memory:')) as image:
            image.deserialize(vault.snapshot(self.base, prev, count=6))
            self.assertEqual(image.execute("SELECT count(*) FROM pixel_history_batches").fetchone(), (0,))
            complete = vault.snapshot(self.base, prev)
            for change in (
                    "UPDATE pixel_history_sources SET since=since-1",
                    "UPDATE pixel_history_sources SET wrap=1",
                    "UPDATE pixel_history_batches SET seq=1",
                    "UPDATE pixel_history_batches SET stop=102",
                    "UPDATE pixel_history_batches SET samples=0",
                    "DELETE FROM pixel_history_batches",
                    "DELETE FROM pixel_history_sources"):
                with self.subTest(change=change):
                    image.deserialize(complete)
                    with image:
                        image.execute(change)
                    with self.assertRaises(ValueError):
                        vault.valid(image, vault.expected(self.base), prev)
            image.deserialize(complete)
            with self.db:
                self.db.execute("UPDATE pixel_history_batches SET samples=0")
            with self.assertRaises(ValueError):
                vault.verify_live(self.db, image, prev, 7, 3)
            with self.assertRaises(ValueError):
                vault.cycle(self.base, self.drive, self.key)
            self.assertEqual(vault.receipts(self.db), [])
            self.assertFalse(self.drive.items)
            self.assertEqual(self.db.execute("SELECT verified FROM pixel_sources").fetchone(), (0,))

    def test_unenrolled_phone_history_tail_cannot_create_a_grant(self):
        self.run_cycle()
        source = self.request['source']
        frame = protocol.frame(bytes([47,24,0]) + struct.pack('<II', 1, self.when) + bytes(85))
        rows = [[6, (self.when+1)*1000, 'history', base64.b64encode(frame).decode()]]
        body = json.dumps(dict(v=1, source=source, rows=rows)).encode()
        derived = hmac.digest(self.key, b'pixel-v1:' + source.encode(), 'sha256')
        self.drive.items['a'*32+'.slp'] = source.encode() + vault.crypt(
            self.base/'Vault', 'seal', derived, gzip.compress(body))
        target = self.base/'no-grant.sqlite'
        with self.assertRaises(ValueError):
            vault.restore(self.base, self.drive, self.key, target)
        self.assertFalse(target.exists())
        self.assertFalse(self.db.execute("SELECT 1 FROM pixel_history_sources").fetchone())

    def test_durable_before_release(self):
        self.run_cycle(reclaim=False)
        self.assertTrue(all(time.time()-row[4] < 60 for row in vault.receipts(self.db)))
        self.assertEqual(self.run_cycle()['summarized'], 3)
        self.assertEqual(self.run_cycle()['summarized'], 0)
        self.assertEqual(vault.restore(self.base, self.drive, self.key)['packets'], 5)

    def test_cleanup_rechecks_key_receipt_and_fresh_remote_bytes(self):
        self.run_cycle(reclaim=False)
        with self.assertRaises(ValueError):
            vault.cleanup(self.base, self.drive, bytes(32))
        with self.db:
            self.db.execute("UPDATE vault_receipts SET stamp=stamp-1 WHERE n=1")
        with self.assertRaisesRegex(ValueError, 'Receipt'):
            vault.cleanup(self.base, self.drive, self.key)
        with self.db:
            self.db.execute("UPDATE vault_receipts SET stamp=stamp+1 WHERE n=1")
        self.drive.corrupt = True
        with self.assertRaisesRegex(ValueError, 'ciphertext'):
            vault.cleanup(self.base, self.drive, self.key)
        self.assertEqual(self.db.execute("SELECT count(*) FROM packets").fetchone()[0], 5)

    def test_retry_legacy_hold_without_starving_later_generations(self):
        self.run_cycle(reclaim=False)
        with self.db:
            self.db.execute("UPDATE vault_receipts SET stage=2")
            self.db.execute("UPDATE pixel_sources SET verified=1")
        def cleanup():
            return vault.cleanup(self.base, self.drive, self.key, max_segments=1)
        self.assertEqual(cleanup()['checked'], 1)
        self.assertEqual(vault.receipts(self.db)[0][-1], 0)
        with self.db:
            self.db.execute("UPDATE pixel_sources SET verified=5")
        self.assertEqual(cleanup()['summarized'], 2)
        self.assertEqual(cleanup()['checked'], 1)
        self.assertEqual(cleanup()['checked'], 0)
        with patch('vault.time.time', return_value=time.time()+3700):
            self.assertEqual(cleanup()['summarized'], 1)
        self.assertEqual(self.db.execute("SELECT id FROM packets ORDER BY id").fetchall(),
                         [(1,), (5,)])
        self.assertEqual(vault.restore(self.base, self.drive, self.key)['packets'], 5)

    def test_mixed_ages_and_late_uploads_do_not_wait_another_48_hours(self):
        with self.db:
            self.db.execute('DELETE FROM history_aux')
        # Delay the upload, then reach each observation's 48-hour boundary
        # separately in the same generation. Preserve both anchors.
        with patch('vault.time.time', return_value=self.when+2*86400+2):
            self.assertEqual(vault.cycle(self.base, self.drive, self.key)['raw'], 1)
            self.assertEqual(vault.receipts(self.db)[0][-1], 0)
            self.assertEqual(vault.cleanup(self.base, self.drive, self.key)['checked'], 0)
        with patch('vault.time.time', return_value=self.when+2*86400+4):
            self.assertEqual(vault.cleanup(self.base, self.drive, self.key)['raw'], 2)
        self.assertEqual(self.db.execute("SELECT id FROM packets WHERE length(raw)>0").fetchall(),
                         [(1,), (5,)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM retained_waves").fetchone(), (0,))
        self.assertEqual(pixel_sync.sync(self.base, self.request)['ack'], 5)
        self.assertEqual(vault.cleanup(self.base, self.drive, self.key)['summarized'], 3)
        self.assertEqual(vault.restore(self.base, self.drive, self.key)['packets'], 5)

    def test_sync_guard(self):
        self.run_cycle()
        key = b'0'*64
        pairing = bridge.Pairing(self.base)
        pairing.issue('0000001234','unused',time.time()+60)
        self.assertEqual(pairing.pair(b'0000001234', key), 200)
        data = json.dumps(self.request).encode()
        line = b'SYNC '+key+b' '+str(len(data)).encode()+b'\n'
        with patch.object(bridge,'BASE',self.base):
            def ask():
                return json.loads(outbound.exchange(line,io.BytesIO(data),pairing)[1])
            self.assertEqual(ask()['verified'],0)
            for age, high, want in ((0, 5, 5), (5000, 5, 0), (0, 4, 0)):
                (self.base/'Vault/status.json').write_text(json.dumps(
                    dict(ok=True, through=high, checked=time.time()-age)))
                self.assertEqual(ask()['verified'], want)
            self.assertEqual(outbound.exchange(line,io.BytesIO(data[:-1]),pairing)[0],400)
            self.assertEqual(outbound.exchange(line.replace(key,b'1'*64),io.BytesIO(data),pairing)[0],401)
            self.assertEqual(outbound.exchange(b'SYNC '+key+b' 600000\n',io.BytesIO(),pairing)[0],400)

    def test_service_final_status_preserves_readback_time(self):
        root = self.base/'Vault'
        self.drive.check = lambda: None
        with patch.object(vault_service.drive_api,'Drive',return_value=self.drive), \
                patch('pixel_drive.refresh', return_value={'issued':12}):
            result = vault_service.run(self.base)
        saved = json.loads((root/'status.json').read_text())
        self.assertTrue(saved['ok'])
        self.assertEqual(saved['checked'], result['checked'])
        self.assertEqual(saved['phone'], {'issued':12})
        self.assertEqual(monitor.backup_summary(self.db)['verification'], 'Verified')

    def test_bad_phone_archive_holds_both_cleanup_permissions(self):
        self.drive.check = lambda: None
        for field in ('invalid', 'unavailable', 'deferred'):
            with patch.object(vault_service.drive_api, 'Drive', return_value=self.drive), \
                    patch('pixel_drive.refresh', return_value={field: 1}), \
                    patch.object(vault, 'cleanup') as cleanup:
                result = vault_service.run(self.base)
            cleanup.assert_not_called()
            self.assertTrue(result['cleanup']['paused'])
            self.assertEqual(monitor.backup_summary(self.db)['verification'], 'Verification paused')
            self.assertFalse(json.loads((self.base/'Vault/status.json').read_text())['ok'])

    def test_cleanup_blocks_when_segment_disappears_after_cycle(self):
        self.drive.check = lambda: None
        self.assertEqual(self.db.execute("SELECT count(*) FROM packets WHERE length(raw)>0").fetchone()[0], 5)

        def vanish_during_phone_refresh(base, drive, key):
            self.drive.items.clear()
            return {'issued': 12}

        with patch.object(vault_service.drive_api, 'Drive', return_value=self.drive), \
                patch('pixel_drive.refresh', side_effect=vanish_during_phone_refresh):
            with self.assertRaises(ValueError):
                vault_service.run(self.base)
        self.assertEqual(self.db.execute("SELECT count(*) FROM packets WHERE length(raw)>0").fetchone()[0], 5)
        self.assertFalse(json.loads((self.base/'Vault/status.json').read_text())['ok'])
