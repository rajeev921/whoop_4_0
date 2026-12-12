from datetime import date
import math
from pathlib import Path
import struct
import tempfile
import unittest

import alarm4
import archive
import coach
import logbook
import protocol as p
import staging


class Coach(unittest.TestCase):
    def test_intervals(self):
        rows = [(i, [1000 + (10 if i%2 else -10)]) for i in range(75)]
        self.assertEqual(coach.intervals(rows), (20, None, 74))
        self.assertEqual(coach.intervals([(i*6, rr) for i,rr in rows]), (None,None,0))

    def test_respiration(self):
        a = [(k, 1000+60*math.sin(math.tau*k*.25)) for k in range(180)]
        b = [(k, 1000+60*math.sin(math.tau*k*.15)) for k in range(180)]
        self.assertEqual(coach.respiratory(a), 15)
        self.assertIsNone(coach.respiratory(a[:90]+b[90:]))
        self.assertIsNone(coach.respiratory([(k,1000) for k in range(180)]))

    def test_activity(self):
        rows = coach.block(0, [(i, kind, dict(hr=125 if kind=='realtime' else 110))
                               for i in range(90) for kind in ('history','motion','realtime')])
        session = dict(kg=30, reps=8, sets=3, minutes=20, effort=6)
        d = coach.training([rows], [session], coach.DEFAULT_ZONES)
        self.assertEqual((d['zones'],d['kg'],d['reps']), ([0,0,90,0,0,0],720,24))
        self.assertGreater(d['muscle'], 0)
        self.assertIsNone(coach.training([],[],coach.DEFAULT_ZONES)['cardio'])

    def test_optical_modulation(self):
        wave = [1000+100*math.sin(math.tau*15*i/(60*5.2015)) for i in range(315)]
        self.assertEqual(coach.modulation(wave), 15)
        self.assertIsNone(coach.modulation([200]*315))

    def test_stress(self):
        b = dict(seconds=250, hrv=60, hr=65, movement=5)
        rows = [dict(t=300*i, **b) for i in range(7)]
        rows[5].update(hr=100,hrv=20)
        rows[6]['movement'] = 300
        self.assertEqual(coach.stress_trace(rows,15), [[1200,1.0],[1500,3.0]])

    def test_recovery(self):
        d = dict(hrv=35,rhr=55,resp=15,sleep={'performance':75})
        self.assertEqual(coach.recovery(d, [d]*3), (50, []))
        self.assertIsNone(coach.recovery(d, [d]*2)[0])
        score, alerts = coach.recovery(dict(d,rhr=70,resp=21), [d]*3)
        self.assertEqual(len(alerts),2)
        self.assertLess(score,50)
        self.assertIsNone(coach.recovery(dict(d,resp=None),[d]*3)[0])

    def test_stages_sparse(self):
        self.assertFalse(staging.classify(0,3600,[(i,60) for i in range(20)]))
        samples = [(i, 68+2*math.cos(i/37)) for i in range(0,7200,5) if not 2400<=i<3000]
        stages = staging.classify(0,7200,samples)
        self.assertTrue(stages)
        self.assertTrue(all(b<=2400 or a>=3000 for a,b,k in stages))
        self.assertTrue(all(k in staging.LABELS for _,_,k in stages))

    def test_planned_night(self):
        d = date(2026,12,10)
        t = coach.stamp(d, '07:00')
        night = coach.sleep_summary(d, [], {}, {}, t)
        self.assertEqual(night['end']-night['start'],28800)
        self.assertIsNone(night['performance'])

    def test_summary(self):
        with tempfile.TemporaryDirectory() as folder:
            store = archive.Archive(Path(folder)/'db', 'demo')
            try:
                now = coach.stamp(date(2026,12,10), '15:00')
                s = coach.summary(store.db,now)
                self.assertEqual(len(s['week']),9)
                self.assertIsNone(s['today']['rhr'])
                for i in range(150):
                    store.add(p.HR,bytes([16,75,0,4]),now-150+i)
                store.db.commit()
                s = coach.summary(store.db,now)
                self.assertEqual(s['current']['pairs'],149)
                self.assertEqual(s['today']['training']['observed'],150)
                logbook.edit(store.db,dict(key='settings',rev=0,value={'maxHR':185}))
                logbook.edit(store.db,dict(key='2026-12-10',rev=0,value={'lean':82}))
                self.assertEqual(coach.summary(store.db,now)['today']['lean'],82)
            finally:
                store.close()


class Alarm(unittest.TestCase):
    def setUp(self):
        self.a = alarm4.Alarm()
        self.now = 1800000000
        self.target = self.now+600

    def reply(self, seq, code, body, result=1):
        self.a.receive(p.RESPONSE, p.frame(bytes([36,0,code,seq,result])+body), self.now)

    def test_explicit_and_idle_only(self):
        self.assertIsNone(self.a.poll(4, self.now, True))
        self.a.request(dict(action='set', when=self.target), self.now)
        self.assertIsNone(self.a.poll(4, self.now, False))
        self.assertEqual(self.a.poll(4, self.now, True), p.command(11,4))
        self.reply(3,11,bytes(11))
        self.assertIsNone(self.a.poll(4, self.now, True))
        self.reply(4,11,struct.pack('<I',self.now)+bytes(7))
        self.assertEqual(self.a.poll(5, self.now, True),
                         p.frame(bytes([35,5,66,1])+struct.pack('<I',self.target)+bytes(4)))
        self.reply(5,66,b'')
        self.assertEqual(self.a.poll(6,self.now,True),p.frame(bytes([35,6,67,1])))
        self.reply(6,67,struct.pack('<I',self.target))
        self.assertIn('read back',self.a.view()['status'])
        self.assertIsNone(self.a.poll(7, self.now, True))

    def test_bad_clock(self):
        self.a.request(dict(action='disable',when=None),self.now)
        self.a.poll(1,self.now,True)
        self.reply(1,11,bytes(11))
        self.assertFalse(self.a.view()['pending'])
        self.assertIsNone(self.a.poll(2,self.now,True))

    def test_disable(self):
        self.a.request(dict(action='disable',when=None),self.now)
        self.a.poll(1,self.now,True)
        self.reply(1,11,struct.pack('<I',self.now)+bytes(7))
        self.assertEqual(self.a.poll(2,self.now,True),p.frame(bytes([35,2,69,1])))
        self.a.disconnected()
        self.assertIsNone(self.a.poll(3,self.now,True))

    def test_expiry(self):
        self.a.request(dict(action='set',when=self.target),self.now)
        self.assertIsNone(self.a.poll(4, self.now+301, True))
        with self.assertRaises(ValueError):
            self.a.request(dict(action='set',when=self.now),self.now)
