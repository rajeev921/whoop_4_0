from contextlib import closing
from datetime import date
import asyncio
from argparse import Namespace
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from zoneinfo import ZoneInfo
import archive
import collector
import lab
import patterns
import phone
import protocol

ZONE=ZoneInfo('Europe/Berlin')
T=1700000100


def pulses(count=300,rate=60):
    return [(T+i,'standard',dict(hr=rate,rr=[1000+(-1)**i*10])) for i in range(count)]


class Bins(unittest.TestCase):
    def test_baseline(self):
        b=patterns.summarize(T,pulses(),ZONE)
        self.assertEqual((b[2],b[3],b[7],b[10]),(60,20,300,299))
        self.assertIsNone(b[4])

    def test_reject_short_run(self):
        b=patterns.summarize(T,pulses(80),ZONE)
        self.assertIsNone(b[3])
        self.assertIn('Short',b[-1])

    def test_gap(self):
        a=pulses()
        del a[45:49]
        b=patterns.summarize(T,a,ZONE)
        self.assertIsNone(b[3])
        self.assertIn('gap',b[-1])

    def test_artifact(self):
        a=pulses()
        a[5][2]['rr']=[1600]
        self.assertIn('Abrupt',patterns.summarize(T,a,ZONE)[-1])

    def test_duplicate_source(self):
        a=pulses()
        a+= [(T+i,'history',dict(hr=71)) for i in range(300)]
        b=patterns.summarize(T,a,ZONE)
        self.assertEqual((b[2],b[7],b[8]),(71,300,'history'))

    def test_off(self):
        a=pulses()
        a[140][2]['contact']=0
        b=patterns.summarize(T,a,ZONE)
        self.assertEqual((b[7],b[9],b[3]),(299,1,None))

    def test_motion_ignores_gap(self):
        a=[(T+i,'history',dict(gx=0,gy=0,gz=1 if i<40 else 0)) for i in range(100) if not 35<=i<45]
        self.assertEqual(patterns.summarize(T,a,ZONE)[4],0)

    def test_no_intervals(self):
        b=patterns.summarize(T,[(T,'history',dict(hr=62))],ZONE)
        self.assertIsNone(b[3])
        self.assertEqual(b[-1],'No intervals')


class Integration(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'data.sqlite'
        self.s=archive.Archive(self.path,'example')
        self.db=self.s.db

    def tearDown(self):
        self.s.close()
        self.temp.cleanup()

    def test_dst(self):
        self.assertEqual(patterns.daily(self.db,date(2026,3,29),ZONE)['length'],276)
        self.assertEqual(patterns.daily(self.db,date(2026,10,25),ZONE)['length'],300)

    def test_summary_from_standard_and_backfill(self):
        self.s.add(protocol.HR,bytes([0,72]),T)
        self.db.commit()
        self.assertEqual(patterns.build(self.db,1)['days'][0]['bins'][0][7],1)
        self.s.add(protocol.HR,bytes([0,74]),T+1)
        self.db.commit()
        row=patterns.build(self.db,1)['days'][0]['bins'][0]
        self.assertEqual((row[2],row[7]),(73,2))
        self.assertFalse(patterns.build(self.db,1,source='history')['days'][0]['bins'])

    def test_aggregate_demo(self):
        db=patterns.example()
        self.assertEqual(len(db['days']),28)
        self.assertTrue(db['demo'])
        self.assertTrue(all(len(b)==len(db['fields']) for d in db['days'] for b in d['bins']))

    def test_import_identity(self):
        path=Path(self.temp.name)/'journal.json'
        row=dict(date='2026-03-01',tag='Coffee',value=1)
        obj=dict(demo=False,identity='other',notes=[row])
        with patch('sys.argv',['lab.py','journal','--db',str(self.path),'--input',str(path)]):
            path.write_text(json.dumps(obj))
            with self.assertRaises(ValueError):
                lab.main()
            self.assertFalse(patterns.entries(self.db,'2000','2099'))
            obj['identity']=patterns.build(self.db,1)['identity']
            path.write_text(json.dumps(obj))
            lab.main()
            self.assertEqual(patterns.entries(self.db,'2000','2099'),[row])

    def test_notes(self):
        row={'date':'2026-03-01','tag':'Late meal','value':0}
        patterns.journal(self.db,[row])
        self.assertEqual(patterns.entries(self.db,'2000','2099'),[row])
        with self.assertRaises(ValueError):
            patterns.journal(self.db,[{**row,'value':1},{**row,'tag':'<script>'}])
        self.assertEqual(patterns.entries(self.db,'2000','2099'),[row])
        patterns.journal(self.db,[{**row,'value':-1}])
        self.assertEqual(patterns.entries(self.db,'2000','2099'),[])

    def test_offline_snapshot(self):
        out=Path(self.temp.name)/'day.html'
        data=patterns.build(self.db,1)
        data['notes']=[dict(tag='</script><script>danger')]
        patterns.snapshot(data,out)
        self.assertEqual(out.read_text().count('</script>'),1)
        with self.assertRaises(FileExistsError):
            patterns.snapshot(data,out)

    def test_http(self):
        http=lab.server(self.path,{},0,'key')
        threading.Thread(target=http.serve_forever,daemon=True).start()
        def q(url,body=None,key='key'):
            query=Request(f'http://127.0.0.1:{http.server_port}'+url,
                          data=json.dumps(body).encode() if body is not None else None,
                          headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
            with urlopen(query,timeout=5) as r:
                return r.read()
        try:
            self.assertIn(b'Personal patterns',q('/patterns'))
            row={'date':'2026-05-01','tag':'Walk','value':0}
            with self.assertRaises(HTTPError) as err:
                q('/api/journal',[row],key='wrong')
            self.assertEqual(err.exception.code,401)
            self.assertTrue(json.loads(q('/api/journal',[row]))['saved'])
            self.assertEqual(json.loads(q('/api/patterns?until=2026-05-02'))['notes'],[row])
            for path in ('/api/patterns?days=999','/api/patterns?source=other'):
                with self.assertRaises(HTTPError) as err:
                    q(path)
                self.assertEqual(err.exception.code,400)
        finally:
            http.shutdown()
            http.server_close()

    def test_phone_merge(self):
        path=Path(self.temp.name)/'session.json'
        data=dict(format='strap-phone-1',start=T*1000,
                  rows=[[T*1000,'10450004'],[T*1000+1000,'0044']])
        path.write_text(json.dumps(data))
        self.assertEqual(phone.merge(self.path,path),2)
        self.assertEqual(phone.merge(self.path,path),0)
        record=patterns.build(self.db,1,source='phone')['days'][0]['bins'][0]
        self.assertEqual((record[8],record[7],record[2]),('phone',2,68.5))
        self.assertEqual(next(lab.packets(self.db))['values']['rr'],[1000])

    def test_invalid_phone_rollback(self):
        path=Path(self.temp.name)/'session.json'
        path.write_text(json.dumps(dict(format='strap-phone-1',start=T*1000,
             rows=[[T*1000,'10450004'],[T*1000+1000,'1f']])))
        with self.assertRaises(ValueError):
            phone.merge(self.path,path)
        self.assertEqual(archive.info(self.db)['counts'],{})

    def test_watch(self):
        args=Namespace(action='watch',interval=1,advance=False)
        status={}
        with patch.object(collector,'collect',side_effect=ConnectionError('absent')) as c, \
             patch.object(asyncio,'sleep',side_effect=asyncio.CancelledError()) as pause:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(collector.watch(args,self.s,status))
            self.assertEqual(c.call_args.args[0].action,'sync')
            self.assertFalse(c.call_args.args[0].advance)
            self.assertEqual(pause.call_args.args[0],60)
            self.assertEqual(status['state'],'Awaiting strap')

    def test_watch_stops_on_bad_frame(self):
        args=Namespace(action='watch',interval=10,advance=True)
        with patch.object(collector,'collect',side_effect=ValueError('CRC error')):
            with self.assertRaises(ValueError):
                asyncio.run(collector.watch(args,self.s,{}))
