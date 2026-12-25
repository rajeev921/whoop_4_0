"""Narrow import of user-selected Apple Health records and TCX lap totals.
No routes, metadata, device IDs or unrelated health records are persisted.
"""
from datetime import datetime
import hashlib
import json
import math
import re
from pathlib import Path
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo
import logbook
import localzone
import ownership

APPLE={
    'BodyMass':('weight',{'kg':1,'lb':0.45359237}),
    'RespiratoryRate':('breaths',{'count/min':1}),
    'VO2Max':('vo2',{'mL/min·kg':1,'mL/kg/min':1,'ml/kg/min':1}),
    'BloodPressureSystolic':('systolic',{'mmHg':1}),
    'BloodPressureDiastolic':('diastolic',{'mmHg':1}),
}


def local(tag):
    return tag.rsplit('}',1)[-1]


def child(e, name, default=None):
    return next((x for x in e if local(x.tag)==name),default)


def numeric(e, name):
    node=child(e,name)
    if node is None:
        return None
    v=float(node.text)
    if not math.isfinite(v) or v<0:
        raise ValueError('Invalid lap value')
    return v


def timestamp(text):
    text=text.replace('Z','+00:00').replace(' +','+').replace(' -','-')
    t=datetime.fromisoformat(re.sub(r'([+-]\d{2})(\d{2})$',r'\1:\2',text))
    if t.tzinfo is None:
        raise ValueError('Missing timezone')
    return int(t.timestamp())


def record(attrs, chosen):
    typ=attrs.get('type','').removeprefix('HKQuantityTypeIdentifier')
    if typ not in APPLE:
        return
    k,units=APPLE[typ]
    if k not in chosen:
        return
    if attrs.get('unit') not in units:
        raise ValueError('Unsupported units for '+typ)
    t=timestamp(attrs['startDate'])
    val=round(float(attrs['value'])*units[attrs['unit']],3)
    logbook.validate('2026-01-01',{k:val})
    return t,k,val


def activity(elem):
    laps=[lap for lap in elem if local(lap.tag)=='Lap']
    if not laps:
        raise ValueError('Expected TCX lap totals')
    when=timestamp(laps[0].attrib['StartTime'])
    sport=elem.get('Sport','Other')
    if sport not in ('Running','Biking','Other','Walking','Swimming'):
        sport='Other'
    duration=meters=weighted=covered=0
    for lap in laps:
        sec=numeric(lap,'TotalTimeSeconds')
        dist=numeric(lap,'DistanceMeters')
        if not sec or dist is None:
            raise ValueError('TCX requires distance and time for each lap')
        duration+=sec
        meters+=dist
        hrnode=child(lap,'AverageHeartRateBpm')
        hr=numeric(hrnode,'Value') if hrnode is not None else None
        if hr and 0<hr<300:
            weighted+=hr*sec
            covered+=sec
    if duration>7*86400 or meters>1e7:
        raise ValueError('Activity outside supported limits')
    return when,'workout',dict(sport=sport,seconds=round(duration,2),km=round(meters/1000,3),
        laps=len(laps),hr=round(weighted/covered,1) if covered==duration else None)


def parse(path, chosen):
    # Trusted personal exports only. Disallow custom entities, including across chunk boundaries.
    with Path(path).open('rb') as f:
        last=b''
        for chunk in iter(lambda:f.read(65536),b''):
            if b'\0' in chunk or b'<!ENTITY' in last+chunk:
                raise ValueError('Use UTF-8 XML without custom entities')
            last=chunk[-16:]
        f.seek(0)
        stack=[]
        for event,elem in ET.iterparse(f,events=('start','end')):
            name=local(elem.tag)
            if event=='start':
                if not stack:
                    root=name
                    if root not in ('HealthData','TrainingCenterDatabase'):
                        raise ValueError('Expected Apple Health or TCX')
                stack.append(elem)
                continue
            stack.pop()
            if root=='HealthData' and name=='Record':
                item=record(elem.attrib,chosen)
                if item:
                    yield item
            elif root=='TrainingCenterDatabase' and name=='Activity' and 'workout' in chosen:
                yield activity(elem)
            if stack and (root=='HealthData' or name in ('Trackpoint','Track','Activity')):
                stack[-1].remove(elem)
                elem.clear()


def import_file(db, path, chosen, apply=False, tz=None):
    if not chosen or set(chosen)-{'weight','breaths','vo2','systolic','diastolic','workout'}:
        raise ValueError('Select supported fields')
    zone=ZoneInfo(tz) if tz else localzone.ZONE
    counts={}
    added=0
    if db.execute("SELECT v FROM meta WHERE k='device'").fetchone()[0]=='demo':
        raise ValueError('Select your existing personal database')
    with db:
        if apply:
            db.execute("""CREATE TABLE IF NOT EXISTS external(
                fingerprint TEXT PRIMARY KEY, t INTEGER NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL)""")
            db.execute('CREATE INDEX IF NOT EXISTS byexternal ON external(t)')
        since = ownership.cutoff(db)
        for stamp,key,value in parse(path,chosen):
            if since and stamp < since:
                continue
            day=datetime.fromtimestamp(stamp,zone).date()
            if not 2000<=day.year<=2100:
                raise ValueError('Check source dates')
            counts[key]=counts.get(key,0)+1
            if apply:
                encoded=json.dumps(value,sort_keys=True,allow_nan=False)
                uid=hashlib.sha256(f'{stamp}/{key}/{encoded}'.encode()).hexdigest()
                added+=db.execute('INSERT OR IGNORE INTO external VALUES(?,?,?,?)',
                                  (uid,stamp,key,encoded)).rowcount
    return dict(preview=not apply,recognized=counts,inserted=added)


def read(db, start, end, zone, first):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='external' AND type='table'").fetchone():
        return {}
    rows={}
    for stamp,key,raw in db.execute('SELECT t,kind,payload FROM external WHERE t>=? AND t<? ORDER BY t',(start,end)):
        when=datetime.fromtimestamp(stamp,zone)
        d=when.date().isoformat()
        if d<first:
            continue
        data=rows.setdefault(d,{'workouts':[],'readings':[]})
        v=json.loads(raw)
        if key=='workout':
            data['workouts'].append(dict(**v,time=when.strftime('%H:%M')))
        else:
            data['readings'].append(dict(key=key,time=when.strftime('%H:%M'),value=v))
    return rows
