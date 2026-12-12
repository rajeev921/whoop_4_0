import tempfile
import time
import unittest
from pathlib import Path
import archive
import continuous
import ownership
import protocol
import strap_sim


class Boundary(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.store = archive.Archive(self.path/'db', 'private')
        self.start = time.time() - 3
        ownership.initialize(self.store.db, self.start)
        self.store.close()
        self.store = archive.Archive(self.path/'db', 'private')

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_one_way(self):
        with self.assertRaises(ValueError):
            ownership.initialize(self.store.db, time.time())
        self.assertEqual(self.store.since, self.start)

    def test_standalone_start_cannot_move_or_relabel_an_old_archive(self):
        self.assertEqual(ownership.begin(self.store.db), self.start)
        for invalid in [self.start-1, self.start+1, 0, float('nan'), time.time()+3600]:
            with self.assertRaises(ValueError):
                ownership.begin(self.store.db, invalid)
        with self.assertRaises(ValueError):
            ownership.authorized_start(None)
        old = archive.Archive(self.path/'legacy', 'example')
        self.addCleanup(old.close)
        old.add(protocol.HR, bytes([0,72]))
        with self.assertRaises(ValueError):
            ownership.begin(old.db, self.start)
        self.assertIsNone(ownership.cutoff(old.db))
        self.assertEqual(archive.info(old.db)['counts'], {'standard': 1})

    def test_no_history_without_saved_boundary(self):
        unowned = archive.Archive(self.path/'unowned', 'example')
        self.addCleanup(unowned.close)
        unowned.add(protocol.DATA, strap_sim.historical(0, 24))
        self.assertEqual(archive.info(unowned.db)['counts'], {})

    def test_exclude(self):
        self.store.add(protocol.HR, bytes([0,72]), self.start-1)
        self.store.add(protocol.DATA, strap_sim.historical(0,24))
        self.store.add(protocol.DATA, strap_sim.historical(0,77))
        self.store.add(protocol.HR, bytes([0,73]))
        self.assertEqual(archive.info(self.store.db)['counts'], {'standard':1})

    def test_no_reimport(self):
        old = archive.Archive(self.path/'test-1/recording.sqlite','private')
        old.add(protocol.HR, bytes([0,75]))
        pin = old.db.execute("SELECT v FROM meta WHERE k='device'").fetchone()[0]
        old.close()
        self.assertEqual(continuous.import_previous(self.path, self.store, pin), (0,0))
        self.assertEqual(archive.info(self.store.db)['counts'], {})
