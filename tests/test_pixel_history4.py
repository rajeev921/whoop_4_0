"""Reconcile durable phone batches only against the strap's own readback."""
import json
import sqlite3
from types import SimpleNamespace
import unittest

import history4
import ownership


class PixelReadbackTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE packets(t REAL);
            CREATE TABLE pixel_history_batches(
                source TEXT, seq INTEGER, start INTEGER, stop INTEGER,
                wrap INTEGER, samples INTEGER, PRIMARY KEY(source,seq));
            CREATE INDEX batch_position ON pixel_history_batches(wrap,start);
        """)
        self.store = SimpleNamespace(db=self.db, since=1700000000)
        ownership.initialize(self.db, self.store.since)
        self.plan = dict(since=self.store.since, cursor=100, limit=90, wrap=3,
                         cleared=120, backedUp=70, archive_after=True)
        self.save_plan()
        self.seq = 0

    def save_plan(self, **changes):
        self.plan.update(changes)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('history4',?)",
                            (json.dumps(self.plan),))

    def read_plan(self):
        return json.loads(self.db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()[0])

    def batch(self, start, stop, samples, wrap=3):
        self.seq += 1
        with self.db:
            self.db.execute("INSERT INTO pixel_history_batches VALUES(?,?,?,?,?,?)",
                            ('pixel', self.seq, start, stop, wrap, samples))

    def observe(self, cursor, head=150, wrap=3):
        recovery = history4.Recovery(self.store, {})
        recovery.check_range((0, 0, head, cursor, wrap, 131072, 0, 0))
        return recovery

    def assert_rejected(self, cursor=110, **kwargs):
        recovery = self.observe(cursor, **kwargs)
        self.assertFalse(recovery.active)
        self.assertIsNone(recovery.poll(1, 10, True))
        self.assertEqual(self.plan, recovery.plan)
        self.assertEqual(self.plan, self.read_plan())
        return recovery

    def test_event_readback_cannot_be_replaced_by_a_phone_chain(self):
        self.save_plan(pendingEventDigest='a'*64, pending=None)
        self.batch(100, 110, 30)
        self.assert_rejected()

    def test_out_of_order_duplicates_side_only_and_bound_at_readback(self):
        self.batch(105, 110, 0)
        self.batch(100, 105, 43)
        self.batch(100, 105, 43)
        self.batch(110, 118, 79)
        recovery = self.observe(110)
        self.assertTrue(recovery.active)
        self.assertEqual(recovery.state['strapStorage']['outstanding'], 40)
        self.assertEqual(recovery.poll(1, 10, True)[6], 22)
        self.assertEqual(self.read_plan()['backedUp'], 113)
        self.assertEqual(self.observe(110).plan['backedUp'], 113)
        last = self.observe(118, head=118)
        self.assertEqual(last.plan['backedUp'], 192)
        self.assertEqual(last.plan['cleared'], 120)
        self.assertEqual(last.plan['cursor'], 118)
        self.assertIsNone(last.poll(1, 10, True))

    def test_mac_pending_with_or_without_phone_replay_counts_once(self):
        for replay in (False, True):
            with self.subTest(replay=replay):
                self.save_plan(pending=105, pendingNew=45, pendingCount=45)
                self.batch(105, 110, 49)
                if replay:
                    self.batch(100, 105, 45)
                recovery = self.observe(110)
                self.assertTrue(recovery.active)
                self.assertEqual(recovery.plan, self.read_plan())
                self.assertEqual(recovery.plan['cursor'], 110)
                self.assertEqual(recovery.plan['backedUp'], 164)
                self.assertEqual(recovery.plan['cleared'], 120)
                self.assertIsNone(recovery.plan['pending'])
                self.assertNotIn('pendingCount', recovery.plan)
                self.assertNotIn('pendingNew', recovery.plan)

    def test_unmatched_pending_and_partial_path_do_not_change_counts(self):
        self.save_plan(pending=105, pendingNew=45, pendingCount=45)
        self.batch(105, 110, 50)
        self.assert_rejected(115)
        self.batch(100, 105, 44)
        self.assert_rejected()

    def test_gap_requires_new_readback_after_late_import(self):
        self.batch(105, 110, 50)
        retry = self.assert_rejected()
        self.assertIsNotNone(retry.retry_at)
        self.batch(100, 105, 45)
        self.assertEqual(self.read_plan(), self.plan)
        self.assertIsNone(retry.poll(2, 20, True))
        self.assertEqual(self.observe(110).plan['backedUp'], 165)

    def test_forks_overlaps_overshoots_and_inconsistent_duplicates_are_unsafe(self):
        for conflict in ((100, 103, 27), (103, 106, 20), (99, 102, 27),
                         (105, 111, 54), (100, 105, 43)):
            with self.subTest(conflict=conflict):
                self.db.execute("DELETE FROM pixel_history_batches")
                self.batch(100, 105, 45)
                self.batch(105, 110, 50)
                self.batch(*conflict)
                self.assertIsNone(self.assert_rejected().retry_at)

    def test_invalid_mac_pending_cannot_bridge_missing_phone_evidence(self):
        self.batch(105, 110, 50)
        for count, new in ((None, 45), (45, 44), (51, 51)):
            with self.subTest(count=count, new=new):
                self.save_plan(pending=105, pendingCount=count, pendingNew=new)
                self.assert_rejected()
        self.batch(115, 120, 45)
        self.save_plan(pending=115, pendingCount=45, pendingNew=45)
        self.assert_rejected(120)

    def test_concurrent_newer_plan_cannot_be_overwritten(self):
        self.batch(100, 110, 90)
        recovery = history4.Recovery(self.store, {})
        self.save_plan(cursor=115, backedUp=202)
        recovery.check_range((0, 0, 150, 110, 3, 131072, 0, 0))
        self.assertFalse(recovery.active)
        self.assertEqual(self.plan, self.read_plan())

    def test_wrong_wrap_invalid_counts_backward_and_unknown_range(self):
        self.batch(100, 110, 90, wrap=4)
        self.assert_rejected()
        self.assert_rejected(wrap=4)
        self.assert_rejected(99)
        self.batch(100, 110, 101)
        self.assert_rejected()
        self.assert_rejected(head=109)
        self.db.execute("DROP TABLE pixel_history_batches")
        self.assert_rejected()

    def test_never_cross_ownership_or_relabel_a_different_collection(self):
        self.batch(100, 110, 90)
        self.save_plan(archive_after=False)
        self.assert_rejected()
        self.save_plan(archive_after=True, limit=100)
        self.assert_rejected()
        self.save_plan(limit=90, since=self.store.since - 10)
        self.assert_rejected()
        self.save_plan(since=self.store.since)
        self.db.execute("UPDATE meta SET v=? WHERE k='collect_since'", (self.store.since-10,))
        self.assert_rejected()
