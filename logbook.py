"""Personal inputs live separately from measurements. Optimistic, per-key writes."""
from datetime import date
import json
import math
import re

RANGES = dict(steps=(0,200000), weight=(1,600), lean=(1,100), oxy=(1,100), systolic=(1,400),
              diastolic=(1,300), breaths=(1,100), vo2=(1,150), nap=(0,720),
              mood=(1,5), stress=(1,5), energy=(1,5), awake=(0,1440),
              water=(0,30000), calories=(0,30000), protein=(0,1000), cycle=(1,365))
PREFS = dict(restGoal=(240,840), weekly=(5,4000), movement=(1,24), maxHR=(80,245),
             zone1=(30,245), zone2=(31,246), zone3=(32,247),
             zone4=(33,248), zone5=(34,249), quiet=(1,1000))
SESSIONS = dict(minutes=(1,1440), effort=(1,10), km=(0,2000),
                sets=(1,1000), reps=(1,1000), kg=(0,1500))


def valid_date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat()!=value:
        raise ValueError('Use YYYY-MM-DD')


def check(data, ranges, extra):
    if not isinstance(data,dict) or data.keys()-ranges.keys()-set(extra):
        raise ValueError('Unknown fields')
    for key,v in data.items():
        if key in ranges:
            low,high=ranges[key]
            if type(v) not in (int,float) or not low<=v<=high or not math.isfinite(v):
                raise ValueError('Out of range')
        elif key in ('bed','wake','alarm','start'):
            if not isinstance(v,str) or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',v):
                raise ValueError('Expected HH:MM')


def validate(key, data):
    if key=='settings':
        check(data,PREFS,('alarm','first'))
        if 'first' in data:
            valid_date(data['first'])
        levels=[data.get('zone'+str(i+1),n) for i,n in enumerate((100,120,140,160,180))]
        if any(a>=b for a,b in zip(levels,levels[1:])):
            raise ValueError('Zones must increase')
        return
    valid_date(key)
    check(data,RANGES,('sessions','bed','wake','note'))
    if ('bed' in data)!=('wake' in data) or ('bed' in data and data['bed']==data['wake']):
        raise ValueError('Use a complete rest interval')
    if data.get('awake'):
        def minutes(x):
            return int(x[:2])*60+int(x[3:])
        if 'bed' not in data or data['awake']>(minutes(data['wake'])-minutes(data['bed']))%1440:
            raise ValueError('Check awake time')
    note=data.get('note','')
    if not isinstance(note,str) or len(note)>500:
        raise ValueError('Note too long')
    sessions=data.get('sessions',[])
    if not isinstance(sessions,list) or len(sessions)>64:
        raise ValueError('Invalid sessions')
    for session in sessions:
        check(session,SESSIONS,('name','start'))
        if not {'name','minutes','effort'}<=session.keys():
            raise ValueError('Incomplete session')
        name=session['name']
        if not isinstance(name,str) or not 1<=len(name.strip())<=60:
            raise ValueError('Invalid exercise')
        if len({'kg','reps','sets'}&session.keys()) not in (0,3):
            raise ValueError('Complete the strength fields')


class Conflict(ValueError):
    pass


def edit(db, row):
    if not isinstance(row,dict) or set(row)!={'key','rev','value'}:
        raise ValueError('Invalid input')
    key,rev,data=(row[k] for k in ('key','rev','value'))
    validate(key,data)
    if type(rev)!=int or not 0<=rev<2**62:
        raise ValueError('Invalid revision')
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS logbook(
                     k TEXT PRIMARY KEY, rev INTEGER NOT NULL, v TEXT NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO logbook VALUES (?,0,'{}')",(key,))
        cur=db.execute('UPDATE logbook SET rev=rev+1,v=? WHERE k=? AND rev=?',
                       (json.dumps(data,allow_nan=False),key,rev))
        if cur.rowcount!=1:
            raise Conflict('Refresh the logbook first')
    return rev+1


def read(db, start='0000', end='9999'):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='logbook' AND type='table'").fetchone():
        return {}
    return {k:dict(rev=r,value=json.loads(v)) for k,r,v in db.execute(
        "SELECT k,rev,v FROM logbook WHERE k='settings' OR k BETWEEN ? AND ?",(start,end))}


def simulated(days):
    book={}
    for i,d in enumerate(days):
        sessions=[]
        if i%3!=1:
            sessions=[dict(name='Run',start='17:00',minutes=40,effort=6,km=round(6.1+i%4*.3,1))]
        else:
            sessions=[dict(name='Squat',start='16:00',minutes=15,effort=5,sets=4,reps=8,kg=50+i//7*2)]
        book[d['date']]=dict(rev=1,value=dict(sessions=sessions,energy=(i+1)%3+3,
            stress=i%4+1,steps=6800+i%6*950,weight=73.2+(i%7)/10,nap=20 if i%6==0 else 0))
    return book
