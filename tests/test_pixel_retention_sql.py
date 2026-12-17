"""Replay the Android cleanup statements in disposable, in-memory SQLite."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import unittest


SOURCE = (Path(__file__).resolve().parents[1] /
          'mobile/android/src/local/straplab/phone/PixelRetention.java').read_text()


def statement(name):
    # Read the literal Android statement so this test cannot silently diverge
    # from the device's cutoff, receipt predicates, order or deletion target.
    code = re.search(rf'String {name} = ([^;]+);', SOURCE).group(1)
    return ''.join(json.loads(part.strip()) for part in code.split('+'))


class PixelCleanup(unittest.TestCase):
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
