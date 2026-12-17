"""Signal coverage from device clocks. Do not equate packet counts with samples."""
from collections import OrderedDict
import json
import math
import struct
import threading

import archive


_burst_cache = OrderedDict()
_night_cache = OrderedDict()
_burst_lock = threading.Lock()


def _raw_clock(kind, raw):
    """Only frames with the complete observed sample layout qualify."""
    version = 10 if kind == 'motion' else 11
    size = 1928 if version == 10 else 1932
    if not raw or len(raw) != size or raw[4:6] != bytes([43, version]):
        return None
    if version == 11 and (raw[18:20] != bytes([50, 4])
                          or raw[1293:1296] != bytes([50, 2, 200])):
        return None
    index, seconds, ticks = struct.unpack_from('<IIH', raw, 7)
    if ticks >= 32768:
        return None
    return seconds * 32768 + ticks, index


def _clocks(db, start, end, identity):
    # The covering (kind,t,rowid) index lets warm calls avoid reading blobs.
    # Revisit only buckets which received a late batch or lost rows. Merge
    # *before* pairing so phone receipt jitter across a bucket never splits a pair.
    groups = db.execute("""SELECT kind,CAST(t/900 AS INTEGER)*900,min(id),max(id),count(*)
                           FROM packets WHERE kind IN ('motion','optical') AND t>=? AND t<?
                           GROUP BY 1,2""", (start, end)).fetchall()
    clocks = {'motion': set(), 'optical': set()}
    for kind, at, low, high, count in groups:
        lo, hi = max(at, start), min(at + 900, end)
        key = (identity, kind, lo, hi, low, high, count)
        with _burst_lock:
            ticks = _burst_cache.get(key) if identity else None
            if ticks is not None:
                _burst_cache.move_to_end(key)
        if ticks is None:
            rows = db.execute("""SELECT raw FROM packets WHERE kind=? AND t>=? AND t<?
                                 AND id<=?""", (kind, lo, hi, high))
            ticks = tuple(clock[0] for raw, in rows if (clock := _raw_clock(kind, raw)))
            if identity:
                with _burst_lock:
                    _burst_cache[key] = ticks
                    if len(_burst_cache) > 160:
                        _burst_cache.popitem(last=False)
        clocks[kind].update(ticks)
    return clocks['motion'] & clocks['optical']


def night_coverage(db, start, end):
    """Observed whole sensor seconds, including leading and trailing outages."""
    lo, hi = math.ceil(start), math.floor(end)
    if hi <= lo or hi - lo > 86400:
        return None
    own_tx = not db.in_transaction
    if own_tx:
        db.execute('BEGIN')
    try:
        if not {'id', 'raw', 't', 'kind'}.issubset(
                row[1] for row in db.execute('PRAGMA table_info(packets)')):
            return None
        identity = archive.packet_cache_key(db, span=(lo, hi))
        cache_key = None
        if identity is not None:
            sig = db.execute(
                """SELECT coalesce(min(id),0), coalesce(max(id),0), count(*)
                   FROM packets WHERE kind IN ('motion','optical') AND t>=? AND t<?""",
                (lo, hi),
            ).fetchone()
            cache_key = (identity, lo, hi, *sig)
            with _burst_lock:
                cached = _night_cache.get(cache_key)
                if cached is not None:
                    _night_cache.move_to_end(cache_key)
                    return dict(cached, bins=list(cached['bins']))
        pairs = _clocks(db, lo, hi, identity=identity)
    finally:
        if own_tx and db.in_transaction:
            db.execute('ROLLBACK')
    seconds = sorted({t // 32768 for t in pairs if lo <= t // 32768 < hi})
    # Equal-duration segments with integer-second boundaries. Keep true
    # denominators even on short, partial or daylight-saving nights.
    duration = hi - lo
    size = min(48, duration)
    hits = [0] * size
    longest, gap_start, previous = 0, None, lo - 1
    for second in seconds:
        hits[(second - lo) * size // duration] += 1
        if second - previous - 1 > longest:
            longest, gap_start = second - previous - 1, previous + 1
        previous = second
    if hi - previous - 1 > longest:
        longest, gap_start = hi - previous - 1, previous + 1
    edges = [math.ceil(i * duration / size) for i in range(size + 1)]
    result = dict(seconds=len(seconds), total=duration, start=lo,
                  longestGap=longest, gapStart=gap_start,
                  bins=[round(100 * n / (b - a), 1)
                        for n, a, b in zip(hits, edges, edges[1:])])
    if cache_key is not None:
        with _burst_lock:
            _night_cache[cache_key] = dict(result, bins=list(result['bins']))
            if len(_night_cache) > 64:
                _night_cache.popitem(last=False)
    return result


def paired(db, end):
    lanes = {}
    counts = {}
    for kind in ('motion', 'optical'):
        frames = {}
        for (raw,) in db.execute(
                "SELECT raw FROM packets WHERE kind=? AND t BETWEEN ? AND ? ORDER BY t DESC LIMIT 140",
                (kind,end-120,end)):
            clock = _raw_clock(kind, raw)
            if clock is not None:
                frames[clock[0]] = clock[1]
        lanes[kind] = frames
        counts[kind] = len(frames)
    times = sorted(lanes['motion'].keys() & lanes['optical'].keys())
    counts['paired'] = len(times)
    elapsed = good = 0
    for a,b in zip(times,times[1:]):
        if not .85 <= (b-a)/32768 <= 1.1:
            continue
        if all((frames[b]-frames[a]) % (1<<32) == 1 for frames in lanes.values()):
            good += 1
            elapsed += (b-a)/32768
    # A gap is defined between successive matched bursts. With fewer than
    # two bursts there is no interval on which to assess continuity.
    counts['gaps'] = len(times) - 1 - good if len(times) >= 2 else None
    if good >= 10:
        counts.update(motionHz=round(100*good/elapsed,2), opticalHz=round(50*good/elapsed,2))
    return counts


def summary(db, start, end, power, trend, *, thermal=None):
    row = db.execute("SELECT v FROM meta WHERE k='sleep_estimate'").fetchone()
    sleep = json.loads(row[0]) if row else None
    if thermal is None:
        n, lo, hi, dual = db.execute("""SELECT count(*), min(json_extract(vals,'$.temp')),
                    max(json_extract(vals,'$.temp')),
                    sum(json_extract(vals,'$.red')>0 AND json_extract(vals,'$.ir')>0)
                    FROM packets WHERE kind='history' AND t BETWEEN ? AND ?
                    AND json_extract(vals,'$.temp') IS NOT NULL""", (start, end)).fetchone()
    else:
        n, lo, hi, dual = thermal
    discharge = power.get('discharge')
    runtime = None
    if discharge and discharge > 0:
        runtime = dict(fullHours=round(100/discharge,1),
                       remainingHours=round(trend['level']/discharge,1))
    return dict(pairs=paired(db,end), sleep=sleep, runtime=runtime,
                thermal=dict(samples=n,lo=lo,hi=hi), redIr=dual or 0)
