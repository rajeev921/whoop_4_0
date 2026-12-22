"""Private monitoring queries. Raw host-time series remain in the local archive."""
from collections import Counter, OrderedDict
from itertools import chain
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import statistics
import threading
import time
import zlib
from zoneinfo import ZoneInfo

import archive
import coach
import evidence
import ownership
import protocol


_RETAINED_SOURCES = {
    'standard': 'Bluetooth pulse', 'realtime': 'Compact pulse', 'history': 'Strap history',
    'motion': 'Motion', 'optical': 'Optical', 'battery': 'Bluetooth charge',
    'vendor-battery': 'Strap charge',
}
_LOCK = threading.Lock()
_BUCKET_CACHE = OrderedDict()
_POWER_CACHE = OrderedDict()
_CHART_CACHE = OrderedDict()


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


_POWER_LIMIT = {'battery': 3000, 'event': 6000, 'vendor-battery': 3000}


def _power_value(kind, values, raw):
    row = json.loads(values)
    if kind == 'event':
        return row.get('event'), event_power(row, raw)
    return row['battery' if kind == 'battery' else 'vendor_battery']


def _power_samples(db, top, cached):
    """Maintain the latest bounded observations, even on late inserts."""
    samples = {}
    if cached and 0 <= top - cached[0] <= 8192:
        if cached[0] == top:
            return cached[1]
        # An ID range is normally just a few seconds. Do not rescan all
        # event timestamps to discover a single new battery observation.
        rows = db.execute("""SELECT kind,t,id,vals,raw FROM packets WHERE id>?
                            AND +kind IN ('battery','event','vendor-battery')
                            AND (kind!='vendor-battery' OR substr(raw,9,1)=x'01')""", (cached[0],))
        for kind, t, pid, val, raw in rows:
            samples.setdefault(kind, []).append((t, pid, _power_value(kind, val, raw)))
        if not samples:
            return cached[1]
        return {k: (sorted(old + samples[k], reverse=True)[:_POWER_LIMIT[k]] if k in samples else old)
                for k, old in cached[1].items()}
    for kind, limit in _POWER_LIMIT.items():
        valid = "AND substr(raw,9,1)=x'01'" if kind == 'vendor-battery' else ''
        rows = db.execute(f"""SELECT t,id,vals,raw FROM packets WHERE kind=? {valid}
                              ORDER BY t DESC,id DESC LIMIT ?""", (kind, limit))
        samples[kind] = [(t, pid, _power_value(kind, val, raw)) for t, pid, val, raw in rows]
    return samples


def _power_raw(db):
    own_tx = not db.in_transaction
    if own_tx:
        db.execute('BEGIN')
    try:
        sig = archive.packet_cache_key(db, power=True)
        top = db.execute('SELECT coalesce(max(id),0) FROM packets').fetchone()[0]
        with _LOCK:
            cached = _POWER_CACHE.get(sig) if sig else None
        samples = _power_samples(db, top, cached)
        if cached and samples is cached[1]:
            with _LOCK:
                if _POWER_CACHE.get(sig) is cached:
                    _POWER_CACHE[sig] = top, samples, cached[2]
                    _POWER_CACHE.move_to_end(sig)
            return cached[2]
    finally:
        if own_tx:
            db.execute('ROLLBACK')
    standard = [(t, value) for t, _, value in samples['battery']]
    events = []
    switch = None
    for t, _, (event, power) in samples['event']:
        if switch is None and event in (7, 8):
            switch = (t, event == 7)
        if power:
            events.append((t, power))
    replies = [(t, value) for t, _, value in samples['vendor-battery']]
    standard_latest = standard[0] if standard else None
    standard_trend = trend(standard[::-1])
    source = 'Bluetooth'
    event_latest = events[0] if events else None
    observed = standard_trend
    stamp = None
    level = None
    if events or replies:
        if replies and (not events or replies[0][0] > events[0][0]):
            source = 'Strap reply'
            segment = replies
        else:
            source = 'Strap event'
            segment = []
            for t, value in events:
                if value['charging'] != events[0][1]['charging']:
                    break
                segment.append((t, value['strap_charge']))
        stamp, level = segment[0]
        if switch and switch[0] <= stamp:
            segment = [(t, v) for t, v in segment if t >= switch[0]]
        observed = trend(segment[::-1])
    packed = (standard_latest, event_latest, switch, source, stamp, level, observed)
    if sig is not None:
        with _LOCK:
            _POWER_CACHE[sig] = top, samples, packed
            _POWER_CACHE.move_to_end(sig)
            if len(_POWER_CACHE) > 4:
                _POWER_CACHE.popitem(last=False)
    return packed


def power_summary(db, now):
    standard_latest, event_latest, switch, source, stamp, level, observed = _power_raw(db)
    result = dict(standard=standard_latest, source=source,
                  event=None, conflict=False, discharge=None, charging=None)
    if source == 'Bluetooth':
        return result, dict(observed)
    if event_latest:
        t, value = event_latest
        result.update(event=dict(t=t, **value))
        if now - t <= 180:
            result['charging'] = bool(value['charging'])
    if switch and (not event_latest or switch[0] > event_latest[0]) and now - switch[0] <= 180:
        result['charging'] = switch[1]
    result['stale'] = now - stamp > 180
    if standard_latest and abs(standard_latest[0] - stamp) <= 180:
        result['conflict'] = abs(standard_latest[1] - level) >= 5
    if (result['charging'] is False and not result['stale'] and observed['hours'] >= 4
            and observed['delta'] <= -5 and observed['per_hour'] is not None):
        result['discharge'] = abs(observed['per_hour'])
    return result, dict(observed)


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


_PRIO = {'standard': 3, 'realtime': 2, 'motion': 1}


def _hist_median(hist, total):
    mid1 = (total - 1) // 2
    mid2 = total // 2
    seen = 0
    v1 = None
    for bpm, cnt in enumerate(hist):
        if not cnt:
            continue
        seen += cnt
        if v1 is None and seen > mid1:
            v1 = bpm
        if seen > mid2:
            return v1 if mid1 == mid2 else (v1 + bpm) / 2
    return None


def _scan_slice(db, lo, hi, inclusive_end=False, max_id=None, coach_key=None):
    cmp_hi = '<=' if inclusive_end else '<'
    id_clause = ' AND id <= ?' if max_id is not None else ''
    params = (lo, hi, max_id) if max_id is not None else (lo, hi)
    motion = "kind='motion'" if coach_key else """(kind='motion' AND
                  (instr(vals,'"hr": null')=0 OR instr(vals,'"rr": []')=0))"""
    rows = db.execute(
        f"""SELECT t, kind,
                   CASE WHEN kind IN ('standard','battery','realtime','event','vendor-battery','history')
                          OR {motion}
                        THEN vals END,
                   CASE WHEN kind IN ('event','vendor-battery') THEN raw END
            FROM packets WHERE t >= ? AND t {cmp_hi} ?{id_clause} ORDER BY t, id""",
        params,
    )
    counts = {}
    hr, rr = {}, {}
    events, energy_strap, energy_bt, voltage, thermal_pts = [], [], [], [], []
    zero = 0
    therm_n = 0
    therm_lo = None
    therm_hi = None
    red_ir = 0
    # For a combined mobile report keep at most one five-minute chunk of
    # decoded data live. Neither cache ever holds packet JSON or raw blobs.
    coaching = []
    loads = json.JSONDecoder().decode
    for t, kind, s, raw in rows:
        counts[kind] = counts.get(kind, 0) + 1
        if s is None:
            continue
        vals = loads(s)
        if coach_key and kind in ('standard', 'realtime', 'motion', 'history'):
            coaching.append((t, kind, vals))
        sec = int(t)
        if kind == 'event':
            events.append([t, vals['event']])
            observation = event_power(vals, raw)
            if observation:
                energy_strap.append([t, observation['strap_charge']])
                if 'voltage_mv' in observation:
                    voltage.append([t, observation['voltage_mv']])
        elif kind == 'vendor-battery':
            if raw and len(raw) > 8 and raw[8] == 1:
                energy_strap.append([t, vals['vendor_battery']])
        elif kind == 'history':
            temp = vals.get('temp')
            if temp is not None:
                therm_n += 1
                if therm_lo is None or temp < therm_lo:
                    therm_lo = temp
                if therm_hi is None or temp > therm_hi:
                    therm_hi = temp
                thermal_pts.append((t, temp))
                r_val = vals.get('red')
                ir_val = vals.get('ir')
                if r_val and ir_val and r_val > 0 and ir_val > 0:
                    red_ir += 1
        if 'battery' in vals:
            energy_bt.append([t, vals['battery']])
        if vals.get('contact') == 0:
            continue
        if kind == 'standard' and not vals.get('hr'):
            zero += 1
        priority = _PRIO.get(kind, 0)
        bpm = vals.get('hr')
        if bpm and (sec not in hr or priority >= hr[sec][0]):
            hr[sec] = (priority, t, bpm)
        rr_vals = vals.get('rr')
        if rr_vals:
            if sec not in rr or priority > rr[sec][0]:
                rr[sec] = (priority, [])
            if priority == rr[sec][0]:
                rr[sec][1].extend((t, v) for v in rr_vals)
    if coach_key:
        coach.cached_block(coach_key, lambda: coaching)
    pulse_pts = []
    hr_hist = [0] * 256
    hr_lo = hr_hi = hr_first = hr_last = None
    hr_gaps = 0
    prev_t = None
    for _, pt, bpm in hr.values():
        pulse_pts.append((pt, bpm))
        if hr_hist is not None:
            if type(bpm) is int and 0 <= bpm < 256:
                hr_hist[bpm] += 1
            else:
                hr_hist = None
        if hr_lo is None or bpm < hr_lo:
            hr_lo = bpm
        if hr_hi is None or bpm > hr_hi:
            hr_hi = bpm
        if prev_t is None:
            hr_first = pt
        elif pt - prev_t > 5:
            hr_gaps += 1
        prev_t = hr_last = pt
    rr_pts = [point for _, pts in rr.values() for point in pts]
    return (counts, pulse_pts, rr_pts, events, energy_strap, energy_bt, voltage,
            thermal_pts, zero, therm_n, therm_lo, therm_hi, red_ir,
            hr_hist, hr_lo, hr_hi, hr_gaps, hr_first, hr_last)


class _ChartIndex:
    """Exact extrema, gaps and frequencies of the complete interior buckets.

    The moving time window can change the number of points and downsampling
    stride on every poll. Only skip points inside a *complete* group whose
    extrema we know. Partial groups and live edges are always read directly.
    """
    STEP = 32

    def __init__(self, points, gap, need_stats):
        self.size = len(points)
        self.counts = Counter(p[1] for p in points) if need_stats else None
        self.gaps = [b[0] for a, b in zip(points, points[1:]) if b[0] - a[0] > gap]
        self.extrema = []
        for i in range(0, len(points) - self.STEP + 1, self.STEP):
            low = high = i
            for j in range(i + 1, i + self.STEP):
                if points[j][1] < points[low][1]:
                    low = j
                elif points[j][1] > points[high][1]:
                    high = j
            self.extrema.append((low, high))

    def candidates(self, start, end, offset):
        step = self.STEP
        lo = max(0, (start - offset + step - 1) // step)
        hi = min(len(self.extrema), (end - offset) // step)
        if lo >= hi:
            return range(start, end)
        return chain(range(start, offset + lo * step),
                     (offset + i for pair in self.extrema[lo:hi] for i in pair),
                     range(offset + hi * step, end))

    def stats(self, points, offset):
        counts = self.counts.copy()
        counts.update(v for _, v in chain(points[:offset], points[offset + self.size:]))
        keys = sorted(counts)
        lower, upper = (len(points) - 1) // 2, len(points) // 2
        n = 0
        middle = None
        for value in keys:
            n += counts[value]
            if n > lower and middle is None:
                middle = value
            if n > upper:
                median = middle if lower == upper else (middle + value) / 2
                return keys[0], keys[-1], median


def _chart_index(key, points, first, last, gap, need_stats):
    with _LOCK:
        cached = _CHART_CACHE.get(key)
        if cached is not None:
            _CHART_CACHE.move_to_end(key)
            return cached
    cached = _ChartIndex(points[first:last], gap, need_stats)
    with _LOCK:
        _CHART_CACHE[key] = cached
        if len(_CHART_CACHE) > 9:
            _CHART_CACHE.popitem(last=False)
    return cached


_WEEK = 7 * 86400


def _chart_digest(key, payload):
    # Bind the derived values to this archive, slot revision, max ID and
    # packet count. Change the version if the chart selection rules change.
    return hashlib.sha256(b'chart-v1' + repr(key).encode() + payload).digest()


def _chart_disk(path, keys, found, cutoff, *, write=False):
    """Best-effort local cache of complete chart slices. No packet bytes or receipts."""
    if not keys:
        return
    disk = None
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
        disk = sqlite3.connect(path, timeout=.05)
        if write:
            def rows():
                for t, key in keys.items():
                    item = found[t]
                    if not all(isinstance(kind, str) for kind in item[0]):
                        continue
                    data = json.dumps(item, separators=(',', ':'), allow_nan=False).encode()
                    if len(data) <= 256 * 1024:
                        payload = zlib.compress(data, 1)
                        yield t, _chart_digest(key, payload), payload
            with disk:
                disk.execute('''CREATE TABLE IF NOT EXISTS charts(
                    t INTEGER PRIMARY KEY, digest BLOB, payload BLOB)''')
                disk.execute('DELETE FROM charts WHERE t<? OR t>=?', (cutoff, cutoff + _WEEK))
                disk.executemany('INSERT OR REPLACE INTO charts VALUES(?,?,?)', rows())
            return
        for t, digest, payload in disk.execute(
                'SELECT t,digest,payload FROM charts WHERE t BETWEEN ? AND ?', (min(keys), max(keys))):
            key = keys.get(t)
            if key is not None and isinstance(payload, bytes) and digest == _chart_digest(key, payload):
                item = json.loads(zlib.decompress(payload))
                # Restore the compact immutable pulse, RR and thermal pairs.
                for column in (1, 2, 7):
                    item[column] = list(map(tuple, item[column]))
                found[t] = tuple(item)
    except (OSError, sqlite3.Error, ValueError, TypeError, zlib.error):
        # A lost, damaged or busy cache never makes the archive unavailable.
        pass
    finally:
        if disk is not None:
            disk.close()


def _complete_slices(db, sig, bounds, prefetch_coach):
    """Resolve the interior from the pinned snapshot. Partial edges always use SQL."""
    found, missing = {}, {}
    with _LOCK:
        for t, last, count, revision in bounds:
            key = sig[0], t, last, count, revision
            item = _BUCKET_CACHE.get(key)
            if item is None:
                missing[t] = key
            else:
                _BUCKET_CACHE.move_to_end(key)
                found[t] = item
    if missing:
        # Reuse the enrollment and revision checks of the private coaching cache.
        private_cache = coach._disk_path(db, sig)
        end = int(time.time() // 300) * 300
        cutoff = end - _WEEK
        disk_keys = {t: k for t, k in missing.items() if private_cache and cutoff <= t < end}
        if disk_keys:
            path = private_cache.with_name('chart-cache.sqlite')
            _chart_disk(path, disk_keys, found, cutoff)
        save = {}
        for t, key in missing.items():
            if t not in found:
                coach_key = (*key, t, t + 300) if prefetch_coach else None
                found[t] = _scan_slice(db, t, t + 300, max_id=key[2], coach_key=coach_key)
                if t in disk_keys:
                    save[t] = key
            with _LOCK:
                _BUCKET_CACHE[key] = found[t]
                if len(_BUCKET_CACHE) > 4096:
                    _BUCKET_CACHE.popitem(last=False)
        if save:
            _chart_disk(path, save, found, cutoff, write=True)
    return [found[b[0]] for b in bounds]


def overview(db,status,span=3600,now=None, *, prefetch_coach=False):
    if span not in (300,3600,21600,86400,604800):
        raise ValueError('unsupported span')
    now=time.time() if now is None else now
    own_tx = not db.in_transaction
    if own_tx:
        db.execute('BEGIN')
    try:
        last=db.execute('SELECT max(t) FROM packets').fetchone()[0]
        end=last if last and now-last>max(span/2,120) else now
        start=end-span
        # Prefer the strap's standard live HR whenever the same second has multiple sources.
        power, charge_trend = power_summary(db, now)
        sig = archive.packet_cache_key(db)
        slices = []
        chart_key = None
        first_b = math.ceil(start / 300) * 300
        last_b = math.floor(end / 300) * 300
        if sig is not None and start >= 0 and last_b > first_b:
            if start < first_b:
                slices.append(_scan_slice(db, start, first_b, inclusive_end=False))
            bounds = archive.packet_bounds(db, sig, first_b, last_b)
            chart_key = sig[0], tuple(bounds)
            slices.extend(_complete_slices(db, sig, bounds, prefetch_coach))
            slices.append(_scan_slice(db, last_b, end, inclusive_end=True))
        else:
            slices.append(_scan_slice(db, start, end, inclusive_end=True))
        backup = backup_summary(db)
        retained = retained_days(db, now)
        ev_summary = None
        demo = db.execute("SELECT v FROM meta WHERE k='device'").fetchone()[0] == 'demo'

        counts = {}
        pulse = []
        intervals = []
        events, energy, volt, therm_pts = [], [], [], []
        zero = therm_n = red_ir = 0
        therm_lo = therm_hi = None
        hr_hist = [0] * 256
        hr_lo = hr_hi = prev_hr_t = None
        hr_gaps = 0
        use_bt = power['source'] == 'Bluetooth'
        for (c, s_pulse, s_rr, s_ev, s_es, s_eb, s_v, s_tp, s_z, s_tn, s_tlo, s_thi, s_ri,
             s_hist, s_hlo, s_hhi, s_hgaps, s_hfirst, s_hlast) in slices:
            for k, n in c.items():
                counts[k] = counts.get(k, 0) + n
            if s_pulse:
                pulse.extend(s_pulse)
                if hr_hist is not None:
                    if s_hist is None:
                        hr_hist = None
                    else:
                        for b_idx, b_cnt in enumerate(s_hist):
                            if b_cnt:
                                hr_hist[b_idx] += b_cnt
                if hr_lo is None or s_hlo < hr_lo:
                    hr_lo = s_hlo
                if hr_hi is None or s_hhi > hr_hi:
                    hr_hi = s_hhi
                hr_gaps += s_hgaps
                if prev_hr_t is not None and s_hfirst - prev_hr_t > 5:
                    hr_gaps += 1
                prev_hr_t = s_hlast
            if s_rr:
                intervals.extend(s_rr)
            if s_ev:
                events.extend(s_ev)
            if s_es:
                energy.extend(s_es)
            if use_bt and s_eb:
                energy.extend(s_eb)
            if s_v:
                volt.extend(s_v)
            if s_tp:
                therm_pts.extend(s_tp)
            zero += s_z
            if s_tn:
                therm_n += s_tn
                if therm_lo is None or s_tlo < therm_lo:
                    therm_lo = s_tlo
                if therm_hi is None or s_thi > therm_hi:
                    therm_hi = s_thi
                red_ir += s_ri
        ev_summary = evidence.summary(db, start, end, power, charge_trend, thermal=(therm_n, therm_lo, therm_hi, red_ir))
    finally:
        if own_tx and db.in_transaction:
            db.execute('ROLLBACK')

    if use_bt and energy:
        energy.sort(key=lambda x: x[0])
    def compact(points, gap, cap, index, offset):
        n_pts = len(points)
        if n_pts <= cap:
            return [list(point) for point in points]
        # Keep extrema per bucket in original order.
        out = []
        buckets = max(50, cap // 2 - 50)
        stride = (n_pts + buckets - 1) // buckets
        for i in range(0, n_pts, stride):
            end_i = min(i + stride, n_pts)
            if end_i - i <= 4:
                out.extend(points[i:end_i])
                continue
            first_pt = points[i]
            lo_v = hi_v = first_pt[1]
            lo_j = hi_j = i
            candidates = index.candidates(i + 1, end_i, offset) if index else range(i + 1, end_i)
            for j in candidates:
                val = points[j][1]
                if val < lo_v:
                    lo_v = val
                    lo_j = j
                if val > hi_v:
                    hi_v = val
                    hi_j = j
            last_j = end_i - 1
            out.append(first_pt)
            if lo_j <= hi_j:
                if lo_j != i and lo_j != last_j:
                    out.append(points[lo_j])
                if hi_j != lo_j and hi_j != i and hi_j != last_j:
                    out.append(points[hi_j])
            else:
                if hi_j != i and hi_j != last_j:
                    out.append(points[hi_j])
                if lo_j != i and lo_j != last_j:
                    out.append(points[lo_j])
            out.append(points[last_j])
        # Mark the first retained point after any real gap, regardless of downsampling.
        missing = []
        def find_gaps(a, b):
            missing.extend(points[k][0] for k in range(a, b)
                           if points[k][0] - points[k-1][0] > gap)
        if index:
            find_gaps(1, offset+1)
            missing.extend(index.gaps)
            find_gaps(offset + index.size, n_pts)
        else:
            find_gaps(1, n_pts)
        if not missing:
            return [[t, v, False] for t, v in out]
        result = []
        j = 0
        m_len = len(missing)
        for t, v in out:
            new = j < m_len and missing[j] <= t
            while j < m_len and missing[j] <= t:
                j += 1
            result.append([t, v, new])
        return result
    def series(points, gap=5, cap=900, stats_fast=None, column=None):
        if not points:
            return dict(n=0, points=[])
        index, offset = None, 0
        if chart_key and column and len(points) > 4096:
            offset = len(slices[0][column]) if start < first_b else 0
            last = len(points) - len(slices[-1][column])
            if last - offset > 4096:
                index = _chart_index((chart_key, column, gap, stats_fast is None), points,
                                     offset, last, gap, stats_fast is None)
        if stats_fast is None:
            if index:
                stats_fast = index.stats(points, offset)
            else:
                values = [x[1] for x in points]
                stats_fast = min(values), max(values), statistics.median(values)
        lo_v, hi_v, med_v = stats_fast
        return dict(n=len(points), points=compact(points, gap, cap, index, offset),
                    low=lo_v, high=hi_v, median=med_v)
    hr_fast = (hr_lo, hr_hi, _hist_median(hr_hist, len(pulse))) if pulse and hr_hist is not None else None
    return dict(state=dict(status),now=now,start=start,end=end,latest=last,
                hr=series(pulse, stats_fast=hr_fast, column=1),rr=series(intervals, column=2),
                backup=backup,
                retained=retained,
                evidence=ev_summary,
                battery=series(energy,420),voltage=series(volt,420,240),thermal=series(therm_pts,420,240,column=7),
                trend=charge_trend,power=power,events=events[-8:],counts=counts,zero=zero,
                gaps=hr_gaps,
                demo=demo)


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
    path = Path(db.execute('PRAGMA database_list').fetchone()[2])
    if path.name == 'strap.sqlite':
        try:
            data = json.loads((path.parent/'Vault/status.json').read_bytes())
            if isinstance(data, dict) and type(data.get('checked')) is int:
                age = time.time() - data['checked']
                current = (0 <= age < 3600 and data.get('ok') is True
                           and type(data.get('through')) is int and data['through'] >= receipt[1])
                state = 'Verified' if current else 'Verification paused'
                if 0 <= age < 3600 and data.get('pending') is True:
                    state = 'Checking Drive'
                result.update(verification=state, checked=data['checked'])
                if current and type(data.get('raw')) is int:
                    result['lastRemoved'] = data['raw']
        except (OSError, ValueError):
            result['verification'] = 'Awaiting Drive check'
    if 'pixel_sources' in present and 'pixel_lease' in present:
        row = db.execute("""SELECT updated,ack,verified FROM pixel_lease JOIN pixel_sources
                           USING(source) WHERE slot=1""").fetchone()
        if row:
            result.update(lastSync=row[0], received=row[1], verified=row[2])
    return result
