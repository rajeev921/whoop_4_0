"""Replay the Android workout copy statements in disposable SQLite. Synthetic rows."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import unittest

from test_pixel_retention_sql import statement
from test_workout_sql import SOURCE as STORE, add

COPY = (Path(__file__).resolve().parents[1] /
        'mobile/android/src/local/straplab/phone/WorkoutCopy.java').read_text()
STEPS = ('CREATE_CHANGES', 'CREATE_RESTORE', 'BEGIN_RESTORE', 'ADDED', 'CHANGED', 'REMOVED', 'EARLIER')


def sql(name):
    # These literals contain semicolons and plus signs of their own.
    code = re.search(rf'String {name} = ((?:"[^"]*"|[^;"])+);', COPY).group(1)
    return ''.join(re.findall(r'"([^"]*)"', code))


def install(db):
    with db:
        for name in STEPS:
            db.execute(sql(name))


def pending(db, held):
    return [row[:3] for row in db.execute(sql('PENDING'), (held,))]


class WorkoutCopyStatements(unittest.TestCase):
    def store(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute(statement('CREATE_WORKOUTS', STORE))
        return db

    def test_every_change_gets_the_next_number(self):
        db = self.store()
        first, second = add(db, 'Run', 100, 200, 'done'), add(db, 'Walk', 300, 400, 'suggested')
        install(db)
        install(db)
        self.assertEqual(pending(db, 0), [(1, first, 'Run'), (2, second, 'Walk')])
        self.assertEqual(db.execute(sql('WANTED')).fetchone(), (-1,))
        third = add(db, 'Ride', 500, None, 'live')
        self.assertEqual(pending(db, 2), [(3, third, 'Ride')])
        db.execute(statement('CHANGE_TYPE', STORE), ('Ride', first))
        self.assertEqual(pending(db, 3), [(4, first, 'Ride')])
        # Saving the same values again is no change.
        db.execute(statement('CHANGE_TYPE', STORE), ('Ride', first))
        self.assertEqual(pending(db, 4), [])
        db.execute(statement('SAVE_SUMMARY', STORE), ('{}', first, 100))
        self.assertEqual(pending(db, 4), [(5, first, 'Ride')])
        db.execute(statement('DISCARD_WORKOUT', STORE), (third,))
        self.assertEqual(pending(db, 5), [(6, third, None)])
        # SQLite reuses the highest removed id. The Mac must see the new row.
        self.assertEqual(add(db, 'Other', 600, 700, 'done'), third)
        self.assertEqual(pending(db, 5), [(7, third, 'Other')])
        # A restored Mac may hold less. Everything it lacks is sent again.
        self.assertEqual([r[1] for r in pending(db, 0)], [second, first, third])

    def test_only_an_empty_installation_asks_for_earlier_workouts(self):
        db = self.store()
        install(db)
        self.assertEqual(db.execute(sql('WANTED')).fetchone(), (0,))
        db.execute(sql('ADVANCE'), (12,))
        add(db, 'Run', 100, 200, 'done')
        install(db)
        self.assertEqual(db.execute(sql('WANTED')).fetchone(), (12,))
        db.execute(sql('ADVANCE'), (-1,))
        install(db)
        self.assertEqual(db.execute(sql('WANTED')).fetchone(), (-1,))

    def test_saved_workouts_win_over_restored_ones_and_those_over_suggestions(self):
        db = self.store()
        install(db)
        add(db, 'Run', 100, 200, 'done')
        add(db, 'Run', 300, 400, 'suggested')
        add(db, 'Run', 900, None, 'live')
        for start, end, taken in ((150, 250, 1), (200, 300, 0), (350, 450, 0), (1000, 1100, 1)):
            self.assertEqual(db.execute(sql('TAKEN'), (end, start)).fetchone(), (taken,), (start, end))
        self.assertEqual(db.execute(sql('YIELD'), (300, 200)).rowcount, 0)
        self.assertEqual(db.execute(sql('YIELD'), (450, 350)).rowcount, 1)
        self.assertEqual(db.execute("SELECT state FROM workouts ORDER BY id").fetchall(), [('done',), ('live',)])


if __name__ == '__main__':
    unittest.main()
