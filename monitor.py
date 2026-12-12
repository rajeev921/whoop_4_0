"""Private monitoring queries. Raw host-time series remain in the local archive."""
from datetime import datetime
import json
import statistics
import time
from zoneinfo import ZoneInfo

import archive
import evidence
import ownership
import protocol


_RETAINED_SOURCES = {
    'standard': 'Bluetooth pulse', 'realtime': 'Compact pulse', 'history': 'Strap history',
    'motion': 'Motion', 'optical': 'Optical', 'battery': 'Bluetooth charge',
    'vendor-battery': 'Strap charge',
}


def retained_days(db, now):
    """Newest seven archived Berlin dates, with independent per-stream means.

    The five-minute blocks no longer carry individual sample timestamps. They
    cannot safely be combined across feeds or mixed into the live HR chart.
    """
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='retained_blocks'").fetchone():
        return []
    since = ownership.cutoff(db)
    if since is None:
        return []
    until = now - 30 * 86400
    # Descending primary-key order keeps the scan bounded as the archive grows.
    blocks = db.execute("""SELECT bucket, kind, records, metrics FROM retained_blocks
                           WHERE bucket BETWEEN ? AND ? AND first>=? AND last<=?
                           AND first>=bucket AND last<bucket+300 AND first<=last
                           ORDER BY bucket DESC, kind DESC""",
                        (int(since // 300) * 300, until, since, until))
    days = {}
    zone = ZoneInfo('Europe/Berlin')
    for bucket, kind, records, metrics in blocks:
        if (kind not in _RETAINED_SOURCES or type(bucket) is not int or bucket % 300
                or type(records) is not int or records <= 0):
            continue
        day = datetime.fromtimestamp(bucket, zone).date().isoformat()
        if day not in days and len(days) == 7:
            break
        source = days.setdefault(day, {}).setdefault(kind, [0, 0, 0])
        source[0] += records
        if kind in ('battery', 'vendor-battery', 'optical'):
            continue
        try:
            n, total, low, high = json.loads(metrics)['hr']
        except (ValueError, KeyError, TypeError):
            continue
        if (type(n) is int and 0 < n <= records
                and all(type(v) in (float, int) for v in (total, low, high))
                and 0 < low <= high <= 255 and low * n <= total <= high * n):
            source[1] += n
            source[2] += total
    result = []
    for date, grouped in days.items():
        streams = []
        for kind, name in _RETAINED_SOURCES.items():
            if kind in grouped:
                count, n, total = grouped[kind]
                streams.append(dict(source=name, records=count, readings=n,
                                    mean=round(total / n, 1) if n else None))
        result.append(dict(date=date, streams=streams))
    return result


def event_power(values, raw):
    """Reinterpret older accepted frames without rewriting the personal archive."""
    if values.get('event') != 3:
        return None
    if 'strap_charge' not in values and raw and len(raw) == 40:
        if protocol.Stream().feed(raw) == [raw]:
            values = protocol.metrics(protocol.EVENT, raw)[2]
    return values if 'strap_charge' in values else None


def power_summary(db, now):
    standard = [(t, json.loads(v)['battery']) for t, v in db.execute(
        "SELECT t,vals FROM packets WHERE kind='battery' ORDER BY t DESC,id DESC LIMIT 3000")]
    events = []
    switch = None
    for t, vals, raw in db.execute(
            "SELECT t,vals,raw FROM packets WHERE kind='event' ORDER BY t DESC,id DESC LIMIT 6000"):
        v = json.loads(vals)
        if switch is None and v.get('event') in (7, 8):
            switch = (t, v['event'] == 7)
        power = event_power(v, raw)
        if power:
            events.append((t, power))
    replies = [(t, json.loads(v)['vendor_battery']) for t, v in db.execute(
        "SELECT t,vals FROM packets WHERE kind='vendor-battery' AND substr(raw,9,1)=x'01' "
        "ORDER BY t DESC,id DESC LIMIT 3000")]
    result = dict(standard=standard[0] if standard else None, source='Bluetooth',
                  event=None, conflict=False, discharge=None, charging=None)
    if not events and not replies:
        return result, trend(standard[::-1])
    if events:
        t, value = events[0]
        result.update(event=dict(t=t, **value))
        if now - t <= 180:
            result['charging'] = bool(value['charging'])
    if switch and (not events or switch[0] > events[0][0]) and now - switch[0] <= 180:
        result['charging'] = switch[1]
    if replies and (not events or replies[0][0] > events[0][0]):
        result['source'] = 'Strap reply'
        segment = replies
    else:
        result['source'] = 'Strap event'
        segment = []
        for t, value in events:
            if value['charging'] != events[0][1]['charging']:
                break
            segment.append((t, value['strap_charge']))
    stamp, level = segment[0]
    result['stale'] = now - stamp > 180
    if standard and abs(standard[0][0] - stamp) <= 180:
        result['conflict'] = abs(standard[0][1] - level) >= 5
    if switch and switch[0] <= stamp:
        segment = [(t, v) for t, v in segment if t >= switch[0]]
    observed = trend(segment[::-1])
    if (result['charging'] is False and not result['stale'] and observed['hours'] >= 4
            and observed['delta'] <= -5 and observed['per_hour'] is not None):
        result['discharge'] = abs(observed['per_hour'])
    return result, observed


def trend(rows):
    """Describe only the latest uninterrupted direction, in percentage points."""
    if not rows:
        return {'direction':'unknown','samples':0}
    last,level=rows[-1]
    first,base=last,level
    direction=0
    count=1
    for t,v in reversed(rows[:-1]):
        if first-t>420:
            break
        inc=(base>v)-(base<v)
        if inc and direction and direction!=inc:
            break
        direction=direction or inc
        first,base=t,v
        count+=1
    duration=last-first
    per_hour=round((level-base)*3600/duration,2) if duration>=3600 and count>=6 and abs(level-base)>=2 else None
    return dict(direction='rising' if direction>0 else 'falling' if direction<0 else 'steady' if count>=2 else 'unknown',
                start=first,end=last,initial=base,level=level,delta=level-base,hours=duration/3600,
                samples=count,per_hour=per_hour)


def overview(db,status,span=3600,now=None):
    if span not in (300,3600,21600,86400,604800):
        raise ValueError('unsupported span')
    now=time.time() if now is None else now
    last=db.execute('SELECT max(t) FROM packets').fetchone()[0]
    end=last if last and now-last>max(span/2,120) else now
    start=end-span
    # Prefer the strap's standard live HR whenever the same second has multiple sources.
    power, charge_trend = power_summary(db, now)
    rows=db.execute("""SELECT t,kind,vals,CASE WHEN kind IN ('event','vendor-battery') THEN raw END FROM packets
                       WHERE t BETWEEN ? AND ? AND kind IN ('standard','battery','realtime','motion','event','vendor-battery','history')
                       ORDER BY t,id""",(start,end))
    hr,rr,events,energy={},{},[],[]
    zero=0
    for t,kind,s,raw in rows:
        vals=json.loads(s)
        sec=int(t)
        if kind=='event':
            events.append([t,vals['event']])
            observation = event_power(vals, raw)
            if observation:
                energy.append([t, observation['strap_charge']])
        if kind == 'vendor-battery' and raw[8] == 1:
            energy.append([t, vals['vendor_battery']])
        if 'battery' in vals and power['source'] == 'Bluetooth':
            energy.append([t,vals['battery']])
        if vals.get('contact') == 0:
            continue
        if kind=='standard' and not vals.get('hr'):
            zero+=1
        priority={'standard':3,'realtime':2,'motion':1}.get(kind,0)
        if vals.get('hr') and (sec not in hr or priority>=hr[sec][0]):
            hr[sec]=(priority,t,vals['hr'])
        if vals.get('rr'):
            if sec not in rr or priority>rr[sec][0]:
                rr[sec]=(priority,[])
            if priority==rr[sec][0]:
                rr[sec][1].extend([t,v] for v in vals['rr'])
    pulse=[[t,v] for priority,t,v in hr.values()]
    intervals=[point for priority,points in rr.values() for point in points]
    def compact(points,gap):
        if len(points)<=900:
            return points
        # Keep extrema per bucket in original order.
        out=[]
        stride=(len(points)+399)//400
        for i in range(0,len(points),stride):
            batch=points[i:i+stride]
            inds=range(len(batch))
            key=lambda j:batch[j][1]
            out.extend(batch[j] for j in sorted({0,min(inds,key=key),max(inds,key=key),len(batch)-1}))
        # Mark the first retained point after any real gap, regardless of downsampling.
        missing=[b[0] for a,b in zip(points,points[1:]) if b[0]-a[0]>gap]
        result=[]
        j=0
        for t,v in out:
            new=j<len(missing) and missing[j]<=t
            while j<len(missing) and missing[j]<=t:
                j+=1
            result.append([t,v,new])
        return result
    def series(points,gap=5):
        v=[x[1] for x in points]
        return dict(n=len(v),points=compact(points,gap),low=min(v),high=max(v),median=statistics.median(v)) if v else dict(n=0,points=[])
    counts=dict(db.execute("SELECT kind, COUNT(*) FROM packets WHERE t BETWEEN ? AND ? GROUP BY kind",(start,end)))
    return dict(state=dict(status),now=now,start=start,end=end,latest=last,hr=series(pulse),rr=series(intervals),
                backup=backup_summary(db),
                retained=retained_days(db, now),
                evidence=evidence.summary(db,start,end,power,charge_trend),
                battery=series(energy,420),trend=charge_trend,power=power,events=events[-8:],counts=counts,zero=zero,
                gaps=sum(b[0]-a[0]>5 for a,b in zip(pulse,pulse[1:])),
                demo=db.execute("SELECT v FROM meta WHERE k='device'").fetchone()[0]=='demo')


def backup_summary(db):
    """Only verified prefixes and times, no Drive names or device identities."""
    present = {row[0] for row in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                      AND name IN ('vault_receipts','pixel_sources','pixel_lease')""")}
    if 'vault_receipts' not in present:
        return None
    receipt = db.execute('SELECT stamp,hi FROM vault_receipts ORDER BY n DESC LIMIT 1').fetchone()
    if not receipt:
        return None
    result = dict(snapshot=receipt[0], through=receipt[1])
    if 'pixel_sources' in present and 'pixel_lease' in present:
        row = db.execute("""SELECT updated,ack,verified FROM pixel_lease JOIN pixel_sources
                           USING(source) WHERE slot=1""").fetchone()
        if row:
            result.update(lastSync=row[0], received=row[1], verified=row[2])
    return result
