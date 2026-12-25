"""Offline, experimental 30-second staging from a single uninterrupted RR source."""
from datetime import datetime, time, timedelta
from pathlib import Path
import json
import math
import sqlite3
import sys
import time as clock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import localzone

ZONE = localzone.ZONE
MIN_SECONDS = 1800


def night(now):
    today = datetime.fromtimestamp(now, ZONE)
    start = today.date() - timedelta(days=int(today.hour < 20))
    return (datetime.combine(start, time(20), ZONE).timestamp(),
            min(now, datetime.combine(start+timedelta(days=1), time(12), ZONE).timestamp()))


def longest(rows):
    """Align beat intervals to wall time without inventing beats during outages."""
    best = (0, [])
    origin = last = None
    beats = []
    for stamp, v in rows:
        rr = v.get('rr', [])
        if v.get('contact') == 0 or not all(
                isinstance(x, (int, float)) and 300 <= x <= 2000 for x in rr):
            origin = None
            continue
        if not rr:
            continue
        duration = sum(rr)/1000
        if (origin is None or stamp-last > 4 or stamp < last or
                abs(stamp-origin-beats[-1]-duration) > 2.5):
            origin = stamp-duration
            beats = [0.0]
        for ms in rr:
            beats.append(beats[-1]+ms/1000)
        last = stamp
        if not best[1] or beats[-1] > best[1][-1]:
            best = (origin, beats)
    return best


def classify(start, beats):
    import numpy as np
    import sleepecg
    model = sleepecg.load_classifier('wrn-gru-mesa', 'SleepECG')
    record = sleepecg.SleepRecord(
        sleep_stage_duration=30,
        recording_start_time=datetime.fromtimestamp(start, ZONE).time(),
        heartbeat_times=np.asarray(beats, dtype=float))
    return sleepecg.stage(model, record, return_mode='str').tolist()


def estimate(db, now, model=classify):
    lo, hi = night(now)
    boundary = db.execute("SELECT v FROM meta WHERE k='collect_since'").fetchone()
    if boundary:
        lo = max(lo, float(boundary[0]))
    candidates = []
    for kind in ('standard', 'realtime', 'history'):
        rows = db.execute('''SELECT t, vals FROM packets WHERE kind=? AND t BETWEEN ? AND ?
                             ORDER BY t,id''', (kind, lo, hi))
        start, beats = longest((t,json.loads(v)) for t,v in rows)
        if beats:
            candidates.append((beats[-1], start, kind, beats))
    out = dict(checked=now, seconds=0, stages=[], model='wrn-gru-mesa', window=lo)
    if not candidates:
        return out
    duration, start, kind, beats = max(candidates)
    out.update(seconds=int(duration), source=kind)
    if duration < MIN_SECONDS:
        return out
    labels = model(start, beats)
    # The GRU's feature windows need two minutes before and 150 s after.
    # Exclude incomplete windows, including a partial first or last epoch.
    for i, label in enumerate(labels):
        when = start + i*30
        if i < 4 or when < lo or (i+1)*30 + 150 > duration:
            continue
        if label not in ('WAKE','NREM','REM'):
            continue
        if out['stages'] and out['stages'][-1][2] == label and abs(out['stages'][-1][1]-when) < .01:
            out['stages'][-1][1] = when + 30
        else:
            out['stages'].append([when, when+30, label])
    return out


if __name__ == '__main__':
    db = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro', uri=True)
    try:
        print(json.dumps(estimate(db,clock.time()),allow_nan=False))
    finally:
        db.close()
