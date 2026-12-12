import base64
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import time
import unittest

import archive
import ownership
import pixel_sync
import protocol as p
import retention
import vault


DAY = retention.DAY
HR = bytes([22, 72, 0, 4])


def motion(stamp):
    body = bytearray(1920)
    body[:2] = bytes([43, 10])
    struct.pack_into('<I', body, 7, stamp)
    body[17:21] = bytes([75, 1, 32, 3])
    return p.frame(body)


class Retention(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = archive.Archive(Path(tmp.name) / 'strap.sqlite',
                                     'a'*64, pinned=True, compact=True)
        self.addCleanup(self.store.close)
        self.db = self.store.db
        self.now = int(time.time())//300*300
        self.old = self.now - 55*DAY
        self.store.since = self.old - 100
        ownership.initialize(self.db, self.store.since)
        self.store.add(p.HR, HR, self.old-60)  # Keep the first measurement.
        self.db.commit()

    def restore(self, mark=True):
        self.store.add(p.BATTERY, bytes([93]), self.now)
        if mark:
            self.db.execute("""INSERT OR REPLACE INTO meta(k,v)
                SELECT 'mac_verified_packet_id',max(id) FROM packets""")
        self.db.commit()
        restored = sqlite3.connect(':memory:')
        self.addCleanup(restored.close)
        self.db.backup(restored)
        return restored

    def run_pass(self, restored, days=0):
        return retention.compact(self.db, restored, now=self.now+days*DAY)

    def test_wave_reverified_before_later_summary(self):
        t = self.now - 4*DAY
        self.store.add(p.DATA, motion(t), t)
        self.store.add(p.DATA, motion(t+1), t+1)
        self.store.add(p.HR, HR, t)
        restored = self.restore()
        first = self.run_pass(restored)
        self.assertEqual((first['raw'], first['summarized']), (2, 0))
        self.assertEqual(self.db.execute("SELECT raw FROM packets WHERE id=2").fetchone()[0], b'')
        self.assertEqual(self.db.execute("SELECT raw FROM packets WHERE id=4").fetchone()[0], HR)
        self.assertEqual(self.run_pass(restored)['raw'], 0)
        restored.execute('UPDATE packets SET raw=? WHERE id=2', (motion(t-1),))
        second = self.run_pass(restored, 31)
        self.assertEqual((second['summarized'], second['skipped']), (2, 1))
        self.assertIsNotNone(self.db.execute("SELECT 1 FROM packets WHERE id=2").fetchone())
        restored.execute('UPDATE packets SET raw=? WHERE id=2', (motion(t),))
        self.assertEqual(self.run_pass(restored, 31)['summarized'], 1)
        self.assertEqual(self.run_pass(restored, 31)['summarized'], 0)
        count, values = self.db.execute(
            "SELECT records,metrics FROM retained_blocks WHERE kind='motion'").fetchone()
        self.assertEqual(count, 2)
        self.assertEqual(json.loads(values)['rr'], [2, 1600, 800, 800])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM retained_waves").fetchone()[0], 0)
        self.assertEqual(self.db.execute('SELECT id FROM packets ORDER BY id').fetchall(), [(1,), (5,)])

    def test_verification_required_for_both_machines(self):
        pixel_sync.Handoff(self.db)
        self.store.add(p.HR, HR, self.old)
        self.store.add(p.HR, HR, self.old+1)
        self.db.execute("INSERT INTO pixel_sources VALUES('p',1,0)")
        self.db.execute("INSERT INTO pixel_packets VALUES('p',1,2,x'00')")
        restored = self.restore(mark=False)
        self.assertEqual(self.run_pass(restored)['summarized'], 0)
        with self.db:
            self.db.execute("INSERT INTO meta VALUES('mac_verified_packet_id',2)")
        self.assertEqual(self.run_pass(restored)['summarized'], 0)
        with self.db:
            self.db.execute("UPDATE pixel_sources SET verified=1")
        self.assertEqual(self.run_pass(restored)['summarized'], 1)
        self.assertEqual(self.db.execute('SELECT seq FROM pixel_packets').fetchall(), [(1,)])
        self.assertEqual(self.db.execute("SELECT id FROM packets ORDER BY id").fetchall(),
                         [(1,), (3,), (4,)])

    def test_digest_retirement_uses_confirmed_local_prefix_never_echoes(self):
        base = self.store.path.parent
        (base / 'collection-start').write_text(str(self.store.since))
        (base / 'selected-whoop.sha256').write_text('a'*64)

        def send(*seqs):
            rows = [[s, (self.old+s)*1000 if s < 5 else self.now*1000,
                     'hr', base64.b64encode(HR).decode()] for s in seqs]
            return pixel_sync.sync(base, dict(v=1, mode='off', source='b'*32, after=0, rows=rows))

        self.assertEqual(send(1, 2)['ack'], 2)
        self.assertEqual(send(3, 4)['ack'], 4)
        with self.db:
            self.db.execute('UPDATE pixel_sources SET verified=4')
        restored = self.restore()
        self.assertEqual(self.run_pass(restored)['summarized'], 4)
        self.assertEqual(self.db.execute(
            "SELECT seq FROM pixel_packets ORDER BY seq").fetchall(), [(3,), (4,)])
        with self.assertRaises(ValueError):
            send(1, 2)  # No replay is accepted without the original digest.
        self.assertEqual(send(3, 4)['ack'], 4)  # Lost last reply can still recover.
        reply = send(5)
        self.assertEqual((reply['ack'], reply['verified']), (5, 4))
        self.assertEqual([row[0] for row in reply['rows']], [6])  # Mac battery only.
        self.assertEqual(self.db.execute('SELECT max(id) FROM packets').fetchone()[0], 7)

    def test_changed_metadata_and_mismatched_values_retained(self):
        self.store.add(p.HR, HR, self.old)
        self.store.add(p.DATA, motion(self.old), self.old+1)
        restored = self.restore()
        restored.execute("UPDATE meta SET v=? WHERE k='device'", ('b'*64,))
        with self.assertRaises(ValueError):
            self.run_pass(restored)
        restored.execute("UPDATE meta SET v=? WHERE k='device'", ('a'*64,))
        restored.execute("UPDATE meta SET v=v+1 WHERE k='collect_since'")
        with self.assertRaises(ValueError):
            self.run_pass(restored)
        restored.execute("UPDATE meta SET v=v-1 WHERE k='collect_since'")
        restored.execute("UPDATE packets SET vals='{}' WHERE id=2")
        restored.execute("UPDATE packets SET received=received+1 WHERE id=3")
        self.assertEqual(self.run_pass(restored)['skipped'], 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 4)
        with self.assertRaises(ValueError):
            self.run_pass(self.db)

    def test_receipt_pending_and_late_imports_do_not_expire(self):
        plan = dict(since=self.store.since, pending=45, cursor=44, limit=4,
                    archive_after=True, backedUp=50)
        self.db.execute("INSERT INTO meta VALUES('history4',?)", (json.dumps(plan),))
        for i, received in enumerate((self.old+1, self.now)):
            body = bytes([47, 24, 0])+struct.pack('<II', i, self.old+i)+bytes(85)
            self.assertEqual(self.store.add(p.DATA, p.frame(body), received), 'history')
        self.db.execute("CREATE TABLE history_aux(raw BLOB)")
        self.db.execute("INSERT INTO history_aux VALUES(x'00')")
        restored = self.restore()
        self.assertEqual(self.run_pass(restored)['summarized'], 0)
        plan.update(pending=None, cursor=45)
        with self.db:
            self.db.execute("UPDATE meta SET v=? WHERE k='history4'", (json.dumps(plan),))
        self.assertEqual(self.run_pass(restored)['summarized'], 1)
        self.assertEqual(self.db.execute("SELECT id FROM packets WHERE kind='history'").fetchall(), [(3,)])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM history_aux').fetchone()[0], 1)
        self.assertEqual(json.loads(self.db.execute(
            "SELECT v FROM meta WHERE k='history4'").fetchone()[0]), plan)

    def test_summary_is_atomic_and_repeated_pages_are_additive(self):
        for i in range(retention.PAGE+10):
            self.store.add(p.HR, HR, self.old+i)
        restored = self.restore()
        self.db.execute("""CREATE TRIGGER stop_delete BEFORE DELETE ON packets
                           WHEN old.id=4 BEGIN SELECT RAISE(ABORT,'disk error'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_pass(restored)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0],
                         retention.PAGE+12)
        self.db.execute("DROP TRIGGER stop_delete")
        self.assertEqual(self.run_pass(restored)['summarized'], retention.PAGE+10)
        self.assertEqual(self.run_pass(restored)['summarized'], 0)
        aggregated = self.db.execute("SELECT records,metrics FROM retained_blocks").fetchall()
        self.assertEqual(len(aggregated), 1)
        self.assertEqual(aggregated[0][0], retention.PAGE+10)
        self.assertEqual(json.loads(aggregated[0][1])['hr'],
                         [retention.PAGE+10, 72*(retention.PAGE+10), 72, 72])
        self.assertEqual(self.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def aux_restore(self):
        base = self.store.path.parent
        (base / 'collection-start').write_text(str(self.store.since))
        (base / 'selected-whoop.sha256').write_text('a'*64)
        plan = dict(since=self.store.since, pending=None, cursor=45, limit=4,
                    archive_after=True, backedUp=50)
        previous = (2, '000000000002-'+'c'*64+'.slv', 1, 1)
        with self.db:
            self.db.execute("INSERT INTO meta VALUES('history4',?)", (json.dumps(plan),))
            self.db.execute("INSERT INTO meta VALUES('mac_verified_packet_id','1')")
            self.db.execute("""CREATE TABLE history_aux(
                         fingerprint BLOB PRIMARY KEY,t INTEGER,received REAL,raw BLOB)""")
            for i, typ in enumerate((48, 48, 50, 50, 48), 1):
                body = bytes([typ, 0, 0, 0])+struct.pack('<I', self.old+i)
                raw = p.frame(body + bytes(56 if typ == 50 else 24))
                received = self.now if i == 4 else self.old+i
                self.db.execute("INSERT INTO history_aux VALUES(?,?,?,?)",
                                (hashlib.sha256(raw).digest(), self.old+i, received, raw))
            self.db.execute("""CREATE TABLE vault_receipts(
                 n INTEGER PRIMARY KEY,name TEXT UNIQUE,hi INTEGER,aux INTEGER,stamp INTEGER,stage INTEGER)""")
            self.db.executemany("INSERT INTO vault_receipts VALUES(?,?,?,?,?,0)",
                                [(1, '000000000001-'+'b'*64+'.slv', 1, 0, self.old),
                                 (*previous, self.old),
                                 (3, '000000000003-'+'d'*64+'.slv', 1, 5, self.old)])
        # A real, auxiliary-only vault segment. No live credentials or files.
        restored = sqlite3.connect(':memory:')
        self.addCleanup(restored.close)
        restored.deserialize(vault.snapshot(base, previous))
        return restored

    def test_auxiliary_exact_restore_latest_late_and_repeat(self):
        restored = self.aux_restore()
        meta = self.db.execute("SELECT * FROM meta ORDER BY k").fetchall()
        self.assertEqual(self.run_pass(restored)['auxiliary'], 2)
        self.assertEqual(self.run_pass(restored)['auxiliary'], 0)
        self.assertEqual(self.db.execute("SELECT rowid FROM history_aux ORDER BY rowid").fetchall(),
                         [(1,), (4,), (5,)])
        self.assertEqual(self.db.execute(
            "SELECT kind,records,metrics FROM retained_blocks ORDER BY kind").fetchall(),
            [('aux-event', 1, '{}'), ('aux-log', 1, '{}')])
        self.assertEqual(self.db.execute("SELECT * FROM meta ORDER BY k").fetchall(), meta)
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], 'ok')

    def test_auxiliary_missing_prefix_wrong_receipt_and_pending_fail_closed(self):
        restored = self.aux_restore()
        with self.db:
            self.db.execute("DELETE FROM vault_receipts WHERE n=1")
        self.assertEqual(self.run_pass(restored)['auxiliary'], 0)
        with self.db:
            self.db.execute("INSERT INTO vault_receipts VALUES(1,'first',1,0,?,0)", (self.old,))
            self.db.execute("UPDATE vault_receipts SET aux=4 WHERE n=3")
        self.assertEqual(self.run_pass(restored)['auxiliary'], 0)
        with self.db:
            self.db.execute("UPDATE vault_receipts SET aux=5 WHERE n=3")
            self.db.execute("UPDATE meta SET v=json_set(v,'$.pending',46) WHERE k='history4'")
        self.assertEqual(self.run_pass(restored)['auxiliary'], 0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM history_aux').fetchone()[0], 5)
        self.assertEqual(self.db.execute(
            "SELECT json_extract(v,'$.pending') FROM meta WHERE k='history4'").fetchone()[0], 46)

    def test_auxiliary_tampering_and_interrupted_summary(self):
        restored = self.aux_restore()
        restored.execute('UPDATE history_aux SET raw=zeroblob(72) WHERE rowid=3')
        restored.execute('UPDATE history_aux SET received=received+1 WHERE rowid=2')
        outcome = self.run_pass(restored)
        self.assertEqual((outcome['skipped'], outcome['auxiliary']), (2, 0))
        restored.rollback()
        self.db.execute("""CREATE TRIGGER stop_aux BEFORE DELETE ON history_aux
                           WHEN old.rowid=3 BEGIN SELECT RAISE(ABORT,'disk error'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_pass(restored)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM history_aux').fetchone()[0], 5)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM retained_blocks').fetchone()[0], 0)
