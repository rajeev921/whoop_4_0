"""Cooperative Mac history slots with an interrupted Pixel link."""
import json
import sqlite3
import unittest
from unittest.mock import patch

import ownership
import pixel_sync as sync


class HistoryScheduleTests(unittest.TestCase):
    def setUp(self):
        self.now = 1700000000
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE packets(id INTEGER PRIMARY KEY, received REAL, t REAL, kind TEXT, vals TEXT);
            CREATE INDEX bykind ON packets(kind,t);
        """)
        self.start = self.now
        self.since = self.now - 86400
        ownership.initialize(self.db, self.since)
        self.plan = dict(since=self.since, archive_after=True, cursor=20, pending=25)
        self.save_plan()
        self.handoff = sync.Handoff(self.db)
        clock = patch.object(sync.time, 'time', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def save_plan(self):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES('history4',?)",
                        (json.dumps(self.plan),))

    def add(self, age, kind='history', **vals):
        self.db.execute("INSERT INTO packets(t,kind,vals) VALUES(?,?,?)",
                        (self.now - age, kind, json.dumps(vals)))

    def beat(self, mode='live', *, controls=True, recording=True, **kwargs):
        return sync._heartbeat(self.db, 'phone', mode, self.now, controls, recording, **kwargs)

    def activate(self):
        self.assertEqual(self.beat(), 'wait')
        self.assertTrue(self.handoff.released())
        self.assertEqual(self.beat(), 'pixel')

    def settle(self, **kwargs):
        """A returning phone first gets time to resume its own recovery."""
        self.assertEqual(self.beat(**kwargs), 'wait')
        self.assertTrue(self.handoff.released())
        for _ in range(sync.HISTORY_RETRY // 10 - 1):
            self.now += 10
            self.assertEqual(self.beat(**kwargs), 'pixel')
        self.now += 10

    def test_five_minute_phone_checks_never_cost_the_strap(self):
        # The oldest reading a phone on time can have: five minutes, one
        # transfer and one sync. It may be paused exactly when a check is due.
        self.activate()
        end = self.now + 2 * sync.HISTORY_INTERVAL + 60
        self.add(0)
        while self.now < end:
            self.now += 10
            self.db.execute('DELETE FROM packets')
            self.add(430)
            self.assertEqual(self.beat(phone_history=False), 'pixel')
        self.db.execute('DELETE FROM packets')
        self.add(sync.HISTORY_OLD)
        while self.now < end + sync.HISTORY_INTERVAL:
            self.now += 10
            if self.beat(phone_history=False) == 'mac':
                return
        self.fail('A really missed history must still be fetched')

    def test_return_judges_history_only_after_the_backlog(self):
        self.add(10)
        self.activate()
        self.now += 660
        self.settle(caught_up=False)
        # Overdue by now, but the phone is still delivering.
        for _ in range(60):
            self.now += 10
            self.assertEqual(self.beat(caught_up=False), 'pixel')
        self.add(70)
        self.assertEqual(self.beat(), 'pixel')
        for _ in range(sync.HISTORY_INTERVAL // 10 - 1):
            self.now += 10
            self.assertEqual(self.beat(), 'pixel')
        self.now += 10
        self.assertEqual(self.beat(), 'mac')  # normal check, history now old

    def test_short_gap_across_the_check_gives_the_phone_time(self):
        self.add(10)
        self.activate()
        while self.now < self.start + sync.HISTORY_INTERVAL - 60:
            self.now += 10
            self.assertEqual(self.beat(), 'pixel')
        self.now += 120
        self.add(315)  # normal for a phone that reads every five minutes
        self.settle()
        self.assertEqual(self.beat(phone_history=True), 'pixel')
        self.now += 10
        self.assertEqual(self.beat(), 'pixel')

    def test_history_check_cannot_be_put_off_forever(self):
        self.add(10)
        self.activate()
        self.now += 660
        self.activate()
        for _ in range(sync.HISTORY_INTERVAL // 10 - 1):
            self.now += 10
            self.assertEqual(self.beat(caught_up=False), 'pixel')
        self.now += 10
        self.assertEqual(self.beat(caught_up=False), 'mac')

    def test_silent_phone_with_a_backlog_still_yields(self):
        self.add(10)
        self.activate()
        for _ in range(sync.ACQUIRE_SECONDS // 10):
            self.now += 10
            self.assertEqual(self.beat(recording=False, caught_up=False), 'pixel')
        self.now += 10
        self.assertEqual(self.beat(recording=False, caught_up=False), 'mac')

    def test_return_after_overnight_gap_honors_shutdown_and_catches_up(self):
        self.add(10)
        self.activate()
        self.now += 8 * 3600
        self.add(1, 'realtime', hr=70)
        self.settle()
        self.assertEqual(self.beat(), 'mac')
        self.assertTrue(self.handoff.requested())  # GATT stop still pending.
        self.assertEqual(self.beat('standby'), 'mac')
        self.assertFalse(self.handoff.released())

        # A Wi-Fi interruption must neither extend nor cancel an active slot.
        self.now += sync.MAC_WINDOW - 1
        self.assertEqual(self.beat('standby'), 'mac')
        self.add(3600)
        self.now += 1
        self.assertEqual(self.beat('standby'), 'wait')
        self.activate()
        for _ in range(sync.HISTORY_RETRY // 10 - 1):
            self.now += 10
            self.assertEqual(self.beat(), 'pixel')
        self.now += 10
        self.assertEqual(self.beat(), 'mac')
        self.assertEqual(self.beat('standby'), 'mac')

        # History reached the head. Restore normal primary-recorder time.
        self.now += sync.MAC_WINDOW
        self.add(5)
        self.assertEqual(self.beat('standby'), 'wait')
        self.activate()
        self.now += sync.HISTORY_RETRY
        self.activate()
        saved = self.db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()[0]
        self.assertEqual(json.loads(saved), self.plan)

    def test_short_interruptions_cannot_postpone_due_or_keep_ble_grant(self):
        self.add(10)
        self.activate()
        deadline = self.now + sync.HISTORY_INTERVAL
        while self.now + sync.HEARTBEAT_TTL < deadline:
            self.now += sync.HEARTBEAT_TTL
            # The Mac still waits, but the phone needs a new grant on return.
            self.assertTrue(self.handoff.requested())
            self.activate()
        # Only the short grace after the last new grant may follow the deadline.
        granted = self.now
        while self.now + 10 < granted + sync.HISTORY_RETRY:
            self.now += 10
            self.assertEqual(self.beat(), 'pixel')
        self.now = granted + sync.HISTORY_RETRY
        self.assertGreater(self.now, deadline)
        self.assertEqual(self.beat(), 'mac')

    def test_a_link_that_keeps_dropping_still_gets_its_history_check(self):
        self.add(10)
        self.activate()
        deadline = self.now + sync.HISTORY_INTERVAL
        while self.now + sync.HEARTBEAT_TTL < deadline + sync.HISTORY_INTERVAL:
            self.now += sync.HEARTBEAT_TTL
            self.activate()
        self.now = deadline + sync.HISTORY_INTERVAL
        self.assertEqual(self.beat(), 'mac')

    def test_first_contact_with_old_history_and_long_gap_without_history(self):
        self.activate()
        self.now += 2 * sync.HISTORY_LAG
        self.settle()
        self.assertEqual(self.beat(), 'mac')
        self.db.execute("DELETE FROM pixel_lease")
        self.add(8 * 3600)
        self.settle()
        self.assertEqual(self.beat(), 'mac')

    def test_no_interruption_with_current_history_missing_consent_or_low_battery(self):
        self.activate()
        self.now += 8 * 3600
        self.add(10)
        self.activate()
        self.now += 8 * 3600
        self.assertEqual(self.beat(controls=False), 'wait')
        self.assertTrue(self.handoff.released())
        self.assertEqual(self.beat(controls=False), 'pixel')
        self.now += 8 * 3600
        self.add(10, 'battery', battery=25)
        self.activate()
        self.now += 8 * 3600
        self.plan['since'] -= 1
        self.save_plan()
        self.activate()

    def test_precise_charge_takes_priority_over_newer_standard_report(self):
        self.add(60, 'vendor-battery', vendor_battery=22)
        self.add(5, 'battery', battery=100)
        self.assertFalse(sync._history_available(self.db, self.now))
        self.now += 130
        self.assertTrue(sync._history_available(self.db, self.now))
        self.add(3, 'event', strap_charge=25)
        self.assertFalse(sync._history_available(self.db, self.now))

    def test_phone_history_skips_maintenance_but_does_not_suppress_live_fallback(self):
        self.add(8 * 3600)
        self.assertEqual(self.beat(phone_history=True), 'wait')
        self.assertTrue(self.handoff.released())
        self.assertEqual(self.beat(phone_history=True), 'pixel')
        self.now += 8 * 3600
        self.assertEqual(self.beat(phone_history=True), 'wait')
        self.assertTrue(self.handoff.released())
        for _ in range(sync.HISTORY_INTERVAL // 10):
            self.now += 10
            self.assertEqual(self.beat(phone_history=True), 'pixel')
        for _ in range(sync.ACQUIRE_SECONDS // 10):
            self.now += 10
            self.assertEqual(self.beat(phone_history=True, recording=False), 'pixel')
        self.now += 10
        self.assertEqual(self.beat(phone_history=True, recording=False), 'mac')
