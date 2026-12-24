"""Local coaching summaries. Missing or sparse signals stay unknown."""
from bisect import bisect_right
from collections import defaultdict, Counter, OrderedDict
from datetime import datetime, timedelta, time as wall_time
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics as stats
import struct
import threading
import time
import zlib
from zoneinfo import ZoneInfo

import archive
import evidence
import logbook
import sleepmodel
import staging

ZONE = ZoneInfo('Europe/Berlin')
DEFAULT_ZONES = [100, 120, 140, 160, 180]
_cache = OrderedDict()
_sleep_cache = OrderedDict()
_optical_cache = OrderedDict()
_day_cache = OrderedDict()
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


def _interval_runs(rows):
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
    return rmssd, best, len(diffs)


def intervals(rows):
    rmssd, best, count = _interval_runs(rows)
    return rmssd, respiratory(best), count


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
    own_tx = not db.in_transaction
    if own_tx:
        db.execute('BEGIN')
    try:
        ids = [r[0] for r in db.execute("""SELECT id FROM packets WHERE kind='optical'
                             AND t>=? AND t<? ORDER BY t DESC,id DESC LIMIT 126""", (start, end))]
        if len(ids) != 126:
            return None
        identity = archive.packet_cache_key(db, span=(start, end))
        cache_key = (identity, tuple(ids)) if identity else None
        if cache_key is not None:
            with _lock:
                if cache_key in _optical_cache:
                    _optical_cache.move_to_end(cache_key)
                    return _optical_cache[cache_key]
        by_id = dict(db.execute(
            f"SELECT id, raw FROM packets WHERE id IN ({','.join('?' * len(ids))})", ids))
        samples = [[],[],[],[]]
        last = None
        result = None
        for pid in reversed(ids):
            raw = by_id.get(pid)
            if (not raw or len(raw) != 1932 or raw[4:6] != bytes([43,11])
                    or raw[18:20] != bytes([50,4])
                    or raw[1293:1296] != bytes([50,2,200])):
                break
            sec, tick = struct.unpack_from('<IH', raw, 11)
            t = sec + tick/32768
            if tick >= 32768 or (last is not None and not .94 < t-last < .98):
                break
            last = t
            for lane, offset in zip(samples,(42,242,1317,1517)):
                arr = struct.unpack_from('<50i',raw,offset)
                lane.extend(sum(arr[i:i+10]) for i in range(0,50,10))
        if len(samples[0]) == 630:
            peaks = []
            for arr in samples:
                a,b = modulation(arr[:315]), modulation(arr[315:])
                if a and b and abs(a-b) <= 1:
                    peaks.append((a+b)/2)
            if len(peaks) >= 2 and max(peaks)-min(peaks) <= 1:
                result = median(peaks)
        if cache_key is not None:
            with _lock:
                _optical_cache[cache_key] = result
                if len(_optical_cache) > 64:
                    _optical_cache.popitem(last=False)
        return result
    finally:
        if own_tx and db.in_transaction:
            db.execute('ROLLBACK')


def block(t0, rows):
    values = {}
    last_rr = None
    seen_history = set()
    rr = defaultdict(list)
    motion = defaultdict(dict)
    contact_gravity, secondary_gravity = {}, {}
    gyro = {}
    rank = {'realtime': 3, 'standard': 4, 'history': 2, 'motion': 1}
    for t, kind, v in rows:
        sec = int(t)
        # A stored second can arrive as separate pulse and gravity records.
        # Deduplicate the beat run, never discard the complementary signal.
        duplicate = False
        if kind == 'history' and (v.get('rr') or v.get('contact') == 0):
            frame = (sec, tuple(v.get('rr') or ()), v.get('contact'))
            duplicate = frame in seen_history
            seen_history.add(frame)
        if v.get('contact') == 0:
            if not duplicate:
                rr[kind].append((t, [0]))
            continue
        pulse = v.get('hr')
        if pulse and 30 <= pulse <= 240 and rank[kind] >= values.get(sec, (0,))[0]:
            values[sec] = (rank[kind], pulse)
        if v.get('rr') and not duplicate:
            rr[kind].append((t, v['rr']))
            for x in v['rr']:
                if 300 <= x <= 2000 and (last_rr is None or t >= last_rr['t']):
                    last_rr = dict(t=t, ms=round(x, 1))
        if kind == 'motion' and 'ax' in v and 'ay' in v and 'az' in v:
            motion[kind][sec] = v['ax'], v['ay'], v['az']
            if 'w_rms' in v:
                gyro[sec] = v['w_rms']
            elif 'wx' in v and 'wy' in v and 'wz' in v:
                gyro[sec] = math.hypot(v['wx'], v['wy'], v['wz'])
        elif kind == 'history' and 'gx' in v and 'gy' in v and 'gz' in v:
            motion[kind][sec] = v['gx'], v['gy'], v['gz']
            if v.get('contact_raw', 0):
                contact_gravity[sec] = motion[kind][sec]
            elif 'contact_raw' not in v:
                secondary_gravity[sec] = motion[kind][sec]
    pairs_by_source = {kind: [(t, 1000*math.dist(x, vector[t-1])) for t, x in vector.items()
                              if t-1 in vector] for kind, vector in motion.items()}
    change_pairs = max(pairs_by_source.values(), key=len, default=[])
    # Match the phone's contact and vector gates. Never compare two different
    # encodings, treat a zero vector as still or combine partial stream counts.
    live = motion.get('motion', {})
    phone_changes = [delta > 15 or gyro.get(sec, 0) > 5
                     for sec, delta in pairs_by_source.get('motion', ())
                     if .1 < math.hypot(*live[sec]) <= 16 and .1 < math.hypot(*live[sec-1]) <= 16]
    if len(contact_gravity) > len(phone_changes):
        historical = []
        for sec, vector in contact_gravity.items():
            previous = contact_gravity.get(sec-1)
            if previous is None:
                continue
            if not (.1 < math.hypot(*vector) <= 16 and .1 < math.hypot(*previous) <= 16):
                vector = secondary_gravity.get(sec)
                previous = secondary_gravity.get(sec-1)
                if (not vector or not previous or not .1 < math.hypot(*vector) <= 16
                        or not .1 < math.hypot(*previous) <= 16):
                    continue
            historical.append(math.dist(vector, previous) > .015)
        if len(historical) > len(phone_changes):
            phone_changes = historical
    changes = [d for _, d in change_pairs]
    mv = median(changes) if len(changes) >= 45 else None
    gyro_p90 = gyro_active = None
    if len(gyro) >= 120:
        sg = sorted(gyro.values())
        gyro_p90 = round(sg[int(0.9 * (len(sg) - 1))], 2)
        gyro_active = sum(w > 5.0 for w in sg) / len(sg)
    slot_mv = defaultdict(list)
    for sec, d in change_pairs:
        idx = int((sec - t0) // 30)
        if 0 <= idx < 10:
            slot_mv[idx].append(d)
    slot_gy = defaultdict(list)
    for sec, w in gyro.items():
        idx = int((sec - t0) // 30)
        if 0 <= idx < 10:
            slot_gy[idx].append(w)
    motion30 = []
    for idx in range(10):
        c30 = slot_mv.get(idx)
        g30 = slot_gy.get(idx)
        has_c = bool(c30 and len(c30) >= 12)
        has_g = bool(g30 and len(g30) >= 12)
        if not (has_c or has_g):
            continue
        mv30 = round(stats.median(c30), 1) if has_c else None
        mf30 = sum(x > 40 for x in c30) / len(c30) if has_c else None
        if has_g:
            sg30 = sorted(g30)
            wp90_30 = round(sg30[int(0.9 * (len(sg30) - 1))], 2)
            wf30 = sum(w > 5.0 for w in sg30) / len(sg30)
        else:
            wp90_30 = wf30 = None
        motion30.append((t0 + idx * 30, mv30, mf30, len(c30) if has_c else 0, wp90_30, wf30))
    # Contact breaks and rejected intervals must not outrank a usable stream.
    # Never join beats from different sources into a single difference.
    estimates = {kind: _interval_runs(series) for kind, series in rr.items()}
    source = max(estimates, key=lambda k: (estimates[k][2], rank[k]), default=None)
    # Source selection depends on usable pairs only. Compute the spectrum
    # once, on exactly the run selected for the displayed estimate.
    hrv, best, pairs = estimates.get(source, (None, (), 0))
    breath = respiratory(best)
    by_five = defaultdict(list)
    for sec, (_, hr) in values.items():
        by_five[sec//5*5].append(hr)
    counts = Counter(v[1] for v in values.values())
    return dict(t=t0, hr=median(v[1] for v in values.values()), hrv=hrv, resp=breath,
                movement=mv, movementSeconds=len(changes), seconds=len(values),
                movingFraction=sum(x > 40 for x in changes)/len(changes) if changes else None,
                gyroP90=gyro_p90, gyroActiveFraction=gyro_active, gyroSeconds=len(gyro),
                motion30=tuple(motion30),
                phoneMotion=len(phone_changes),
                phoneMoving=sum(phone_changes),
                pairs=pairs, counts=counts, lastRR=last_rr,
                samples=[(t, median(a)) for t,a in by_five.items()])


def cached_block(key, rows):
    """Only decode rows on a miss. The mobile bridge can reuse a monitor scan."""
    with _lock:
        cached = _cache.get(key)
        if cached is not None:
            _cache.move_to_end(key)
            return cached
    cached = block(key[1], rows())
    with _lock:
        _cache[key] = cached
        # 21 days and the two before them.
        if len(_cache) > 7000:
            _cache.popitem(last=False)
    return cached


def _disk_path(db, signature):
    """Only enable for the enrolled app, with per-slot rewrite tracking."""
    if not signature or not isinstance(signature[1], tuple) or not hasattr(db, 'identity'):
        return None
    root = Path.home() / 'Library/Application Support/Strap Lab'
    if db.identity[0] != str(root/'strap.sqlite') or root.stat().st_mode & 0o077:
        return None
    return root/'coach-cache.sqlite'


def _cache_digest(key, data):
    # Includes the archive inode, tracking scope, exact counts, maximum ID,
    # time bounds and per-slot revision. Bump for a block format change.
    return hashlib.sha256(b'blocks-v3' + repr(key).encode() + data).digest()


def _disk_blocks(path, keys, found, write=False):
    """Disposable derived data. A miss or damaged file always falls back to packets."""
    if not path or not keys:
        return
    db = None
    try:
        if not path.exists():
            if not write:
                return
            try:
                path.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            return
        db = sqlite3.connect(path, timeout=.05)
        if write:
            with db:
                db.execute('''CREATE TABLE IF NOT EXISTS bins(
                    slot INTEGER PRIMARY KEY, t INTEGER, digest BLOB, payload BLOB)''')
                def encoded():
                    for t, key in keys.items():
                        data = zlib.compress(json.dumps(found[t], separators=(',', ':'),
                                                        allow_nan=False).encode(), 1)
                        yield t//300 % (15*288), t, _cache_digest(key, data), data
                db.executemany('INSERT OR REPLACE INTO bins VALUES(?,?,?,?)', encoded())
            return
        for t, digest, data in db.execute('SELECT t,digest,payload FROM bins WHERE t BETWEEN ? AND ?',
                                          (min(keys), max(keys))):
            key = keys.get(t)
            if key is None or digest != _cache_digest(key, data):
                continue
            r = json.loads(zlib.decompress(data))
            r['counts'] = Counter({json.loads(k): n for k, n in r['counts'].items()})
            r['samples'] = list(map(tuple, r['samples']))
            r['motion30'] = tuple(map(tuple, r['motion30']))
            found[t] = r
            with _lock:
                _cache[key] = r
                if len(_cache) > 7000:
                    _cache.popitem(last=False)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, zlib.error):
        pass
    finally:
        if db is not None:
            db.close()


def _read_blocks(db, keys, found, cacheable):
    """Stream ordered rows from the pinned snapshot, retaining one bin at a time."""
    cursor = db.execute("""SELECT id,t,kind,vals FROM packets
        WHERE t>=? AND t<? AND +kind IN ('standard','motion','history','realtime')
        ORDER BY t,id""", (keys[0][-2], keys[-1][-1]))
    row = next(cursor, None)
    decode = json.JSONDecoder().decode
    for key in keys:
        _, t, last, _, _, lo, hi = key
        records = []
        while row is not None and row[1] < hi:
            pid, ts, kind, v = row
            if pid <= last and ts >= lo:
                records.append((ts, kind, v or '{}'))
            row = next(cursor, None)

        def read():
            # Decode one JSON array per block instead of invoking the Python
            # decoder separately for each second and each stream.
            values = decode('[' + ','.join(r[2] for r in records) + ']')
            if len(values) != len(records):
                raise ValueError('Invalid packet payload count')
            return ((r[0], r[1], v) for r, v in zip(records, values))

        found[t] = cached_block(key, read) if cacheable else block(t, read())


def blocks(db, lo, hi):
    """Invalidate late backfill by packet id. Cache only compact summaries."""
    if lo >= hi:
        return []
    own_tx = not db.in_transaction
    if own_tx:
        db.execute('BEGIN')
    try:
        signature = archive.packet_cache_key(db)
        # Preserve the in-memory simulation behavior independently of whether
        # this connection is eligible to populate the shared reader cache.
        include_empty = not signature and not db.execute('PRAGMA database_list').fetchone()[2]
        if signature:
            bounds = archive.packet_bounds(db, signature, lo, hi)
        else:
            bounds = db.execute("""SELECT CAST(t/300 AS INT)*300, max(id), count(*), NULL
                FROM packets WHERE t>=? AND t<? AND kind IN ('standard','motion','history','realtime')
                GROUP BY 1 ORDER BY 1""", (lo, hi)).fetchall()
        # Resolve hits before opening a payload cursor. Each miss group is
        # contiguous and bounded to a day, even for an uncached long report.
        found = {}
        misses = []
        with _lock:
            for t, last, n, revision in bounds:
                key = (signature[0] if signature else None, t, last, n, revision,
                       max(lo, t), min(hi, t + 300))
                cached = _cache.get(key) if signature else None
                if cached is not None:
                    _cache.move_to_end(key)
                    found[t] = cached
                else:
                    misses.append(key)
        # Never persist an open bin. A normal warm refresh performs no disk
        # cache work and never writes an incremental live sample here.
        end = int(min(hi, time.time()) // 300) * 300
        path = _disk_path(db, signature) if misses else None
        closed = {k[1]: k for k in misses if path and k[-2] == k[1]
                  and k[-1] == k[1]+300 and end-15*86400 <= k[1] < end}
        _disk_blocks(path, closed, found)
        pending = []
        save = {}
        for key in misses:
            t = key[1]
            if t in found:
                continue
            if not pending or len(pending[-1]) >= 288 or pending[-1][-1][1] + 300 != t:
                pending.append([])
            pending[-1].append(key)
            if t in closed:
                save[t] = key
        for group in pending:
            _read_blocks(db, group, found, bool(signature))
        _disk_blocks(path, save, found, write=True)
        result = []
        for bound in bounds:
            cached = found[bound[0]]
            if cached['seconds'] or cached['pairs'] or cached['movement'] is not None or include_empty:
                result.append(cached)
        return result
    finally:
        if own_tx and db.in_transaction:
            db.execute('ROLLBACK')


_BLOCKS_ORIG = blocks


def _copy_daily(base):
    """Return an isolated copy of a cached daily record so callers cannot mutate cache state."""
    daily = dict(base)
    sl = base['sleep']
    daily['sleep'] = dict(
        sl,
        minutes=dict(sl['minutes']),
        stages=[list(s) for s in sl['stages']],
        episodes=[dict(e, stages=[list(s) for s in e.get('stages', ())])
                  for e in sl.get('episodes', ())],
        wakes=[list(w) for w in sl.get('wakes', ())],
        unsure=[list(u) for u in sl.get('unsure', ())],
    )
    daily['quietSignals'] = list(base.get('quietSignals', ()))
    tr = base['training']
    daily['training'] = dict(tr, zones=list(tr['zones']))
    daily['activity'] = dict(base['activity'])
    return daily


def z(value, history, floor):
    center = stats.median(history)
    scale = max(floor, 1.4826*stats.median(abs(x-center) for x in history))
    return max(-3., min(3., (value-center)/scale))


@lru_cache(maxsize=320)
def _stress_point(hr, hrv, baseline_hr, baseline_hrv):
    """Cache only a displayed day's points. A late observation changes the key."""
    score = 1 + .45*z(hr, baseline_hr, 5) - .35*z(hrv, baseline_hrv, 8)
    return round(max(0, min(3, score)), 2)


def _stress_scan(rows, quiet, cutoff=None, *, trace_start=None):
    prior_hr, prior_hrv, points = [], [], []
    ref_hr = ref_hrv = None
    for row in rows:
        if cutoff is not None and ref_hr is None and row['t'] + 300 > cutoff:
            ref_hr = prior_hr[-288:]
            ref_hrv = prior_hrv[-288:]
        if (row['seconds'] < 90 or row['hrv'] is None or row['hr'] is None or
                row['movement'] is None or row['movement'] > quiet):
            continue
        # Preserve every eligible prior observation for the reference,
        # without sorting two distributions for points never displayed.
        if len(prior_hr) >= 4 and (trace_start is None or row['t'] >= trace_start):
            score = _stress_point(row['hr'], row['hrv'], tuple(prior_hr[-288:]),
                                  tuple(prior_hrv[-288:]))
            points.append([row['t'], score])
        prior_hr.append(row['hr'])
        prior_hrv.append(row['hrv'])
    if cutoff is not None and ref_hr is None:
        ref_hr = prior_hr[-288:]
        ref_hrv = prior_hrv[-288:]
    return points, ref_hr, ref_hrv


def stress_trace(rows, quiet):
    return _stress_scan(rows, quiet)[0]


def zone_thresholds(preferences):
    return [preferences.get('zone' + str(i), default)
            for i, default in enumerate(DEFAULT_ZONES, start=1)]


@lru_cache(maxsize=16)
def _zone_lut(thresholds):
    return tuple(bisect_right(thresholds, bpm) for bpm in range(256))


def zones(rows, thresholds):
    seconds = [0]*6
    lut = _zone_lut(tuple(thresholds))
    for b in rows:
        for pulse, count in b['counts'].items():
            idx = lut[pulse] if type(pulse) is int and 0 <= pulse < 256 else bisect_right(thresholds, pulse)
            seconds[idx] += count
    return seconds


def training(rows, sessions, thresholds, resting=None, peak=None):
    seconds = zones(rows, thresholds)
    load = sum(n*w for n,w in zip(seconds, (0, 1, 2, 3, 5, 8)))/60
    # One minute at half the measured reserve contributes half a minute.
    # Keep this separate from user-defined zones and the existing 0–100 score.
    reserve = None
    if resting is not None and peak and peak > resting and sum(seconds) >= 600:
        reserve = round(sum(
            n * max(0, min(1, (pulse - resting) / (peak - resting)))
            for row in rows for pulse, n in row['counts'].items()
        ) / 60, 1)
    strength = [s for s in sessions if 'sets' in s]
    kg = sum(s['sets']*s['reps']*s['kg'] for s in strength)
    efforts = sum(s['sets']*s['reps']*s['effort']/10 for s in strength)
    return dict(zones=seconds, observed=sum(seconds), reserveLoad=reserve,
                cardio=round(100*(1-math.exp(-load/120)),1) if sum(seconds) >= 60 else None,
                muscle=round(100*(1-math.exp(-efforts/60)),1) if strength else None,
                kg=round(kg,1), sets=sum(s['sets'] for s in strength),
                reps=sum(s['sets']*s['reps'] for s in strength),
                minutes=sum(s['minutes'] for s in strength))


def stamp(day, hm):
    return datetime.combine(day, wall_time.fromisoformat(hm), ZONE).timestamp()


def _rest_signal(row):
    """Enough joint evidence to use a five-minute bin for boundary detection."""
    return (row.get('hr') is not None and row.get('seconds', 0) >= 210
            and row.get('movement') is not None and row.get('movementSeconds', 0) >= 120)


# Look past midnight only to see whether a sleep near it has ended.
_EDGE = 2 * 3600
# The evening before, and a full day of pulse to compare that evening with.
_LEAD = timedelta(days=2)
# Earlier nights a recovery score is compared with. The phone uses the same.
BASELINE_DAYS = 21


def _rotating(row):
    return ((row.get('gyroP90') or 0) > 6.0
            or (row.get('gyroActiveFraction') or 0) > .12)


def _still(row, quiet):
    # Reject repeated short bursts or sustained wrist rotation that a median
    # would hide. Keep the personal quiet limit as a ceiling, independent of plan.
    if not (_rest_signal(row) and row['movement'] <= min(quiet, 10)
            and (row.get('movingFraction') or 0) <= .12):
        return False
    return not _rotating(row)


def _sleep_block(row):
    """The same whole numbers as PixelWellness.Bin.block()."""
    seconds, motion = min(300, row.get('seconds', 0)), row.get('phoneMotion') or 0
    return sleepmodel.Block(
        int(row['t']), seconds, int(row['hr'] * 10 + .5) if seconds and row.get('hr') is not None else -1,
        int(row['phoneMoving'] / motion * 1000 + .5) if motion >= sleepmodel.MOTION_SECONDS else -1)


def _sleep_marks(db):
    """The owner's sleep corrections from the current phone, oldest first."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pixel_workouts'").fetchone():
        return ()
    marks = []
    for (body,) in db.execute("""SELECT body FROM pixel_workouts WHERE body IS NOT NULL AND source=
            (SELECT source FROM pixel_workouts ORDER BY at DESC,rev DESC LIMIT 1) ORDER BY id"""):
        kind, start, end, state = json.loads(body)[:4]
        if state == 'mark' and kind in ('Asleep', 'Awake') and 0 < end - start <= sleepmodel.LONGEST:
            marks.append((start, end, kind == 'Asleep'))
    return tuple(marks)


def _marks_between(marks, lo, hi):
    return tuple(m for m in marks if m[1] > lo and m[0] < hi)


def _night_signals(daily, overnight, current, quiet):
    """Keep partial signal counts separate from scored overnight vitals."""
    night = daily['sleep']
    observed = night.get('source') != 'planned'
    if observed:
        # Include only 5-minute blocks fully contained inside the observed rest
        # interval so post-wake or pre-sleep minutes never contaminate vitals.
        awake_bins, sleep_bins = set(), set()
        for a, b, label in night.get('stages', ()):
            bins = awake_bins if label == 'Awake' else sleep_bins
            bins.update(range(int(a // 300) * 300, math.ceil(b), 300))
        samples = [r for r in overnight
                   if night['start'] <= r['t'] and r['t'] + 300 <= night['end']
                   # Legacy intervals may omit the stage field entirely.
                   # An explicitly empty timeline has no sleep evidence.
                   and ('stages' not in night or r['t'] in sleep_bins)
                   and r['t'] not in awake_bins and _still(r, quiet)
                   and not staging.has_heavy_motion(r.get('motion30'))]
    else:
        samples = [r for r in current if _still(r, quiet)]
    daily['quietSignals'] = []
    for k, field in [('hr', 'rhr'), ('hrv', 'hrv'), ('resp', 'resp')]:
        good = [r[k] for r in samples if r[k] is not None]
        if len(good) >= 3:
            daily['quietSignals'].append(field)
        daily[field] = median(good) if observed and len(good) >= 3 else None


def _stages(start, end, relevant):
    """Cache pulse + 30-second motion staging. Reevaluate on late motion backfill."""
    # Staging uses five-second bins and complete 30-second epochs. Keep
    # sample inclusion exact even at an exclusive end on a bin boundary.
    samples = tuple(pair for row in relevant for pair in row['samples'] if start <= pair[0] < end)
    motion = tuple(item for row in relevant for item in (row.get('motion30') or ())
                   if item[0] + 30 > start and item[0] < end)
    cache_key = (start, int((end-start) // 5), samples, motion)
    with _lock:
        cached = _sleep_cache.get(cache_key)
        if cached is not None:
            _sleep_cache.move_to_end(cache_key)
            return [list(s) for s in cached]
    stages = staging.classify(start, end, samples, motion=motion) if motion else staging.classify(start, end, samples)
    with _lock:
        _sleep_cache[cache_key] = tuple(tuple(s) for s in stages)
        if len(_sleep_cache) > 128:
            _sleep_cache.popitem(last=False)
    return stages


def _wake_up(stages, wakes):
    """The sleep model decides when the owner was awake. Stages divide the rest."""
    result = []
    for a, b, label in stages:
        asleep = 'Light' if label == 'Awake' else label
        for lo, hi in wakes:
            if hi <= a or lo >= b:
                continue
            if lo > a:
                result.append([a, lo, asleep])
            result.append([max(a, lo), min(b, hi), 'Awake'])
            a = min(b, hi)
        if a < b:
            result.append([a, b, asleep])
    return result


def _stage_rest(start, end, rows, now, wakes=None):
    """Classify one observed interval in isolation, never the gap between rests."""
    cutoff_end = min(now, end)
    relevant = [row for row in rows if row['t'] + 300 > start and row['t'] < cutoff_end]
    stages = _stages(start, cutoff_end, relevant) if cutoff_end > start and relevant else []
    if wakes is not None:
        stages = _wake_up(stages, wakes)
    minutes = {k: 0. for k in staging.LABELS}
    for a, b, k in stages:
        minutes[k] += (b-a)/60
    covered = sum(minutes.values())
    complete = end > start and now >= end and covered >= .8 * ((end - start) / 60)
    return stages, minutes, covered, complete, relevant


def sleep_summary(day, rows, entry, preferences, now, marks=()):
    wake = entry.get('wake', preferences.get('alarm', '07:00'))
    goal = int(preferences.get('restGoal', 480))
    end = stamp(day, wake)
    found = sleepmodel.sleeps([_sleep_block(r) for r in rows if r['t'] + 300 <= now], int(now), marks)
    main, naps, unsure = sleepmodel.day(
        found, int(stamp(day, '00:00')), int(stamp(day + timedelta(days=1), '00:00')), int(stamp(day, '06:00')))
    if 'bed' in entry:
        start = stamp(day - timedelta(days=int(entry['bed'] > wake)), entry['bed'])
        source, confidence, reason = 'logged', None, 'Your logged rest interval'
    elif main and main.ended:
        start, end = main.start, main.end
        source = 'detected'
        confidence = 'moderate' if 2 * main.measured >= main.seconds else 'limited'
        reason = ('With your corrections' if main.marked else
                  'Still wrist and lower pulse' if confidence == 'moderate' else
                  'Mostly from pulse, because movement is missing')
    else:
        # Legacy report readers expect numeric plan bounds. They are never
        # used for staging, vitals, coverage, recovery or the observed timeline.
        start, source, confidence = end - goal*60, 'planned', None
        if main:
            reason = 'Still asleep, or waking up is not confirmed yet.'
        elif naps or unsure:
            reason = 'Short rest detected. No main sleep confirmed.'
        elif sum(_rest_signal(r) for r in rows) < 24:
            reason = 'Need more overlapping pulse and movement readings.'
        else:
            reason = 'No main sleep found yet.'
    wakes = main.wakes if source == 'detected' else []
    extras = []
    for s in sorted(naps + ([main] if main and main.ended and source == 'logged' else []), key=lambda s: s.start):
        if source != 'planned' and s.end > start and s.start < end:
            continue
        seg, _, seen, enough, _ = _stage_rest(s.start, s.end, rows, now, s.wakes)
        extras.append(dict(start=s.start, end=s.end, marked=s.marked,
                           kind='nap' if s.seconds < sleepmodel.MAIN_SECONDS else 'rest',
                           confidence='moderate' if 2 * s.measured >= s.seconds else 'limited',
                           stages=seg, covered=seen, complete=enough, asleep=s.seconds / 60))
    additional = sum(e['asleep'] for e in extras)
    cutoff_end = min(now, end)
    stages, minutes, covered, complete, relevant = _stage_rest(
        start, end, rows if source != 'planned' else (), now, wakes if source == 'detected' else None)
    # The shared model counts sleep, so the phone and the Mac agree. Stages
    # only divide it. A logged interval has nothing but its stages.
    asleep = main.seconds / 60 if source == 'detected' else covered - minutes['Awake']
    duration = max(0, end - start)
    joint = sum(max(0, min(cutoff_end, r['t'] + 300) - max(start, r['t']))
                for r in relevant if _rest_signal(r))
    performance = min(100, round(100*asleep/goal)) if complete else None
    total = asleep + additional if complete else additional if source == 'planned' and extras else None
    return dict(minutes=minutes, stages=stages, covered=covered, asleep=asleep,
                totalAsleep=total, extraAsleep=additional,
                totalPerformance=min(100, round(100*total/goal)) if complete else None,
                performance=performance, complete=complete, start=start, end=end,
                goal=goal, wake=wake, planned=source == 'planned', source=source,
                confidence=confidence, reason=reason, episodes=extras,
                wakes=[list(w) for w in wakes], unsure=[[s.start, s.end] for s in unsure],
                coveragePct=round(6000 * covered / duration, 1) if duration else 0,
                motionCoveragePct=round(100 * joint / duration, 1) if duration else 0)


RECOVERY_VITALS = {'hrv': 'HRV', 'rhr': 'resting pulse', 'resp': 'breathing'}


def _measured(value):
    return type(value) in (int, float) and math.isfinite(value)


def _complete_night(day):
    sleep = day.get('sleep', {})
    # Older reports only provided performance for completed sleep windows.
    return sleep.get('complete', True) is True and _measured(sleep.get('performance'))


def recovery_eligible(day):
    return _complete_night(day) and all(_measured(day.get(k)) for k in RECOVERY_VITALS)


def _references(day, prior):
    """Key by calendar distance. Today's score never includes today's data."""
    if not day.get('date'):
        # Older callers supply one ordered entry per night without dates.
        return {age: d for age, d in enumerate(reversed(prior[-BASELINE_DAYS:]), 1) if recovery_eligible(d)}
    today = datetime.fromisoformat(day['date']).date()
    result = {}
    for d in prior:
        if d.get('date') and recovery_eligible(d):
            age = (today - datetime.fromisoformat(d['date']).date()).days
            if 1 <= age <= BASELINE_DAYS:
                result[age] = d
    return result


def _recovery_score(day, references):
    components, alerts, drivers = [], [], {}
    for key, name, scale, sign in [('hrv','HRV',8,1), ('rhr','Resting pulse',4,-1),
                                    ('resp','Respiration',1.5,-1)]:
        history = [d[key] for d in references]
        if not _measured(day.get(key)) or len(history) < 3:
            continue
        deviation = z(day[key], history, scale)
        if key in ('rhr','resp') and abs(deviation) >= 2:
            alerts.append(name + (' above' if deviation > 0 else ' below') + ' your recent range')
        contribution = sign * deviation
        components.append(contribution)
        drivers[key] = dict(z=round(deviation, 2), impact=round(contribution, 2),
                            delta=round(day[key] - stats.median(history), 1))
    night = day.get('sleep', {})
    # Naps count towards the day's sleep. The vitals stay overnight.
    sleep = night.get('totalPerformance', night['performance']) if _complete_night(day) else None
    if sleep is not None:
        drivers['sleep'] = sleep
    if sleep is None or len(components) < 3:
        return None, alerts, drivers
    value = 50 + 14*stats.mean(components) + .35*(sleep-75)
    return round(max(0,min(100,value))), alerts, drivers


def recovery_detail(day, prior):
    return _recovery_score(day, _references(day, prior).values())


def recovery(day, prior):
    value, alerts, _ = recovery_detail(day, prior)
    return value, alerts


def recovery_reason(day, *, now=None, scored_before=False):
    if day['recovery'] is not None:
        return ''
    prior = day.get('recoveryPriorNights')
    if prior is None:
        prior = min(day['recoveryBaseline'].values())
    progress = f' {prior} of 3 prior nights qualify.' if prior < 3 else ''
    if not _complete_night(day):
        night = day.get('sleep', {})
        if night.get('source') == 'planned':
            return 'Insufficient evidence for a main sleep period.' + progress
        if now is not None and night.get('end', 0) > now:
            return 'Waiting for the sleep window to end.' + progress
        return 'Insufficient sleep coverage. At least 80% is required.' + progress
    missing = [label for key, label in RECOVERY_VITALS.items() if not _measured(day.get(key))]
    if missing:
        return 'Missing overnight ' + ', '.join(missing) + '.' + progress
    collected = day.get('recoveryNextNights')
    if collected is None:
        return progress.strip()
    if collected >= 3:
        action = 'Scoring resumes' if scored_before else 'First score'
        return f'3 of 3 nights collected. {action} after the next qualifying night.'
    return f'{collected} of 3 nights collected. Scoring needs three earlier nights in {BASELINE_DAYS} days.'


def _daily_recovery(day, days, now):
    prior = days[-BASELINE_DAYS:]
    # Preserve the individual coverage diagnostics, even for partial nights.
    day['recoveryBaseline'] = {
        k: sum(d[k] is not None or k in d.get('quietSignals', ()) for d in prior)
        for k in RECOVERY_VITALS}
    references = _references(day, prior)
    day['recoveryEligible'] = recovery_eligible(day)
    day['recoveryPriorNights'] = len(references)
    day['recoveryNextNights'] = len(references) - (BASELINE_DAYS in references) + day['recoveryEligible']
    day['recovery'], day['alerts'], day['recoveryDrivers'] = _recovery_score(day, references.values())
    day['recoveryReason'] = recovery_reason(
        day, now=now, scored_before=any(d.get('recovery') is not None for d in days))


def signal_reasons(current, quiet, references):
    hrv = '' if current['hrv'] is not None else f"{current['pairs']} of 60 usable beat pairs"
    if current['seconds'] < 90:
        stress = f"{current['seconds']} of 90 seconds of pulse"
    elif hrv:
        stress = 'Needs HRV · ' + hrv
    elif current['movement'] is None:
        stress = f"{current['movementSeconds']} of 45 motion comparisons"
    elif current['movement'] > quiet:
        stress = 'Movement above your quiet threshold'
    elif references < 4:
        stress = f'{references} of 4 prior quiet windows'
    else:
        stress = ''
    return hrv, stress


def weekly(days):
    """Compare two trailing seven-day periods, excluding the in-progress day."""
    def samples(group):
        def measured(key):
            return [d[key] for d in group if d[key] is not None]
        nights = [d['sleep'] for d in group if d['sleep']['complete']]
        onsets = []
        for night in nights:
            start = next((a for a,b,k in night['stages'] if k != 'Awake'), None)
            if start is not None:
                t = datetime.fromtimestamp(start, ZONE)
                onsets.append(t.hour * 60 + t.minute)
        observed = [d['training'] for d in group if d['training']['observed'] >= 8*3600]
        strength = [d['training']['minutes'] for d in group if d['training']['minutes']]
        return [onsets, [s.get('totalAsleep', s['asleep']) for s in nights], measured('steps'),
                [sum(d['zones'][1:4]) for d in observed],
                [sum(d['zones'][4:]) for d in observed],
                measured('vo2'), measured('rhr'), strength, measured('lean')]

    def zone_minutes(seconds):
        return round(sum(seconds) / 60)

    def onset_spread(times):
        # Unwrap at the largest unused gap on the clock, so a cluster across
        # midnight (or noon for daytime sleepers) stays together.
        ordered = sorted(times)
        following = ordered[1:] + [ordered[0] + 1440]
        _, start = max((b - a, b) for a, b in zip(ordered, following))
        return round(stats.pstdev((t - start) % 1440 for t in ordered), 1)

    metrics = [
        ('Sleep onset spread', 'min', 4, onset_spread),
        ('Time asleep', 'min', 4, median),
        ('Steps', '/day', 4, median),
        ('Zones 1–3', 'min', 5, zone_minutes),
        ('Zones 4–5', 'min', 5, zone_minutes),
        ('VO₂ max', 'ml/kg/min', 1, median),
        ('Resting pulse', 'bpm', 4, median),
        ('Strength sessions', 'min', 1, sum),
        ('Lean mass', '%', 1, median),
    ]
    result = []
    for (name, unit, required, reduce), prior, current in zip(
            metrics, samples(days[-14:-7]), samples(days[-7:])):
        result.append(dict(name=name, unit=unit, required=required,
                           previousCount=len(prior), currentCount=len(current),
                           previous=reduce(prior) if len(prior) >= required else None,
                           current=reduce(current) if len(current) >= required else None))
    return result


def week_progress(days):
    """A rolling preview, including today. Never used for weekly changes."""
    recent = days[-7:]
    pulse = [d['training']['observed'] for d in recent if d['training']['observed']]
    active = [d['activity']['activeMin'] for d in recent if d['activity']['activeMin'] is not None]
    sleep = [s.get('totalAsleep', s['asleep']) for s in (d['sleep'] for d in recent) if s['complete']]
    resting = [d['rhr'] for d in recent if d['rhr'] is not None]
    return dict(pulseSeconds=sum(pulse), pulseDays=len(pulse),
                activeMin=round(sum(active), 1) if active else None, motionDays=len(active),
                asleep=median(sleep), nights=len(sleep), rhr=median(resting), rhrDays=len(resting))


def _active_minutes(day_rows, quiet):
    """Estimate daily movement minutes from 1-second IMU motion comparisons, independent of pulse."""
    observed = sum(r.get('movementSeconds', 0) for r in day_rows if r.get('movement') is not None)
    if not observed:
        return dict(activeMin=None, moderateMin=None, vigorousMin=None, observedMin=0.0)
    active = sum(r.get('movementSeconds', 0) for r in day_rows
                 if r.get('movement') is not None and r['movement'] > quiet)
    vigorous = sum(r.get('movementSeconds', 0) for r in day_rows
                   if r.get('movement') is not None and r['movement'] > quiet * 3)
    return dict(
        activeMin=round(active / 60, 1),
        moderateMin=round(max(0, active - vigorous) / 60, 1),
        vigorousMin=round(vigorous / 60, 1),
        observedMin=round(observed / 60, 1),
    )


def _compact_day(d, *, include_activity=True):
    out = dict(
        date=d['date'], rhr=d['rhr'], hrv=d['hrv'], resp=d['resp'],
        recoveryReason=d.get('recoveryReason'),
        recovery=d['recovery'], cardio=d['training']['cardio'],
        asleep=d['sleep'].get('totalAsleep', d['sleep']['asleep'] if d['sleep']['complete'] else None),
    )
    if 'recoverySource' in d:
        out['recoverySource'] = d['recoverySource']
    if include_activity:
        out['activeMin'] = d.get('activity', {}).get('activeMin')
    return out


def _long_days(db, today, now, recent_days, first_recent_date, pref, thresholds, quiet, first, marks=()):
    """Return up to 90 daily summaries, caching completed days earlier than the 15-21d window.

    Include the reference nights before the 90-day display horizon
    so scores at the start of a moving 90-day window remain stable as days advance.
    """
    first_date = datetime.fromisoformat(first).date() if first != '0000' else None
    horizon_start = max(today - timedelta(days=89), first_date) if first_date else today - timedelta(days=89)
    ref_start = horizon_start - timedelta(days=BASELINE_DAYS)
    if first_date:
        ref_start = max(ref_start, first_date)
    if ref_start >= first_recent_date:
        return [_compact_day(d) for d in recent_days if d['date'] >= horizon_start.isoformat()]
    first_clamp = stamp(first_date, '00:00') if first_date else -float('inf')
    own_tx = not db.in_transaction
    if own_tx:
        db.execute('BEGIN')
    try:
        lo_bound = max(first_clamp, stamp(ref_start - _LEAD, '00:00'))
        hi_bound = stamp(first_recent_date, '00:00')
        earliest = db.execute("SELECT min(t) FROM packets WHERE t>=? AND t<?", (lo_bound, hi_bound)).fetchone()[0]
        if earliest is None:
            return [_compact_day(d) for d in recent_days if d['date'] >= horizon_start.isoformat()]
        start_day = max(ref_start, datetime.fromtimestamp(earliest, ZONE).date())
        older_dates = []
        cur = start_day
        while cur < first_recent_date:
            older_dates.append(cur)
            cur += timedelta(days=1)
        if not older_dates:
            return [_compact_day(d) for d in recent_days if d['date'] >= horizon_start.isoformat()]
        sig = archive.packet_cache_key(db)
        scope = sig[0] if sig else None
        book = logbook.read(db, older_dates[0].isoformat(), (first_recent_date - timedelta(days=1)).isoformat())
        pref_key = (quiet, tuple(thresholds), pref.get('restGoal'), pref.get('alarm'),
                    pref.get('maxHR'), pref.get('first', '0000'))
        older_full = []
        missing_range = []
        cached_by_date = {}
        if scope is not None:
            bounds_lo = max(first_clamp, stamp(older_dates[0] - _LEAD, '00:00'))
            bounds = archive.packet_bounds(db, sig, bounds_lo, hi_bound + _EDGE)
            by_bucket = {b: (last, n, rev) for b, last, n, rev in bounds}
            for d_obj in older_dates:
                key = d_obj.isoformat()
                prev_t = int(max(first_clamp, stamp(d_obj - _LEAD, '00:00')) // 300) * 300
                hi_t = int(stamp(d_obj + timedelta(days=1), '00:00')) + _EDGE
                win_sig = tuple((b, by_bucket[b]) for b in range(prev_t, hi_t, 300) if b in by_bucket)
                entry = book.get(key, {}).get('value', {})
                cache_k = (scope, key, pref_key, win_sig, json.dumps(entry, sort_keys=True),
                           _marks_between(marks, prev_t, hi_t))
                with _lock:
                    hit = _day_cache.get(cache_k)
                    if hit is not None:
                        _day_cache.move_to_end(cache_k)
                if hit is not None:
                    cached_by_date[key] = (cache_k, hit)
                else:
                    missing_range.append((d_obj, cache_k))
        else:
            missing_range = [(d_obj, None) for d_obj in older_dates]
        rows_older = []
        if missing_range:
            fetch_lo = max(first_clamp, stamp(missing_range[0][0] - _LEAD, '00:00'))
            fetch_hi = stamp(missing_range[-1][0] + timedelta(days=1), '00:00')
            rows_older = blocks(db, fetch_lo, fetch_hi + _EDGE)
        miss_map = {d_obj.isoformat(): ck for d_obj, ck in missing_range}
        for d_obj in older_dates:
            key = d_obj.isoformat()
            hi = stamp(d_obj + timedelta(days=1), '00:00')
            if key in cached_by_date:
                daily = _copy_daily(cached_by_date[key][1])
                _daily_recovery(daily, older_full, hi)
                older_full.append(daily)
                continue
            entry = book.get(key, {}).get('value', {}) if key >= first else {}
            lo = stamp(d_obj, '00:00')
            previous = max(first_clamp, stamp(d_obj - _LEAD, '00:00'))
            overnight = [r for r in rows_older if previous <= r['t'] < hi + _EDGE]
            current = [r for r in overnight if lo <= r['t'] < hi]
            night = sleep_summary(d_obj, overnight, entry, pref, hi + _EDGE,
                                  _marks_between(marks, previous, hi + _EDGE))
            base_daily = dict(date=key, sleep=night, steps=entry.get('steps'),
                              lean=entry.get('lean'), vo2=entry.get('vo2'))
            _night_signals(base_daily, overnight, current, quiet)
            base_daily['training'] = training(current, entry.get('sessions', []), thresholds,
                                              base_daily['rhr'] if night['complete'] else None, pref.get('maxHR'))
            base_daily['activity'] = _active_minutes(current, quiet)
            ck = miss_map.get(key)
            if ck is not None:
                with _lock:
                    _day_cache[ck] = base_daily
                    if len(_day_cache) > 180:
                        _day_cache.popitem(last=False)
            daily = dict(base_daily)
            _daily_recovery(daily, older_full, hi)
            older_full.append(daily)
        # Score the recent days again with all their earlier nights, so that
        # every view of a day shows one number. The caller owns these copies.
        stitched = list(older_full)
        for d in recent_days:
            d_hi = stamp(datetime.fromisoformat(d['date']).date() + timedelta(days=1), '00:00')
            _daily_recovery(d, stitched, min(now, d_hi))
            stitched.append(d)
        cutoff_iso = horizon_start.isoformat()
        return [_compact_day(d) for d in stitched if d['date'] >= cutoff_iso]
    finally:
        if own_tx and db.in_transaction:
            db.execute('ROLLBACK')


def _personal_baselines(long_days):
    """Compute personal rolling range bands (20th–80th percentile) over up to 30 prior days."""
    if not long_days:
        return {}
    today_d = long_days[-1]
    prior = long_days[:-1][-30:]
    result = {}
    for key in ('recovery', 'hrv', 'rhr', 'resp', 'asleep', 'cardio', 'activeMin'):
        vals = sorted(d[key] for d in prior if d.get(key) is not None)
        if len(vals) < 3:
            continue
        n = len(vals)
        lo_v = vals[max(0, int((n - 1) * 0.2))]
        hi_v = vals[min(n - 1, int(math.ceil((n - 1) * 0.8)))]
        med_v = median(vals)
        cur = today_d.get(key)
        status = None
        if cur is not None:
            status = 'low' if cur < lo_v else 'high' if cur > hi_v else 'in'
        result[key] = dict(lo=round(lo_v, 1), median=med_v, hi=round(hi_v, 1),
                           count=n, current=cur, status=status)
    return result


def _coach_insights(day, days, long_days, baselines, stress, current, need, bedtime, wake_at):
    """Deterministic local coaching insights grounded strictly in observed measurements."""
    night = day['sleep']
    rec = day.get('recovery')
    prior_cardio = [d['training']['cardio'] for d in days[:-1][-7:] if d['training'].get('cardio') is not None]
    avg_cardio = round(sum(prior_cardio) / len(prior_cardio)) if len(prior_cardio) >= 3 else None
    target_cardio = None
    if rec is not None:
        anchor = avg_cardio if avg_cardio is not None else 45
        if rec >= 67:
            lo_t = min(74, max(25, anchor))
            target_cardio = [lo_t, min(92, lo_t + 18)]
        elif rec >= 34:
            lo_t = min(70, max(15, anchor - 8))
            target_cardio = [lo_t, min(84, lo_t + 14)]
        else:
            target_cardio = [5, max(20, min(45, anchor - 10))]

    cards = []
    if rec is not None:
        tone = 'good' if rec >= 67 else 'steady' if rec >= 34 else 'caution'
        tier = 'Primed for strain' if rec >= 67 else 'Balanced readiness' if rec >= 34 else 'Prioritize recovery'
        hrv_b = baselines.get('hrv')
        hrv_note = ''
        if hrv_b and day.get('hrv') is not None:
            diff = round(day['hrv'] - hrv_b['median'], 1)
            hrv_note = f" Overnight HRV is {'+' if diff > 0 else ''}{diff} ms vs your {hrv_b['count']}-day baseline."
        cards.append(dict(hub='today', tone=tone, kicker='Readiness', title=tier,
                          value=f'{rec}/100',
                          detail=(f"Recovery {rec}/100." + hrv_note
                                  + (f" Suggested cardio target {target_cardio[0]}–{target_cardio[1]}." if target_cardio else '')).strip()))
    else:
        collected = day.get('recoveryNextNights', 0)
        ready = collected >= 3
        cards.append(dict(hub='today', tone='steady', kicker='Readiness',
                          title='Baseline ready' if ready else f'{collected} of 3 qualifying nights',
                          value='Ready' if ready else 'Building',
                          detail=day.get('recoveryReason') or 'Collecting overnight HR, HRV, breathing and sleep coverage.'))

    if night.get('complete'):
        asleep = night.get('totalAsleep', night['asleep'])
        goal = night['goal']
        gap = asleep - goal
        tone = 'good' if gap >= -15 else 'steady' if gap >= -60 else 'caution'
        h_s, m_s = divmod(int(asleep), 60)
        delta_txt = (f'{abs(round(gap))} min above goal.' if gap >= 0
                     else f'{abs(round(gap))} min below your {goal} min goal.')
        cards.append(dict(hub='sleep', tone=tone, kicker='Sleep',
                          title=f'{h_s}h {m_s:02d}m estimated sleep',
                          value=f"{night.get('totalPerformance', night['performance'])}%",
                          detail=f"{delta_txt} Tonight's target need is {need} min."))
    else:
        cards.append(dict(hub='sleep', tone='steady', kicker='Sleep',
                          title='Awaiting overnight coverage',
                          value='—',
                          detail=night.get('reason') or 'Wear the strap overnight for sleep staging and goal tracking.'))

    cardio = day['training'].get('cardio')
    act_min = day.get('activity', {}).get('activeMin')
    if cardio is not None:
        if target_cardio:
            in_t = target_cardio[0] <= cardio <= target_cardio[1]
            above_t = cardio > target_cardio[1]
            tone = 'caution' if above_t else 'good' if in_t else 'steady'
            status_txt = ('Above today\'s target range — prioritize cooldown.' if above_t else
                          'Inside today\'s target load range.' if in_t else
                          f'Room for {max(1, target_cardio[0] - round(cardio))}+ more cardio load today.')
        else:
            tone = 'steady'
            status_txt = f"{round(day['training']['observed'] / 60)} min of pulse observed today."
        act_note = f' {round(act_min)} active motion min (IMU estimate).' if act_min else ''
        cards.append(dict(hub='fitness', tone=tone, kicker='Cardio load',
                          title=f'Load {cardio} · ' + (f'target {target_cardio[0]}–{target_cardio[1]}' if target_cardio else 'tracking'),
                          value=str(cardio),
                          detail=status_txt + act_note))

    if day.get('alerts'):
        cards.append(dict(hub='vitals', tone='caution', kicker='Vitals check',
                          title=f"{len(day['alerts'])} metric{'s' if len(day['alerts']) != 1 else ''} outside personal range",
                          value='Watch',
                          detail=' · '.join(day['alerts'])))
    elif baselines:
        vital_b = [baselines[k] for k in ('hrv', 'rhr', 'resp')
                   if k in baselines and baselines[k].get('status') is not None]
        if vital_b:
            in_range = sum(1 for b in vital_b if b['status'] == 'in')
            cards.append(dict(hub='vitals', tone='good' if in_range == len(vital_b) else 'steady',
                              kicker='Health vitals',
                              title=f"{in_range} of {len(vital_b)} vital{'s' if len(vital_b) != 1 else ''} inside personal range",
                              value=f'{in_range}/{len(vital_b)}',
                              detail='HRV, resting HR and breathing compared against your 20th–80th percentile baseline.'))

    headline = cards[0]['detail'] if cards else 'Wear your strap to build daily coaching baselines.'
    return dict(headline=headline, targetCardio=target_cardio, cards=cards[:4])


def _paired_nights(db, path):
    """Only the currently enrolled archive can use the paired recovery summaries."""
    try:
        base = Path(path).parent
        root = base / 'Phone'
        file = root / 'night-comparison.json'
        if file.is_symlink() or not file.is_file() or file.stat().st_size > 65536 or file.stat().st_mode & 0o077:
            return None
        check = json.loads(file.read_bytes())
        since = db.execute("SELECT v FROM meta WHERE k='collect_since'").fetchone()
        pin = db.execute("SELECT v FROM meta WHERE k='device'").fetchone()
        if (not since or not pin or pin[0] == 'demo'
                or (base/'selected-whoop.sha256').read_text().strip() != pin[0]
                or check['since'] != math.ceil(float(since[0])*1000)
                or check['paired'] != (root/'paired.sha256').stat().st_mtime_ns
                or type(check['received']) is not int or not isinstance(check.get('days'), list)
                or not isinstance(check.get('scores', {}), dict)):
            return None
        return check
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return None


def _comparison_view(check, now):
    if not check or not 0 <= now-check['received'] < 86400:
        return None
    return {key: check[key] for key in ('build','received','radio','retry','asOf','days') if key in check}


def _apply_phone_scores(days, long_days, check, first, now):
    """Project one device decision across all date-indexed views, after Mac scoring.

    Never mutate the underlying cached night, reuse a score from another wake
    date, or make the independent staging pass depend on phone connectivity.
    """
    if not check or check.get('asOf', 0) > now+120:
        return
    decisions = dict(check.get('scores', {}))
    for row in check.get('days', []):
        if row.get('start') and row.get('end') and row['end'] <= now+120:
            decisions[row['date']] = row
        else:
            decisions.pop(row['date'], None)
    for day in [*days, *long_days]:
        key = day['date']
        phone = decisions.get(key)
        if not phone or key < first or phone['end'] > now+120:
            day['recoverySource'] = 'Mac'
            continue
        prior = phone['baselineNights']
        eligible = phone['eligible']
        score = phone['recovery']
        following = phone.get('nextBaselineNights', min(BASELINE_DAYS, prior + int(eligible)))
        if score is not None:
            reason = ''
        elif phone.get('provisional'):
            reason = 'Still asleep, or waking up is not confirmed yet.'
        elif eligible:
            reason = f'Pixel baseline · {prior} of 3 earlier qualifying nights.'
        elif phone['restMin'] < 180:
            reason = f"Your phone recorded {phone['restMin']} of 180 required minutes of sleep."
        else:
            reason = 'Pixel lacks enough quiet windows for all three overnight signals.'
        day.update(recovery=score, recoverySource='Pixel', recoveryReason=reason)
        if 'sleep' not in day:
            continue
        drivers = {}
        x = phone.get('inputs')
        if score is not None and x and len(x) == 8:
            for i, name in enumerate(('hrv','rhr','resp','rest')):
                drivers[name] = dict(z=round(x[i], 2), delta=round(x[i+4], 1),
                                     impact=round(-x[i] if i in (1, 2) else x[i], 2))
        day.update(recoveryPriorNights=prior, recoveryEligible=eligible, recoveryNextNights=following,
                   recoveryDrivers=drivers, recoveryBaseline=dict.fromkeys(RECOVERY_VITALS, prior))


def summary(db, now=None, *, dashboard=False):
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, ZONE).date()
    own_tx = not db.in_transaction
    if own_tx:
        db.execute('BEGIN')
    try:
        # Older reference nights come from the cached long history. Keep the
        # existing 15-day sweep for new installations with no earlier packets.
        stress_start = stamp(today - timedelta(days=15), '00:00')
        first_row = db.execute("""SELECT t FROM packets WHERE t>=? AND t<?
                                  ORDER BY t LIMIT 1""", (stamp(today - timedelta(days=21), '00:00'),
                                                           stamp(today - timedelta(days=14), '00:00'))).fetchone()
        limit = min(21, (today - datetime.fromtimestamp(first_row[0], ZONE).date()).days + 1) if first_row else 15
        dates = [today - timedelta(days=i) for i in reversed(range(limit))]
        book = logbook.read(db, dates[0].isoformat(), today.isoformat())
        pref = book.get('settings', {}).get('value', {})
        quiet = pref.get('quiet', 15)
        thresholds = zone_thresholds(pref)
        first = max((dates[0]-_LEAD).isoformat(), pref.get('first','0000'))
        first_stamp = stamp(datetime.fromisoformat(first).date(), '00:00')
        rows = blocks(db, first_stamp, now)
        marks = _sleep_marks(db)
        sig = archive.packet_cache_key(db) if blocks is _BLOCKS_ORIG else None
        scope = sig[0] if sig else None
        by_bucket = None
        pref_key = (quiet, tuple(thresholds), pref.get('restGoal'), pref.get('alarm'),
                    pref.get('maxHR'), pref.get('first', '0000'))
        if scope is not None:
            bounds = archive.packet_bounds(db, sig, first_stamp, now) if first_stamp < now else []
            by_bucket = {b: (last, n, rev) for b, last, n, rev in bounds}
        days = []
        recent_coverage = None
        peak = pref.get('maxHR')
        for day in dates:
            key = day.isoformat()
            entry = book.get(key, {}).get('value', {}) if key >= first else {}
            lo, hi = stamp(day,'00:00'), stamp(day+timedelta(days=1),'00:00')
            previous = stamp(day - _LEAD, '00:00')
            cache_k = None
            cached_daily = None
            if by_bucket is not None and day < today and hi + _EDGE <= now:
                prev_t = int(max(first_stamp, previous) // 300) * 300
                hi_t = int(hi) + _EDGE
                win_sig = tuple((b, by_bucket[b]) for b in range(prev_t, hi_t, 300) if b in by_bucket)
                cache_k = (scope, key, pref_key, win_sig, json.dumps(entry, sort_keys=True),
                           _marks_between(marks, prev_t, hi_t))
                with _lock:
                    hit = _day_cache.get(cache_k)
                    if hit is not None:
                        _day_cache.move_to_end(cache_k)
                        cached_daily = _copy_daily(hit)
            if cached_daily is not None:
                daily = cached_daily
                night = daily['sleep']
                sessions = entry.get('sessions', [])
            else:
                overnight = [r for r in rows if previous <= r['t'] < hi + _EDGE]
                current = [r for r in overnight if lo <= r['t'] < hi]
                night = sleep_summary(day, overnight, entry, pref, hi + _EDGE if cache_k is not None else now,
                                      _marks_between(marks, previous, hi + _EDGE))
                if day == today:
                    night['rawCoverage'] = None
                    if night.get('source') != 'planned':
                        night['rawCoverage'] = evidence.night_coverage(
                            db, max(first_stamp, night['start']), min(now, night['end']))
                    else:
                        # Keep the sensor diagnostic available without inventing a night.
                        minute = int(now // 60) * 60
                        recent_coverage = evidence.night_coverage(db, max(first_stamp, minute - 3600), minute)
                sessions = entry.get('sessions', [])
                base_daily = dict(date=key, sleep=night, steps=entry.get('steps'),
                                  lean=entry.get('lean'), vo2=entry.get('vo2'))
                _night_signals(base_daily, overnight, current, quiet)
                base_daily['training'] = training(current, sessions, thresholds,
                                                  base_daily['rhr'] if night['complete'] else None, peak)
                base_daily['activity'] = _active_minutes(current, quiet)
                if cache_k is not None:
                    with _lock:
                        _day_cache[cache_k] = base_daily
                        if len(_day_cache) > 180:
                            _day_cache.popitem(last=False)
                    daily = _copy_daily(base_daily)
                else:
                    daily = base_daily
            daily['vo2Estimated'] = False
            if not daily['vo2'] and daily['rhr'] and peak and peak > daily['rhr']:
                daily.update(vo2=round(15.3*peak/daily['rhr'],1), vo2Estimated=True)
            _daily_recovery(daily, days, now)
            days.append(daily)
        day = days[-1]
        deficit = sum(max(0, s['goal']-s.get('totalAsleep', s['asleep'])) for s in
                      (d['sleep'] for d in days[-3:]) if s['complete'])
        need = day['sleep']['goal'] + min(60, round(deficit/3))
        wake = pref.get('alarm', '07:00')
        wake_at = stamp(today + timedelta(days=int(stamp(today,wake) <= now)), wake)
        # Live vital estimates use the last five minutes, independent of day boundaries.
        stream = db.execute("""SELECT t,kind,vals FROM packets WHERE t BETWEEN ? AND ?
                 AND kind IN ('standard','motion','history','realtime') ORDER BY t,id""",
                            (max(first_stamp, now-300), now))
        current = block(now-300, ((t,k,json.loads(v)) for t,k,v in stream))
        if current['lastRR'] is None:
            current['lastRR'] = next((dict(r['lastRR']) for r in reversed(rows)
                                      if r['lastRR'] and r['lastRR']['t'] >= now - 86400), None)
        optical = None
        if current['movement'] is not None and current['movement'] <= quiet:
            optical = optical_rate(db, max(first_stamp, now-145), now)
        # Current stress uses a rolling window. Keep earlier historical scores
        # separate and exclude the overlapping five minutes from its reference.
        stress_rows = rows if limit == 15 else [r for r in rows if r['t'] >= stress_start]
        trace, ref_hr, ref_hrv = _stress_scan(stress_rows, quiet, cutoff=now - 300, trace_start=lo)
        current['hrvReason'], current['stressReason'] = signal_reasons(current, quiet, len(ref_hr))
        latest = None
        if (len(ref_hr) >= 4 and current['seconds'] >= 90 and current['hrv'] is not None
                and current['hr'] is not None and current['movement'] is not None
                and current['movement'] <= quiet):
            score = 1 + .45*z(current['hr'], ref_hr, 5) - .35*z(current['hrv'], ref_hrv, 8)
            latest = round(max(0, min(3, score)), 2)
        today_rows = [r for r in rows if r['t'] >= lo]
        active_bins = [r['t'] for r in today_rows if r['movement'] is not None and r['movement'] > quiet]
        long_days = _long_days(db, today, now, days, dates[0], pref, thresholds, quiet, pref.get('first', '0000'), marks)
        identity = getattr(db, 'identity', None)
        check = _paired_nights(db, identity[0]) if isinstance(identity, tuple) else None
        _apply_phone_scores(days, long_days, check, pref.get('first','0000'), now)
        series = [_compact_day(d, include_activity=False) for d in days[-14:]]
        baselines = _personal_baselines(long_days)
        insights = _coach_insights(day, days, long_days, baselines, latest, current, need, wake_at - need * 60, wake_at)
        report = dict(today=day, thresholds=thresholds, current={k:current[k] for k in
                    ('hr','hrv','resp','seconds','movement','pairs','lastRR','hrvReason',
                     'stressReason')}, stress=latest,
                    trace=trace, stressActive=active_bins, stressDay=[lo, hi],
                    week=weekly(days[:-1]), weekProgress=week_progress(days), recentCoverage=recent_coverage,
                    sleepHistory=[dict(date=d['date'], sleep=d['sleep']) for d in days[-8:-1]
                                  if d['training']['observed'] or d['sleep'].get('source') == 'logged'
                                  or d['sleep'].get('episodes')],
                    days=series, longDays=long_days,
                    baselines=baselines, insights=insights, activity=day['activity'],
                    bedtime=wake_at-need*60, wake=wake_at,
                    trend=[[d['date'],d['recovery'],d['training']['cardio']] for d in days[-7:]],
                    sessions=sessions, oxygen=entry.get('oxy'), referenceBreaths=entry.get('breaths'),
                    opticalRhythm=optical, measuredMax=pref.get('maxHR'), now=now)
        if dashboard and (view := _comparison_view(check, now)):
            report['pixelCheck'] = view
        return report
    finally:
        if own_tx and db.in_transaction:
            db.execute('ROLLBACK')
