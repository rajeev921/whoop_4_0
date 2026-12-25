from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import urlopen, Request
from urllib.error import HTTPError
import json

import archive
import exchange
import lab
import logbook
import patterns
import protocol

DAY='2026-12-01'
BERLIN='Europe/Berlin'
APPLE="""<?xml version="1.0"?>
<!DOCTYPE HealthData [<!ELEMENT HealthData ANY>]>
<HealthData>
<Record type="HKQuantityTypeIdentifierBodyMass" unit="lb" startDate="2026-11-30 23:05:00 +0000" value="175"/>
<Record type="HKQuantityTypeIdentifierRespiratoryRate" unit="count/min" startDate="2026-12-01 09:00:00 +0100" value="13"/>
<Record type="HKQuantityTypeIdentifierStepCount" unit="count" value="456"/>
</HealthData>"""
TCX="""<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
<Activities><Activity Sport="Running"><Lap StartTime="2026-12-01T10:00:00Z"><TotalTimeSeconds>600</TotalTimeSeconds>
<DistanceMeters>1500</DistanceMeters><AverageHeartRateBpm><Value>120</Value></AverageHeartRateBpm>
<Track><Trackpoint><Position><LatitudeDegrees>46.3</LatitudeDegrees></Position></Trackpoint></Track></Lap>
<Lap StartTime="2026-12-01T10:10:00Z"><TotalTimeSeconds>300</TotalTimeSeconds>
<DistanceMeters>500</DistanceMeters><AverageHeartRateBpm><Value>150</Value></AverageHeartRateBpm></Lap>
</Activity></Activities></TrainingCenterDatabase>"""


class Studio(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'test.db'
        self.archive=archive.Archive(self.path,'example')
        self.db=self.archive.db
        self.xml=Path(self.temp.name)/'import.xml'

    def tearDown(self):
        self.archive.close()
        self.temp.cleanup()

    def put(self,key,value,rev=0):
        return logbook.edit(self.db,dict(key=key,value=value,rev=rev))

    def test_revision(self):
        self.assertEqual(self.put(DAY,dict(energy=3)),1)
        with self.assertRaises(logbook.Conflict):
            self.put(DAY,dict(energy=2))
        self.assertEqual(logbook.read(self.db)[DAY]['value']['energy'],3)
        self.assertEqual(self.put(DAY,{},1),2)

    def test_reject_invalid_entries(self):
        for v in [dict(awake=400,bed='22:00',wake='04:00'),dict(bed='11:11'),dict(steps=-1),
                  dict(energy=True),dict(weight=float('nan')),dict(unknown='a'),
                  dict(sessions=[dict(name='Run',minutes=40,effort=5,sets=3)])]:
            with self.assertRaises(ValueError):
                self.put(DAY,v)
        with self.assertRaises(ValueError):
            self.put('settings',dict(zone3=170))
        self.assertEqual(logbook.read(self.db),{})

    def test_exclusion(self):
        self.archive.add(protocol.HR,b'\0\x50',1700000000)
        self.db.commit()
        self.assertTrue(patterns.build(self.db,1)['days'][0]['bins'])
        self.put('settings',dict(first=DAY))
        self.assertTrue(patterns.build(self.db,1)['days'][0]['excluded'])
        self.assertEqual(archive.info(self.db)['counts'],{'standard':1})

    def test_apple_preview_scope_and_repeat(self):
        self.xml.write_text(APPLE)
        def run(apply):
            return exchange.import_file(self.db,self.xml,['weight'],apply,BERLIN)
        self.assertEqual(run(False)['recognized'],{'weight':1})
        self.assertFalse(patterns.build(self.db,1,until=DAY,tz=BERLIN)['external'])
        self.assertEqual(run(True)['inserted'],1)
        self.assertEqual(run(True)['inserted'],0)
        readings=patterns.build(self.db,1,until=DAY,tz=BERLIN)['external'][DAY]['readings']
        self.assertEqual(readings,[dict(key='weight',time='00:05',value=79.379)])

    def test_import_rollback(self):
        self.xml.write_text(APPLE.replace('count/min','badunit'))
        with self.assertRaises(ValueError):
            exchange.import_file(self.db,self.xml,['weight','breaths'],True)
        self.assertFalse(patterns.build(self.db,1,until=DAY,tz=BERLIN)['external'])

    def test_tcx(self):
        self.xml.write_text(TCX)
        self.assertEqual(exchange.import_file(self.db,self.xml,['workout'],True,BERLIN)['inserted'],1)
        e=patterns.build(self.db,1,until=DAY,tz=BERLIN)['external'][DAY]
        self.assertEqual(e['workouts'],[dict(time='11:00',laps=2,hr=130,sport='Running',seconds=900,km=2)])
        self.assertNotIn('Latitude',self.db.execute('SELECT payload FROM external').fetchone()[0])
        self.assertFalse(archive.info(self.db)['counts'])

    def test_reject_unexpected_xml(self):
        for file in ('<Unknown/>','<!ENTITY x "">'):
            self.xml.write_text(file)
            with self.assertRaises(ValueError):
                exchange.import_file(self.db,self.xml,['weight'],True)

    def test_signal_check(self):
        self.assertIsNone(patterns.check(self.db)['end'])
        for i in range(120):
            self.archive.add(protocol.HR,bytes([0,72]),1700000000+i)
            self.archive.add(protocol.HR,bytes([0,74]),1700000000+i)
        result=patterns.check(self.db)
        self.assertEqual(result['seconds'],120)
        self.assertEqual(result['median'],74)
        self.assertEqual(result['channels']['hr'],120)
        self.assertIsNone(patterns.check(self.db,1700000050)['median'])

    def test_api(self):
        http=lab.server(self.path,{},0,'key')
        threading.Thread(target=http.serve_forever,daemon=True).start()
        def get(p,value=None,key='key'):
            r=Request(f'http://127.0.0.1:{http.server_port}'+p,
                      data=json.dumps(value).encode() if value else None,
                      headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
            with urlopen(r,timeout=5) as f:
                return f.read()
        try:
            row=dict(key=DAY,rev=0,value=dict(note='</script><script>'))
            with self.assertRaises(HTTPError) as err:
                get('/api/logbook',row,'wrong')
            self.assertEqual(err.exception.code,401)
            self.assertTrue(json.loads(get('/api/logbook',row))['saved'])
            with self.assertRaises(HTTPError) as err:
                get('/api/logbook',row)
            self.assertEqual(err.exception.code,409)
            self.assertEqual(json.loads(get('/api/logbook'))[DAY]['value'],row['value'])
            page=get('/patterns')
            self.assertNotIn(b'/*INSIGHTS*/',page)
            self.assertIn(b'function scorecard()',page)
            target=Path(self.temp.name)/'snapshot.html'
            patterns.snapshot(patterns.build(self.db,1,until=DAY,tz=BERLIN),target)
            self.assertNotIn(row['value']['note'],target.read_text())
        finally:
            http.shutdown()
            http.server_close()
