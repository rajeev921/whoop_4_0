"""Strap history across the restart of its page counter. Synthetic frames only."""
import base64
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import struct
import tempfile
import time
import unittest

import archive
import history4
import ownership
import pixel_sync as sync
import protocol as p
import retention
import vault

N = p.PAGES
PIN, PHONE = 'a' * 64, 'b' * 32


def sample(index, stamp):
    return p.frame(bytes([47, 24, 0]) + struct.pack('<II', index, stamp) + bytes(85))


def end(page, wrap):
    return p.frame(bytes([49, 1, 2]) + bytes(10) + struct.pack('<II', page, wrap) + bytes(3))


class Strap:
    """The ring buffer. As seen on 22 Dec, its wrap is always the newest page's."""
    def __init__(self, cursor, head):
        self.cursor, self.head = cursor, head

    def range(self):
        return 0, 0, self.head % N, self.cursor % N, self.head // N, N, 0, 0

    def receipt(self, payload):
        page, wrap = struct.unpack('<II', payload[1:])
        assert wrap == self.head // N and page < N
        stop = self.cursor + (page - self.cursor) % N
        assert self.cursor < stop <= self.head
        self.cursor = stop


class Positions(unittest.TestCase):
    def test_saved_form_is_unambiguous_and_unchanged_before_the_edge(self):
        for wrap in (0, 1, 3, 2**31 - 1):
            for page in (1, 100, N - 1):
                self.assertEqual(p.stored(p.absolute(page, wrap), wrap), page)
            for position in ((wrap + 1) * N, (wrap + 1) * N + 7, (wrap + 5) * N - 1):
                self.assertEqual(p.stored(position, wrap), position)
                self.assertEqual(p.absolute(position, wrap), position)

    def test_batch_ends(self):
        self.assertEqual(p.span(100, 105, 3), (3*N + 100, 3*N + 105))
        self.assertEqual(p.span(N - 4, 1, 4), (4*N - 4, 4*N + 1))
        self.assertEqual(p.span(N - 4, 0, 4), (4*N - 4, 4*N))
        self.assertEqual(p.span(0, 5, 4), (4*N, 4*N + 5))


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.now = int(time.time())
        self.since = self.now - 12 * 86400
        (self.base / 'collection-start').write_text(str(self.since))
        (self.base / 'selected-whoop.sha256').write_text(PIN)
        self.store = archive.Archive(self.base / 'strap.sqlite', PIN, pinned=True, compact=True)
        self.addCleanup(self.store.close)
        self.db = self.store.db
        ownership.initialize(self.db, self.since)
        self.store.since = self.since
        sync.Handoff(self.db)
        self.index = 0

    def save(self, cursor, **changes):
        plan = dict(since=self.since, cursor=cursor, limit=30651, wrap=3, cleared=7,
                    archive_after=True, backedUp=10, pending=None, **changes)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('history4',?)", (json.dumps(plan),))
        return plan

    def plan(self):
        return json.loads(self.db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()[0])

    def open(self, strap, state=None):
        reader = history4.Recovery(self.store, {} if state is None else state)
        reader.check_range(strap.range())
        return reader

    def transfer(self, reader, start, stop, *, wrap=None, page=None):
        """Deliver one regular batch and return any receipt payload."""
        reader.requested = True
        reader.receive(p.DATA, p.frame(bytes([49, 0, 1]) + bytes(37)), self.now)
        for _ in range((stop - start) * 10):
            reader.receive(p.DATA, sample(self.index, self.now - 3600 + self.index), self.now)
            self.index += 1
        reader.receive(p.DATA, end(stop % N if page is None else page,
                                   reader.checked_head // N if wrap is None else wrap), self.now)
        return reader.receipt() if reader.active else None

    def confirm(self, reader):
        reader.requested = True
        reader.receive(p.RESPONSE, p.frame(bytes([36, 0, 23, 0, 1]) + bytes(4)), self.now)
        self.assertTrue(reader.accepted)


class MacReader(Base):
    def test_batches_before_at_across_and_after_the_edge(self):
        for ahead in (200, 90000):
            for edges in ((-10, -5, 0, 5, 10), (-7, -2, 3, 8)):
                with self.subTest(ahead=ahead, edges=edges):
                    self.db.execute('DELETE FROM packets')
                    self.index = 0
                    self.save(N + edges[0])
                    strap = Strap(4*N + edges[0], 4*N + ahead)
                    reader = self.open(strap)
                    self.assertTrue(reader.active, reader.state)
                    self.assertEqual(reader.state['strapStorage']['outstanding'], ahead - edges[0])
                    for start, stop in zip(edges, edges[1:]):
                        payload = self.transfer(reader, 4*N + start, 4*N + stop)
                        self.assertEqual(payload, b'\1' + struct.pack('<II', (4*N+stop) % N, 4))
                        strap.receipt(payload)
                        self.confirm(reader)
                    done = self.open(strap)
                    self.assertTrue(done.active)
                    self.assertEqual(p.absolute(done.plan['cursor'], 3), 4*N + edges[-1])
                    total = (edges[-1] - edges[0]) * 10
                    self.assertEqual(done.plan['backedUp'], 10 + total)
                    self.assertEqual(done.plan['cleared'], 7)
                    self.assertEqual(self.db.execute('SELECT count(*),count(DISTINCT raw) FROM packets')
                                     .fetchone(), (total, total))

    def test_the_counters_seen_on_the_strap(self):
        self.save(131064)
        reader = history4.Recovery(self.store, {})
        reader.check_range((1152, 131069, 1122, 131064, 4, N, 10893, 1299420))
        self.assertTrue(reader.active, reader.state)
        payload = self.transfer(reader, 3*N + 131064, 3*N + 131069, wrap=4)
        self.assertEqual(payload, b'\1' + struct.pack('<II', 131069, 4))
        self.assertEqual(self.plan()['pending'], 131069)
        done = history4.Recovery(self.store, {})
        done.check_range((1152, 131072 - 1, 1124, 131069, 4, N, 10895, 1299400))
        self.assertTrue(done.active, done.state)
        self.assertEqual((done.plan['cursor'], done.plan['pending']), (131069, None))

    def test_the_head_may_restart_while_a_batch_arrives(self):
        for head, accepted in ((4*N - 3, True), (4*N - 1025, False)):
            with self.subTest(head=head):
                self.db.execute('DELETE FROM packets')
                self.save(head - 5 - 3*N)
                reader = self.open(Strap(head - 5, head))
                payload = self.transfer(reader, head - 5, head, wrap=4)
                self.assertEqual(payload is not None, accepted)

    def test_power_loss_between_save_and_receipt(self):
        for delivered in (False, True):
            with self.subTest(delivered=delivered):
                self.db.execute('DELETE FROM packets')
                self.index = 0
                self.save(N - 2)
                strap = Strap(4*N - 2, 4*N + 50)
                payload = self.transfer(self.open(strap), 4*N - 2, 4*N + 3)
                if delivered:
                    strap.receipt(payload)
                resumed = self.open(strap)
                self.assertTrue(resumed.active)
                self.assertIsNone(resumed.plan['pending'])
                self.assertEqual(p.absolute(resumed.plan['cursor'], 3), strap.cursor)
                if not delivered:
                    self.index = 0
                    self.assertEqual(self.transfer(resumed, 4*N - 2, 4*N + 3), payload)
                self.assertEqual(self.db.execute('SELECT count(*) FROM packets').fetchone(), (50,))

    def test_unexplained_ranges_never_move_or_request(self):
        original = self.save(N - 8)
        cases = {
            'skipped wrap': (0, 0, 60, 10, 5, N, 0, 0),
            'cursor wrap': (0, 0, 60, N - 8, 3, N, 0, 0),
            'older wrap': (0, 0, N - 1, N - 8, 2, N, 0, 0),
            'backward': (0, 0, N - 1, N - 9, 3, N, 0, 0),
            'whole buffer later': (0, 0, N - 1, N - 8, 4, N, 0, 0),
            'behind after restart': (0, 0, 5, N - 9, 4, N, 0, 0),
            'unsaved advance': (0, 0, 60, 10, 4, N, 0, 0),
            'capacity': (0, 0, 60, N - 8, 4, N // 2, 0, 0),
            'page outside': (0, 0, N, N - 8, 3, N, 0, 0)}
        for name, positions in cases.items():
            with self.subTest(name):
                state = {}
                reader = history4.Recovery(self.store, state)
                reader.check_range(positions)
                self.assertFalse(reader.active)
                self.assertIsNone(reader.poll(1, 10, True))
                self.assertEqual(self.plan(), original)
                self.assertEqual(state['historyProgress']['range'], list(positions))

    def test_unrecognized_batch_end_stays_on_the_strap(self):
        for page, wrap in ((3, 3), (N, 3), (3, 5), (N - 1, 3), (N - 1, 5), (N - 1, 4), (N - 8, 3), (20, 4)):
            with self.subTest(page=page, wrap=wrap):
                original = self.save(N - 2)
                reader = self.open(Strap(4*N - 2, 4*N + 50))
                self.assertIsNone(self.transfer(reader, 4*N - 2, 4*N + 3, page=page, wrap=wrap))
                self.assertFalse(reader.active)
                self.assertEqual(self.plan(), original)
                self.assertEqual(self.db.execute('SELECT count(*) FROM packets').fetchone(), (0,))

    def test_no_restart_before_the_ownership_limit(self):
        self.save(20000)
        with self.db:
            plan = {**self.plan(), 'backedUp': 0, 'archive_after': False}
            self.db.execute("UPDATE meta SET v=? WHERE k='history4'", (json.dumps(plan),))
        reader = history4.Recovery(self.store, {})
        reader.check_range((0, 0, 60, 20000, 4, N, 0, 0))
        self.assertTrue(reader.active)
        self.assertIsNone(self.transfer(reader, 0, 5, page=5, wrap=4))
        self.assertEqual(self.plan(), plan)


class PhoneLink(Base):
    def setUp(self):
        super().setUp()
        grant = self.base / 'pixel-history.json'
        grant.write_text(json.dumps([PIN, self.since, PHONE]))
        grant.chmod(0o600)
        (self.base / 'vendor-controls.json').write_text(json.dumps([PIN, self.since]))
        self.seq = 0

    def send(self, *rows, **options):
        return sync.sync(self.base, {**dict(v=1, mode='off', source=PHONE, after=0,
                                            rows=list(rows)), **options})

    def row(self, raw, channel='history'):
        self.seq += 1
        return [self.seq, self.now * 1000, channel, base64.b64encode(raw).decode()]

    def batch(self, start, stop, newest=None):
        rows = []
        for _ in range((stop - start) * 10):
            rows.append(self.row(sample(self.index, self.now - 3600 + self.index)))
            self.index += 1
        newest = max(4, stop // N) if newest is None else newest
        marker = struct.pack('<II', p.stored(start, 3), len(rows)) + end(stop % N, newest)
        return rows + [self.row(marker, 'history-end')]

    def test_reconciles_the_real_gap_then_crosses_the_edge(self):
        self.save(N - 20)
        for start, stop in ((-20, -15), (-15, -10), (-10, -8), (-8, -3), (-3, 2), (2, 7)):
            self.assertEqual(self.send(*self.batch(4*N + start, 4*N + stop))['ack'], self.seq)
        for cursor in (-8, 2, 7):
            with self.subTest(cursor=cursor):
                self.save(N - 20)
                reader = self.open(Strap(4*N + cursor, 4*N + 90))
                self.assertTrue(reader.active, reader.state)
                self.assertEqual(p.absolute(reader.plan['cursor'], 3), 4*N + cursor)
                self.assertEqual(reader.plan['backedUp'], 10 + (cursor + 20) * 10)
        self.save(N - 20)
        self.assertFalse(self.open(Strap(4*N + 1, 4*N + 90)).active)
        self.assertEqual(self.plan()['cursor'], N - 20)

    def test_the_proof_names_its_own_wrap(self):
        """The strap's number can be one later. Saved rows keep the batch's own."""
        self.save(N - 20)
        for start, stop, newest in ((-12, -8, 3), (-8, -3, 4), (-3, 2, 4), (2, 7, 5)):
            self.send(*self.batch(4*N + start, 4*N + stop, newest))
        self.assertEqual(self.db.execute(
            'SELECT start,stop,wrap FROM pixel_history_batches ORDER BY seq').fetchall(),
            [(N - 12, N - 8, 3), (N - 8, N - 3, 3), (N - 3, 2, 4), (2, 7, 4)])
        with closing(sqlite3.connect(':memory:')) as image:
            self.db.backup(image)
            vault._validate_history(image, self.since)
            image.execute('UPDATE pixel_history_batches SET wrap=4 WHERE start=?', (N - 8,))
            with self.assertRaises(ValueError):
                vault._validate_history(image, self.since)
        kept, rows = self.seq, self.db.execute('SELECT count(*) FROM packets').fetchone()
        for newest in (3, 6):
            with self.subTest(newest=newest), self.assertRaises(ValueError):
                self.send(*self.batch(4*N + 7, 4*N + 12, newest))
            self.seq = kept
        self.assertEqual(self.db.execute('SELECT count(*) FROM packets').fetchone(), rows)

    def test_waits_for_a_missing_crossing_batch(self):
        self.save(N - 3)
        later = self.batch(4*N + 2, 4*N + 7)
        self.seq = 0
        self.index = 0
        crossing = self.batch(4*N - 3, 4*N + 2)
        reader = self.open(Strap(4*N + 2, 4*N + 90))
        self.assertFalse(reader.active)
        self.assertEqual(reader.missing_phone_edge, 4*N - 3)
        due = reader.next_edge_check
        self.assertFalse(reader.retry_due(due))
        self.assertIsNone(self.db.execute("SELECT 1 FROM meta WHERE k='history_hold'").fetchone())
        self.send(*crossing)
        self.assertTrue(reader.retry_due(due + 10))
        self.assertTrue(self.open(Strap(4*N + 2, 4*N + 90)).active)
        self.assertEqual(len(later), 51)

    def test_extension_across_the_edge_counts_once(self):
        self.save(N - 1)
        first = self.batch(4*N - 1, 4*N)
        self.send(*first)
        self.index = 0
        self.send(*self.batch(4*N - 1, 4*N + 2))
        reader = self.open(Strap(4*N + 2, 4*N + 90))
        self.assertTrue(reader.active, reader.state)
        self.assertEqual(reader.plan['backedUp'], 40)

    def test_grants_stay_readable_by_an_older_app_and_reject_a_jump(self):
        self.save(N - 5)
        reply = self.send()
        self.assertEqual(reply['history'], dict(limit=30651, cursor=N-5, pending=0, wrap=3, across=True))
        self.assertNotIn('historyLater', reply)
        self.save(N - 5)
        with self.db:
            plan = {**self.plan(), 'pending': 4*N + 1}
            self.db.execute("UPDATE meta SET v=? WHERE k='history4'", (json.dumps(plan),))
        reply = self.send()
        self.assertNotIn('history', reply)
        self.assertEqual(reply['historyLater'], dict(limit=30651, cursor=N-5, pending=4*N+1,
                                                     wrap=3, across=True))
        self.save(4*N + 6)
        self.assertEqual(self.send()['historyLater']['cursor'], 4*N + 6)
        with self.assertRaises(ValueError):
            self.send(*self.batch(9*N, 9*N + 5))
        self.assertEqual(self.db.execute('SELECT count(*) FROM packets').fetchone(), (0,))

    def test_a_skipped_buffer_is_rejected_in_an_old_archive(self):
        self.save(N - 5)
        self.send(*self.batch(4*N - 5, 4*N - 2))
        kept = self.seq
        for start in (5*N - 2, 3*N - 2):
            with self.subTest(start=start), self.assertRaises(ValueError):
                self.send(*self.batch(start, start + 3))
            self.seq = kept
        self.assertEqual(self.send(*self.batch(4*N - 2, 4*N + 3))['ack'], self.seq)
        self.assertTrue(sync.follows(4*N, 5*N + 9, 4 * 86400))
        self.assertFalse(sync.follows(4*N, 5*N + 9, 86400))

    def test_a_batch_straddling_the_cursor_at_the_edge_is_seen(self):
        self.save(N - 20)
        for start, stop in ((-20, -8), (-8, -4), (-4, 3)):
            self.send(*self.batch(4*N + start, 4*N + stop))
        self.assertIn((4*N - 4, 4*N + 3, 70), history4.Recovery._phone_spans(self.db, 4*N - 20, 4*N - 2))
        self.assertFalse(self.open(Strap(4*N - 2, 4*N + 90)).active)
        self.assertEqual(self.plan()['cursor'], N - 20)

    def test_a_damaged_hold_does_not_stop_the_sync(self):
        self.save(N - 5)
        for value in ('nonsense', '[]', '{}', '{"cursor":%d,"at":null}' % (N - 5)):
            with self.subTest(value=value):
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO meta VALUES('history_hold',?)", (value,))
                self.assertIn('history', self.send())

    def test_a_long_phone_only_period_picks_the_later_reading(self):
        self.save(N - 20)
        reader = history4.Recovery(self.store, {})
        reader._phone_end = lambda: 5*N - 20
        self.assertEqual(reader._locate(Strap(5*N - 10, 5*N + 90).range()),
                         (5*N - 10, 5*N + 90))

    def test_retention_follows_batches_across_the_edge(self):
        self.save(4*N + 7)
        self.send(*self.batch(4*N - 3, 4*N + 2), *self.batch(4*N + 2, 4*N + 7))
        with self.db:
            self.db.execute('UPDATE pixel_sources SET verified=ack')
        high = self.db.execute('SELECT max(id) FROM packets').fetchone()[0]
        tables = {'pixel_packets', 'pixel_sources', 'pixel_history_sources', 'pixel_history_batches'}
        def proven(packet, **changes):
            return retention._phone_history_verified(self.db, packet, high, tables,
                                                     {**self.plan(), **changes})
        self.assertTrue(proven(1))
        self.assertTrue(proven(60))
        self.assertTrue(proven(1, cursor=N - 3))      # a later saved batch follows it
        self.assertFalse(proven(60, cursor=N - 3))
        self.assertFalse(proven(1, cursor=N - 3, pending=4*N + 2))
        saved = dict(self.plan(), cursor=N - 20, pending=N - 10)
        self.assertTrue(retention._past_pending(self.plan(), saved))
        self.assertFalse(retention._past_pending({**self.plan(), 'cursor': N - 1}, saved))

    def test_stuck_history_stops_taking_the_strap_from_the_phone(self):
        self.save(N - 8)
        with self.db:
            self.db.execute("DELETE FROM packets")
        now = time.time()
        self.assertTrue(sync._history_available(self.db, now))
        reader = history4.Recovery(self.store, {})
        reader.check_range((0, 0, 60, 10, 5, N, 0, 0))
        self.assertIsNotNone(reader.retry_at)
        self.assertFalse(sync._history_available(self.db, now + 60))
        self.assertTrue(sync._history_available(self.db, now + sync.HISTORY_HOLD + 60))
        self.assertTrue(self.open(Strap(4*N - 8, 4*N + 4)).active)
        self.assertTrue(sync._history_available(self.db, now + 60))


class PhoneStorage(unittest.TestCase):
    """Run the app's own statements against a table written by version 1.40."""
    def test_upgrade_keeps_the_position_and_the_phone_interval(self):
        source = (Path(__file__).resolve().parents[1] /
                  'mobile/android/src/local/straplab/phone/PixelStore.java').read_text()

        def literal(start, stop):
            code = source[source.index(start):]
            code = code[:code.index(stop)]
            return ''.join(json.loads(part) for part in re.findall(r'"(?:[^"\\]|\\.)*"', code))
        create = literal('"CREATE TABLE IF NOT EXISTS history_access', ');\n')
        alter = literal('"ALTER TABLE history_access', ');')
        same = literal('"since=excluded.since AND pageLimit', ';')
        body = source[source.index('"INSERT INTO history_access(slot'):]
        upsert = ''.join(same if part == 'same' else json.loads(part) for part in re.findall(
            r'"(?:[^"\\]|\\.)*"|\bsame\b', body[:body.index('new Object')]))
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute(create)
            db.execute('INSERT INTO history_access VALUES(1,5,30651,131059,0,3,131059,131064)')
            db.execute(alter)
            update = source[source.index('"UPDATE history_access SET " + column'):]
            parts = re.findall(r'"(?:[^"\\]|\\.)*"|\bcolumn\b', update[:update.index(');')])
            for column in ('pageLimit', 'cursor', 'pending', 'previous', 'next'):
                statement = ''.join(column if v == 'column' else json.loads(v) for v in parts)
                db.execute(statement)
                db.execute(statement)  # an absolute value never moves again
            db.execute(upsert, (5, 3*N + 30651, 3*N + 131059, 0, 3, 1))
            row = db.execute('SELECT * FROM history_access').fetchone()
            self.assertEqual(row[2:6], (3*N + 30651, 3*N + 131059, 0, 3))
            self.assertEqual(row[6:], (3*N + 131059, 3*N + 131064, 1))
            db.execute(upsert, (6, 3*N + 30651, 3*N + 131059, 0, 3, 1))
            self.assertEqual(db.execute('SELECT previous,next FROM history_access').fetchone(), (0, 0))


if __name__ == '__main__':
    unittest.main()
