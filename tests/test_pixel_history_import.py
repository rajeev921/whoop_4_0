"""Synthetic phone history, both on the paired link and via Drive ingestion."""
import base64
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

import archive
import coach
import history4
import live
import monitor
import ownership
import pixel_drive
import pixel_sync as sync
import protocol as p


PIN = 'b' * 64
SOURCE = 'a' * 32


def sample(stamp, index=0, version=24):
    body = bytearray(76 if version == 25 else 96)
    struct.pack_into('<BBBII', body, 0, 47, version, 0, index, stamp)
    if version == 24:
        struct.pack_into('<BBH', body, 17, 72, 1, 833)
        body[51] = 80  # Valid contact.
        struct.pack_into('<HHH', body, 64, 2000, 2400, 1450)
    return p.frame(body)


def event(stamp, kind=48):
    return p.frame(struct.pack('<BBBBI', kind, 0, 0, 0, stamp) + bytes(56 if kind == 50 else 8))


def marker(count, start=100, stop=101, wrap=3):
    end = p.frame(bytes([49, 1, 2]) + bytes(10) + struct.pack('<II', stop, wrap) + bytes(3))
    return struct.pack('<II', start, count) + end


class PixelHistoryImport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.now = int(time.time())
        self.since = self.now - 86400 + .125
        clock = patch.object(sync.time, 'time', return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        (self.base / 'collection-start').write_text(str(self.since))
        (self.base / 'selected-whoop.sha256').write_text(PIN)
        (self.base / 'vendor-controls.json').write_text(json.dumps([PIN, self.since]))
        self.grant = self.base / 'pixel-history.json'
        self.store = archive.Archive(self.base / 'strap.sqlite', PIN, pinned=True, compact=True)
        self.addCleanup(self.store.close)
        self.db = self.store.db
        ownership.initialize(self.db, self.since)
        self.store.since = self.since
        self.handoff = sync.Handoff(self.db)
        self.plan = dict(since=self.since, cursor=100, limit=90, wrap=3, cleared=0,
                         archive_after=True, backedUp=10, pending=None)
        self.save_plan()

    def save_plan(self, **updates):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('history4',?)",
                            (json.dumps({**self.plan, **updates}),))

    def authorize(self):
        self.grant.write_text(json.dumps([PIN, self.since, SOURCE]))
        self.grant.chmod(0o600)

    def row(self, seq, raw, channel='history'):
        return [seq, self.now * 1000, channel, base64.b64encode(raw).decode('ascii')]

    def send(self, *rows, **options):
        request = dict(v=1, mode='off', source=SOURCE, after=0, rows=list(rows))
        return sync.sync(self.base, {**request, **options})

    def test_explicit_private_grant_for_one_archive_and_phone(self):
        self.assertNotIn('history', self.send(historyReady=True))
        with self.assertRaises(ValueError):
            self.send(self.row(1, sample(self.now)))
        with self.assertRaises(ValueError):
            self.send(historyReady=1)
        self.authorize()
        self.assertNotIn('history', self.send(source='c' * 32))
        self.grant.chmod(0o644)
        self.assertNotIn('history', self.send())
        self.grant.chmod(0o600)
        for content in ('{', json.dumps([PIN, self.since - 1, SOURCE]),
                        json.dumps(['c' * 64, self.since, SOURCE])):
            self.grant.write_text(content)
            self.assertNotIn('history', self.send())
        self.authorize()
        for updates in (dict(archive_after=False), dict(finished=True), dict(backedUp=0),
                        dict(pendingEventDigest='a'*64, pending=None),
                        dict(since=self.since - 1), dict(cursor=90), dict(cursor=131072)):
            with self.subTest(updates=updates):
                self.save_plan(**updates)
                self.assertNotIn('history', self.send())
        self.assertEqual(self.db.execute("SELECT count(*) FROM pixel_history_sources").fetchone(), (0,))
        self.save_plan()
        self.assertEqual(self.send()['history'], dict(limit=90, cursor=100, pending=0,
                                                        wrap=3, across=True))
        self.assertEqual(self.db.execute("SELECT * FROM pixel_history_sources").fetchall(),
                         [(SOURCE, self.since, 90, 3)])
        (self.base / 'standard-only').touch()
        self.assertNotIn('history', self.send(historyReady=True))

    def test_bad_enrollment_never_breaks_normal_sync(self):
        self.authorize()
        for updates in (dict(pending=120), dict(pending=99), dict(cursor=100.5),
                        dict(wrap=-1), dict(wrap=2**31), dict(backedUp=-1)):
            with self.subTest(updates=updates):
                self.save_plan(**updates)
                self.assertNotIn('history', self.send())
        self.assertEqual(self.send(mode='claim')['role'], 'wait')
        self.assertTrue(self.handoff.released())
        for seq, invalid in enumerate(('[]', '{'), 1):
            with self.db:
                self.db.execute("UPDATE meta SET v=? WHERE k='history4'", (invalid,))
                self.db.execute('UPDATE pixel_lease SET due=0')
            result = self.send(self.row(seq, bytes([80]), 'battery'), mode='live')
            self.assertNotIn('history', result)
            self.assertEqual((result['ack'], result['role']), (seq, 'pixel'))
        self.assertEqual(self.db.execute("SELECT * FROM pixel_history_sources").fetchall(), [])

    def test_only_a_ready_enrolled_phone_defers_mac_history_window(self):
        self.authorize()
        self.assertEqual(self.send(mode='claim')['role'], 'wait')
        self.assertTrue(self.handoff.released())
        with self.db:
            self.db.execute('UPDATE pixel_lease SET due=0')
        result = self.send(mode='live', historyReady=True)
        self.assertEqual(result['role'], 'pixel')
        self.assertEqual(result['history']['cursor'], 100)
        with self.db:
            self.db.execute('UPDATE pixel_lease SET due=0')
        # Older builds and read-only sessions omit historyReady.
        self.assertEqual(self.send(mode='live')['role'], 'mac')

    def replay_extension(self, changed=False):
        self.authorize()
        a = sample(self.now-3)
        b = event(self.now-2)
        c = sample(self.now-1, 1)
        rows = [self.row(1, a), self.row(2, b, 'history-event'),
                self.row(3, marker(2), 'history-end'), self.row(4, a),
                self.row(5, event(self.now-1) if changed else b, 'history-event'),
                self.row(6, c), self.row(7, marker(3, stop=102), 'history-end')]
        for row in rows[:3]:
            row[1] -= 1000
        self.assertEqual(self.send(*rows, mode='live', historyReady=True)['ack'], 7)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pixel_history_batches").fetchone(), (2,))

    def read_extended(self):
        recovery = history4.Recovery(self.store, {})
        recovery.check_range((0, 0, 102, 102, 3, 131072, 0, 0))
        return recovery.plan

    def test_extension_only_counts_longer_replay_on_readback(self):
        self.replay_extension()
        self.assertEqual(history4.Recovery(self.store, {}).plan, self.plan)
        self.assertEqual(self.read_extended()['backedUp'], 12)
        self.assertEqual(self.read_extended()['cursor'], 102)
        self.assertEqual(self.db.execute("SELECT count(*) FROM packets").fetchone(), (7,))

    def test_extension_rejects_valid_but_different_event(self):
        self.replay_extension(changed=True)
        self.assertEqual(self.read_extended(), self.plan)

    def duplicate_extension(self, conflict=None):
        self.authorize()
        a = sample(self.now-4)
        b = sample(self.now-3, 1)
        duplicate = sample(self.now-2) if conflict == 'prefix' else a
        suffix = sample(self.now-1, 1) if conflict == 'suffix' else b
        short, full = marker(1), marker(2, stop=102)
        data = [a, short, duplicate, short, a, b, full, a, suffix, full]
        if conflict == 'order':
            data = data[4:] + data[:4]
        rows = [self.row(i, body, 'history-end' if len(body) == 40 else 'history')
                for i, body in enumerate(data, 1)]
        self.assertEqual(self.send(*rows, mode='live', historyReady=True)['ack'], 10)

    def test_duplicate_extension_counts_once(self):
        self.duplicate_extension()
        self.assertEqual(self.read_extended()['backedUp'], 12)

    def test_duplicate_extension_rejects_conflicting_short(self):
        self.duplicate_extension('prefix')
        self.assertEqual(self.read_extended(), self.plan)

    def test_duplicate_extension_rejects_conflicting_long(self):
        self.duplicate_extension('suffix')
        self.assertEqual(self.read_extended(), self.plan)

    def test_duplicate_extension_rejects_reversed_order(self):
        self.duplicate_extension('order')
        self.assertEqual(self.read_extended(), self.plan)

    def test_duplicate_extension_needs_provable_suffix(self):
        self.duplicate_extension()
        with self.db:
            self.db.execute("UPDATE pixel_sources SET verified=10")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('mac_verified_packet_id','10')")
            self.db.execute("UPDATE packets SET raw=x'' WHERE id IN (6,9)")
        self.assertEqual(self.read_extended(), self.plan)
        with self.db:
            self.db.execute("UPDATE packets SET raw=? WHERE id=9", (sample(self.now-3,1),))
        self.assertEqual(self.read_extended()['backedUp'], 12)

    def test_extension_never_swallow_pending_mac_batch(self):
        self.replay_extension()
        self.save_plan(pending=101, pendingNew=1, pendingCount=1)
        self.assertEqual(self.read_extended()['cursor'], 100)

    def test_extension_proves_compacted_prefix_and_rejects_tampering(self):
        self.replay_extension()
        with self.db:
            self.db.execute("UPDATE packets SET raw=x'' WHERE id BETWEEN 4 AND 6")
        self.assertEqual(self.read_extended(), self.plan)
        with self.db:
            self.db.execute("UPDATE pixel_sources SET verified=7")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('mac_verified_packet_id','7')")
        for sql in ("UPDATE pixel_packets SET digest=zeroblob(32) WHERE seq=4",
                    "UPDATE packets SET received=received+1 WHERE id=5",
                    "UPDATE pixel_history_batches SET samples=1 WHERE seq=7",
                    "UPDATE pixel_history_sources SET boundary=100",
                    "UPDATE pixel_sources SET verified=6",
                    "UPDATE packets SET raw=x'' WHERE id=2",
                    "UPDATE packets SET raw=x'' WHERE id=7",
                    "DELETE FROM pixel_packets WHERE seq=5",
                    "INSERT INTO pixel_history_batches SELECT 'other',seq,start,stop,wrap,samples "
                    "FROM pixel_history_batches WHERE seq=3"):
            with self.subTest(sql=sql):
                # Recovery commits its own transaction. Restore each fixture
                # from an isolated snapshot, never by modifying a live store.
                snapshot = sqlite3.connect(':memory:')
                try:
                    self.db.backup(snapshot)
                    snapshot.execute(sql)
                    with patch.object(self.store, 'db', snapshot):
                        self.assertEqual(self.read_extended(), self.plan)
                finally:
                    snapshot.close()
        self.assertEqual(self.read_extended()['backedUp'], 12)

    def test_missing_edge_wakes_new_range_check_only_after_phone_commit(self):
        self.authorize()
        reader = history4.Recovery(self.store, {})
        positions = (0, 0, 120, 101, 3, 131072, 0, 0)
        with patch.object(history4.time, 'monotonic', return_value=10):
            reader.check_range(positions)
        self.assertIn('verified Pixel history', reader.state['historyStatus'])
        self.assertFalse(reader.retry_due(40))
        self.assertTrue(reader.retry_due(310))
        self.send(self.row(1, sample(self.now-2)), self.row(2, sample(self.now-1, 1, 25)),
                  self.row(3, marker(2), 'history-end'), historyReady=True)
        self.assertFalse(reader.retry_due(41))
        self.assertTrue(reader.retry_due(45))
        fresh = history4.Recovery(self.store, {})
        self.assertEqual(fresh.plan, self.plan)
        fresh.check_range(positions)
        self.assertEqual((fresh.plan['cursor'], fresh.plan['backedUp']), (101, 12))

    def test_mixed_history_is_durable_and_never_live(self):
        self.authorize()
        records = [('history', sample(self.now - 2)), ('history-event', event(self.now - 2)),
                   ('history', sample(self.now - 1, 1, 25)),
                   ('history-event', event(self.now - 1, 50)), ('history-end', marker(4))]
        rows = [self.row(i, raw, name) for i, (name, raw) in enumerate(records, 1)]
        result = self.send(*rows, mode='live', historyReady=True)
        self.assertEqual((result['ack'], result['verified'], result['after'], result['rows']),
                         (5, 0, 5, []))
        self.assertEqual(result['history']['cursor'], 100)
        self.assertEqual(self.db.execute("SELECT channel,raw FROM packets ORDER BY id").fetchall(),
                         records)
        self.assertEqual(self.db.execute("SELECT received-t FROM packets ORDER BY id").fetchall(),
                         [(2,), (2,), (1,), (1,), (0,)])
        self.assertEqual(self.db.execute("SELECT * FROM pixel_history_batches").fetchall(),
                         [(SOURCE, 5, 100, 101, 3, 2)])
        feed, state = live.Feed(), {}
        self.handoff.stream(feed, state)
        self.assertEqual((feed.seq, state['pixelSignals']), (0, []))
        self.assertNotIn('lastPulse', state)
        self.assertFalse(sync._recording_progress(
            sync.decode_batch(rows, self.since, self.now), 5, self.now, None))
        self.assertEqual(self.send(*rows, mode='live', historyReady=True), result)
        with self.assertRaises(ValueError):
            self.send(self.row(1, sample(self.now - 2, 9)))
        # A saved proof alone never advances the physical cursor.
        reader = history4.Recovery(self.store, {})
        self.assertEqual(reader.plan, self.plan)
        reader.check_range((0, 0, 120, 101, 3, 131072, 0, 0))
        self.assertEqual((reader.plan['cursor'], reader.plan['backedUp']), (101, 12))

    def test_late_backfill_updates_cached_monitor_and_coach_once(self):
        self.authorize()
        start = (self.now // 300 - 24) * 300
        end = start + 300
        with self.db:
            self.store.add(p.DATA, sample(start), self.now)
        self.assertEqual(monitor.overview(self.db, {}, 86400, self.now)['hr']['n'], 1)
        self.assertEqual(coach.blocks(self.db, start, end)[0]['seconds'], 1)
        rows = [self.row(i + 1, sample(start + i, i)) for i in range(60)]
        rows.append(self.row(61, marker(60, stop=106), 'history-end'))
        reply = self.send(*rows)
        self.assertEqual(reply['rows'], [[1, start * 1000, 72, [833], None]])
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM packets WHERE kind='pixel-overlap'").fetchone(), (1,))
        report = monitor.overview(self.db, {}, 86400, self.now)
        self.assertEqual((report['hr']['n'], report['rr']['n'], report['thermal']['n']), (60, 60, 60))
        self.assertEqual(report['hr']['points'][-1], [start + 59, 72])
        block, = coach.blocks(self.db, start, end)
        self.assertEqual((block['seconds'], block['hr']), (60, 72))
        # A later Mac read of the same original must leave the count unchanged.
        with self.db:
            self.store.add(p.DATA, sample(start + 1, 1), self.now)
        self.assertEqual(self.db.execute("SELECT count(*) FROM packets").fetchone(), (62,))

    def test_burst_break_inside_a_phone_batch(self):
        self.authorize()
        start = self.now - 100
        def rows(second):
            return [self.row(i + 1, sample(start + i, 19413 + i if i < 6 else second + i - 6, 25))
                    for i in range(12)] + [self.row(13, marker(12, stop=102), 'history-end')]
        with self.assertRaisesRegex(ValueError, 'Broken history batch'):
            self.send(*rows(19480))  # ahead of the strap's own clock
        self.assertEqual(self.db.execute('SELECT count(*) FROM packets').fetchone(), (0,))
        self.assertEqual(self.send(*rows(19420))['ack'], 13)
        self.assertEqual(self.db.execute('SELECT samples FROM pixel_history_batches').fetchone(), (12,))

    def test_repeated_burst_inside_a_phone_batch(self):
        self.authorize()
        start = self.now - 100
        ticks = [*range(28, 40), *range(38)]
        rows = [self.row(i + 1, sample(start + n * 31504 // 32768, 19413 + n, 25)) for i, n in enumerate(ticks)]
        rows.append(self.row(51, marker(50, stop=105), 'history-end'))
        self.assertEqual(self.send(*rows)['ack'], 51)
        self.assertEqual(self.db.execute('SELECT samples FROM pixel_history_batches').fetchone(), (50,))
        self.assertEqual(dict(self.db.execute('SELECT kind,count(*) FROM packets GROUP BY kind')),
                         {'history': 40, 'pixel-overlap': 10, 'pixel-history-end': 1})

    def test_drive_batch_crosses_upload_boundary_then_paired_replay(self):
        rows = [self.row(i + 1, sample(self.now - 200 + i, i)) for i in range(128)]
        rows.append(self.row(129, marker(128, stop=113), 'history-end'))
        packets = sync.decode_batch(rows, self.since, self.now)
        cache = pixel_drive._cache(self.base, create=True)
        self.addCleanup(cache.close)
        digest = hashlib.sha256(json.dumps(rows).encode()).hexdigest()

        def ingest():
            return pixel_drive._ingest(self.db, cache, SOURCE, packets, digest, (PIN, self.since))

        self.send()  # Pairing alone cannot enroll a phone for history.
        with self.assertRaises(ValueError):
            ingest()
        self.authorize()
        self.send()
        lease = self.db.execute("SELECT * FROM pixel_lease").fetchone()
        self.assertEqual(ingest(), 129)
        self.assertEqual(self.db.execute("SELECT * FROM pixel_lease").fetchone(), lease)
        self.assertEqual(self.db.execute("SELECT * FROM pixel_local_receipts").fetchall(), [])
        self.assertEqual(self.db.execute("SELECT ack,verified FROM pixel_sources").fetchone(), (129, 0))
        self.assertEqual(self.send(*rows[:128])['ack'], 128)
        self.assertEqual(self.send(rows[128])['ack'], 129)
        self.assertEqual(self.db.execute("SELECT count(*) FROM packets").fetchone(), (129,))
        self.assertEqual(self.db.execute("SELECT * FROM pixel_history_batches").fetchall(),
                         [(SOURCE, 129, 100, 113, 3, 128)])

    def test_invalid_frames_and_clocks_never_enter_archive(self):
        self.authorize()
        valid = sample(self.now)
        for channel, raw in (
                ('history', valid[:-1] + bytes([valid[-1] ^ 1])),
                ('history', sample(int(self.since))), ('history', sample(self.now + 6)),
                ('history', sample(self.now, version=12)), ('history', event(self.now)),
                ('history-event', event(int(self.since))), ('history-event', valid),
                ('history-event', event(self.now, 49)), ('history-end', marker(1)[:-1]),
                ('history-end', bytes(8) + valid), ('data', valid)):
            with self.subTest(channel=channel, length=len(raw)), self.assertRaises(ValueError):
                self.send(self.row(1, raw, channel))
        self.assertEqual(self.db.execute('SELECT count(*) FROM packets').fetchone(), (0,))

    def test_bad_proof_rolls_back_only_current_transaction(self):
        self.authorize()
        original = self.row(1, sample(self.now - 120))
        self.assertEqual(self.send(original)['ack'], 1)
        second = self.row(2, sample(self.now - 119, 1))
        duplicate = self.row(2, sample(self.now - 120))
        broken = [self.row(i + 1, sample(self.now - 120 + i, i + 1)) for i in range(1, 51)]
        cases = [
            ([second], marker(2, wrap=2)), ([second], marker(2, wrap=5)),
            ([second], marker(2, start=90)), ([second], marker(2, start=131072)),
            ([second], marker(2, stop=100)), ([second], marker(2, stop=115)),
            ([second], marker(2, stop=114)),
            ([self.row(2, event(self.now), 'history-event')], marker(1, stop=114)),
            ([second], marker(0)), ([second], marker(3)), ([duplicate], marker(2)),
            ([self.row(2, bytes([80]), 'battery')], marker(2)),
            (broken[:1], marker(2)),  # Short batch skips its second sample.
            (broken, marker(51, stop=106)), (broken[:10], marker(11)),
        ]
        for rest, raw in cases:
            with self.subTest(count=len(rest), marker=raw):
                with self.assertRaises(ValueError):
                    self.send(*rest, self.row(len(rest) + 2, raw, 'history-end'), mode='claim')
                self.assertEqual(self.db.execute('SELECT ack FROM pixel_sources').fetchone(), (1,))
                self.assertEqual(self.db.execute('SELECT count(*) FROM packets').fetchone(), (1,))
                self.assertEqual(self.db.execute('SELECT count(*) FROM pixel_packets').fetchone(), (1,))
                self.assertEqual(self.db.execute('SELECT * FROM pixel_history_batches').fetchall(), [])
                self.assertFalse(self.handoff.requested())
        self.assertEqual(self.send(second, self.row(3, marker(2), 'history-end'))['ack'], 3)
