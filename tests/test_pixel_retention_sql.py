"""Replay the Android cleanup statements in disposable, in-memory SQLite."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest


SOURCE = (Path(__file__).resolve().parents[1] /
          'mobile/android/src/local/straplab/phone/PixelRetention.java').read_text()


def statement(name, source=SOURCE):
    # Read the literal Android statement so this test cannot silently diverge
    # from the device's cutoff, receipt predicates, order or deletion target.
    code = re.search(rf'String {name} = ([^;]+);', source).group(1)
    return ''.join(json.loads(part.strip()) for part in code.split('+'))


class PixelCleanup(unittest.TestCase):
    def test_retired_prefix_needs_complete_ledger_and_paired_ack(self):
        source = (Path(__file__).resolve().parents[1] /
                  'mobile/android/src/local/straplab/phone/PhoneArchive.java').read_text()
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE state(source TEXT,seq INTEGER,ack INTEGER,verified INTEGER,since INTEGER);
                INSERT INTO state VALUES ('test',107,103,0,42);
                CREATE TABLE retention_state(slot INTEGER PRIMARY KEY,checked,removed,prior);
                INSERT INTO retention_state VALUES(1,123,100,3);
                CREATE TABLE frames(seq INTEGER PRIMARY KEY);
                INSERT INTO frames VALUES (104),(105),(106),(107);
            """)
            db.execute(statement('STATE', source))
            db.execute("INSERT INTO phone_drive(slot,source) VALUES(1,'test')")
            db.commit()
            # Android's rawQuery binds each argument as text, even the sequence numbers.
            def valid():
                return db.execute(statement('RETIRED', source), ('42', '103', '0', '104')).fetchone()[0]
            self.assertEqual(valid(), 1)
            for change in ('UPDATE state SET ack=102', 'UPDATE state SET since=43',
                           'UPDATE state SET source="other"', 'UPDATE retention_state SET removed=99',
                           'UPDATE retention_state SET checked=0', 'DELETE FROM frames WHERE seq=105',
                           'UPDATE frames SET seq=103 WHERE seq=104'):
                db.execute(change)
                self.assertEqual(valid(), 0, change)
                db.rollback()
            self.assertEqual(db.execute('SELECT ack,verified,through,macBase FROM state,phone_drive')
                             .fetchone(), (103, 0, 0, 0))

    def test_direct_upload_starts_after_the_verified_mac_copy(self):
        folder = Path(__file__).resolve().parents[1] / 'mobile/android/src/local/straplab/phone'
        after = statement('AFTER', (folder/'DriveBackup.java').read_text())
        archive = (folder/'PhoneArchive.java').read_text()
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE state(source); INSERT INTO state VALUES('test');
                CREATE TABLE drive_progress(uploaded INTEGER); INSERT INTO drive_progress VALUES(50);
            """)
            db.execute(statement('STATE', archive))
            start = lambda: db.execute(after).fetchone()[0]
            self.assertEqual(start(), 50)
            db.execute("INSERT INTO phone_drive(slot,source) VALUES(1,'test')")
            self.assertEqual(start(), 50)
            # A stale Mac status reports zero. The start must not move back.
            for reported, expected in ((90, 90), (0, 90), (70, 90), (95, 95)):
                db.execute(statement('MAC_BASE', archive), (reported, reported))
                self.assertEqual(start(), expected)
            db.execute('UPDATE drive_progress SET uploaded=120')
            self.assertEqual(start(), 120)
            db.execute("UPDATE phone_drive SET source='other',macBase=999")
            self.assertEqual(start(), 120)

    def test_hourly_tasker_retention_without_mac(self):
        source = (Path(__file__).resolve().parents[1] /
                  'mobile/android/src/local/straplab/phone/PhoneArchive.java').read_text()
        hour = 3600_000
        trim = statement('TRIM', source)
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE state(source,ack,verified);
                INSERT INTO state VALUES ('test',0,0);
                CREATE TABLE frames(seq INTEGER PRIMARY KEY,ms INTEGER);
            """)
            for name in ('STATE', 'RECEIPT'):
                db.execute(statement(name, source))
            db.execute("INSERT INTO phone_drive(slot,source) VALUES(1,'test')")
            # One synthetic three-row file per hour. This isolates SQLite
            # receipt and age boundaries from the separate crypto tests.
            for tick in range(1, 21*24+1):
                now = tick*hour
                first, last = tick*3-2, tick*3
                db.executemany("INSERT INTO frames VALUES (?,?)",
                               [(first, now-hour+1), (first+1, now-1), (last, now)])
                db.execute("INSERT INTO phone_files VALUES(?,?,?,'test',?)",
                           (str(tick), first, last, now+24*hour))
                db.execute("UPDATE phone_drive SET through=?", (last,))
                # Simulate unavailable readbacks for three hours, then catch up.
                if 48 <= tick < 51:
                    self.assertGreater(db.execute("SELECT count(*) FROM frames").fetchone()[0], 75)
                    continue
                due = db.execute("SELECT file,first,last FROM phone_files WHERE due<? "
                                 "ORDER BY due LIMIT 8", (now,)).fetchall()
                for file, lo, hi in due:
                    self.assertEqual(db.execute(trim, (lo, hi, now-24*hour)).rowcount, 3)
                    db.execute("DELETE FROM phone_files WHERE file=?", (file,))
                count, oldest = db.execute("SELECT count(*),min(seq) FROM frames").fetchone()
                self.assertEqual(count, min(25, tick)*3)
                self.assertEqual(oldest, last-count+1)
            self.assertEqual(db.execute("SELECT ack,verified FROM state").fetchone(), (0, 0))

    def test_three_weeks_of_verified_only_cleanup_never_changes_mac_receipts(self):
        archive = (Path(__file__).resolve().parents[1] /
                   'mobile/android/src/local/straplab/phone/PhoneArchive.java').read_text()
        day = 86400_000
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE state(source,ack,verified);
                INSERT INTO state VALUES ('test',0,0);
                CREATE TABLE frames(seq INTEGER PRIMARY KEY,ms);
            """)
            for name in ('STATE', 'RECEIPT'):
                db.execute(statement(name, archive))
            db.execute("INSERT INTO phone_drive(slot,source) VALUES(1,'test')")
            trim = statement('TRIM', archive)
            for n in range(1, 22):
                db.execute("INSERT INTO frames VALUES (?,?)", (n, n*day))
                if n>2:
                    old = n-2
                    db.execute("UPDATE phone_drive SET through=?", (old,))
                    db.commit()
                    db.execute(trim, (old, n, (n-1)*day))
                    db.rollback()
                    self.assertEqual(db.execute('SELECT count(*) FROM frames').fetchone()[0], 3)
                    self.assertEqual(db.execute(trim, (old, old, (n-1)*day)).rowcount, 1)
                    self.assertEqual(db.execute(trim, (old+1, n, (n-1)*day)).rowcount, 0)
            self.assertEqual(db.execute('SELECT seq FROM frames').fetchall(), [(20,), (21,)])
            self.assertEqual(db.execute('SELECT ack,verified FROM state').fetchone(), (0,0))
            for value in (18, 19, 17):
                db.execute(statement('MAC_BASE', archive), (value, value))
            self.assertEqual(db.execute('SELECT macBase FROM phone_drive').fetchone(), (19,))
            base = statement('BASE', archive)
            self.assertEqual(db.execute(base).fetchone(), (19,))
            # A Mac confirmation alone cannot skip a retained row. Neither
            # can a hole after the last known verified sequence.
            db.execute('UPDATE phone_drive SET through=0, macBase=21')
            self.assertEqual(db.execute(base).fetchone(), (19,))
            db.execute('UPDATE phone_drive SET macBase=17')
            self.assertEqual(db.execute(base).fetchone(), (17,))
            db.execute('UPDATE phone_drive SET through=20')
            self.assertEqual(db.execute(base).fetchone(), (20,))

    def test_pending_summary_survives_restart_and_failed_commit(self):
        source = (Path(__file__).resolve().parents[1] /
                  'mobile/android/src/local/straplab/phone/PixelStore.java').read_text()
        create, mark, due, clear, earliest = [
            statement(name, source) for name in
            ('CREATE_PENDING', 'MARK_PENDING', 'DUE_BLOCKS', 'CLEAR_DUE', 'NEXT_PENDING')]
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'recorder.db'
            with closing(sqlite3.connect(path)) as db:
                db.execute(create)
                db.execute('CREATE TABLE samples(sec INTEGER PRIMARY KEY,localId INTEGER,macId INTEGER)')
                db.execute('CREATE TABLE blocks(t INTEGER PRIMARY KEY,observed INTEGER)')
                for sec in range(300, 610):
                    db.execute('INSERT INTO samples VALUES(?,1,1)', (sec,))
                    db.execute(mark, (sec // 300 * 300,))
                db.commit()
                db.execute(mark, (900,))
                db.rollback()
            with closing(sqlite3.connect(path)) as db:
                db.execute(create)
                self.assertEqual(list(db.execute(due, (600,))), [(300,)])
                self.assertEqual(list(db.execute(due, (300,))), [])
                for fail in (True, False):
                    pending, = db.execute(earliest).fetchone()
                    self.assertEqual(pending, 300)
                    self.assertEqual(db.execute(statement('SAMPLES_SQL'),
                                                (pending, 1, 1, 256)).rowcount, 0)
                    db.execute('INSERT INTO blocks SELECT 300,count(*) FROM samples WHERE sec<600')
                    db.execute(clear, (600,))
                    if fail:
                        db.rollback()
                        self.assertEqual(list(db.execute('SELECT * FROM blocks')), [])
                    else:
                        db.commit()
                self.assertEqual(list(db.execute('SELECT * FROM blocks')), [(300, 300)])
                self.assertEqual(list(db.execute(due, (1200,))), [(600,)])
                db.execute(clear, (900,))
                self.assertEqual(db.execute(earliest).fetchone(), (-1,))

    def test_waiting_display_tracks_both_limits_across_late_history(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE frames(seq INTEGER PRIMARY KEY,ms INTEGER);
                CREATE INDEX frames_by_ms ON frames(ms);
                CREATE TABLE state(ack INTEGER,verified INTEGER);
                INSERT INTO state VALUES(4,2);
                INSERT INTO frames VALUES(1,11),(2,199),(3,1),(4,100),(5,30);
            """)
            query = statement('WAITING_SQL')
            self.assertEqual(db.execute(query, ('100',)).fetchone(), (2,))
            db.execute("UPDATE state SET ack=3,verified=5")
            self.assertEqual(db.execute(query, ('100',)).fetchone(), (1,))
            db.execute("UPDATE state SET ack=5")
            self.assertEqual(db.execute(query, ('100',)).fetchone(), (0,))

    def test_only_old_verified_frames_across_out_of_order_pages(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute("CREATE TABLE frames(seq INTEGER PRIMARY KEY,ms INTEGER)")
            db.execute("CREATE INDEX frames_by_ms ON frames(ms)")
            db.executemany("INSERT INTO frames VALUES (?,?)",
                           [(1, 200), (2, 100), (3, 10), (4, 99), (5, 5)])
            db.commit()
            trim = statement('FRAMES_SQL')
            self.assertEqual(db.execute(trim, (4, 100, 1)).rowcount, 1)
            self.assertEqual(list(db.execute('SELECT seq FROM frames ORDER BY seq')),
                             [(1,), (2,), (4,), (5,)])
            db.rollback()
            self.assertEqual(db.execute(trim, (0, 100, 512)).rowcount, 0)
            self.assertEqual(db.execute(trim, (4, 100, 512)).rowcount, 2)
            self.assertEqual(list(db.execute('SELECT seq FROM frames ORDER BY seq')),
                             [(1,), (2,), (5,)])

    def test_both_origins_must_clear_their_own_verified_prefix(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute("CREATE TABLE samples(sec INTEGER PRIMARY KEY,localId INTEGER,macId INTEGER)")
            db.executemany("INSERT INTO samples VALUES(?,?,?)",
                           [(1, 2, 10), (2, 3, 10), (3, 2, 11), (4, 2, 10)])
            self.assertEqual(db.execute(statement('SAMPLES_SQL'), (4, 2, 10, 256)).rowcount, 1)
            self.assertEqual(list(db.execute("SELECT sec FROM samples ORDER BY sec")),
                             [(2,), (3,), (4,)])
