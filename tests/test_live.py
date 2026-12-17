import json
from pathlib import Path
import struct
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import archive
import continuous
import lab
import live
import logbook
import monitor
import patterns
import protocol as p
import strap_sim as sim


def power(level, voltage=3971, charging=0):
    data = bytearray(32)
    data[0] = 48
    data[2] = 3
    struct.pack_into('<H2xH', data, 13, round(level * 10), voltage)
    data[22] = charging
    return sim.envelope(data)


class Live(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = archive.Archive(Path(self.tmp.name) / 'db', 'demo', compact=True)
        self.db = self.store.db
        self.r = continuous.Recorder(self.store, 'demo', {}, raw=True)
        self.r.streams = {c: p.Stream() for c in p.NOTIFY}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_monitor_uses_saved_zone_thresholds(self):
        logbook.edit(self.db, dict(key='settings', rev=0, value={'zone1': 90}))
        data = lab.api(self.db, '/api/monitor', {}, {})
        self.assertEqual(data['thresholds'], [90, 120, 140, 160, 180])
        self.assertEqual(data['thresholds'], lab.api(self.db, '/api/coach', {}, {})['thresholds'])

    def test_power(self):
        self.r.persist(p.EVENT, power(19.2, charging=1), 100)
        self.r.persist(p.BATTERY, bytes([100]), 105)
        s = monitor.overview(self.db, {}, now=110)
        self.assertEqual(s['battery']['points'], [[100, 19.2]])
        self.assertEqual(s['power']['event']['voltage_mv'], 3971)
        self.assertTrue(s['power']['charging'])
        self.assertTrue(s['power']['conflict'])
        self.assertIn('low charge', self.r.raw_blocked(True, 4*continuous.GB,
                                                       time.monotonic(), True))
        self.assertIsNone(s['power']['discharge'])

    def test_old_packets(self):
        self.store.add(p.EVENT, power(34.1), 100)
        self.db.execute("""UPDATE packets SET vals='{"event":3}'""")
        self.assertEqual(monitor.power_summary(self.db, 300)[1]['level'], 34.1)
        self.assertTrue(monitor.power_summary(self.db, 300)[0]['stale'])
        self.assertEqual(self.db.execute("SELECT vals FROM packets").fetchone()[0], '{"event":3}')
        for bad in (power(101), power(22, 111), sim.envelope(bytes([48, 0, 3]))):
            self.assertNotIn('strap_charge', p.metrics(p.EVENT, bad)[2])

    def test_discharge(self):
        for i in range(49):
            self.store.add(p.EVENT, power(90 - .2*i), 300*i)
        self.assertEqual(monitor.power_summary(self.db, 14400)[0]['discharge'], 2.4)
        self.store.add(p.EVENT, power(79), 15000)
        self.assertIsNone(monitor.power_summary(self.db, 15000)[0]['discharge'])

    def test_reply(self):
        self.r.battery_seq = 7
        self.r.reply_deadline = time.monotonic() + 10
        for seq, result in [(6, 1), (7, 0), (7, 1), (7, 1)]:
            self.r.persist(p.RESPONSE, sim.envelope(bytes([36, 0, 26, seq, result, 144, 1])), 100)
        self.assertEqual(self.r.feed.seq, 1)
        self.assertEqual(monitor.power_summary(self.db, 105)[1]['level'], 40)

    def test_motion(self):
        rows = [(i, 'motion', dict(ax=i % 2, ay=0, az=1)) for i in range(300)]
        summary = lambda a: patterns.summarize(0, a, ZoneInfo('Europe/Berlin'))[4]
        self.assertEqual(summary(rows), 1000)
        self.assertIsNone(summary(rows[::2]))
        self.assertIsNone(summary(rows[:240]))
        self.assertIsNone(summary(rows + [(i, 'standard', dict(contact=0)) for i in range(80)]))

    def test_no_history(self):
        for raw in [sim.historical(1, 24), sim.marker(1), sim.envelope(bytes([36, 1, 35]))]:
            self.r.persist(p.RESPONSE if raw[4] == 36 else p.DATA, raw, 10)
        self.assertEqual(self.r.feed.seq, 0)
        self.assertEqual(archive.info(self.db)['counts'], {})

    def test_cursor(self):
        feed = live.Feed()
        self.assertEqual(feed.read(-1)['rows'], [])
        for i in range(135):
            feed.publish(i, 'standard', {'hr': 75}, {})
        update = feed.read(3)
        self.assertEqual(len(update['rows']), 128)
        self.assertEqual(update['missed'], 4)
        self.assertEqual(feed.read(135, timeout=0)['rows'], [])
        self.assertEqual(feed.read(134)['rows'][0]['seq'], 135)
        with self.assertRaises(ValueError):
            feed.read(-2)

    def test_preview_before_commit(self):
        self.r.persist(p.HR, bytes([0, 70]), time.time())
        self.assertTrue(self.db.in_transaction)
        server = lab.server(self.store.path, {'station': True}, 0, 'local-secret', feed=self.r.feed)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for path in ('live', 'portable'):
                url = f'http://127.0.0.1:{server.server_port}/api/{path}'
                with self.assertRaises(HTTPError) as error:
                    urlopen(url)
                self.assertEqual(error.exception.code, 401)
                error.exception.close()
                with urlopen(Request(url, headers={'Authorization': 'Bearer local-secret'})) as r:
                    body = r.read()
                self.assertNotIn(b'local-secret', body)
                if path == 'live':
                    self.assertEqual(json.loads(body)['rows'][0]['values']['hr'], 70)
                    self.db.commit()
                else:
                    self.assertNotIn(b'/*PORTABLE*/null', body)
                    self.assertIn(b'Snapshot', body)
        finally:
            server.shutdown()
            server.server_close()
