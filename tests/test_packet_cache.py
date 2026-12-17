"""Use real concurrent WAL snapshots, without a radio or personal data."""
from contextlib import closing
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch

import archive
import coach
import evidence
import monitor
import protocol


START = 1_700_000_100
END = START + 3600


class PacketCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'synthetic.sqlite'
        self.store = archive.Archive(path, 'synthetic-cache-test')
        self.addCleanup(self.store.close)
        self.writer = self.store.db
        with self.writer:
            self.writer.executemany("""INSERT INTO packets(t,kind,vals)
                VALUES(?, 'standard', '{"hr":70}')""", ((START + s,) for s in range(6000)))
        self.reader = archive.readonly(path)
        self.addCleanup(self.reader.close)

    def check_counts(self, expected, db=None):
        db = db or self.reader
        report = monitor.overview(db, {}, span=3600, now=END - .1)
        self.assertEqual(report['hr']['n'], expected)
        rows = coach.blocks(db, START, END)
        self.assertEqual(sum(r['seconds'] for r in rows), expected)

    def test_pinned_snapshot_before_first_read(self):
        self.reader.execute('BEGIN')
        self.reader.execute('SELECT max(t) FROM packets').fetchone()
        with self.writer:
            self.writer.execute('DELETE FROM packets WHERE id=3000')
        self.check_counts(3600)
        self.reader.rollback()
        self.check_counts(3599)

    def test_replayed_history_keeps_cached_buckets(self):
        self.store.since = START
        raw = protocol.frame(bytes([47, 24, 0]) + struct.pack('<II', 1, START) + bytes(85))
        token = 'SELECT token FROM packet_generation WHERE slot=1'
        with self.writer:
            self.assertEqual(self.store.add(protocol.DATA, raw, END), 'history')
        original = self.writer.execute(token).fetchone()
        with self.writer:
            self.assertEqual(self.store.add(protocol.DATA, raw, END + 1), 'history')
        self.assertEqual(self.writer.execute(token).fetchone(), original)
        self.assertEqual(self.writer.execute("SELECT count(*) FROM packets WHERE kind='history'").fetchone(), (1,))

    def test_append_plus_delete_and_late_backfill(self):
        self.check_counts(3600)
        with self.writer:
            self.writer.execute('DELETE FROM packets WHERE id=3000')
            self.store.add(protocol.HR, bytes([0, 72]), END + 3000)
        self.check_counts(3599)
        with self.writer:
            self.store.add(protocol.HR, bytes([0, 72]), START + 2999)
        self.check_counts(3600)

    def test_partial_tracking_upgrade_and_top_id_reuse(self):
        self.check_counts(3600)
        with self.writer:
            for name in archive._REVISION_TRIGGERS:
                self.writer.execute('DROP TRIGGER ' + name)
            self.writer.execute('DROP TABLE ' + archive._REVISION_TABLE)
        self.assertFalse(archive._tracked(self.writer))
        self.check_counts(3600)
        with self.writer:
            self.writer.execute("DELETE FROM packets WHERE id=3000")
        self.check_counts(3599)
        with self.writer:
            archive._track_rewrites(self.writer)
        self.assertTrue(archive._tracked(self.writer))
        self.check_counts(3599)
        with self.writer:
            self.writer.execute("DELETE FROM packets WHERE id=6000")
            self.store.add(protocol.HR, bytes([0,72]), START + 2999)
        self.check_counts(3600)

    def test_only_affected_full_buckets_are_rescanned(self):
        self.check_counts(3600)
        with self.writer:
            # Retention repacks a row with an explicit ID without changing
            # either the max ID or the number of records in its bucket.
            self.writer.execute("DELETE FROM packets WHERE id=3000")
            self.writer.execute("""INSERT INTO packets(id,t,kind,vals)
                VALUES(3000,?,'standard','{"hr":null}')""", (START + 2999,))
        with closing(archive.readonly(self.store.path)) as second, \
                patch.object(monitor, '_scan_slice', wraps=monitor._scan_slice) as scan, \
                patch.object(coach, 'block', wraps=coach.block) as block:
            self.check_counts(3599, second)
        self.assertEqual([x.args[0] for x in block.call_args_list], [START + 2700])
        self.assertEqual([x.args[1] for x in scan.call_args_list
                          if x.kwargs.get('max_id') is not None], [START + 2700])

    def test_timestamp_move_and_replacement_by_fingerprint(self):
        with self.writer:
            self.writer.execute("UPDATE packets SET fingerprint=x'1234' WHERE id=3000")
        self.check_counts(3600)
        with self.writer:
            self.writer.execute("UPDATE packets SET t=? WHERE id=3000", (START + 3500,))
        self.check_counts(3599)
        self.assertEqual(monitor.overview(self.reader, {}, 3600, END-.1)['counts']['standard'], 3600)
        with self.writer:
            self.writer.execute("""INSERT OR REPLACE INTO packets(t,kind,vals,fingerprint)
                    VALUES(?,'standard','{"hr":77}',x'1234')""", (START + 2999,))
        self.check_counts(3600)
        self.assertEqual(monitor.overview(self.reader, {}, 3600, END-.1)['counts']['standard'], 3600)

    def test_short_reads_are_bounded_and_do_not_flush_older_snapshots(self):
        calls = []
        self.reader.set_trace_callback(calls.append)
        monitor.overview(self.reader, {}, span=3600, now=END-.1)
        bounds = [sql for sql in calls if 'GROUP BY 1' in sql]
        self.assertTrue(bounds)
        self.assertTrue(all('WHERE t>=' in sql and 'AND t<' in sql for sql in bounds))
        self.reader.execute('BEGIN')
        self.check_counts(3600)
        with self.writer:
            self.writer.execute("UPDATE packets SET vals='{}' WHERE id=2600")
        with closing(archive.readonly(self.store.path)) as second:
            self.check_counts(3599, second)
            self.check_counts(3600)
            self.check_counts(3599, second)
        self.reader.rollback()
        self.check_counts(3599)

    def test_late_power_updates_and_rewrites(self):
        with self.writer:
            self.store.add(protocol.BATTERY, bytes([100]), START)
            self.store.add(protocol.BATTERY, bytes([94]), START + 500)
        self.assertEqual(monitor.power_summary(self.reader, END)[1]['samples'], 1)
        with self.writer:
            self.store.add(protocol.BATTERY, bytes([97]), START + 250)
        result = monitor.power_summary(self.reader, END)
        self.assertEqual(result[1]['samples'], 3)
        self.assertEqual(result, monitor.power_summary(self.writer, END))
        with self.writer:
            self.writer.execute("""UPDATE packets SET vals='{"battery":99}'
                WHERE kind='battery' AND t=?""", (START + 500,))
        self.assertEqual(monitor.power_summary(self.reader, END),
                         monitor.power_summary(self.writer, END))

    def test_fused_chart_matches_direct_rows_and_coaching(self):
        with self.writer:
            self.writer.execute("""UPDATE packets SET kind='history',
                     vals=json_object('hr',60+id%27,'rr',json_array(730+(id%23),745),
                                      'temp',300+(id%10))""")
            self.writer.execute("DELETE FROM packets WHERE id BETWEEN 310 AND 759")
            self.writer.execute("DELETE FROM packets WHERE id BETWEEN 2470 AND 2495")
        for delta in (0, 3.125, 70, 190, 335):
            now = START+5989+delta
            # Both sides of partial chart edges, gaps and tied extrema.
            direct = monitor.overview(self.writer, {}, 21600, now)
            actual = monitor.overview(self.reader, {}, 21600, now, prefetch_coach=True)
            self.assertEqual(direct, actual)
            self.assertEqual(coach.blocks(self.reader, START, now), coach.blocks(self.writer, START, now))

    def test_update_replace_and_hole_fill(self):
        self.check_counts(3600)
        with self.writer:
            self.writer.execute("""UPDATE packets SET vals='{"hr":null}' WHERE id=3000""")
        self.check_counts(3599)
        with self.writer:
            self.writer.execute("""INSERT OR REPLACE INTO packets(id,t,kind,vals)
                VALUES(3000,?,'standard','{"hr":77}')""", (START + 2999,))
        self.check_counts(3600)
        with self.writer:
            self.writer.execute("DELETE FROM packets WHERE id=3000")
        self.check_counts(3599)
        with self.writer:
            self.writer.execute("""INSERT INTO packets(id,t,kind,vals)
                VALUES(3000,?,'standard','{"hr":77}')""", (START + 2999,))
        self.check_counts(3600)

    def test_compaction_rechecks_raw_coverage(self):
        with self.writer:
            for kind, version, size in [('motion', 10, 1928), ('optical', 11, 1932)]:
                raw = bytearray(size)
                raw[4:6] = bytes([43, version])
                struct.pack_into('<IIH', raw, 7, 42, START + 2, 0)
                if version == 11:
                    raw[18:20] = bytes([50, 4])
                    raw[1293:1296] = bytes([50, 2, 200])
                self.writer.execute("INSERT INTO packets(t,kind,raw) VALUES(?,?,?)",
                                    (START + 2, kind, raw))
        self.reader.execute('BEGIN')
        self.assertEqual(evidence.night_coverage(self.reader, START, END)['seconds'], 1)
        with self.writer:
            self.writer.execute("UPDATE packets SET raw=x'' WHERE kind='optical'")
        self.assertEqual(evidence.night_coverage(self.reader, START, END)['seconds'], 1)
        self.reader.rollback()
        self.assertEqual(evidence.night_coverage(self.reader, START, END)['seconds'], 0)

    def test_legacy_reader_versions_stay_connection_local(self):
        # A partial migration is as untrusted as an old archive.
        with self.writer:
            self.writer.execute('DROP TRIGGER packet_deleted')
        self.reader.execute('BEGIN')
        self.reader.execute('SELECT max(t) FROM packets').fetchone()
        with self.writer:
            self.writer.execute('DELETE FROM packets WHERE id=3000')
        self.check_counts(3600)
        with closing(archive.readonly(self.store.path)) as second:
            self.check_counts(3599, second)
        self.reader.rollback()
        self.check_counts(3599)
        self.assertFalse(archive._tracked(self.writer))
        with self.assertRaises(sqlite3.OperationalError):
            self.reader.execute("UPDATE packets SET kind='legacy'")

    def test_appends_preserve_fast_path_across_readers(self):
        self.check_counts(3600)
        with self.writer:
            self.store.add(protocol.HR, bytes([0, 72]), END + 3000)
        queries = []
        with closing(archive.readonly(self.store.path)) as second:
            second.set_trace_callback(queries.append)
            self.check_counts(3600, second)
        self.assertFalse(any('GROUP BY 1' in sql for sql in queries))
        self.assertTrue(any('FROM packets WHERE id>6000' in sql for sql in queries))

    def test_uncommitted_writes_never_contaminate_readers(self):
        self.writer.execute("DELETE FROM packets WHERE id=3000")
        self.check_counts(3599, self.writer)
        self.writer.rollback()
        self.check_counts(3600)

    def test_empty_blocks_agree_on_writable_and_read_only_archives(self):
        with self.writer:
            self.writer.execute("UPDATE packets SET vals='{}' WHERE id <= 300")
        rows = coach.blocks(self.reader, START, END)
        self.assertEqual(len(rows), 11)
        self.assertEqual(coach.blocks(self.writer, START, END), rows)

    def test_slot_modulus_upgrade_and_stale_snapshot_preservation(self):
        # 30 days earlier must not alias onto current buckets (16384 slots > 56 days).
        old_t = START - 30 * 86400
        with self.writer:
            self.writer.execute("INSERT INTO packets(t,kind,vals) VALUES(?,'standard','{\"hr\":70}')",
                                (old_t,))
            old_id = self.writer.execute("SELECT max(id) FROM packets").fetchone()[0]
        self.check_counts(3600)
        with self.writer:
            self.writer.execute("DELETE FROM packets WHERE id=?", (old_id,))
        # Deleting the max id resets scope; add one newer packet then delete an older-below-max row.
        with self.writer:
            self.writer.execute("INSERT INTO packets(t,kind,vals) VALUES(?,'standard','{\"hr\":70}')",
                                (old_t,))
            old_id = self.writer.execute("SELECT max(id) FROM packets").fetchone()[0]
            self.store.add(protocol.HR, bytes([0, 72]), END + 3000)
        self.check_counts(3600)
        with self.writer:
            self.writer.execute("DELETE FROM packets WHERE id=?", (old_id,))
        with closing(archive.readonly(self.store.path)) as second, \
                patch.object(coach, 'block', wraps=coach.block) as block:
            self.check_counts(3600, second)
        self.assertEqual(block.call_count, 0)

        # A stale snapshot at identical max(id) after an UPDATE must not clobber _INDEX.
        self.reader.execute('BEGIN')
        self.reader.execute('SELECT max(t) FROM packets').fetchone()
        with self.writer:
            self.writer.execute("UPDATE packets SET vals='{}' WHERE id=2600")
        with closing(archive.readonly(self.store.path)) as fresh:
            self.check_counts(3599, fresh)
        self.check_counts(3600)  # stale reader sees 3600 without overwriting _INDEX
        queries = []
        with closing(archive.readonly(self.store.path)) as fresh2:
            fresh2.set_trace_callback(queries.append)
            self.check_counts(3599, fresh2)
        self.assertFalse(any('GROUP BY 1' in sql for sql in queries))
        self.reader.rollback()

        # Simulate legacy v1.12 8192-slot table/triggers: new read-only falls
        # back safely, and writer upgrade removes the legacy table/triggers so
        # older v1.12 readers also fall back to packet_generation cleanly.
        with self.writer:
            for name in archive._REVISION_TRIGGERS:
                self.writer.execute('DROP TRIGGER ' + name)
            self.writer.execute('DROP TABLE ' + archive._REVISION_TABLE)
            self.writer.execute("""CREATE TABLE packet_revisions(
                slot INTEGER PRIMARY KEY, token BLOB NOT NULL)""")
            self.writer.executemany("INSERT INTO packet_revisions VALUES(?,randomblob(16))",
                                    [(-1,), (-2,)])
            for name, event in archive._REWRITES.items():
                self.writer.execute(f"""CREATE TRIGGER {name}_revision {event} BEGIN
                    INSERT INTO packet_revisions VALUES(0 % 8192, randomblob(16))
                    ON CONFLICT(slot) DO UPDATE SET token=excluded.token;
                END""")
        self.assertFalse(archive._tracked(self.writer))
        self.check_counts(3599)
        with self.writer:
            self.writer.execute("UPDATE packets SET vals='{\"hr\":70}' WHERE id=2600")
        self.check_counts(3600)
        with self.writer:
            archive._track_rewrites(self.writer)
        self.assertTrue(archive._tracked(self.writer))
        names = {r[0] for r in self.writer.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','trigger')")}
        self.assertNotIn('packet_revisions', names)
        self.assertFalse(archive._LEGACY_TRIGGERS & names)
        before_gen = self.writer.execute("SELECT token FROM packet_generation WHERE slot=1").fetchone()
        # Update a packet whose 5-minute slot is >= 8192 (would alias/miss on an 8192-slot reader).
        high_slot_t = ((START // 300) // 16384 * 16384 + 9000) * 300
        with self.writer:
            self.writer.execute("INSERT INTO packets(t,kind,vals) VALUES(?,'standard','{\"hr\":70}')",
                                (high_slot_t,))
            high_id = self.writer.execute("SELECT max(id) FROM packets").fetchone()[0]
            self.writer.execute("UPDATE packets SET vals='{}' WHERE id=?", (high_id,))
        after_gen = self.writer.execute("SELECT token FROM packet_generation WHERE slot=1").fetchone()
        self.assertNotEqual(before_gen, after_gen)
        self.check_counts(3600)
