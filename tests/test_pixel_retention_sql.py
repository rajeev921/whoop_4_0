"""Replay the Android cleanup statements in disposable, in-memory SQLite."""
from contextlib import closing
import json
from pathlib import Path
import random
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

    def test_frames_go_only_after_their_drive_copy_was_read_back(self):
        folder = Path(__file__).resolve().parents[1] / 'mobile/android/src/local/straplab/phone'
        archive = (folder/'PhoneArchive.java').read_text()
        sql = {name: statement(name, archive) for name in
               ('RECEIPT', 'STATE', 'UPLOADED', 'DUE', 'PROVEN', 'NEXT', 'COVERED', 'REWIND', 'FORGET', 'GAP', 'MAC_BASE')}
        after, trim = statement('AFTER', (folder/'DriveBackup.java').read_text()), statement('FRAMES_SQL')
        keep = 6*3600

        def play(seed):
            """The same steps as DriveBackup, PhoneArchive and PixelRetention, in random order."""
            rng, now, drive, mac = random.Random(seed), 10**6, {}, 0
            away = seed % 2  # the Mac never comes by at all
            gap = None
            with closing(sqlite3.connect(':memory:')) as db:
                # Android's rawQuery binds text, execSQL binds numbers.
                one = lambda query, *args: db.execute(query, [str(a) for a in args]).fetchone()[0]
                db.executescript("""CREATE TABLE state(source,seq); INSERT INTO state VALUES('test',0);
                    CREATE TABLE drive_progress(uploaded INTEGER); INSERT INTO drive_progress VALUES(0);
                    CREATE TABLE frames(seq INTEGER PRIMARY KEY,ms INTEGER);""")
                db.execute(sql['STATE'])
                db.execute(sql['RECEIPT'])
                db.execute("INSERT INTO phone_drive(slot,source) VALUES(1,'test')")

                def step(calm=False):
                    nonlocal now, mac, gap
                    now += rng.randrange(60, 7200)
                    seq = one('SELECT seq FROM state')
                    if not calm:
                        for _ in range(rng.randrange(6)):
                            seq += 1
                            # Strap history arrives late, so time does not follow the sequence.
                            db.execute('INSERT INTO frames VALUES(?,?)', (seq, (now-rng.choice((0, 0, 90000)))*1000))
                        db.execute('UPDATE state SET seq=?', (seq,))
                        if not away and rng.random() < .2:  # it came by and checked a prefix
                            mac = max(mac, rng.randrange(seq+1))
                            db.execute(sql['MAC_BASE'], (mac, mac))
                        if drive and rng.random() < .15:  # a copy is lost or damaged
                            drive[rng.choice(list(drive))] = rng.choice((None, 'damaged'))
                    # upload
                    rows = db.execute('SELECT seq FROM frames WHERE seq>? ORDER BY seq LIMIT 4',
                                      (one(after),)).fetchall()
                    if rows and (calm or rng.random() < .8):
                        first = last = rows[0][0]
                        while (last+1,) in rows:  # a sealed file never has a gap
                            last += 1
                        name = f'f{len(drive)}'
                        drive[name] = f'{first}-{last}'
                        db.execute('UPDATE drive_progress SET uploaded=?', (last,))
                        if calm or rng.random() < .9:  # otherwise it used a link from the Mac
                            db.execute(sql['UPLOADED'], (name, first, last, drive[name], now+keep-900))
                    # read back
                    due = db.execute(sql['DUE'], (str(now), str(now+keep), '3')).fetchall()
                    for name, first, last, digest in due if calm or rng.random() < .8 else ():
                        if drive[name] != digest:
                            db.execute(sql['REWIND'], (first,))
                            db.execute(sql['FORGET'], (first,))
                            break
                        db.execute(sql['PROVEN'], (name, digest))
                        proof.update(range(first, last+1))
                    end = max(one('SELECT through FROM phone_drive'), one('SELECT macBase FROM phone_drive'))
                    while (further := one(sql['NEXT'], end+1, end)) > end:
                        end = further
                    db.execute('UPDATE phone_drive SET through=?', (end,))
                    db.execute(sql['COVERED'], (end,))
                    # A stretch nobody can prove goes out again after a while.
                    if not one(sql['GAP'], end+1, end+1, end):
                        gap = None
                    elif not gap or gap[0] != end:
                        gap = end, now
                    elif now-gap[1] >= keep:
                        resent.append(end+1)
                        db.execute(sql['REWIND'], (end+1,))
                        db.execute(sql['FORGET'], (end+1,))
                    # clean
                    before = dict(db.execute('SELECT seq,ms FROM frames'))
                    db.execute(trim, (end, (now-keep)*1000, 512))
                    for gone in before.keys() - {s for s, in db.execute('SELECT seq FROM frames')}:
                        self.assertTrue(gone in proof or gone <= mac, (seed, gone))
                        self.assertLess(before[gone], (now-keep)*1000)
                        removed.add(gone)
                    # What is not proven is still here.
                    self.assertEqual(one('SELECT count(*) FROM frames WHERE seq>?', end), seq-end)
                proof, removed, resent = set(), set(), []
                for _ in range(60):
                    step()
                alone = len(removed - set(range(mac+1)))
                for _ in range(40):
                    step(calm=True)
                self.assertEqual(one('SELECT count(*) FROM frames'), 0)
                self.assertEqual(one('SELECT count(*) FROM phone_files'), 0)
                again.append(len(resent))
                return alone
        again = []
        self.assertGreater(sum(play(seed) for seed in range(60)), 200)
        self.assertGreater(sum(again), 20)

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
                CREATE TABLE state(source,ack INTEGER,verified INTEGER);
                CREATE TABLE phone_drive(slot INTEGER,source,through INTEGER);
                INSERT INTO state VALUES('test',4,2);
                INSERT INTO frames VALUES(1,11),(2,199),(3,1),(4,100),(5,30);
            """)
            query = statement('WAITING_SQL')
            self.assertEqual(db.execute(query, ('100',)).fetchone(), (2,))
            db.execute("UPDATE state SET ack=3,verified=5")
            self.assertEqual(db.execute(query, ('100',)).fetchone(), (1,))
            db.execute("UPDATE state SET ack=5")
            self.assertEqual(db.execute(query, ('100',)).fetchone(), (0,))
            # What the phone proved itself counts too, whatever the Mac has.
            db.execute("UPDATE state SET ack=0,verified=0")
            self.assertEqual(db.execute(query, ('100',)).fetchone(), (3,))
            db.execute("INSERT INTO phone_drive VALUES(1,'test',3)")
            self.assertEqual(db.execute(query, ('100',)).fetchone(), (1,))
            db.execute("UPDATE phone_drive SET source='other'")
            self.assertEqual(db.execute(query, ('100',)).fetchone(), (3,))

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
