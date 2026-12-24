import asyncio
import base64
import json
from pathlib import Path
import struct
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import archive
import continuous
import live
import monitor
import ownership
import pixel_sync as sync
import protocol as p
import station
import strap_sim as sim


DEVICE = SimpleNamespace(address='synthetic')
PIN = continuous.identity(DEVICE)
HR = bytes([22, 72, 0, 4])


def pulse(t):
    return p.frame(struct.pack('<BBIHBBH', 40, 4, t, 3, 74, 1, 827) + bytes(8))


def burst(t, version, *, active=True):
    frame = bytearray(1920 if version == 10 else 1924)
    frame[:2] = bytes([43, version])
    struct.pack_into('<I', frame, 7, t)
    if version == 11:
        frame[15] = 4
        frame[1290:1292] = bytes([2, 200])
        if active:
            frame[1289] = 50
    return p.frame(frame)


class PixelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.now = int(time.time())
        self.start = self.now - 32*86400 + .125
        (self.base / 'collection-start').write_text(str(self.start))
        (self.base / 'selected-whoop.sha256').write_text(PIN)
        self.store = archive.Archive(self.base / 'strap.sqlite', PIN, pinned=True, compact=True)
        self.addCleanup(self.store.close)
        self.db = self.store.db
        ownership.initialize(self.db, self.start)
        self.store.since = self.start
        self.handoff = sync.Handoff(self.db)

    def send(self, *rows, mode='off', **kw):
        request = dict(v=1, mode=mode, source='a'*32, after=0, rows=list(rows))
        request.update(kw)
        return sync.sync(self.base, request)

    def row(self, seq, channel='hr', raw=HR, when=None):
        t = self.now if when is None else when
        return [seq, int(t*1000), channel, base64.b64encode(raw).decode('ascii')]

    def test_import_persists_frames_and_only_verified_prefix(self):
        rows = [self.row(1), self.row(2, 'battery', bytes([78])),
                self.row(3, 'data', pulse(self.now)),
                self.row(4, 'data', burst(self.now, 10)),
                self.row(5, 'data', burst(self.now, 11)),
                self.row(6, 'response', p.frame(bytes([36, 0, 26, 2, 1, 32, 3])))]
        result = self.send(*rows)
        self.assertEqual((result['ack'], result['verified'], result['macVerified']), (6, 0, 0))
        self.assertEqual((result['rows'], result['after'], result['more']), ([], 6, False))
        self.assertEqual(result['since'], int(self.start * 1000))
        archived = self.db.execute('SELECT received,t,raw,wave FROM packets ORDER BY id')
        self.assertEqual(archived.fetchall(), [(r[1]/1000, r[1]/1000,
                                                base64.b64decode(r[3]), '{}') for r in rows])
        self.assertEqual(self.send(*rows), result)
        with self.db:
            self.db.execute('UPDATE pixel_sources SET verified=3')
            self.db.execute("INSERT INTO meta VALUES('mac_verified_packet_id','3')")
            self.db.execute("UPDATE packets SET raw=x'' WHERE id=2")
        repeated = self.send(*rows)
        self.assertEqual((repeated['ack'], repeated['verified'], repeated['macVerified']), (6, 3, 3))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 6)
        with self.assertRaises(ValueError):
            self.send(self.row(2, 'battery', bytes([77])))

    def test_batch_is_atomic_and_restored_mac_reports_real_prefix(self):
        self.assertEqual(self.send(self.row(2))['ack'], 0)
        self.assertEqual(self.send(self.row(1))['ack'], 1)
        with self.assertRaises(ValueError):
            self.send(self.row(2), self.row(4))
        self.db.execute("""CREATE TRIGGER stop_batch BEFORE INSERT ON pixel_packets
                           WHEN new.seq=3 BEGIN SELECT RAISE(ABORT,'disk error'); END""")
        with self.assertRaises(sync.sqlite3.Error):
            self.send(self.row(2), self.row(3), mode='claim')
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 1)
        self.assertFalse(self.handoff.requested())
        self.assertEqual(self.send()['ack'], 1)
        self.assertEqual(self.send(source='b'*32)['ack'], 0)

    def workout(self, rev, key=1, start=None, end=600, state='done', reps=5):
        start = self.now - 3600 if start is None else start
        return [rev, key, 'Run', start, None if end is None else start + end, state,
                [[start+60, start+90]], [dict(reps=reps, at=start+30)], dict(avg=120)]

    def test_workouts_are_copied_without_touching_recordings(self):
        self.send(self.row(1), self.row(2))
        ask = lambda **kw: sync.workouts(self.base, 'a'*32, kw)
        before = [self.db.execute(q).fetchall() for q in
                  ('SELECT * FROM packets', 'SELECT * FROM pixel_sources')]
        self.assertEqual(sync.workouts(self.base, 'a'*32), dict(rev=0))
        self.assertEqual(ask(rows=[self.workout(3), self.workout(5, 2, end=None, state='live')]), dict(rev=5))
        # A replay, also one with other content, never replaces a held change.
        self.assertEqual(ask(rows=[self.workout(3, reps=9)]), dict(rev=5))
        self.assertEqual(ask(rows=[self.workout(5, 2), self.workout(6, 1, reps=7), [7, 2]]), dict(rev=7))
        rows = self.db.execute('SELECT id,rev,at,body FROM pixel_workouts ORDER BY id').fetchall()
        self.assertEqual([r[:3] for r in rows], [(1, 6, 3), (2, 7, 3)])
        self.assertEqual(json.loads(rows[0][3])[5][0]['reps'], 7)
        self.assertIsNone(rows[1][3])
        self.assertEqual(before, [self.db.execute(q).fetchall() for q in
                                  ('SELECT * FROM packets', 'SELECT * FROM pixel_sources')])
        # Nothing from before the collection start is stored.
        self.assertEqual(ask(rows=[self.workout(8, 3, start=int(self.start)-60)]), dict(rev=8))
        self.assertEqual(self.db.execute('SELECT body FROM pixel_workouts WHERE id=3').fetchone(), (None,))

    def test_bad_workouts_change_nothing(self):
        self.send(self.row(1))
        good = self.workout(1)
        bad = [dict(rows=[good, good]), dict(rows=good), dict(rows=[[1]]), dict(rows=[good], x=1),
               dict(want=-1), dict(want=True), [], dict(rows=[[True, 1]])]
        for part in bad:
            with self.subTest(part=str(part)[:60]), self.assertRaises(ValueError):
                sync.workouts(self.base, 'a'*32, part)
        with self.assertRaises(ValueError):
            sync.workouts(self.base, 'b'*32, dict(rows=[good]))
        self.assertEqual(self.db.execute('SELECT count(*) FROM pixel_workouts').fetchone(), (0,))

    def test_one_unreadable_workout_keeps_its_copy_and_never_stops_the_next(self):
        self.send(self.row(1))
        good = self.workout(1)
        ask = lambda *rows: sync.workouts(self.base, 'a'*32, dict(rows=list(rows)))['rev']
        body = lambda key: self.db.execute('SELECT body FROM pixel_workouts WHERE id=?', (key,)).fetchone()[0]
        self.assertEqual(ask(good), 1)
        saved, rev = body(1), 1
        for row in (good[:-1], [0, 1, None], self.workout(0, state='live'), self.workout(0, end=None),
                    self.workout(0, end=-1), good[:-1] + [dict(x=float('nan'))],
                    good[:-1] + [dict(x='x'*sync.MAX_WORKOUT)]):
            with self.subTest(row=str(row)[:60]):
                self.assertEqual(ask([rev+1, *row[1:]], self.workout(rev+2, 2, reps=rev)), rev+2)
                self.assertEqual((body(1), json.loads(body(2))[5][0]['reps']), (saved, rev))
                rev += 2
        # An unreadable row without an earlier copy leaves nothing behind.
        self.assertEqual(ask([rev+1, 9, None]), rev+1)
        self.assertIsNone(body(9))
        # A phone clock ahead of the Mac loses nothing.
        self.assertEqual(ask(self.workout(rev+2, 1, start=self.now+4000)), rev+2)
        self.assertEqual(json.loads(body(1))[1], self.now+4000)

    def test_a_busy_archive_gives_up_soon(self):
        self.send(self.row(1))
        self.db.execute('BEGIN IMMEDIATE')
        began = time.monotonic()
        with self.assertRaises(sync.sqlite3.OperationalError):
            sync.workouts(self.base, 'a'*32, dict(rows=[self.workout(1)]))
        self.assertLess(time.monotonic() - began, 2)
        self.db.execute('ROLLBACK')

    def test_new_phone_gets_finished_workouts_of_earlier_phones(self):
        for i, source in enumerate('abc', 1):
            self.send(self.row(1), source=source*32)
            if source != 'c':
                rows = [self.workout(n, n, reps=10*i+n) for n in range(1, 5)]
                rows[1][3:6] = [rows[1][3], None, 'live']
                rows[2] = [3, 3]
                sync.workouts(self.base, source*32, dict(rows=rows))
        with patch.object(sync, 'WORKOUT_REPLY', 300):
            got, want, pages = [], 0, 0
            while True:
                reply = sync.workouts(self.base, 'c'*32, dict(want=want))
                got += reply['rows']
                # A change from an earlier phone must not shift the next page.
                sync.workouts(self.base, 'a'*32, dict(rows=[self.workout(10+pages, 9, reps=99)]))
                self.assertGreater(reply['next'], want)
                want, pages = reply['next'], pages + 1
                if not reply['more']:
                    break
        self.assertGreater(pages, 1)
        self.assertEqual(reply['rev'], 0)
        self.assertEqual([row[5][0]['reps'] for row in got], [21, 24, 11, 14, 99])
        self.assertEqual(sync.workouts(self.base, 'b'*32, dict(want=0))['rows'][0][5][0]['reps'], 11)

    def test_new_phone_gets_sleep_corrections_only_from_the_latest_phone(self):
        for source in 'abc':
            self.send(self.row(1), source=source*32)
        def mark(key, rev, hours):
            start = self.now - 3600 * hours
            return [rev, key, 'Awake', start, start+300, 'mark', [], [], None]
        sync.workouts(self.base, 'a'*32, dict(rows=[mark(1, 1, 5), mark(2, 2, 3), self.workout(3, 3)]))
        # The second phone restored both, then the owner removed the first.
        sync.workouts(self.base, 'b'*32, dict(rows=[mark(1, 1, 5), mark(2, 2, 3), [3, 1]]))
        rows = sync.workouts(self.base, 'c'*32, dict(want=0))['rows']
        self.assertEqual([(r[1], r[3]) for r in rows if r[3] == 'mark'], [(self.now - 3 * 3600, 'mark')])
        self.assertEqual(sum(r[3] != 'mark' for r in rows), 1)

    def test_rejects_malformed_control_history_and_bad_clocks(self):
        for row in (self.row(2, 'battery', bytes([101])), self.row(2, 'hr', bytes([16, 65])),
                    self.row(2, 'data', p.command(26)), self.row(2, 'event', p.command(26)),
                    self.row(2, 'data', pulse(self.now) + b'0'),
                    self.row(2, 'data', pulse(self.now)[:-1] + bytes([pulse(self.now)[-1] ^ 1])),
                    self.row(2, 'data', sim.historical(0, 24)),
                    self.row(2, 'data', burst(self.now, 12)),
                    self.row(2, 'response', p.frame(bytes([36, 0, 23, 2, 1, 0, 0]))),
                    self.row(2, 'response', p.frame(bytes([36, 0, 26, 2, 0, 0, 0]))),
                    self.row(2, 'response', p.frame(bytes([36, 0, 26, 2, 1, 255, 255]))),
                    self.row(2, 'data', pulse(int(self.start))),
                    self.row(2, 'data', pulse(self.now+500)),
                    self.row(2, when=self.start-.001), self.row(2, when=self.now+500),
                    [2, self.now*1000, 'hr', '@@@@']):
            with self.assertRaises(ValueError):
                self.send(self.row(1), row, mode='claim')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM packets').fetchone()[0], 0)
        self.assertFalse(self.handoff.requested())

    def test_request_validation_and_ownership_guard(self):
        for fields in (dict(mode='other'), dict(source='x'*32), dict(unknown=0),
                       dict(rows=[self.row(1)]*129), dict(after=-1), dict(after=True),
                       dict(v=True), dict(after=2**63)):
            with self.assertRaises(ValueError):
                self.send(**fields)
        (self.base / 'collection-start').write_text(str(self.start-1))
        with self.assertRaises(ValueError):
            self.send(self.row(1))
        (self.base / 'collection-start').write_text(str(self.start))
        (self.base / 'selected-whoop.sha256').write_text('0'*64)
        with self.assertRaises(ValueError):
            self.send(self.row(1))

    def test_worker_validates_collection_start_before_opening_archive(self):
        base = self.base / 'worker'
        base.mkdir()
        pin = base / 'selected-whoop.sha256'
        pin.write_text(PIN)
        with patch.multiple(station, BASE=base, PIN=pin, DB=base / 'strap.sqlite',
                            LOCK=base / 'collector.lock', STOP=base / 'stop'), \
                patch.object(station.archive, 'Archive') as open_archive:
            for value in (None, '', 'invalid', 'nan', '0', str(self.now + 3600)):
                with self.subTest(value=value):
                    if value is not None:
                        (base / 'collection-start').write_text(value)
                    with self.assertRaisesRegex(SystemExit, 'collection start'):
                        asyncio.run(station.worker())
                    open_archive.assert_not_called()

    def test_mac_pull_is_bounded_no_echo_no_double_rr(self):
        with self.db:
            self.store.add(p.HR, HR, self.start+1)
            self.store.add(p.HR, HR, self.now)
            self.store.add(p.BATTERY, bytes([46]), self.now)
            for i in range(512):
                self.store.add(p.HR, HR, self.now-1000+i)
        page = self.send(self.row(1), self.row(2, 'battery', bytes([45])))
        self.assertEqual(len(page['rows']), 512)
        self.assertEqual(page['rows'][:2], [[2, self.now*1000, 72, [1000], None],
                                             [3, self.now*1000, None, [], 46]])
        self.assertTrue(page['more'])
        rest = self.send(after=page['after'])
        self.assertFalse(rest['more'])
        self.assertEqual(len(rest['rows']), 2)
        self.assertEqual(rest['after'], 517)
        labelled = self.send(rrSources=True)
        self.assertEqual(labelled['rows'][:2], [page['rows'][0]+[7], page['rows'][1]+[2]])
        self.assertEqual(labelled['after'], page['after'])
        self.assertEqual(monitor.overview(self.db, {}, 300, self.now)['rr']['n'], 1)

    def test_handoff_requires_a_fresh_claim_and_disconnected_mac(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            self.assertEqual(self.send(mode='standby')['role'], 'wait')
            self.assertFalse(self.handoff.released())
            self.assertEqual(self.send(mode='claim')['role'], 'wait')
            self.assertTrue(self.handoff.requested())
            self.assertEqual(self.send(mode='claim')['role'], 'wait')
            self.assertTrue(self.handoff.released())
            self.assertEqual(self.send(mode='claim')['role'], 'pixel')
            self.assertEqual(self.send(self.row(1), mode='live')['role'], 'pixel')
            feed = live.Feed()
            state = {}
            self.handoff.stream(feed, state)
            self.handoff.stream(feed, state)
            self.assertEqual(feed.seq, 1)
            self.assertEqual(state['lastPulse'], self.now)
            clock.return_value += sync.HEARTBEAT_TTL
            self.assertTrue(self.handoff.released())
            clock.return_value = self.now + sync.OFFLINE_HOLD
            self.assertFalse(self.handoff.released())
            self.assertEqual(self.send(mode='claim')['role'], 'wait')
            self.assertTrue(self.handoff.released())
            self.assertEqual(self.send()['role'], 'mac')
            self.assertFalse(self.handoff.requested())

    def test_wake_grace_only_after_sleep_during_a_live_phone_lease(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            self.send(mode='claim')
            self.assertTrue(self.handoff.released())
            self.send(self.row(1), mode='live')
            clock.return_value += sync.OFFLINE_HOLD
            self.assertFalse(self.handoff.released())
            self.assertTrue(self.handoff.waking_from_standby(self.now))
            self.assertFalse(self.handoff.waking_from_standby(clock.return_value-1))
            self.assertFalse(self.handoff.waking_from_standby(self.now+60))
            self.assertFalse(self.handoff.requested())
            self.send(mode='off')
            self.assertFalse(self.handoff.waking_from_standby(self.now))

    def live_phone(self, *rows):
        self.send(mode='claim')
        self.assertTrue(self.handoff.released())
        self.assertEqual(self.send(*(rows or [self.row(1)]), mode='live')['role'], 'pixel')

    def test_mac_leaves_the_strap_to_a_phone_that_lost_wifi(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            self.live_phone()
            clock.return_value = self.now + sync.HEARTBEAT_TTL
            state = {}
            self.assertTrue(self.handoff.released())
            self.handoff.stream(live.Feed(), state)
            self.assertEqual(state['state'], 'Pixel not in contact · Mac takes over at '
                             + time.strftime('%H:%M', time.localtime(self.now + sync.OFFLINE_HOLD)))
            # A Mac restart must not forget the phone.
            self.assertTrue(sync.Handoff(self.db).requested())
            clock.return_value = self.now + sync.OFFLINE_HOLD - 1
            self.assertTrue(self.handoff.requested())
            clock.return_value += 1
            self.assertFalse(self.handoff.requested())
            clock.return_value = self.now - 60  # small clock correction
            self.assertTrue(self.handoff.requested())
            clock.return_value = self.now - 86400
            self.assertFalse(self.handoff.requested())

    def test_mac_takes_over_at_once_from_a_phone_that_was_not_recording(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            def lost():
                clock.return_value += sync.HEARTBEAT_TTL
                return self.handoff.requested()
            self.live_phone()
            self.send(mode='off')
            self.assertFalse(lost())  # stopped by the owner
            self.live_phone(self.row(2, when=clock.return_value))
            self.send(mode='standby')
            self.assertFalse(lost())  # paused, for example Bluetooth is off
            self.live_phone(self.row(3, when=clock.return_value))
            for _ in range(sync.ACQUIRE_SECONDS//10+1):
                clock.return_value += 10
                role = self.send(mode='live')['role']
            self.assertEqual(role, 'mac')
            self.assertFalse(lost())  # it had stopped receiving

    def test_wifi_lost_during_the_handover_still_leaves_the_strap_to_the_phone(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            self.send(mode='claim')  # no grant yet
            clock.return_value += sync.HEARTBEAT_TTL
            self.assertTrue(self.handoff.requested())
            self.live_phone()
            clock.return_value += 60
            self.assertEqual(self.send(mode='live')['role'], 'wait')  # back for a moment
            clock.return_value += sync.HEARTBEAT_TTL
            self.assertTrue(self.handoff.requested())

    def test_drive_copies_renew_the_wait_and_end_a_mac_session(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            self.live_phone()
            source, = self.db.execute("SELECT source FROM pixel_lease").fetchone()
            def drive(seq, when, *payload):
                packets = sync.decode_batch([self.row(seq, *payload, when=when)], self.start,
                                            clock.return_value)
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    sync.import_paired(self.db, source, packets)
                clock.return_value += 30
            clock.return_value = self.now + sync.OFFLINE_HOLD
            self.assertFalse(self.handoff.requested())
            drive(2, self.now + 200)  # sent just around the drop
            self.assertFalse(self.handoff.requested())
            drive(3, self.now + 3600, 'battery', bytes([80]))
            self.assertFalse(self.handoff.requested())
            drive(4, self.now + 3600)
            self.assertTrue(self.handoff.requested())
            # A strap history readout at the end of an upload, all other kinds.
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                sync.import_paired(self.db, source, sync.decode_batch(
                    [self.row(5+j, 'battery', bytes([j % 100]), self.now+3601+j) for j in range(600)],
                    self.start, clock.return_value))
            clock.return_value += 30
            self.assertTrue(self.handoff.requested())
            clock.return_value = self.now + 3600 + sync.OFFLINE_HOLD
            self.assertFalse(self.handoff.requested())
            # A phone clock that runs ahead still counts.
            drive(605, clock.return_value + 60)
            self.assertTrue(self.handoff.requested())
            # Nothing but Drive copies after a restored Mac archive.
            with self.db:
                self.db.execute("DELETE FROM pixel_lease")
            restored = sync.Handoff(self.db)
            self.assertTrue(restored.released())
            state = {}
            restored.stream(live.Feed(), state)
            self.assertIn('Mac takes over at', state['state'])
            clock.return_value += 60 + sync.OFFLINE_HOLD
            self.assertFalse(self.handoff.requested())
            # Its return needs a fresh grant after the Mac has disconnected.
            self.assertEqual(self.send(mode='claim')['role'], 'wait')
            self.assertTrue(self.handoff.released())
            self.assertEqual(self.send(mode='claim')['role'], 'pixel')

    def test_a_failing_handover_cannot_freeze_the_recorder(self):
        calls = []

        def broken():
            calls.append(1)
            raise RuntimeError
        self.live_phone()
        self.handoff.released = broken
        recorder = continuous.Recorder(self.store, PIN, dict(drops=0, invalid=0, connections=0),
                                       handoff=self.handoff)
        with patch.object(continuous, 'bleak_api', return_value=(None, None)):
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(asyncio.wait_for(recorder.run(), 1))
        self.assertLessEqual(len(calls), 6)

    def test_failed_claim_and_history_both_yield_bounded_slots(self):
        plan = dict(archive_after=True, since=self.start, pending=55, cursor=50)
        with self.db:
            self.db.execute("INSERT INTO meta VALUES('history4',?)", (json.dumps(plan),))
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            for attempt, mode in ((sync.ACQUIRE_SECONDS, 'claim'), (sync.HISTORY_INTERVAL, 'live')):
                # The failed acquisition needs no vendor permission. A live
                # phone only yields a history window after explicit consent.
                if mode == 'live':
                    station.authorize_controls(self.base)
                self.assertEqual(self.send(mode=mode)['role'], 'wait')
                self.assertTrue(self.handoff.released())
                for elapsed in range(10, attempt, 10):
                    clock.return_value += 10
                    # The maintenance window case represents a recording phone,
                    # not a stalled link that only renews its heartbeat.
                    rows = [self.row(elapsed // 10, when=clock.return_value)] if mode == 'live' else []
                    self.assertEqual(self.send(*rows, mode=mode)['role'], 'pixel')
                clock.return_value += 10
                self.assertEqual(self.send(mode=mode)['role'], 'mac')
                self.assertTrue(self.handoff.released())  # GATT stop hasn't completed
                for elapsed in range(0, sync.MAC_WINDOW, 10):
                    self.assertEqual(self.send(mode='standby')['role'], 'mac')
                    self.assertFalse(self.handoff.released())
                    clock.return_value += 10
                self.assertEqual(self.send(mode='standby')['role'], 'wait')
        self.assertEqual(json.loads(self.db.execute(
            "SELECT v FROM meta WHERE k='history4'").fetchone()[0]), plan)

    def test_mac_waits_for_the_backlog_before_it_fetches_history(self):
        plan = dict(archive_after=True, since=self.start, pending=55, cursor=50)
        with self.db:
            self.db.execute("INSERT INTO meta VALUES('history4',?)", (json.dumps(plan),))
        station.authorize_controls(self.base)
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            self.live_phone()
            clock.return_value += 3600
            seq = 2
            for i in range(24):  # four minutes, past the grace period
                rows = [self.row(seq+j, when=self.now+seq+j) for j in range(128)]
                seq += 128
                self.assertEqual(self.send(*rows, mode='live')['role'], 'wait' if i == 0 else 'pixel')
                self.assertTrue(self.handoff.released())
                clock.return_value += 10
            # The backlog is complete and holds no strap history.
            self.assertEqual(self.send(self.row(seq, when=clock.return_value), mode='live')['role'], 'mac')

    def test_independent_drive_catchup_lease_cannot_ack_or_insert_a_gap(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            self.send(mode='claim')
            self.assertTrue(self.handoff.released())
            for i in range(20):
                clock.return_value += 10
                proof = self.row(2000000+i, 'data', pulse(clock.return_value), clock.return_value)
                reply = self.send(mode='live', liveProof=proof)
                self.assertEqual((reply['role'], reply['ack'], reply['verified']), ('pixel', 0, 0))
            self.assertEqual(self.db.execute("SELECT count(*) FROM packets").fetchone()[0], 0)
            for invalid in [self.row(2, 'battery', bytes([90])), self.row(3, 'data', b'bad')]:
                with self.assertRaises(ValueError):
                    self.send(mode='live', liveProof=invalid)
            with self.assertRaises(ValueError):
                self.send(self.row(1), mode='live', liveProof=proof)
            for i in range(15):
                clock.return_value += 10
                reply = self.send(mode='live', liveProof=proof)
            self.assertEqual(reply['role'], 'mac')

    def test_silent_live_phone_releases_only_after_bounded_wait_and_cleanup(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            self.assertEqual(self.send(mode='claim')['role'], 'wait')
            self.assertTrue(self.handoff.released())
            self.assertEqual(self.send(self.row(1), mode='live')['role'], 'pixel')
            for i in range(1, 14):
                clock.return_value += 10
                # Power, zero pulse and an old backlogged reading cannot keep
                # claiming a live link. Neither can an empty heartbeat.
                seq = 2 + (i-1)*3
                rows = [self.row(seq, 'battery', bytes([80]), clock.return_value),
                        self.row(seq+1, 'hr', bytes([0, 0]), clock.return_value),
                        self.row(seq+2, when=self.now-300)]
                reply = self.send(*rows, mode='live')
                self.assertEqual(reply['role'], 'mac' if i == 13 else 'pixel')
            self.assertTrue(self.handoff.released())
            self.assertEqual(self.send(mode='standby')['role'], 'mac')
            self.assertFalse(self.handoff.released())

    def test_busy_rejoining_phone_and_resume_before_timeout(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            self.assertEqual(self.send(mode='claim')['role'], 'wait')
            self.assertTrue(self.handoff.released())
            for i in range(1, 30):
                clock.return_value += 10
                rows = []
                if i == 12:
                    rows = [self.row(j, when=self.now-500+j) for j in range(1, 129)]
                if i == 24:
                    rows = [self.row(129, when=clock.return_value)]
                self.assertEqual(self.send(*rows, mode='live')['role'], 'pixel')

    def test_lease_ignores_stale_replays_inactive_optics_and_power_backlogs(self):
        readings = [self.row(j, when=self.now-501+j) for j in range(1, 129)]
        packets = sync.decode_batch(readings, self.start, self.now)
        self.assertTrue(sync._recording_progress(packets, 128, self.now, None))
        self.assertFalse(sync._recording_progress(packets, 128, self.now, (128, 0)))
        self.assertFalse(sync._recording_progress(packets, 0, self.now, None))
        power = [self.row(j, 'battery', bytes([80])) for j in range(1, 129)]
        self.assertFalse(sync._recording_progress(
            sync.decode_batch(power, self.start, self.now), 128, self.now, None))
        raw = burst(self.now, 11, active=False)
        empty = self.row(1, 'data', raw)
        self.assertFalse(sync._recording_progress(
            sync.decode_batch([empty], self.start, self.now), 1, self.now, None))
        self.send(empty, mode='live')
        state = {}
        self.handoff.stream(live.Feed(), state)
        self.assertEqual(state['pixelSignals'], [])
        self.assertEqual(self.db.execute("SELECT raw FROM packets").fetchone()[0], raw)
        skew = sync.decode_batch([self.row(2, when=self.now+7)], self.start, self.now)
        self.assertTrue(sync._recording_progress(skew, 2, self.now, (1, 0)))

    def test_pixel_freshness_is_per_stream_and_excludes_mac_and_power(self):
        with patch.object(sync.time, 'time', return_value=self.now) as clock:
            state = {'last_motion': self.now, 'lastPulse': self.now}
            feed = live.Feed()
            self.send(self.row(1, 'battery', bytes([82])), mode='live')
            self.handoff.stream(feed, state)
            self.assertEqual(state['pixelSignals'], [])
            self.assertIn('waiting for sensor data', state['state'])
            self.send(self.row(2), self.row(3, 'data', burst(self.now, 10)), mode='live')
            self.handoff.stream(feed, state)
            self.assertEqual(state['pixelSignals'], ['motion', 'pulse'])
            clock.return_value += 21
            self.send(self.row(4, 'data', burst(self.now + 21, 11), self.now + 21), mode='live')
            self.handoff.stream(feed, state)
            self.assertEqual(state['pixelSignals'], ['optical'])
            self.assertIn('waiting for pulse', state['state'])

    def test_history_cannot_interrupt_live_pixel_without_matching_consent(self):
        plan = dict(archive_after=True, since=self.start, pending=55, cursor=50)
        with self.db:
            self.db.execute("INSERT INTO meta VALUES('history4',?)", (json.dumps(plan),))
        grant = self.base / 'vendor-controls.json'
        self.assertEqual(self.send(mode='live')['role'], 'wait')
        self.assertTrue(self.handoff.released())
        cases = {
            'missing': None,
            'malformed': 'invalid',
            'wrong strap': json.dumps(['0' * 64, self.start]),
            'wrong start': json.dumps([PIN, self.start - 1]),
            'standard only': json.dumps([PIN, self.start]),
        }
        for reason, content in cases.items():
            with self.subTest(reason=reason):
                if content is not None:
                    grant.write_text(content)
                if reason == 'standard only':
                    (self.base / 'standard-only').touch()
                with self.db:
                    self.db.execute('UPDATE pixel_lease SET due=0')
                self.assertEqual(self.send(mode='live')['role'], 'pixel')
                self.assertEqual(self.db.execute('SELECT fallback FROM pixel_lease').fetchone(), (0,))

    def test_session_hands_off_after_stopping_streams(self):
        client = sim.Strap()
        status = {}
        recorder = continuous.Recorder(self.store, PIN, status, raw=True, handoff=self.handoff)

        async def watch():
            task = asyncio.create_task(recorder.session(client, DEVICE))
            try:
                while not client.raw:
                    await asyncio.sleep(.01)
                self.assertTrue(client.is_connected)
                reply = await asyncio.to_thread(self.send, mode='claim')
                self.assertEqual(reply['role'], 'wait')
                await task
                self.assertFalse(client.raw or client.is_connected or recorder.stop_pending)
                self.assertEqual(self.send(mode='claim')['role'], 'wait')
                self.assertTrue(self.handoff.released())
                self.assertEqual(self.send(mode='claim')['role'], 'pixel')
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        with patch.object(continuous, 'RAW_DELAY', 0), patch(
                'continuous.shutil.disk_usage', return_value=SimpleNamespace(free=8*continuous.GB)):
            asyncio.run(asyncio.wait_for(watch(), 6))

    def test_disconnect_failure_delays_grant(self):
        state = {}
        recorder = continuous.Recorder(self.store, PIN, state, handoff=self.handoff)

        class Adapter:
            is_connected = True
            attempts = 0

            async def disconnect(self):
                self.attempts += 1
                if self.attempts == 1:
                    raise OSError()
                self.is_connected = False

        adapter = recorder.link = Adapter()
        self.assertEqual(self.send(mode='claim')['role'], 'wait')

        async def watch(delay):
            reply = self.send(mode='claim')
            if adapter.attempts == 1:
                self.assertEqual(reply['role'], 'wait')
            else:
                self.assertFalse(adapter.is_connected)
                self.assertEqual(reply['role'], 'pixel')
                raise asyncio.CancelledError

        with patch.object(continuous, 'bleak_api', return_value=(None, None)), patch(
                'asyncio.sleep', watch):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(recorder.run())
        self.assertEqual(adapter.attempts, 2)

    def test_stream_multiple_motion_frames(self):
        stamps = [self.now - 2, self.now - 1, self.now]
        rows = [self.row(seq, 'data', burst(t, 10), when=t)
                for seq, t in enumerate(stamps, 1)]
        reply = self.send(*rows, mode='live')
        self.assertEqual(reply['ack'], 3)
        feed = live.Feed()
        state = {}
        self.handoff.stream(feed, state)
        published = feed.read(-1, timeout=0)['rows']
        self.assertEqual(len(published), 3)
        self.assertEqual([row['t'] for row in published], stamps)
        self.assertNotIn('wave', published[0])
        self.assertNotIn('wave', published[1])
        self.assertIn('ax', published[2]['wave'])
        self.assertEqual(len(published[2]['wave']['ax']), 100)
        self.assertEqual([raw for raw, in self.db.execute('SELECT raw FROM packets ORDER BY id')],
                         [burst(t, 10) for t in stamps])
        self.assertEqual(state['raw'], 'Pixel stream')
