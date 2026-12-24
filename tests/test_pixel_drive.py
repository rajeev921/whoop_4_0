import base64
from contextlib import closing
import gzip
import hashlib
import hmac
from itertools import count
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import archive
import drive_api
import ownership
import pixel_drive
import pixel_sync
import vault


SOURCE = 'a'*32
MASTER = b'K'*32
DERIVED = hmac.digest(MASTER, b'pixel-v1:' + SOURCE.encode(), 'sha256')
ENDPOINT = ('https://www.googleapis.com/upload/drive/v3/files?'
            'fields=id%2Csha256Checksum%2Csize&session_crd=x/01==&uploadType=resumable&upload_id=')


class FixtureDrive:
    def __init__(self):
        self.bodies = {}
        self.mac = {}
        self.downloads = []
        self.issued = 0
        self.fail_at = None
        self.preflights = []

    def files(self, folder):
        if folder == 'Mac':
            return [dict(name=name, sha256Checksum=vault.digest(wire))
                    for name, wire in self.mac.items()]
        assert folder == 'Pixel'
        return [dict(name=name, createdTime=str(i), size=str(len(wire)),
                     mimeType='application/octet-stream',
                     sha256Checksum=hashlib.sha256(wire).hexdigest())
                for i, (name, wire) in enumerate(self.bodies.items())]

    def get(self, folder, name):
        if folder == 'Mac':
            return self.mac[name]
        assert folder == 'Pixel'
        self.downloads.append(name)
        return self.bodies[name]

    def put(self, folder, name, wire):
        assert folder == 'Mac' and name not in self.mac
        self.mac[name] = wire

    def slot(self, folder, name):
        assert folder == 'Pixel'
        if self.issued == self.fail_at:
            raise OSError('offline')
        self.issued += 1
        return ENDPOINT+name

    def pixel_slots(self, names):
        self.preflights.append(names)
        return (self.slot('Pixel', name) for name in names)


class PixelDriveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kit = tempfile.TemporaryDirectory()
        cls.addClassCleanup(kit.cleanup)
        cls.seal = Path(kit.name) / 'seal'
        subprocess.run(['swiftc', '-module-cache-path', cls.seal.parent/'cache',
                        Path(__file__).resolve().parents[1]/'mobile/Seal.swift', '-o', cls.seal],
                       check=True)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base/'Vault'
        self.root.mkdir(mode=0o700)
        shutil.copy2(self.seal, self.root/'seal')
        self.now = int(time.time())
        (self.base/'selected-whoop.sha256').write_text('b'*64)
        (self.base/'collection-start').write_text(str(self.now-100))
        self.store = archive.Archive(self.base/'strap.sqlite', 'b'*64, pinned=True, compact=True)
        self.addCleanup(self.store.close)
        self.db = self.store.db
        ownership.initialize(self.db, self.now-100)
        self.drive = FixtureDrive()

    def register(self, source=SOURCE, rows=()):
        return pixel_sync.sync(self.base, dict(v=1, mode='off', source=source,
                                               after=0, rows=list(rows)))

    def refresh(self):
        return pixel_drive.refresh(self.base, self.drive, MASTER)

    def slots(self, used=None):
        return pixel_drive.offer(self.base, SOURCE, used or [])['slots']

    def row(self, seq):
        return [seq, (self.now-10+seq)*1000, 'hr', base64.b64encode(bytes([22, 72, 0, 4])).decode()]

    def seal_rows(self, *rows, extra=b''):
        body = json.dumps(dict(v=1, source=SOURCE, rows=rows)).encode()
        return SOURCE.encode() + vault.crypt(self.root, 'seal', DERIVED, gzip.compress(body)+extra)

    def test_native_receipts_stop_slot_bursts_without_skipping_restore(self):
        self.register()
        self.drive.owner_stamp = Mock(return_value='a'*64)
        self.assertEqual(self.refresh()['issued'], 12)
        used = [row[0] for row in self.slots()]
        grant = pixel_drive.offer(self.base, SOURCE, used, autonomous=True)
        self.assertEqual((grant['ownerStamp'], grant['slots']), ('a'*64, []))
        self.assertEqual(base64.b64decode(grant['key']), DERIVED)
        self.assertFalse(pixel_drive.needs_reserve(self.base))
        self.drive.bodies['d'*32+'.slp'] = self.seal_rows(self.row(1), self.row(2))
        report = self.refresh()
        self.assertTrue(report['independent'])
        self.assertEqual((report['issued'], report['imported'], self.register()['ack']), (0, 2, 2))
        self.assertEqual(self.refresh()['imported'], 0)
        self.drive.owner_stamp.assert_called_once_with()
        self.assertEqual(self.drive.issued, 12)
        pixel_drive.offer(self.base, SOURCE, [], autonomous=False)
        self.assertTrue(pixel_drive.needs_reserve(self.base))
        self.assertEqual(self.refresh()['issued'], 12)

    def test_own_access_joins_the_grant_and_its_loss_keeps_mac_links(self):
        self.register()
        self.assertEqual(self.refresh()['issued'], 12)
        self.assertIsNone(pixel_drive.offer(self.base, SOURCE, [])['access'])
        own = dict(url='synthetic', key='synthetic')
        with patch('phone_drive.access', return_value=own):
            self.assertEqual(pixel_drive.offer(self.base, SOURCE, [])['access'], own)
        for failure in (PermissionError(), ValueError()):
            with patch('phone_drive.access', side_effect=failure):
                grant = pixel_drive.offer(self.base, SOURCE, [])
                self.assertNotIn('access', grant)
                self.assertEqual(len(grant['slots']), 12)

    def test_direct_file_may_skip_frames_the_mac_already_has(self):
        self.register()
        self.drive.bodies['b'*32+'.slp'] = self.seal_rows(self.row(1), self.row(2))
        self.assertEqual(self.refresh()['imported'], 2)
        self.assertEqual(self.register(rows=[self.row(3), self.row(4)])['ack'], 4)
        # No phone file holds 3 and 4. The Mac got them through local sync.
        self.drive.bodies['c'*32+'.slp'] = self.seal_rows(self.row(5), self.row(6))
        report = self.refresh()
        self.assertEqual((report['imported'], report['deferred'], report['invalid']), (2, 0, 0))
        # A real hole is held, never skipped.
        self.drive.bodies['d'*32+'.slp'] = self.seal_rows(self.row(8))
        report = self.refresh()
        self.assertEqual((report['imported'], report['deferred'], self.register()['ack']), (0, 1, 6))

    def test_quota_only_defers_future_links_after_successful_inventory(self):
        self.register()
        limit = drive_api.DriveRateLimit('quota')
        with patch.object(self.drive, 'files', side_effect=limit):
            result = self.refresh()
            self.assertTrue(result['unavailable'])
            self.assertNotIn('refillThrottled', result)
        for operation in ('pixel_slots', 'slot'):
            with patch.object(self.drive, operation, side_effect=limit):
                result = self.refresh()
                self.assertTrue(result['refillThrottled'])
                self.assertFalse(result['unavailable'])
                self.assertEqual(self.slots(), [])
        self.assertEqual(self.refresh()['issued'], 12)

    def test_owner_only_derived_grants_and_outage(self):
        self.assertIsNone(pixel_drive.offer(self.base, SOURCE, []))
        self.assertEqual(self.refresh()['issued'], 0)
        self.register()
        self.drive.fail_at = 2
        result = self.refresh()
        self.assertTrue(result['unavailable'])
        self.assertEqual(result['issued'], 2)
        grant = pixel_drive.offer(self.base, SOURCE, [])
        self.assertEqual(base64.b64decode(grant['key']), DERIVED)
        self.assertIsNone(pixel_drive.offer(self.base, 'd'*32, [grant['slots'][0][0]]))
        self.assertEqual(len(self.slots()), 2)
        path = self.root/pixel_drive.CACHE
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(MASTER, path.read_bytes())
        self.assertEqual(len(self.slots([grant['slots'][0][0]])), 1)
        self.assertEqual(len(self.slots()), 1)
        with patch.object(pixel_drive.time, 'time', return_value=self.now+6*86400):
            self.assertEqual(self.slots(), [])
        with self.assertRaises(ValueError):
            pixel_drive.offer(self.base, SOURCE, ['x'*32])
        with self.assertRaises(ValueError):
            pixel_drive.offer(self.base, SOURCE, ['d'*32]*129)

    def test_scheduling_hint_ignores_expired_and_consumed_slots(self):
        self.assertFalse(pixel_drive.needs_reserve(self.base))
        self.register()
        queue = []
        pixel_drive.refresh(self.base, self.drive, MASTER, after_checks=queue)
        self.assertFalse(pixel_drive.needs_reserve(self.base))
        with patch.object(pixel_drive.time, 'time', return_value=self.now+7*3600):
            self.assertTrue(pixel_drive.needs_reserve(self.base))
        self.slots([self.slots()[0][0]])
        self.assertTrue(pixel_drive.needs_reserve(self.base))

    def test_throttled_pass_preserves_inventory_and_defers_grant_pressure(self):
        self.register()
        queue = []
        for early in (0, 1):
            self.drive.preflights.clear()
            counts = pixel_drive.refresh(self.base, self.drive, MASTER,
                                         after_checks=queue, early_reserve=early)
            self.assertEqual(len(self.slots()), early)
            self.assertEqual(len(self.drive.preflights), early)
            with patch.object(self.drive, 'pixel_slots', side_effect=drive_api.DriveRateLimit()):
                queue.pop()()
            self.assertTrue(counts['refillThrottled'])
            self.assertFalse(counts['unavailable'])
            self.assertEqual(counts['issued'], early)
            self.assertEqual(len(self.slots()), early)

    def test_only_defer_refills_with_a_reserve_and_preserve_every_partial_grant(self):
        self.register()
        queue = []
        first = pixel_drive.refresh(self.base, self.drive, MASTER, after_checks=queue)
        self.assertEqual((first['issued'], len(queue), len(self.slots())), (3, 1, 3))
        queue.pop()()
        self.assertEqual((first['issued'], queue), (12, []))
        initial = self.slots()
        counts = pixel_drive.refresh(self.base, self.drive, MASTER, after_checks=queue)
        self.assertEqual((counts['issued'], self.drive.issued, len(queue)), (0, 12, 1))
        self.assertEqual(self.slots(), initial)
        self.assertEqual(len(self.slots([initial[0][0]])), 11)
        with patch.object(self.drive, 'slot', side_effect=[
                ENDPOINT + 'new', drive_api.DriveRateLimit('rate')]):
            queue.pop()()
        self.assertEqual((counts['issued'], len(self.slots())), (1, 12))
        self.assertTrue(counts['refillThrottled'])
        self.assertFalse(counts['unavailable'])

    def test_grants_bounded_and_endpoint_checked(self):
        self.register()
        self.assertEqual(self.refresh()['issued'], 12)
        for _ in range(10):
            self.refresh()
        self.assertEqual(len(self.slots()), 104)
        self.assertEqual(self.drive.issued, 104)
        self.assertEqual([len(batch) for batch in self.drive.preflights], [12]*8 + [8])
        for bad in (ENDPOINT+'x&session_crd=y', ENDPOINT+'t#frag',
                    ENDPOINT.replace('https://', 'http://')+'x',
                    ENDPOINT.replace('googleapis.com', 'example.com')+'x',
                    ENDPOINT+'x&token=z'):
            with self.assertRaises(ValueError):
                pixel_drive._check_url(bad)

    def test_grant_rotation_and_newest_first(self):
        self.register()
        with patch.object(pixel_drive.time, 'time', return_value=self.now):
            self.refresh()
            old = {s[0] for s in self.slots()}
        with patch.object(pixel_drive.time, 'time', return_value=self.now+3600):
            self.refresh()
            self.assertNotIn(self.slots()[0][0], old)
        with patch.object(pixel_drive.time, 'time', return_value=self.now+6*3600+1):
            self.assertFalse(old.intersection(s[0] for s in self.slots()))
            self.assertEqual(len(self.slots()), 12)

    def test_slow_grant_issuance_preserves_partial_pool_for_next_pass(self):
        self.register()
        with patch.object(pixel_drive.time, 'monotonic', side_effect=[10, 10.1, 23]):
            first = self.refresh()
        self.assertEqual(first['issued'], 1)
        self.assertFalse(first['unavailable'])
        self.assertEqual(len(self.slots()), 1)
        self.assertEqual(self.refresh()['issued'], 12)
        self.assertEqual(len(self.slots()), 13)

    def test_quota_waits_do_not_cancel_the_refill(self):
        self.register()
        clock = [0]

        def issue(folder, name):
            # One refusal stretch far longer than the issuing bound.
            if not clock[0]:
                clock[0] = 30
                self.drive.quota_seconds = 30
            return ENDPOINT+name

        self.drive.quota_seconds = 0
        with patch.object(pixel_drive.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(self.drive, 'slot', side_effect=issue):
            self.assertEqual(self.refresh()['issued'], 12)

    def test_optional_refill_survives_a_refusal_and_stays_bounded(self):
        self.register()
        clock = [0]
        refusals = []
        sessions = count()

        def reply():
            refused = bool(refusals) and refusals.pop()
            response = Mock(status=429 if refused else 200)
            response.getheader.side_effect = lambda name: (
                ENDPOINT+str(next(sessions)) if name == 'Location' else None)
            response.read.return_value = b''
            return response

        def advance(seconds):
            clock[0] += seconds

        with patch.object(drive_api.time, 'sleep', side_effect=advance) as sleep, \
                patch.object(drive_api.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(drive_api, '_token', return_value='demo'), \
                patch.object(drive_api.http.client, 'HTTPSConnection') as conn:
            conn.return_value.getresponse.side_effect = reply
            for stretch, issued in [(1, 12), (100, 3)]:
                queue = []
                clock[0] = 0
                sleep.reset_mock()
                with self.subTest(stretch=stretch), \
                        drive_api.background_session(self.root) as drive, \
                        patch.object(drive, '_list', return_value=[]), \
                        patch.object(drive, '_parent', return_value='phone'):
                    drive.files, drive.owner_stamp = self.drive.files, lambda: 'a'*64
                    with closing(pixel_drive._cache(self.base, create=True)) as cache, cache:
                        cache.execute('DELETE FROM slots')
                    counts = pixel_drive.refresh(self.base, drive, MASTER, after_checks=queue)
                    drive.finish_checks()
                    refusals.extend([True]*stretch)
                    queue.pop()()
                    self.assertEqual((counts['issued'], len(self.slots())), (issued, issued))
                    self.assertEqual(bool(counts.get('refillThrottled')), stretch > 1)
                    self.assertFalse(counts['unavailable'])
                    self.assertTrue(0 < sum(c.args[0] for c in sleep.call_args_list) <= 60)
                    refusals.clear()

    def test_slow_failed_or_colliding_preflight_leaves_existing_grants_intact(self):
        self.register()
        self.assertEqual(self.refresh()['issued'], 12)
        initial = self.slots()
        with patch.object(pixel_drive.time, 'monotonic', side_effect=[10, 23]):
            self.assertEqual(self.refresh()['issued'], 0)
        with patch.object(self.drive, 'pixel_slots', side_effect=OSError('offline')):
            result = self.refresh()
            self.assertTrue(result['unavailable'])
            self.assertEqual(result['issued'], 0)
        with patch.object(pixel_drive.secrets, 'token_hex', return_value=initial[0][0]):
            self.assertTrue(self.refresh()['unavailable'])
        self.assertEqual(self.drive.issued, 12)
        self.assertEqual(self.slots(), initial)
        self.assertEqual(self.refresh()['issued'], 12)
        self.assertEqual(len(self.slots()), 24)

    def test_direct_drive_import_preserves_lease_and_waits_for_mac_verification(self):
        self.register()
        lease = self.db.execute("SELECT * FROM pixel_lease").fetchone()
        self.refresh()
        token = self.slots()[0][0]
        self.drive.bodies[token+'.slp'] = self.seal_rows(self.row(1), self.row(2))
        self.assertEqual(self.refresh()['imported'], 2)
        self.assertNotIn(token, [s[0] for s in self.slots()])
        self.assertEqual(self.db.execute("SELECT ack,verified FROM pixel_sources").fetchone(), (2, 0))
        self.assertEqual(self.db.execute("SELECT * FROM pixel_lease").fetchone(), lease)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 2)
        self.assertEqual(self.refresh()['imported'], 0)
        self.assertEqual(len(self.drive.downloads), 1)
        with self.db:
            self.db.execute("UPDATE pixel_sources SET verified=2")
        # A local retry after Drive import proves only its submitted prefix.
        reply = self.register(rows=[self.row(1)])
        self.assertEqual((reply['ack'], reply['verified']), (1, 1))
        self.assertEqual(self.register(rows=[self.row(2)])['ack'], 2)

    def test_out_of_order_delivery_retries_only_after_predecessor(self):
        self.register()
        self.drive.bodies['d'*32+'.slp'] = self.seal_rows(self.row(2))
        self.assertEqual(self.refresh()['deferred'], 1)
        self.assertEqual(self.refresh()['deferred'], 1)
        self.assertEqual(len(self.drive.downloads), 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 0)
        self.drive.bodies['c'*32+'.slp'] = self.seal_rows(self.row(1))
        self.assertEqual(self.refresh()['imported'], 1)
        self.assertEqual(self.refresh()['imported'], 1)
        self.assertEqual(self.db.execute("SELECT ack,verified FROM pixel_sources").fetchone(), (2, 0))

    def test_late_encrypted_replay_after_mac_compaction_checks_exact_digest(self):
        frames = [self.row(seq) for seq in range(1, 61)]
        for batch in (frames[:30], frames[30:57], frames[57:58]):
            self.register(rows=batch)
        vault.cycle(self.base, self.drive, MASTER, count=15, reclaim=False)
        with patch('vault.time.time', return_value=self.now+31*86400):
            result = vault.cleanup(self.base, self.drive, MASTER)
        self.assertEqual(result['summarized'], 56)
        self.assertEqual(self.db.execute("SELECT seq FROM pixel_packets ORDER BY seq").fetchall(),
                         [(1,), (58,)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM retained_pixel_proofs").fetchone(), (3,))

        # A retry crossing several retired blocks must import only the tail.
        self.drive.bodies['d'*32+'.slp'] = self.seal_rows(*frames[:59])
        result = self.refresh()
        self.assertEqual((result['imported'], result['invalid'], result['deferred']), (1, 0, 0))
        self.assertEqual(self.refresh()['imported'], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM packets").fetchone(), (3,))
        self.assertEqual(self.db.execute("SELECT ack,verified FROM pixel_sources").fetchone(), (59, 58))
        recovery = vault.restore(self.base, self.drive, MASTER)
        self.assertEqual((recovery['packets'], recovery['fromPixel']), (59, 1))

        # A valid encryption tag is insufficient if one archived frame changed.
        changed = frames.copy()
        changed[27] = [*frames[27][:3], base64.b64encode(bytes([22, 75, 0, 4])).decode()]
        self.drive.bodies['e'*32+'.slp'] = self.seal_rows(*changed)
        result = self.refresh()
        self.assertEqual((result['invalid'], result['imported']), (1, 0))
        self.assertEqual(self.db.execute("SELECT ack FROM pixel_sources").fetchone(), (59,))
        self.assertEqual(self.register(rows=[frames[59]])['ack'], 60)

    def test_corruption_unknown_source_and_inflation_fail_closed(self):
        self.register()
        wire = self.seal_rows(self.row(1))
        for i, data in enumerate((wire[:-1]+bytes([wire[-1]^1]), b'c'*32+wire[32:],
                                  self.seal_rows(self.row(1), extra=b'bad'),
                                  self.seal_rows(self.row(1), self.row(3)),
                                  self.seal_rows([1, (self.now-200)*1000, 'hr', 'AEg=']),
                                  self.seal_rows(*([self.row(1)]*100)))):
            self.drive.bodies[f'{i:032x}.slp'] = data
        with patch.object(pixel_drive, 'MAX_BYTES', 1024):
            self.assertEqual(self.refresh()['invalid'], len(self.drive.bodies))
        self.assertEqual(self.db.execute("SELECT ack,verified FROM pixel_sources").fetchone(), (0, 0))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 0)
        self.drive.bodies = {'d'*32+'.slp': wire}
        with patch.object(self.drive, 'get', return_value=wire[:-1]+bytes([wire[-1]^1])):
            self.assertEqual(self.refresh()['invalid'], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 0)
