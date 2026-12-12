"""Local coaching summaries. Missing or sparse signals stay unknown."""
from collections import defaultdict, Counter, OrderedDict
from datetime import datetime, timedelta, time as wall_time
from functools import lru_cache
import json
import math
from pathlib import Path
import statistics as stats
import struct
import threading
import time
from zoneinfo import ZoneInfo

import logbook
import staging

ZONE = ZoneInfo('Europe/Berlin')
DEFAULT_ZONES = [100, 120, 140, 160, 180]
_cache = OrderedDict()
_lock = threading.Lock()


def median(values, places=1):
    usable = [x for x in values if x is not None]
    return round(stats.median(usable), places) if usable else None


def respiratory(beats):
    """Dominant beat-interval modulation. Require a clear, repeatable peak."""
    if len(beats) < 70 or beats[-1][0] - beats[0][0] < 100:
        return None

    def peak(group):
        center = stats.median(x for t, x in group)
        points = [(t-group[0][0], x-center) for t, x in group if abs(x-center) < center*.25]
        if len(points) < .85*len(group):
            return None
        # Stay below half the median beat frequency.
        top = min(25, int(28000/center))
        powers = []
        for rate in range(7, top+1):
            w = math.tau*rate/60
            a = sum(x*math.sin(w*t) for t, x in points)
            b = sum(x*math.cos(w*t) for t, x in points)
            powers.append((a*a+b*b, rate))
        strength, rate = max(powers)
        total = sum(v for v, _ in powers)
        return rate if total and strength > .28*total else None

    n = len(beats)//2
    a, b = peak(beats[:n]), peak(beats[n:])
    return (a+b)/2 if a and b and abs(a-b) <= 1 else None


def intervals(rows):
    """Measure successive differences inside uninterrupted runs of one source."""
    last = prev = None
    diffs, best, run = [], [], []
    for t, rr in rows:
        if last is None or t-last > 3 or t < last:
            run, prev = [], None
        last = t
        for x in rr:
            if not 300 <= x <= 2000:
                run, prev = [], None
                continue
            if prev is not None and abs(x-prev) <= .25*prev:
                diffs.append((x-prev)**2)
            else:
                run = []
            run.append(((run[-1][0] if run else 0)+x/1000, x))
            if len(run) > len(best):
                best = run
            prev = x
    rmssd = round(math.sqrt(stats.mean(diffs)), 1) if len(diffs) >= 60 else None
    return rmssd, respiratory(best), len(diffs)


@lru_cache(maxsize=1)
def spectrum_basis():
    # 63 frames per minute, 5 block averages per frame. Keep the pulse
    # fundamental above the respiratory band instead of folding it into it.
    n = 315
    return [(rate, [math.cos(i*math.tau*rate/(60*5.2015)) for i in range(n)],
                   [math.sin(i*math.tau*rate/(60*5.2015)) for i in range(n)])
            for rate in range(7, 26)]


def modulation(values):
    mid = stats.mean(values)
    slope = sum((x-mid)*(i-157) for i,x in enumerate(values))/sum(i*i for i in range(-157,158))
    y = [(x-mid-slope*(i-157))*(1-math.cos(i*math.tau/314)) for i,x in enumerate(values)]
    power = [sum(a*b for a,b in zip(y,c))**2 + sum(a*b for a,b in zip(y,s))**2
             for rate,c,s in spectrum_basis()]
    top = power.index(max(power))
    if power[top] > .32*sum(power):
        return top+7
    return None


def optical_rate(db, start, end):
    """Only estimate a stationary, repeated modulation shared by multiple lanes."""
    data = db.execute("""SELECT raw FROM packets WHERE kind='optical'
                         AND t>=? AND t<? ORDER BY t DESC,id DESC LIMIT 126""", (start,end))
    samples = [[],[],[],[]]
    last = None
    for (raw,) in reversed(list(data)):
        if (len(raw) != 1932 or raw[4:6] != bytes([43,11]) or raw[18:20] != bytes([50,4])
                or raw[1293:1296] != bytes([50,2,200])):
            return None
        sec, tick = struct.unpack_from('<IH', raw, 11)
        t = sec + tick/32768
        if tick >= 32768 or (last is not None and not .94 < t-last < .98):
            return None
        last = t
        for lane, offset in zip(samples,(42,242,1317,1517)):
            arr = struct.unpack_from('<50i',raw,offset)
            lane.extend(sum(arr[i:i+10]) for i in range(0,50,10))
    if len(samples[0]) != 630:
        return None
    peaks = []
    for arr in samples:
        a,b = modulation(arr[:315]), modulation(arr[315:])
        if a and b and abs(a-b) <= 1:
            peaks.append((a+b)/2)
    if len(peaks) >= 2 and max(peaks)-min(peaks) <= 1:
        return median(peaks)
    return None


def block(t0, rows):
    values = {}
    rr = defaultdict(list)
    motion = defaultdict(dict)
    rank = {'realtime': 3, 'standard': 4, 'history': 2, 'motion': 1}
    for t, kind, v in rows:
        sec = int(t)
        if v.get('contact') == 0:
            rr[kind].append((t, [0]))
            continue
        pulse = v.get('hr')
        if pulse and 30 <= pulse <= 240 and rank[kind] >= values.get(sec, (0,))[0]:
            values[sec] = (rank[kind], pulse)
        if v.get('rr'):
            rr[kind].append((t, v['rr']))
        axes = ('ax','ay','az') if kind == 'motion' else ('gx','gy','gz')
        if kind in ('motion','history') and all(k in v for k in axes):
            motion[kind][sec] = tuple(v[k] for k in axes)
    vector = max(motion.values(), key=len, default={})
    changes = [1000*math.dist(x, vector[t-1]) for t, x in vector.items() if t-1 in vector]
    mv = median(changes) if len(changes) >= 45 else None
    source = max(rr, key=lambda k: (sum(len(a) for _, a in rr[k]), rank[k]), default=None)
    hrv, breath, pairs = intervals(rr.get(source, []))
    by_five = defaultdict(list)
    for sec, (_, hr) in values.items():
        by_five[sec//5*5].append(hr)
    counts = Counter(v[1] for v in values.values())
    return dict(t=t0, hr=median(v[1] for v in values.values()), hrv=hrv, resp=breath,
                movement=mv, seconds=len(values), pairs=pairs, counts=counts,
                samples=[(t, median(a)) for t,a in by_five.items()])


def blocks(db, lo, hi):
    """Invalidate late backfill by packet id. Cache only compact summaries."""
    path = db.execute('PRAGMA database_list').fetchone()[2]
    signature = (path, Path(path).stat().st_ino) if path else None
    bounds = db.execute("""SELECT CAST(t/300 AS INT)*300, max(id), count(*)
        FROM packets WHERE t>=? AND t<? AND kind IN ('standard','motion','history','realtime')
        GROUP BY 1 ORDER BY 1""", (lo, hi))
    result = []
    for t, last, n in bounds:
        key = signature, t, last, n, max(lo, t)
        with _lock:
            cached = _cache.get(key) if signature else None
        if cached is None:
            rows = db.execute("""SELECT t,kind,vals FROM packets
                WHERE t>=? AND t<? AND id<=? AND kind IN ('standard','motion','history','realtime')
                ORDER BY t,id""", (max(t, lo), min(t+300, hi), last))
            cached = block(t, ((ts, k, json.loads(v)) for ts,k,v in rows))
            if signature:
                with _lock:
                    _cache[key] = cached
                    if len(_cache) > 5400:
                        _cache.popitem(last=False)
        result.append(cached)
    return result


def z(value, history, floor):
    center = stats.median(history)
    scale = max(floor, 1.4826*stats.median(abs(x-center) for x in history))
    return max(-3., min(3., (value-center)/scale))


def stress_trace(rows, quiet):
    prior_hr, prior_hrv, points = [], [], []
    for row in rows:
        if (row['seconds'] < 90 or row['hrv'] is None or row['hr'] is None or
                row['movement'] is None or row['movement'] > quiet):
            continue
        if len(prior_hr) >= 4:
            score = 1 + .45*z(row['hr'], prior_hr[-288:], 5) - .35*z(row['hrv'], prior_hrv[-288:], 8)
            points.append([row['t'], round(max(0, min(3, score)), 2)])
        prior_hr.append(row['hr'])
        prior_hrv.append(row['hrv'])
    return points


def zones(rows, thresholds):
    seconds = [0]*6
    for b in rows:
        for pulse, count in b['counts'].items():
            seconds[sum(pulse >= t for t in thresholds)] += count
    return seconds


def training(rows, sessions, thresholds):
    seconds = zones(rows, thresholds)
    load = sum(n*w for n,w in zip(seconds, (0, 1, 2, 3, 5, 8)))/60
    strength = [s for s in sessions if 'sets' in s]
    kg = sum(s['sets']*s['reps']*s['kg'] for s in strength)
    efforts = sum(s['sets']*s['reps']*s['effort']/10 for s in strength)
    return dict(zones=seconds, observed=sum(seconds),
                cardio=round(100*(1-math.exp(-load/120)),1) if sum(seconds) >= 60 else None,
                muscle=round(100*(1-math.exp(-efforts/60)),1) if strength else None,
                kg=round(kg,1), sets=sum(s['sets'] for s in strength),
                reps=sum(s['sets']*s['reps'] for s in strength),
                minutes=sum(s['minutes'] for s in strength))


def stamp(day, hm):
    return datetime.combine(day, wall_time.fromisoformat(hm), ZONE).timestamp()


def sleep_summary(day, rows, entry, preferences, now):
    wake = entry.get('wake', preferences.get('alarm', '07:00'))
    goal = int(preferences.get('restGoal', 480))
    end = stamp(day, wake)
    if 'bed' in entry:
        start = stamp(day - timedelta(days=int(entry['bed'] > wake)), entry['bed'])
    else:
        start = end - goal*60
    samples = (pair for row in rows for pair in row['samples'])
    stages = staging.classify(start, min(now, end), samples) if now > start else []
    minutes = {k: 0. for k in staging.LABELS}
    for a,b,k in stages:
        minutes[k] += (b-a)/60
    covered = sum(minutes.values())
    asleep = covered - minutes['Awake']
    complete = now >= end and covered >= .8*((end-start)/60)
    performance = min(100, round(100*asleep/goal)) if complete else None
    return dict(minutes=minutes, stages=stages, covered=covered, asleep=asleep,
                performance=performance, complete=complete, start=start, end=end,
                goal=goal, wake=wake, planned='bed' not in entry)


def recovery(day, prior):
    components, alerts = [], []
    for key, name, scale, sign in [('hrv','HRV',8,1), ('rhr','Resting pulse',4,-1),
                                    ('resp','Respiration',1.5,-1)]:
        history = [d[key] for d in prior if d[key] is not None]
        if day[key] is None or len(history) < 3:
            continue
        deviation = z(day[key], history, scale)
        if key in ('rhr','resp') and abs(deviation) >= 2:
            alerts.append(name + (' above' if deviation > 0 else ' below') + ' your recent range')
        components.append(sign*deviation)
    sleep = day['sleep']['performance']
    if sleep is None or len(components) < 3:
        return None, alerts
    value = 50 + 14*stats.mean(components) + .35*(sleep-75)
    return round(max(0,min(100,value))), alerts


def weekly(days):
    def summarize(group):
        def measured(key):
            vals = [d[key] for d in group if d[key] is not None]
            return median(vals) if len(vals) >= 4 else None
        nights = [d['sleep'] for d in group if d['sleep']['complete']]
        onsets = []
        for night in nights:
            start = next((a for a,b,k in night['stages'] if k != 'Awake'), None)
            if start is not None:
                t = datetime.fromtimestamp(start, ZONE)
                onsets.append((t.hour*60 + t.minute + 720)%1440)
        observed = [d['training'] for d in group if d['training']['observed'] >= 8*3600]
        strength = [d['training']['minutes'] for d in group if d['training']['minutes']]
        return [round(stats.pstdev(onsets),1) if len(onsets)>=4 else None,
                median(s['asleep'] for s in nights) if len(nights)>=4 else None,
                measured('steps'), round(sum(sum(d['zones'][1:4]) for d in observed)/60) if len(observed)>=5 else None,
                round(sum(sum(d['zones'][4:]) for d in observed)/60) if len(observed)>=5 else None,
                median(d['vo2'] for d in group), measured('rhr'), sum(strength) if strength else None,
                median(d['lean'] for d in group)]
    prior, current = summarize(days[-14:-7]), summarize(days[-7:])
    return [dict(name=label, unit=unit, previous=p, current=c) for (label,unit),p,c in zip([
        ('Sleep onset spread','min'), ('Time asleep','min'), ('Steps','/day'), ('Zones 1–3','min'),
        ('Zones 4–5','min'), ('VO₂ max','ml/kg/min'), ('Resting pulse','bpm'),
        ('Strength sessions','min'), ('Lean mass','%')], prior, current)]


def summary(db, now=None):
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, ZONE).date()
    dates = [today - timedelta(days=i) for i in reversed(range(15))]
    book = logbook.read(db, dates[0].isoformat(), today.isoformat())
    pref = book.get('settings', {}).get('value', {})
    quiet = pref.get('quiet', 15)
    thresholds = [pref.get('zone'+str(i+1), n) for i,n in enumerate(DEFAULT_ZONES)]
    first = max((dates[0]-timedelta(days=1)).isoformat(), pref.get('first','0000'))
    first_stamp = stamp(datetime.fromisoformat(first).date(), '00:00')
    rows = blocks(db, first_stamp, now)
    days = []
    for day in dates:
        key = day.isoformat()
        entry = book.get(key, {}).get('value', {}) if key >= first else {}
        lo, hi = stamp(day,'00:00'), stamp(day+timedelta(days=1),'00:00')
        overnight = [r for r in rows if lo-86400 <= r['t'] < hi]
        current = [r for r in overnight if r['t'] >= lo]
        night = sleep_summary(day, overnight, entry, pref, now)
        rest = [r for r in overnight if night['start'] <= r['t'] < night['end']
                and r['seconds'] >= 210 and r['movement'] is not None and r['movement'] <= quiet]
        sessions = entry.get('sessions', [])
        daily = dict(date=key, sleep=night, training=training(current, sessions, thresholds),
                     steps=entry.get('steps'), lean=entry.get('lean'), vo2=entry.get('vo2'))
        for k, field in [('hr','rhr'), ('hrv','hrv'), ('resp','resp')]:
            good = [r[k] for r in rest if r[k] is not None]
            daily[field] = median(good) if len(good)>=3 else None
        peak = pref.get('maxHR')
        daily['vo2Estimated'] = False
        if not daily['vo2'] and daily['rhr'] and peak and peak > daily['rhr']:
            daily.update(vo2=round(15.3*peak/daily['rhr'],1), vo2Estimated=True)
        daily['recovery'], daily['alerts'] = recovery(daily, days[-7:])
        days.append(daily)
    day = days[-1]
    deficit = sum(max(0, s['goal']-s['asleep']) for s in
                  (d['sleep'] for d in days[-3:]) if s['complete'])
    need = day['sleep']['goal'] + min(60, round(deficit/3))
    wake = pref.get('alarm', '07:00')
    wake_at = stamp(today + timedelta(days=int(stamp(today,wake) <= now)), wake)
    # Live vital estimates use the last five minutes, independent of day boundaries.
    stream = db.execute("""SELECT t,kind,vals FROM packets WHERE t BETWEEN ? AND ?
             AND kind IN ('standard','motion','history','realtime') ORDER BY t,id""",
                        (max(first_stamp, now-300), now))
    current = block(now-300, ((t,k,json.loads(v)) for t,k,v in stream))
    optical = None
    if current['movement'] is not None and current['movement'] <= quiet:
        optical = optical_rate(db, max(first_stamp, now-145), now)
    # Current stress uses a rolling window. Keep earlier historical scores
    # separate and exclude the overlapping five minutes from its reference.
    trace = [p for p in stress_trace(rows, quiet) if p[0] >= lo]
    rolling = stress_trace([r for r in rows if r['t']+300 <= now-300]+[current], quiet)
    latest = rolling[-1][1] if rolling and rolling[-1][0] == current['t'] else None
    return dict(today=day, thresholds=thresholds, current={k:current[k] for k in
                ('hr','hrv','resp','seconds','movement','pairs')}, stress=latest,
                trace=trace, week=weekly(days[:-1]), bedtime=wake_at-need*60, wake=wake_at,
                trend=[[d['date'],d['recovery'],d['training']['cardio']] for d in days[-7:]],
                sessions=sessions, oxygen=entry.get('oxy'), referenceBreaths=entry.get('breaths'),
                opticalRhythm=optical, measuredMax=pref.get('maxHR'), now=now)
