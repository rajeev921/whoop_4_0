"""Radio-free retained history tests with a temporary single-owner archive."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import archive
import localzone
import monitor
import ownership
import protocol
import retention

DAY = 86400
BERLIN = ZoneInfo('Europe/Berlin')
MIDNIGHT = datetime(2024, 7, 10, tzinfo=BERLIN).timestamp()
NOW = MIDNIGHT + 40 * DAY


class RetainedView(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = archive.Archive(Path(tmp.name) / 'test.sqlite', 'a' * 64, pinned=True)
        self.addCleanup(self.store.close)
        self.db = self.store.db
        self.store.since = MIDNIGHT - 20 * DAY
        ownership.initialize(self.db, self.store.since)
        self.store.add(protocol.HR, bytes([0, 65]), self.store.since)

    def compact(self):
        self.store.add(protocol.HR, bytes([0, 81]), NOW - 1)
        self.db.execute("""INSERT INTO meta(k,v)
                           SELECT 'mac_verified_packet_id',max(id) FROM packets""")
        self.db.commit()
        with closing(sqlite3.connect(':memory:')) as restored:
            self.db.backup(restored)
            retention.compact(self.db, restored, now=NOW)

    def report(self):
        with closing(archive.readonly(self.store.path)) as db:
            db.execute('PRAGMA query_only=ON')
            with patch.object(localzone, 'ZONE', BERLIN):
                return monitor.overview(db, {}, span=300, now=NOW)

    def test_absent_table(self):
        self.db.commit()
        self.assertEqual(self.report()['retained'], [])

    def test_dates_counts_weighted_mean_and_separate_overlapping_sources(self):
        self.store.add(protocol.BATTERY, bytes([70]), MIDNIGHT - 1)
        for offset, rate in ((0, 60), (1, 90), (301, 60), (302, 0)):
            self.store.add(protocol.HR, bytes([0, rate]), MIDNIGHT + offset)
        body = bytearray(20)
        body[0], body[8] = 40, 100
        self.store.add(protocol.DATA, protocol.frame(body), MIDNIGHT)
        self.compact()
        report = self.report()
        self.assertEqual(report['hr']['n'], 1)
        self.assertEqual(report['hr']['median'], 81)
        today, yesterday = report['retained']
        self.assertEqual(today['date'], '2024-07-10')
        self.assertEqual(today['streams'], [
            dict(source='Bluetooth pulse', records=4, readings=3, mean=70.0),
            dict(source='Compact pulse', records=1, readings=1, mean=100.0)])
        self.assertEqual(yesterday['date'], '2024-07-09')
        self.assertEqual(yesterday['streams'], [
            dict(source='Bluetooth charge', records=1, readings=0, mean=None)])

    def test_boundaries_duplicate_kinds_and_malformed_stats(self):
        self.store.add(protocol.HR, bytes([0, 72]), MIDNIGHT)
        self.compact()
        with self.db:
            self.db.execute("UPDATE retained_blocks SET metrics='bad'")
            for bucket, kind in [(self.store.since - 300, 'standard'),
                                 (MIDNIGHT + DAY * 11, 'standard'),
                                 (MIDNIGHT, 'pixel-overlap')]:
                self.db.execute('INSERT INTO retained_blocks VALUES(?,?,?,?,?,?)',
                                (bucket, kind, 2, bucket, bucket + 1,
                                 json.dumps({'hr': [2, 150, 70, 80]})))
        self.assertEqual(self.report()['retained'], [
            dict(date='2024-07-10', streams=[
                dict(source='Bluetooth pulse', records=1, readings=0, mean=None)])])

    def test_recent_seven_archived_dates_only(self):
        for day in range(10):
            self.store.add(protocol.HR, bytes([0, 75]), MIDNIGHT - day * DAY)
        self.compact()
        dates = [entry['date'] for entry in self.report()['retained']]
        self.assertEqual(dates, [f'2024-07-{day:02}' for day in range(10, 3, -1)])
