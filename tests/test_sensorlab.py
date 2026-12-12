from contextlib import closing, redirect_stdout
import io
import asyncio
import csv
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
