"""Signal coverage from device clocks. Do not equate packet counts with samples."""
import json
import struct


def paired(db, end):
    lanes = {}
    counts = {}
    for kind, version, length in [('motion',10,1928), ('optical',11,1932)]:
        frames = {}
        for (raw,) in db.execute(
                "SELECT raw FROM packets WHERE kind=? AND t BETWEEN ? AND ? ORDER BY t DESC LIMIT 140",
                (kind,end-120,end)):
            if len(raw) != length or raw[4:6] != bytes([43,version]):
                continue
            if version == 11 and (raw[18:20] != bytes([50,4])
                                  or raw[1293:1296] != bytes([50,2,200])):
                continue
            index, seconds, ticks = struct.unpack_from('<IIH',raw,7)
            if ticks < 32768:
                frames[seconds*32768+ticks] = index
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
    counts['gaps'] = max(0,len(times)-1-good)
    if good >= 10:
        counts.update(motionHz=round(100*good/elapsed,2), opticalHz=round(50*good/elapsed,2))
    return counts


def summary(db, start, end, power, trend):
    row = db.execute("SELECT v FROM meta WHERE k='sleep_estimate'").fetchone()
    sleep = json.loads(row[0]) if row else None
    n,lo,hi,dual = db.execute("""SELECT count(*), min(json_extract(vals,'$.temp')),
                max(json_extract(vals,'$.temp')),
                sum(json_extract(vals,'$.red')>0 AND json_extract(vals,'$.ir')>0)
                FROM packets WHERE kind='history' AND t BETWEEN ? AND ?
                AND json_extract(vals,'$.temp') IS NOT NULL""", (start,end)).fetchone()
    discharge = power.get('discharge')
    runtime = None
    if discharge and discharge > 0:
        runtime = dict(fullHours=round(100/discharge,1),
                       remainingHours=round(trend['level']/discharge,1))
    return dict(pairs=paired(db,end), sleep=sleep, runtime=runtime,
                thermal=dict(samples=n,lo=lo,hi=hi), redIr=dual or 0)
