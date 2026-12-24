"""Replay the Android workout statements in disposable SQLite. Synthetic rows."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest

from test_pixel_retention_sql import statement

SOURCE = (Path(__file__).resolve().parents[1] /
          'mobile/android/src/local/straplab/phone/PixelStore.java').read_text()


def sql(name):
    return statement(name, SOURCE)


def joined(name):
    """Like sql(), for a literal which itself contains a plus sign."""
    code = re.search(rf'String {name} = ([^;]+);', SOURCE).group(1)
    return ''.join(re.findall(r'"([^"]*)"', code))


def add(db, kind, start, end, state):
    return db.execute(sql('INSERT_WORKOUT'),
                      (kind, start, end, state, '[]', '[]', None)).lastrowid


class WorkoutStatements(unittest.TestCase):
    def test_open_workout_survives_restart(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'recorder.db'
            with closing(sqlite3.connect(path)) as db:
                db.execute(sql('CREATE_WORKOUTS'))
                add(db, 'Run', 100, 200, 'done')
                open_id = add(db, 'Walk', 300, None, 'live')
                db.execute(sql('UPDATE_WORKOUT'),
                           (None, 'paused', '[[400,null]]', '[]', None, open_id))
                db.commit()
            with closing(sqlite3.connect(path)) as db:
                db.execute(sql('CREATE_WORKOUTS'))
                self.assertEqual(db.execute(sql('OPEN_WORKOUT')).fetchall(),
                                 [(open_id, 'Walk', 300, None, 'paused', '[[400,null]]', '[]', None)])
                db.execute(sql('UPDATE_WORKOUT'), (500, 'done', '[]', '[]', '{}', open_id))
                self.assertIsNone(db.execute(sql('OPEN_WORKOUT')).fetchone())

    def test_naming_a_suggestion_keeps_it(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute(sql('CREATE_WORKOUTS'))
            ids = [add(db, 'Other', 100 * i, 100 * i + 50, state)
                   for i, state in enumerate(('suggested', 'done', 'paused', 'dismissed'), 1)]
            for i in ids:
                db.execute(sql('CHANGE_TYPE'), ('Ride', i))
            self.assertEqual(db.execute('SELECT type,state FROM workouts ORDER BY id').fetchall(),
                             [('Ride', 'done'), ('Ride', 'done'), ('Ride', 'paused'), ('Other', 'dismissed')])

    def test_movement_minutes(self):
        """The fuller copy of a minute stays, and an old slot is reused."""
        code = re.findall(r'execSQL\(("(?:CREATE TABLE IF NOT EXISTS|INSERT INTO) exercise_minutes.*?")(?:\)|,\n)', SOURCE, re.S)
        create, save = (''.join(re.findall(r'"([^"]*)"', c)) for c in code)
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute(create)

            def put(t, windows, kind):
                db.execute(save, (t // 60 % 21600, t, windows, kind, 0, 0))

            put(600, 5, 1); put(600, 12, 2); put(600, 3, 0)
            self.assertEqual(db.execute('SELECT * FROM exercise_minutes').fetchall(), [(10, 600, 12, 2, 0, 0)])
            put(600 + 15 * 86400, 1, 3)
            put(600, 13, 1)
            self.assertEqual(db.execute('SELECT * FROM exercise_minutes').fetchall(), [(10, 1296600, 1, 3, 0, 0)])

    def test_suggestions_and_labels(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute(sql('CREATE_WORKOUTS'))
            done = add(db, 'Run', 1000, 2000, 'done')
            kept = add(db, 'Walk', 3000, 4000, 'suggested')
            gone = add(db, 'Other', 5000, 6000, 'suggested')

            def changed(name, *values):
                return db.execute(sql(name), values).rowcount

            self.assertEqual(changed('KEEP_WORKOUT', done), 0)
            self.assertEqual(changed('DISMISS_WORKOUT', done), 0)
            self.assertEqual(changed('KEEP_WORKOUT', kept), 1)
            self.assertEqual(changed('DISMISS_WORKOUT', kept), 0)
            self.assertEqual(changed('DISMISS_WORKOUT', gone), 1)
            # A dismissal is a label. Nothing shows, retypes or removes it.
            self.assertEqual(changed('KEEP_WORKOUT', gone), 0)
            self.assertEqual(changed('CHANGE_TYPE', 'Ride', gone), 0)
            self.assertEqual(changed('DELETE_WORKOUT', '9000', gone), 0)
            self.assertIsNone(db.execute(sql('WORKOUT_ROW'), (str(gone),)).fetchone())
            self.assertEqual(changed('CHANGE_TYPE', 'Ride', done), 1)
            self.assertEqual(db.execute(sql('WORKOUT_ROW'), (str(done),)).fetchone()[1], 'Ride')
            self.assertEqual([row[0] for row in db.execute(sql('LIST_WORKOUTS'), ('0',))],
                             [kept, done])
            self.assertEqual([row[0] for row in db.execute(sql('LIST_WORKOUTS'), ('1001',))], [kept])
            # A saved summary cannot land on a later row which reused an id.
            self.assertEqual(changed('SAVE_SUMMARY', '{}', done, 999), 0)
            self.assertEqual(changed('SAVE_SUMMARY', '{}', done, 1000), 1)

    def test_delete_leaves_only_a_label(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute(sql('CREATE_WORKOUTS'))
            done = add(db, 'Run', 1000, 2000, 'done')
            db.execute("UPDATE workouts SET sets='[{}]',summary='{\"trace\":[1]}' WHERE id=?", (done,))
            live = add(db, 'Walk', 5000, None, 'live')
            for workout in (done, live):
                self.assertEqual(db.execute(sql('DELETE_WORKOUT'), (6000, workout)).rowcount, 1)
                self.assertEqual(db.execute(sql('DELETE_WORKOUT'), (7000, workout)).rowcount, 0)
                self.assertIsNone(db.execute(sql('WORKOUT_ROW'), (str(workout),)).fetchone())
                # A view computed before the delete cannot restore the summary.
                self.assertEqual(db.execute(sql('SAVE_SUMMARY'), ('{}', workout, 1000)).rowcount, 0)
            self.assertEqual(db.execute('SELECT start,end,state,sets,summary FROM workouts').fetchall(),
                             [(1000, 2000, 'dismissed', '[]', None),
                              (5000, 6000, 'dismissed', '[]', None)])
            self.assertEqual(db.execute(sql('LIST_WORKOUTS'), ('0',)).fetchall(), [])
            self.assertIsNone(db.execute(sql('OPEN_WORKOUT')).fetchone())
            # The finder still sees both periods as covered.
            self.assertEqual(db.execute(sql('COVERED'), ('0',)).fetchall(), [(1000, 2000), (5000, 6000)])
            self.assertEqual(db.execute(sql('OVERLAPS'), ('1500', '1400')).fetchone(), (1,))
            # Only the under-a-minute discard removes a row.
            self.assertEqual(db.execute(sql('DISCARD_WORKOUT'), (live,)).rowcount, 1)

    def test_covered_periods_with_text_bindings(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute(sql('CREATE_WORKOUTS'))
            add(db, 'Run', 1000, 2000, 'done')
            add(db, 'Walk', 3000, 4000, 'dismissed')

            # Android's rawQuery binds every argument as text.
            def overlaps(start, end):
                return db.execute(sql('OVERLAPS'), (str(end), str(start))).fetchone()[0]

            self.assertEqual([overlaps(0, 1000), overlaps(2000, 3000), overlaps(1999, 3001),
                              overlaps(3500, 3600), overlaps(4000, 9000)], [0, 0, 2, 1, 0])
            self.assertEqual(db.execute(sql('COVERED'), ('2000',)).fetchall(), [(3000, 4000)])
            add(db, 'Ride', 5000, None, 'live')
            self.assertEqual(overlaps(8000, 9000), 1)
            self.assertEqual(db.execute(sql('COVERED'), ('90000',)).fetchall(), [(5000, None)])

    def test_pulse_reads_are_indexed_ranges(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute("CREATE TABLE samples(sec INTEGER PRIMARY KEY,bpm INTEGER)")
            db.executemany("INSERT INTO samples VALUES(?,?)",
                           [(299, 99), (300, 100), (301, 119), (302, 120), (303, 139), (304, 140),
                            (305, 160), (306, 180), (307, 29), (308, 241), (309, None), (600, 90),
                            (900, 200)])
            rows = db.execute(sql('PULSES'), ('300', '309')).fetchall()
            self.assertEqual([r[0] for r in rows], [300, 301, 302, 303, 304, 305, 306])
            self.assertEqual(db.execute(sql('LAST_PULSE'), ('300', '599')).fetchone(), (306,))
            self.assertEqual(db.execute(sql('LAST_PULSE'), ('307', '599')).fetchone(), (-1,))
            limits = ('100', '100', '120', '140', '160', '180')

            def sums(lo, hi):
                return db.execute(sql('SAMPLE_SUMS'), (*limits, str(lo), str(hi))).fetchone()

            # {observed, sum, zone 1 or higher, weight}. Exact thresholds move up.
            self.assertEqual(sums(300, 600), (7, 958, 7, 1 + 1 + 2 + 2 + 3 + 5 + 8))
            self.assertEqual(sums(0, 300), (1, 99, 0, 0))
            self.assertEqual(sums(1200, 1500), (0, None, None, None))
            for name, values in (('PULSES', ('300', '309')), ('LAST_PULSE', ('300', '309')),
                                 ('SAMPLE_SUMS', (*limits, '0', '900'))):
                plan = ' '.join(r[-1] for r in db.execute('EXPLAIN QUERY PLAN ' + sql(name), values))
                self.assertIn('SEARCH samples USING INTEGER PRIMARY KEY', plan, name)

    def test_rollup_reads_and_personalized_weights(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute("CREATE TABLE samples(sec INTEGER PRIMARY KEY,bpm INTEGER)")
            db.execute("CREATE TABLE blocks(t INTEGER PRIMARY KEY,observed INTEGER,active INTEGER,"
                       "weight INTEGER,total INTEGER,hrv REAL,pairs INTEGER)")
            db.execute(sql('CREATE_PENDING'))
            db.executemany("INSERT INTO blocks VALUES(?,?,?,?,?,NULL,0)",
                           [(t, t // 30, 4, 5, 700) for t in (300, 600, 900, 1200)])
            db.execute(sql('MARK_PENDING'), (900,))
            db.executemany("INSERT INTO samples VALUES(?,?)",
                           [(sec, 180) for sec in range(300, 600)] + [(600, 90), (601, 95), (602, 250)])
            self.assertEqual(db.execute(sql('BLOCK_ROWS'), ('600', '1200')).fetchall(),
                             [(600, 20, 700, 4, 5), (900, 30, 700, 4, 5)])
            self.assertEqual(db.execute(sql('PENDING_IN'), ('600', '1200')).fetchall(), [(900,)])
            self.assertEqual(db.execute(sql('HELD'), ('300', '900')).fetchone(), (60,))
            self.assertEqual(db.execute(sql('HELD'), ('5000', '6000')).fetchone(), (0,))
            # A full block of top-zone seconds fits beside its count.
            query = joined('WEIGHT_ROWS') + '?,?,?) ORDER BY b.t'
            rows = db.execute(query, ('90', '110', '130', '150', '170', '90', '300', '600', '900'))
            self.assertEqual([(t, None if v is None else divmod(v, 1000)) for t, v in rows],
                             [(300, (2400, 300)), (600, (2, 2)), (900, None)])


if __name__ == '__main__':
    unittest.main()
