import datetime
import csv
import json
from pathlib import Path
import struct
import tempfile
import unittest

import archive
import evidence
import lab
import protocol as p
import sensorlab
import sleep_worker


def burst(version, index, stamp):
    raw = bytearray(1920 if version==10 else 1924)
    raw[:2] = bytes([43,version])
    struct.pack_into('<IIH',raw,3,index,int(stamp),int((stamp%1)*32768))
    if version == 11:
        raw[14:16] = bytes([50,4])
        raw[1289:1292] = bytes([50,2,200])
        for offset in (42,242,1317,1517):
            struct.pack_into('<50i',raw,offset-4,*range(-offset,-offset+50))
    return p.frame(raw)


class Evidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = archive.Archive(Path(tmp.name)/'demo','demo',compact=True)
        self.addCleanup(self.store.close)

    def test_no_intervals_do_not_imply_continuous_capture(self):
        t = 1700000000
        self.assertIsNone(evidence.paired(self.store.db, t)['gaps'])
        for version in (10, 11):
            self.store.add(p.DATA, burst(version, 1, t), t)
        report = evidence.paired(self.store.db, t)
        self.assertEqual(report['paired'], 1)
        self.assertIsNone(report['gaps'])

    def test_paired(self):
        for i in range(24):
            for v in (10,11):
                if v == 11 and i == 6:
                    continue
                stamp = 1700000000 + i*100/104
                self.store.add(p.DATA, burst(v,i,stamp),stamp+.2)
        stats=evidence.paired(self.store.db,1700000024)
        self.assertEqual(stats,dict(motion=24,optical=23,paired=23,gaps=1,motionHz=104,opticalHz=52))
        raw=burst(11,14,1700000001.25)
        _,_,vals,wave=p.metrics(p.DATA,raw)
        self.assertEqual([wave[k][0] for k in 'ABCD'],[-42,-242,-1317,-1517])
        self.assertEqual(vals['subticks'],8192)
        self.assertEqual(vals['record_index'],14)
        self.assertEqual(wave['ppg'],wave['A'])

    def test_transport(self):
        for v in [10,11]:
            s=p.Stream()
            raw=burst(v,1,1700000000)
            full=raw+bytes([3])*(1936-len(raw))
            packets=[]
            for i in range(0,len(full),244):
                packets.extend(s.feed(full[i:i+244]))
            self.assertEqual(packets,[raw])
            self.assertEqual((s.errors,s.tail_bytes,len(s.buf)),(0,1936-len(raw),0))
            corrupt=bytearray(full)
            corrupt[104]^=2
            self.assertFalse(s.feed(corrupt))
            self.assertGreater(s.errors,0)

    def test_night_pairs_require_same_tick_and_cover_both_edges(self):
        start = 1_700_000_100  # 900-second boundary
        db = self.store.db
        self.assertIsNone(evidence.night_coverage(db, start, start))
        lo, hi = start - 60, start + 120
        empty = evidence.night_coverage(db, lo, hi)
        self.assertEqual((empty['seconds'], empty['longestGap']), (0, 180))
        self.assertEqual(empty['gapStart'], lo)
        for i, t in enumerate([start-.3, start+.2, start+.6, start+1.1]):
            self.store.add(p.DATA, burst(10, i, t), t)
            self.store.add(p.DATA, burst(11, i, t if i != 3 else t+.01), t+.4)
        self.store.add(p.HR, bytes([0,72]), start+2)
        x = evidence.night_coverage(db, lo, hi)
        self.assertEqual((x['seconds'], x['total'], x['longestGap']), (2,180,119))
        self.assertEqual(x['gapStart'], start + 1)
        self.assertEqual(evidence.night_coverage(db, lo, start)['gapStart'], lo)
        self.assertIsNone(evidence.night_coverage(db, start, start + 1)['gapStart'])
        self.assertEqual(len(x['bins']), 48)
        self.assertTrue(all(0 <= v <= 100 for v in x['bins']))
        self.assertEqual(x, evidence.night_coverage(db, lo, hi))
        self.store.add(p.DATA, burst(11,3,start+1.1), start+5)
        self.assertEqual(evidence.night_coverage(db,lo,hi)['seconds'], 3)
        self.assertEqual(evidence.night_coverage(db, start+1, start+10)['longestGap'], 8)

    def test_night_empty_legacy_table(self):
        import sqlite3
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE packets(t REAL,kind TEXT)')
        self.assertIsNone(evidence.night_coverage(db, 100, 110))

    def test_rr_segments(self):
        data=[(n,{'rr':[1000]}) for n in range(35) if n != 12 and n != 13 and n != 14]
        start,beats=sleep_worker.longest(data)
        self.assertEqual((start,beats[-1]),(14,20))
        self.assertEqual(sleep_worker.longest([(1,{'rr':[800],'contact':0})]),(0,[]))

    def test_night(self):
        start=datetime.datetime(2026,12,11,22,tzinfo=sleep_worker.ZONE).timestamp()
        db=self.store.db
        for i in range(1801):
            self.store.add(p.HR,bytes([16,60,0,4]),start+i)
        out=sleep_worker.estimate(db,start+1810,lambda start,beats:['REM']*60)
        self.assertEqual(out['stages'],[[start+119,start+1649,'REM']])
        for i in range(61):
            self.store.add(p.HR,bytes([16,60,0,4]),start+2000+i)
        self.assertEqual(sleep_worker.estimate(db,start+2060,lambda a,b:[])['seconds'],1801)

    def test_wave_export(self):
        for v in (10,11):
            self.store.add(p.DATA, burst(v,75,1700000000.5),1700000001)
        rows=list(lab.sample_rows(self.store.db,1700000000,1700000002))
        self.assertEqual(len(rows),11)
        self.assertEqual({len(r) for r in rows},{108})
        self.assertEqual(rows[-1][2:9],[1700000000,16384,75,'optical','D',50,-1517])
        self.assertEqual(rows[-1][-1],'')

    def test_independent_optical_blocks(self):
        body = bytearray(burst(11, 0, 1700000000)[4:-4])
        for first, second, present in [(0, 50, 'CD'), (50, 0, 'AB'), (0, 0, ''), (51, 50, 'CD')]:
            with self.subTest(counts=(first, second)):
                body[14], body[1289] = first, second
                _, _, vals, wave = p.metrics(p.DATA, p.frame(body))
                self.assertEqual(''.join(k for k in 'ABCD' if wave[k]), present)
                self.assertEqual(wave['ppg'], wave['A'])
                self.assertEqual('ppg_span' in vals, 'A' in present)
                self.assertNotIn('aux', wave)
                for k in 'ABCD':
                    self.assertEqual('span_' + k in vals, k in present)

    def test_partial_optical_exports(self):
        body = bytearray(burst(11, 0, 1700000000)[4:-4])
        body[14] = 0
        self.store.add(p.DATA, p.frame(body), 1700000000)
        db = self.store.db
        rows = list(lab.sample_rows(db, 0, 2**32))[1:]
        self.assertEqual([r[6:9] for r in rows], [['C', 50, -1317], ['D', 50, -1517]])
        self.assertEqual(evidence.paired(db, 1700000001)['optical'], 0)
        with tempfile.TemporaryDirectory() as out:
            sensorlab.export_waves(db, Path(out), owned_since=1700000000)
            with (Path(out)/'optical.csv').open() as f:
                data = list(csv.DictReader(f))
        self.assertEqual(len(data), 50)
        self.assertEqual([data[0][k] for k in ['ppg_signed','stride_byte','A','B','C','D']],
                         ['', '', '', '', '-1317', '-1517'])

    def test_tail_sync_byte(self):
        raw=burst(10,1,1700000000)
        second=burst(11,2,1700000001)
        for suffix in (bytes([170])+bytes(7),second[:8]):
            s=p.Stream()
            full=raw+suffix
            packets=[]
            for i in range(0,len(full),244):
                packets.extend(s.feed(full[i:i+244]))
            self.assertEqual(packets,[raw])
            if suffix==second[:8]:
                self.assertEqual(s.feed(second[8:]),[second])
                self.assertEqual(s.tail_bytes,0)
            else:
                self.assertEqual(s.tail_bytes,8)
            self.assertEqual(s.errors,0)
