import base64
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch

import drive_api
import drive_copy
import pixel_sync
import test_vault
import vault


class Drive(test_vault.Remote):
    """Refuses every write once the archive exists."""
    refused = 0

    def files(self, folder):
        return [dict(item, id=item['name'].replace('.', '_'), size=str(item['size']),
                     createdTime='2026-01-01T00:00:00Z') for item in super().files(folder)]

    def _request(self, method, path):
        if method != 'GET':
            raise AssertionError('Drive must only be read')
        if self.refused:
            self.refused -= 1
            raise drive_api.DriveRateLimit('Request quota exhausted')
        name = path.split('/')[-1].removesuffix('?alt=media').replace('_', '.')
        return self.get('', name), None


class DriveCopyTests(unittest.TestCase):
    setUpClass = classmethod(test_vault.VaultTests.setUpClass.__func__)
    run_cycle = test_vault.VaultTests.run_cycle

    def setUp(self):
        test_vault.VaultTests.setUp(self)
        plain = self.drive
        self.drive = Drive()
        self.drive.items = plain.items
        self.run_cycle(reclaim=False)
        self.run_cycle(reclaim=False)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)/'copy'
        sleep = patch.object(drive_copy.time, 'sleep')
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        # Time Machine is slow to answer. vault.py keeps its own subprocess.
        backup = patch.object(drive_copy, 'subprocess')
        self.backup = backup.start()
        self.addCleanup(backup.stop)

    def sync(self):
        return drive_copy.sync(self.drive, self.root, report=lambda line: None)

    def test_copy_alone_rebuilds_the_archive(self):
        count = len(self.drive.items)
        self.assertEqual(self.sync()['added'], count)
        self.assertEqual(self.sync()['added'], 0)
        for path in (self.root, *self.root.rglob('*')):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)
        # Cleaned readings live only in the archive. The rest must be the same.
        with self.db:
            self.db.execute("UPDATE packets SET raw=x'' WHERE id<=2")
        found = drive_copy.check(self.base, self.root, self.key)
        self.assertEqual((found['packets'], found['compared'], found['onlyInArchive'],
                          found['segmentsBehind']), (5, 3, 2, 0))
        self.assertEqual(self.backup.run.call_args.args[0][:2], ['/usr/bin/tmutil', 'addexclusion'])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ['.lock', 'Mac', 'Pixel', 'index.json'])

    def test_a_later_sync_adds_only_new_files(self):
        self.sync()
        rows = [[i, (self.when+i)*1000, 'hr', base64.b64encode(bytes([0, 72])).decode()] for i in range(6, 9)]
        pixel_sync.sync(self.base, dict(self.request, after=5, rows=rows))
        before = len(self.drive.items)
        self.run_cycle(reclaim=False)
        # Receipts may already be ahead of the copy. That is not a difference.
        found = drive_copy.check(self.base, self.root, self.key)
        self.assertEqual((found['packets'], found['segmentsBehind']), (5, len(self.drive.items)-before))
        self.assertEqual(self.sync()['added'], len(self.drive.items)-before)
        self.assertEqual(drive_copy.check(self.base, self.root, self.key)['packets'], 8)

    def test_damage_is_found_and_never_repaired_silently(self):
        self.sync()
        victim = next((self.root/'Mac').glob('*.slv'))
        good = victim.read_bytes()
        victim.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.sync()
        with self.assertRaises(ValueError):
            drive_copy.check(self.base, self.root, self.key)
        self.assertNotEqual(victim.read_bytes(), good)
        victim.write_bytes(good)
        with self.db:
            self.db.execute("UPDATE packets SET raw=x'ff' WHERE id=3")
        with self.assertRaisesRegex(ValueError, 'differs from readings'):
            drive_copy.check(self.base, self.root, self.key)

    def test_missing_segment_or_wrong_key(self):
        self.sync()
        with self.assertRaises(ValueError):
            drive_copy.check(self.base, self.root, bytes(32))
        sorted((self.root/'Mac').glob('*.slv'))[0].unlink()
        # With the index, and also in a folder downloaded without one.
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            drive_copy.check(self.base, self.root, self.key)
        (self.root/'index.json').unlink()
        with self.assertRaisesRegex(ValueError, 'Missing'):
            drive_copy.check(self.base, self.root, self.key)

    def test_refusals_wait_and_bad_downloads_leave_nothing(self):
        self.drive.refused = 3
        self.sync()
        self.assertEqual(self.sleep.call_count, 3)
        self.root = self.root.with_name('second')
        self.drive.corrupt = True
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            self.sync()
        self.assertEqual(list((self.root/'Mac').iterdir()), [])
        self.drive.corrupt = False
        self.sync()
        with patch.object(drive_copy, 'SPARE', 1 << 60):
            self.drive.items['f'*32 + '.slp'] = b'x'*100
            with self.assertRaisesRegex(ValueError, 'free space'):
                self.sync()

    def test_other_errors_stop_at_once(self):
        for text, tries in (('Drive connection interrupted', drive_copy.TRIES), ('Drive request failed (HTTP 404)', 1)):
            with self.subTest(text=text), patch.object(
                    self.drive, '_request', side_effect=drive_api.DriveError(text)) as sent:
                with self.assertRaises(drive_api.DriveError):
                    self.sync()
                self.assertEqual(sent.call_count, tries)

    def test_incomplete_copy_is_refused(self):
        self.sync()
        self.drive.items['f'*32 + '.slp'] = b'x'*100
        with patch.object(drive_copy, '_download', side_effect=OSError('stopped')), self.assertRaises(OSError):
            self.sync()
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            drive_copy.check(self.base, self.root, self.key)

    def test_readings_missing_in_the_copy_are_found(self):
        self.sync()
        for change in ("UPDATE pixel_sources SET ack=99,verified=99",
                       "INSERT INTO history_aux(rowid,fingerprint,t,received,raw) VALUES(-5,x'aa',1,1,x'01')"):
            with self.subTest(change=change):
                with self.db:
                    self.db.execute(change)
                with self.assertRaisesRegex(ValueError, 'missing in the copy'):
                    drive_copy.check(self.base, self.root, self.key)
                with self.db:
                    self.db.execute('UPDATE pixel_sources SET verified=5,ack=5')
                    self.db.execute('DELETE FROM history_aux WHERE rowid=-5')

    def test_leftovers_go_and_runs_do_not_overlap(self):
        self.sync()
        left = self.root/'.check-old'
        left.mkdir()
        (left/'rebuilt.sqlite').write_bytes(b'plain')
        (self.root/'Mac'/'.part-old').write_bytes(b'x')
        outside = Path(tempfile.mkdtemp(dir=self.root.parent))
        (outside/'.part-mine').write_bytes(b'x')
        (self.root/'link').symlink_to(outside)
        with drive_copy._locked(self.root):
            self.assertTrue((outside/'.part-mine').exists())
            for run in (self.sync, lambda: drive_copy.check(self.base, self.root, self.key)):
                with self.assertRaisesRegex(ValueError, 'running'):
                    run()
        self.assertFalse(left.exists() or (self.root/'Mac'/'.part-old').exists())
        with patch.object(drive_copy, 'SPARE', 1 << 60), self.assertRaisesRegex(ValueError, 'free space'):
            drive_copy.check(self.base, self.root, self.key)

    def test_file_only_here_is_kept(self):
        self.sync()
        name = next(iter(self.drive.items))
        del self.drive.items[name]
        self.assertEqual(self.sync()['onlyHere'], 1)
        self.assertTrue((self.root/'Mac'/name).is_file())

    def test_folder_refuses_links_and_public_roots(self):
        self.sync()
        (self.root/'Mac'/'link').symlink_to('/etc/hosts')
        with self.assertRaises(ValueError):
            drive_copy.Folder(self.root).files('Mac')
        with self.assertRaises(drive_api.DriveError):
            drive_copy.Folder(self.root).get('Mac', '../index.json')
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            drive_copy.Folder(self.root)


if __name__ == '__main__':
    unittest.main()
