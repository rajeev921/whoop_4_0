"""Five-minute summaries for one device. Each bucket is independent; keep holes."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json
import localzone
import logbook
import exchange
import math
from pathlib import Path
import random
import re
import hashlib
import threading
from collections import OrderedDict
import statistics as stat
import time
from zoneinfo import ZoneInfo

FIELDS = 't slot hr rmssd motion temp green seconds source off rrPairs reason'.split()
TZ = localzone.local_name()
SOURCES = ('history', 'standard', 'realtime', 'phone', 'motion')
VECTORS = ('gx','gy','gz')
EMPTY = (None, None, None)


def med(xs, places=1):
    return round(stat.median(xs), places) if xs else None


def rr_window(observations):
    """Reject short/gappy or irregularly sampled windows, never bridge missing RR."""
    if not observations:
        return None, 0, 'No intervals'
    intervals = []
    previous = None
    for t, rr in observations:
        if previous is not None and t - previous > 3:
            return None, 0, 'Interval gap'
        previous = t
        for x in rr:
            if not 300 <= x <= 2000:
                return None, 0, 'Interval outside filter'
            intervals.append(x)
    if len(intervals) < 150 or observations[-1][0]-observations[0][0] < 270:
        return None, 0, 'Short interval run'
    if not 270000 <= sum(intervals) <= 330000:
        return None, 0, 'Incomplete beat timing'
    diffs = [b-a for a,b in zip(intervals, intervals[1:])]
    if any(abs(d) > 0.25*a for d,a in zip(diffs,intervals)):
        return None, 0, 'Abrupt interval change'
    return round(math.sqrt(stat.mean(d*d for d in diffs)),1), len(diffs), ''


def summarize(start, rows, zone):
    dt = datetime.fromtimestamp(start, zone)
    sources = defaultdict(dict)
    off = set()
    vectors = {'history': {}, 'motion': {}}
    temperatures = []
    optical = []
    for t, kind, v in rows:
        sec = int(t)
        if v.get('contact') == 0:
            off.add(sec)
            continue
        if kind in vectors:
            keys = VECTORS if kind == 'history' else ('ax', 'ay', 'az')
            vector = tuple(v.get(k) for k in keys)
            if None not in vector:
                vectors[kind][sec] = vector
        if kind == 'history':
            if 'temp' in v:
                temperatures.append(v['temp'])
            if 'green' in v:
                optical.append(v['green'])
        if kind in SOURCES and (v.get('hr') or v.get('rr')):
            # Keep one record per source per epoch second.
            sources[kind][sec] = v
    def changes(samples):
        return [math.dist(vec, samples[t-1]) * 1000 for t, vec in samples.items()
                if t-1 in samples and t not in off and t-1 not in off]

    historical = changes(vectors['history'])
    live = changes(vectors['motion'])
    # Keep one source per bin. Sparse live bursts cannot establish stillness.
    motion = live if len(live) >= 240 and len(live) > len(historical) else historical

    def choose(s):
        return sum(1 for sec, v in sources[s].items() if sec not in off and v.get('hr'))
    src = max(SOURCES, key=choose)
    hr = [v['hr'] for sec,v in sources[src].items() if sec not in off and v.get('hr')]
    rr = [(sec,v['rr']) for sec,v in sources[src].items() if sec not in off and v.get('rr')]
    rmssd,pairs,reason = rr_window(rr)
    if off:
        rmssd,pairs,reason = None,0,'Contact break'
    return [start, dt.hour*12 + dt.minute//5, med(hr), rmssd,
            med(motion) if len(motion)>=30 else None, med(temperatures), med(optical),
            len(hr), src if hr else '', len(off), pairs, reason]


_cache=OrderedDict()
_guard=threading.Lock()


def daily(db, day, zone, source='auto'):
    """Bound memory to a five-minute bin. Dates that change clocks retain both folds."""
    begin = int(datetime.combine(day, datetime.min.time(), zone).timestamp())
    end = int(datetime.combine(day+timedelta(days=1), datetime.min.time(), zone).timestamp())
    # Only cache completed days in append-only archives. Late backfill changes max(id).
    path=db.execute("PRAGMA database_list").fetchone()[2]
    cacheable=path and end<time.time()
    if cacheable:
        fingerprint=db.execute("SELECT count(*),max(id) FROM packets WHERE t>=? AND t<?",(begin,end)).fetchone()
        key=(path,Path(path).stat().st_ino,begin,end,source,fingerprint)
        with _guard:
            if key in _cache:
                return _cache[key]
    bins = []
    prev = None
    rows = []
    stmt = """SELECT t,kind,vals FROM packets WHERE t>=? AND t<?
              AND kind IN ('history','standard','realtime','phone','motion') ORDER BY t,id"""
    for t, kind, value in db.execute(stmt,(begin,end)):
        if source != 'auto' and source != kind:
            continue
        start = int(t)//300*300
        if prev is not None and start != prev:
            bins.append(summarize(prev,rows,zone))
            rows = []
        prev = start
        rows.append((t,kind,json.loads(value)))
    if rows:
        bins.append(summarize(prev,rows,zone))
    result=dict(date=day.isoformat(), length=(end-begin)//300, bins=bins)
    if cacheable:
        with _guard:
            _cache[key]=result
            if len(_cache)>100:
                _cache.popitem(last=False)
    return result


def validate_entry(entry):
    if not isinstance(entry,dict):
        raise ValueError('Invalid entry')
    day=entry.get('date','')
    tag=entry.get('tag','')
    state=entry.get('value')
    if not isinstance(day,str) or date.fromisoformat(day).isoformat()!=day:
        raise ValueError('Use YYYY-MM-DD')
    if not isinstance(tag,str) or not re.fullmatch(r'[\w][\w .()/+-]{0,39}',tag):
        raise ValueError('Use a short plain-text label')
    if type(state) is not int or state not in (0,1,-1):
        raise ValueError('Use yes=1, no=0 or unknown=-1')
    return day,tag,state


def journal(db, entries):
    if not isinstance(entries,list) or len(entries)>5000:
        raise ValueError('Invalid journal batch')
    parsed=[validate_entry(e) for e in entries]
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS notes(
            day TEXT, tag TEXT, state INTEGER, PRIMARY KEY(day,tag))""")
        for day,tag,state in parsed:
            if state==-1:
                db.execute("DELETE FROM notes WHERE day=? AND tag=?",(day,tag))
            else:
                db.execute("INSERT OR REPLACE INTO notes VALUES(?,?,?)",(day,tag,state))


def entries(db, start, end):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='notes'").fetchone():
        return []
    return [dict(date=d,tag=k,value=v) for d,k,v in db.execute(
        'SELECT day,tag,state FROM notes WHERE day BETWEEN ? AND ? ORDER BY day,tag',(start,end))]


def archive_key(db):
    signature=db.execute("SELECT v FROM meta WHERE k='device'").fetchone()[0]
    return hashlib.sha256(('journal/'+signature).encode()).hexdigest()[:16]


def build(db, days=28, tz=TZ, source='auto', until=None):
    if source not in (*SOURCES,'auto') or not 1<=days<=90:
        raise ValueError('Select 1–90 days and a known source')
    zone=ZoneInfo(tz)
    latest=db.execute("""SELECT max(t) FROM packets WHERE kind IN
        ('history','standard','realtime','phone','motion')""").fetchone()[0]
    end=date.fromisoformat(until) if until else datetime.fromtimestamp(latest or time.time(),zone).date()
    if not 2000 <= end.year <= 2100:
        raise ValueError('Date outside supported range')
    dates=[end-timedelta(days=i) for i in reversed(range(days))]
    demo=db.execute("SELECT v FROM meta WHERE k='device'").fetchone()[0]=='demo'
    identity=archive_key(db)
    book=logbook.read(db,dates[0].isoformat(),end.isoformat())
    first=book.get('settings',{}).get('value',{}).get('first','0000')
    lo=datetime.combine(dates[0],datetime.min.time(),zone).timestamp()
    hi=datetime.combine(end+timedelta(days=1),datetime.min.time(),zone).timestamp()
    extra=exchange.read(db,lo,hi,zone,first)
    return dict(external=extra,book=book,demo=demo,identity=identity,zone=tz,fields=FIELDS,source=source,
                days=[daily(db,d,zone,source) if d.isoformat()>=first else
                      dict(date=d.isoformat(),length=288,bins=[],excluded=True) for d in dates],
                notes=entries(db,dates[0].isoformat(),end.isoformat()))


@lru_cache(maxsize=1)
def example(count=28):
    """Deterministic example of aggregated data, never inserted into a personal archive."""
    rnd=random.Random(44)
    zone=ZoneInfo(TZ)
    start=date(2026,12,6)-timedelta(days=count-1)
    days=[]
    notes=[]
    late=False
    for i in range(count):
        d=start+timedelta(days=i)
        day=d.isoformat()
        t=int(datetime.combine(d,datetime.min.time(),zone).timestamp())
        prev=late
        late=(i%2==1)
        workout=i%3!=1
        for k,v in [('Late dinner',late),('Training',workout),('Afternoon coffee',i%5<2)]:
            if not (i==8 and k=='Late dinner'):
                notes.append(dict(date=day,tag=k,value=int(v)))
        bins=[]
        shift=rnd.gauss(0,1.3)
        peak=206+rnd.randint(-8,8)
        wake=84+rnd.randint(-5,7)
        for j in range(288):
            if (i%6==0 and 123<=j<140) or (i==15 and 0<=j<100) or (i==count-1 and 144<=j<150) or rnd.random()<.006:
                continue
            quiet=j<wake or j>276
            m=4+rnd.random()*7 if quiet else 20+rnd.random()*26
            pulse=0
            for at,n,high in [(wake+9,5,64),(153,6,78),(peak,9 if workout else 4,145 if workout else 65)]:
                if at<=j<at+n:
                    m=high+rnd.uniform(4,23)
                    pulse=high*.45
                if 0<=j-at-n<7:
                    m=12+rnd.random()*10
                    pulse=high*.30*math.exp(-(j-at-n)/2.3)
            extra=(7 if prev and j<80 else 0)+(11 if i==count-1 and 116<=j<=124 else 0)
            hr=(54 if quiet else 68)+shift+3*math.sin(j/16)+pulse+extra+rnd.gauss(0,1.55)
            loss=(j in range(132,135) and i%3==0)
            sec=95 if loss else rnd.randint(284,300)
            ok=not loss and m<55 and rnd.random()>.12
            var=max(13,50-(hr-55)*.6+rnd.gauss(0,3)) if ok else None
            bins.append([t+j*300,j,round(hr,1),round(var,1) if ok else None,round(m,1),
                         round(1450+22*math.cos(j/50)+rnd.gauss(0,3)),round(4350+rnd.gauss(0,100)),sec,
                         'history',170 if loss else 0,round(hr*5) if ok else 0,
                         '' if ok else ('Contact break' if loss else 'Interval gap')])
        days.append(dict(date=day,length=288,bins=bins))
    external={d['date']:dict(workouts=[dict(sport='Biking',seconds=2100,km=10+i/10,
        time='14:20',laps=3,hr=125+i%5)],readings=[dict(key='breaths',time='07:10',value=15+i%3)])
        for i,d in enumerate(days) if (count-i)%5==1}
    return dict(external=external,book=logbook.simulated(days),demo=True,zone=TZ,source='illustrative',fields=FIELDS,days=days,notes=notes)


def page():
    root=Path(__file__).parent
    return (root/'patterns.html').read_text(encoding='utf8').replace(
        '/*INSIGHTS*/',(root/'insights.js').read_text(encoding='utf8'))


def snapshot(data, output):
    template=page()
    if not data['demo']:
        key=hashlib.sha256(json.dumps(data['notes'],sort_keys=True).encode()).hexdigest()[:16]
        data={**data,'notesVersion':key,'bookVersion':hashlib.sha256(json.dumps(data.get('book',{}),sort_keys=True).encode()).hexdigest()[:16]}
    payload=json.dumps(data,allow_nan=False,ensure_ascii=True,separators=(',',':')).replace('<',r'\u003c')
    with Path(output).open('x',encoding='utf8') as file:
        file.write(template.replace('/*ARCHIVE*/null',payload))

def check(db, end=None):
    """Review 120 aligned seconds, preserving absence and choosing a single pulse source."""
    if end is None:
        end=db.execute("SELECT max(t) FROM packets WHERE vals!='{}' AND kind NOT IN ('marker','event')").fetchone()[0]
    if end is None:
        return {'end':None,'channels':{},'seconds':0,'off':0,'source':None,
                'median':None,'minimum':None,'maximum':None,'intervals':0}
    if not 0<=end<=1e11:
        raise ValueError('Check end timestamp')
    stop=int(end)+1
    begin=stop-120
    channels=defaultdict(set)
    sources={k:{} for k in SOURCES}
    off=set()
    for t,kind,raw in db.execute('SELECT t,kind,vals FROM packets WHERE t>=? AND t<? ORDER BY t,id',(begin,stop)):
        sec=int(t)
        v=json.loads(raw)
        if v.get('contact')==0:
            off.add(sec)
        for k,x in v.items():
            if x is not None and x!=[]:
                channels[k].add(sec)
        if kind in sources and v.get('hr'):
            sources[kind][sec]=v
    best=max(sources,key=lambda k:len(sources[k].keys()-off))
    vals=[v for t,v in sources[best].items() if t not in off]
    hr=[v['hr'] for v in vals]
    return dict(end=stop-1,source=best if hr else None,seconds=len(hr),off=len(off),
                median=med(hr) if len(hr)>=96 else None,
                minimum=min(hr) if len(hr)>=96 else None,maximum=max(hr) if len(hr)>=96 else None,
                intervals=sum(len(v.get('rr',[])) for v in vals),
                channels={k:len(v) for k,v in sorted(channels.items())})
