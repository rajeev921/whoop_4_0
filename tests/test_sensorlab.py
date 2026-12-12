from contextlib import closing, redirect_stdout, redirect_stderr
import io
import asyncio
import csv
import hashlib
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import archive
import collector
import lab
import ownership
import patterns
import protocol as p
import sensorlab as sl
import strap_sim as sim


class Decoders(unittest.TestCase):
    def test_signed_extremes(self):
        body=bytearray(1924)
        body[0]=43
        body[38:50]=bytes.fromhex('000080d1 ffff7f03 ffffffaa')
        body[1710:1714]=bytes.fromhex('010000ee')
        kind,_,v,w=p.metrics(p.DATA,sim.envelope(body))
        self.assertEqual(kind,'optical')
        self.assertEqual(w['ppg'][:3],[-8388608,8388607,-1])
        self.assertEqual(w['aux'][:3],[209,3,170])
        self.assertEqual(w['ppg'][-1],1)
        self.assertEqual(len(w['ppg']),419)
        self.assertEqual(v['ppg_span'],16777215)

    def test_unknown_optical_variant(self):
        self.assertTrue(p.metrics(p.DATA,sim.envelope(bytes([43])+bytes(1922)))[0].startswith('raw-'))

    def test_imu(self):
        kind,_,v,w=p.metrics(p.DATA,sim.burst(0))
        self.assertEqual((kind,v['hr'],v['rr']),('motion',72,[833]))
        self.assertEqual(w['ax_counts'][0],0)
        self.assertEqual(len(w['wz_counts']),100)
        self.assertAlmostEqual(w['ay'][0],w['ay_counts'][0]/4096,6)

    def test_bad_pulse_does_not_destroy_motion(self):
        body=bytearray(sim.burst(0)[4:-4])
        body[18]=17
        _,_,v,w=p.metrics(p.DATA,sim.envelope(body))
        self.assertNotIn('hr',v)
        self.assertTrue(v['invalid_pulse_header'])
        self.assertEqual(len(w['ax_counts']),100)

    def test_realtime_sequence(self):
        for i in [0,2,5,253,254,255]:
            b=sim.envelope(struct.pack('<BBIHBBH',40,i,sim.BASE,0,66,1,909)+bytes(8))
            self.assertEqual(p.metrics(p.DATA,b)[2]['hr'],66)

    def test_v24(self):
        _,_,v,_=p.metrics(p.DATA,sim.historical(2,24))
        self.assertEqual((v['word80'],v['word82'],v['contact_raw']),(3073,3074,82))
        self.assertFalse(set(v)&{'quality','resp'})
        self.assertIsNone(v['contact'])

    def test_event_wide(self):
        self.assertEqual(p.metrics(p.EVENT,sim.envelope(struct.pack('<BBHII',48,0,513,10,0)))[2]['event'],513)

    def test_bad_layout(self):
        b=sim.envelope(sim.historical(0,24)[4:-5])
        self.assertNotEqual(p.metrics(p.DATA,b)[0],'history')


class Bench(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.out=Path(self.temp.name)
        self.stdout=redirect_stdout(io.StringIO())
        self.stdout.__enter__()

    def tearDown(self):
        self.stdout.__exit__(None,None,None)
        self.temp.cleanup()

    def sim(self,profile='full',chunk=17,seconds=4):
        with patch.object(collector,'bleak_api',side_effect=AssertionError('unexpected BLE call')):
            asyncio.run(sl.acquire(self.out,None,profile,seconds,'raw',chunk))
        return json.loads((self.out/'channels.json').read_text())

    def test_replay_equivalent(self):
        a=self.sim(chunk=2)
        dest=self.out/'replay'
        dest.mkdir()
        sl.replay(self.out/'capture.ndjson',dest)
        b=json.loads((dest/'channels.json').read_text())
        self.assertEqual(a,{**b,'mode':'full'})
        self.assertEqual(a['kinds']['optical'],4)
        self.assertEqual(a['samples']['ppg'][0]['a'][86],sim.waveform(86))
        with closing(archive.readonly(dest/'replay.sqlite')) as db:
            self.assertTrue(archive.info(db)['demo'])
            self.assertTrue(sl.verified_demo(db))
            self.assertEqual(lab.api(db,'/api/optical',dict(start=0,end=1),{}),None)
            self.assertEqual(lab.api(db,'/api/optical',dict(start=sim.BASE,end=sim.BASE+6),{})['wave']['ppg'][0],sim.waveform(419*3))

    def test_no_false_channels(self):
        a=self.sim('standard')
        self.assertFalse(a['samples'])
        self.assertEqual(set(a['kinds']),{'battery','standard'})
        self.assertTrue(all(not r['count'] for r in a['fields'] if r['key'] in ('temp','red','ppg','az')))

    def test_motion_only(self):
        a=self.sim('motion')
        self.assertIn('ax',a['samples'])
        self.assertNotIn('ppg',a['samples'])

    def test_v25(self):
        self.sim('v25')
        with closing(archive.readonly(self.out/'recording.sqlite')) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM packets WHERE kind='history' AND json_extract(vals,'$.hr') IS NOT NULL").fetchone()[0],0)

    def test_unknown_preserved(self):
        r=self.sim('unknown')
        self.assertTrue(r['unknown'])
        self.assertNotIn('ppg',r['samples'])
        with closing(archive.readonly(self.out/'recording.sqlite')) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM packets WHERE kind LIKE 'raw-%'").fetchone()[0],4)

    def test_damaged(self):
        with self.assertRaises(ValueError):
            self.sim('damaged')
        a=json.loads((self.out/'channels.json').read_text())
        self.assertEqual(a['kinds']['optical'],3)
        self.assertTrue(a['issues'])

    def test_truncated(self):
        a=self.sim('truncated')
        self.assertIn('partial-frame',str(a['issues']))
        with self.assertRaises(ValueError):
            sl.replay(self.out/'capture.ndjson',self.out)
        self.assertFalse((self.out/'replay.sqlite').exists())

    def test_silent_fails_closed(self):
        self.assertTrue(self.sim('silent')['issues'])

    def test_trace_tamper(self):
        self.sim()
        path=self.out/'capture.ndjson'
        path.write_text(path.read_text().replace('1767830400','1767830401',1))
        with self.assertRaises(ValueError):
            sl.replay(path,self.out)
        self.assertFalse((self.out/'replay.sqlite').exists())

    def test_wave_export(self):
        self.sim()
        with closing(archive.readonly(self.out/'recording.sqlite')) as db:
            sl.export_waves(db,self.out)
        for file,count in [('motion',400),('optical',1676)]:
            with (self.out/(file+'.csv')).open() as f:
                self.assertEqual(len(list(csv.DictReader(f))),count)

    def test_verified_fixture_respects_requested_cutoff(self):
        self.sim()
        with closing(archive.readonly(self.out/'recording.sqlite')) as db:
            with patch.object(collector, 'bleak_api', side_effect=AssertionError('unexpected BLE call')):
                self.assertTrue(sl.verified_demo(db))
                filtered = sl.observe(db, owned_since=sim.BASE+2)
                self.assertEqual(filtered['kinds']['motion'], 2)
                self.assertNotIn('history', filtered['kinds'])
                sl.export_waves(db, self.out, owned_since=sim.BASE+2)
        with (self.out/'motion.csv').open() as stream:
            self.assertEqual(len(list(csv.DictReader(stream))), 200)

    def test_changed_fixture_cannot_bypass_boundary(self):
        self.sim()
        with closing(archive.Archive(self.out/'recording.sqlite', 'demo')) as store:
            store.db.execute("UPDATE packets SET vals='{}' WHERE id=1")
            self.assertFalse(sl.verified_demo(store.db))
            with self.assertRaises(ValueError):
                sl.export_waves(store.db, self.out)
            self.assertFalse((self.out/'motion.csv').exists())

    def test_listen_and_cleanup(self):
        for raw in (False,True):
            store=archive.Archive(self.out/'stub.db','demo')
            fake=sim.Strap(seconds=3)
            args=SimpleNamespace(device='sim',scan_seconds=1,seconds=3,standard=False,raw=raw,listen=not raw,advance=False,action='live')
            try:
                asyncio.run(collector.collect(args,store,{},emulator=fake))
                if raw:
                    self.assertEqual(fake.commands[-2:],[(63,'00'),(3,'00')])
                else:
                    self.assertFalse(fake.commands)
            finally:
                store.close()

    def test_response_exclusion(self):
        tr=sl.Trace(self.out,True)
        b=sim.envelope(bytes([36,0,35,0,1])+b'private-example')
        tr.record(p.RESPONSE,b[:8],sim.BASE)
        tr.record(p.RESPONSE,b[8:],sim.BASE)
        tr.close()
        self.assertEqual(tr.rows,0)
        store=archive.Archive(self.out/'test.db','demo')
        try:
            self.assertEqual(store.add(p.RESPONSE,b),'omitted-response')
            self.assertEqual(archive.info(store.db)['counts'],{})
        finally:
            store.close()


class PrivateCapture(unittest.TestCase):
    since = sim.BASE - 3599

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.out = Path(work.name)
        self.store = archive.Archive(self.out/'session.sqlite', 'owned')
        self.addCleanup(self.store.close)
        self.store.since = ownership.begin(self.store.db, self.since)

    def raw(self, stamp):
        body = bytearray(sim.burst(0)[4:-4])
        body[1] = 10
        struct.pack_into('<I', body, 7, stamp)
        return sim.envelope(body)

    def mixed(self):
        return (sim.marker(1) + sim.historical(0, 24) + sim.historical(1, 77)
                + sim.historical(2, 24) + sim.historical(9999, 24)
                + sim.envelope(bytes([48, 0, 3]) + b'private-event')
                + sim.envelope(bytes([50, 0, 3]) + b'private-log') + sim.marker(2))

    def test_fragmented_preview_keeps_only_owned_history_and_no_trace_payloads(self):
        trace = sl.Trace(self.out, False, since=self.since)
        session = collector.Transfer(self.store, history=True, trace=trace)
        body = self.mixed()
        for i in range(0, len(body), 41):
            self.assertEqual(session.ingest(p.DATA, body[i:i+41], sim.BASE), [])
        trace.close()
        self.store.db.commit()
        self.assertIn('Preview', session.finished)
        self.assertEqual(self.store.db.execute('SELECT raw FROM packets').fetchall(),
                         [(sim.historical(2, 24),)])
        self.assertEqual(trace.rows, 0)
        self.assertEqual(len((self.out/'capture.ndjson').read_text().splitlines()), 2)
        out = self.out/'result.csv'
        lab.export(self.store.path, out)
        with out.open() as stream:
            data = list(csv.DictReader(stream))
        self.assertEqual([float(r['unix_seconds']) for r in data], [self.since+1])

    def test_live_filters_prestart_undated_and_unsolicited_history_before_tracing(self):
        trace = sl.Trace(self.out, False, since=self.since)
        session = collector.Transfer(self.store, trace=trace)
        kept = self.raw(self.since)
        raw = (self.raw(0) + self.raw(self.since-1) + sim.historical(2, 24) + kept
               + self.raw(self.since-1)[:67])
        session.ingest(p.DATA, raw[:90], sim.BASE)
        session.ingest(p.DATA, raw[90:], sim.BASE)
        session.ingest(p.HR, bytes([0, 69]), self.since-1)
        trace.close()
        self.assertEqual(self.store.db.execute('SELECT raw FROM packets').fetchall(), [(kept,)])
        rows = (self.out/'capture.ndjson').read_text().splitlines()
        self.assertEqual(len(rows), 3)
        self.assertEqual(json.loads(rows[1])[3], kept.hex())
        with redirect_stdout(io.StringIO()):
            sl.replay(self.out/'capture.ndjson', self.out, owned_since=self.since)
        with closing(archive.readonly(self.out/'replay.sqlite')) as db:
            self.assertEqual(db.execute('SELECT raw FROM packets').fetchall(), [(kept,)])

    def test_missing_start_prevents_real_preview(self):
        with patch.object(collector, 'bleak_api') as radio, self.assertRaises(ValueError):
            asyncio.run(sl.acquire(self.out, 'example', None, 2, 'history'))
        radio.assert_not_called()
        self.assertFalse((self.out/'recording.sqlite').exists())

    def test_real_history_only_probe_does_not_report_missing_measurements(self):
        class HistoryOnly(sim.Strap):
            async def write_gatt_char(self, ch, data, response):
                await super().write_gatt_char(ch, data, response)
                if data[6] == 22:
                    self.emit(p.DATA, sim.marker(1) + sim.historical(2, 24) + sim.marker(2))

        fake = HistoryOnly(mtu=12)
        with patch.object(collector, 'bleak_api', return_value=(fake, None)), \
                patch.object(collector, 'select_device', return_value='owned'), \
                redirect_stdout(io.StringIO()):
            asyncio.run(sl.acquire(self.out, 'owned', None, 2, 'history', owned_since=self.since))
        report = json.loads((self.out/'channels.json').read_text())
        self.assertEqual(report['records'], 0)
        self.assertEqual(report['kinds'], {'history': 1})
        self.assertEqual(report['issues'], [])
        self.assertEqual(len((self.out/'capture.ndjson').read_text().splitlines()), 2)

    def test_abbreviated_permissions_refused(self):
        argv = ['sensorlab.py', 'probe', '--device', 'owned', '--mode', 'history',
                '--owned', str(self.since), '--out', str(self.out/'probe')]
        with patch('sys.argv', argv), redirect_stderr(io.StringIO()), \
                patch.object(collector, 'bleak_api') as radio, self.assertRaises(SystemExit) as result:
            sl.main()
        self.assertEqual(result.exception.code, 2)
        radio.assert_not_called()
        self.assertFalse((self.out/'probe').exists())

    def test_standard_default_on_vendor_capable_strap(self):
        fake = sim.Strap(seconds=3)
        args = SimpleNamespace(action='live', raw=False, standard=False, seconds=3)
        asyncio.run(collector.collect(args, self.store, {}, emulator=fake))
        self.assertEqual(fake.commands, [])
        self.assertEqual(set(fake.callbacks), {p.HR, p.BATTERY})
        self.assertEqual(archive.info(self.store.db)['counts'], dict(standard=3, battery=1))

    def legacy_trace(self, simulation=False):
        payload = self.mixed()
        header = dict(format='strap-trace-1', simulation=simulation,
                      fixture=['standard', 1, 32] if simulation else None)
        parts = [header, [1, sim.BASE, p.DATA, payload[:40].hex()],
                 [2, sim.BASE, p.DATA, payload[40:].hex()]]
        body = ''.join(json.dumps(item)+'\n' for item in parts)
        trailer = dict(rows=2, sha256=hashlib.sha256(body.encode()).hexdigest(),
                       warnings=[['secret', 'legacy', 'sensitive']])
        path = self.out/'legacy.ndjson'
        path.write_text(body+json.dumps(trailer)+'\n')
        return path

    def test_real_legacy_replay_filters_history_and_untrusted_fields(self):
        path = self.legacy_trace()
        with self.assertRaises(ValueError):
            sl.replay(path, self.out)
        self.assertFalse((self.out/'replay.sqlite').exists())
        with redirect_stdout(io.StringIO()):
            sl.replay(path, self.out, owned_since=self.since)
        with closing(archive.readonly(self.out/'replay.sqlite')) as db:
            self.assertEqual(db.execute('SELECT raw FROM packets').fetchall(),
                             [(sim.historical(2, 24),)])
        self.assertNotIn('sensitive', (self.out/'channels.json').read_text())

    def test_spoofed_simulation_header_cannot_bypass_cutoff(self):
        path = self.legacy_trace(simulation=True)
        with self.assertRaises(ValueError):
            sl.replay(path, self.out)
        self.assertFalse((self.out/'replay.sqlite').exists())

    def test_legacy_export_checks_clock_and_requires_boundary(self):
        with closing(archive.Archive(self.out/'old.sqlite', 'owned')) as old:
            for stamp in (0, self.since-1, self.since):
                old.add(p.DATA, self.raw(stamp), sim.BASE)
            with self.assertRaises(ValueError):
                sl.export_waves(old.db, self.out)
            self.assertFalse((self.out/'motion.csv').exists())
            sl.export_waves(old.db, self.out, owned_since=self.since)
            self.assertEqual(sl.observe(old.db, owned_since=self.since)['packets'], 1)
            with (self.out/'motion.csv').open() as stream:
                self.assertEqual({int(row['device_seconds']) for row in csv.DictReader(stream)},
                                 {self.since})

    def test_legacy_demo_label_never_relaxes_either_boundary(self):
        with closing(archive.Archive(self.out/'legacy.sqlite', 'demo')) as old:
            for stamp in (self.since-1, self.since, self.since+1):
                old.add(p.DATA, self.raw(stamp), sim.BASE)
            self.assertFalse(sl.verified_demo(old.db))
            for operation in (lambda: sl.observe(old.db), lambda: sl.export_waves(old.db, self.out)):
                with self.assertRaises(ValueError):
                    operation()
            self.assertEqual(sl.observe(old.db, owned_since=self.since)['packets'], 2)
            old.db.execute("INSERT INTO meta VALUES('collect_since',?)", (str(self.since),))
            self.assertEqual(sl.observe(old.db)['packets'], 2)
            self.assertEqual(sl.observe(old.db, owned_since=self.since+1)['packets'], 1)
            sl.export_waves(old.db, self.out, owned_since=self.since-1)
        with (self.out/'motion.csv').open() as stream:
            self.assertEqual({int(r['device_seconds']) for r in csv.DictReader(stream)},
                             {self.since, self.since+1})
