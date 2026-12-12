"""Local archive. A single database belongs to one strap or one simulation."""
import hashlib
import json
import math
import sqlite3
import time
from pathlib import Path
import protocol as p
import ownership

FIELDS = 'hr rr battery contact energy green red_ir red ir temp ambient drive1 drive2 resp quality gx gy gz g2x g2y g2z ax ay az wx wy wz event marker contact_raw word80 word82 ppg_span vendor_battery sensor_sec subticks record_index span_A span_B span_C span_D strap_charge voltage_mv charging'.split()


def standalone_measurement(channel, raw, received, since, *, history=False):
    """Allow only complete, dated measurements in standalone captures and exports."""
    if (since is None or type(received) not in (float, int) or not math.isfinite(received)
            or not since <= received <= time.time() + 5 or not raw):
        return False
    if channel == p.BATTERY:
        return len(raw) == 1 and raw[0] <= 100
    if channel == p.HR:
        try:
            return (len(raw) <= 69 and not raw[0] & 0xe0 and p.parse_hr(raw).bpm <= 255)
        except ValueError:
            return False
    # Never infer a measurement time from arrival for stored or vendor data.
    # Exclude logs, metadata, unsolicited history, markers and unknown layouts.
    if channel != p.DATA or len(raw) < 11 or p.frame(raw[4:-4]) != raw:
        return False
    if raw[4] == 47:
        if not history or (raw[5], len(raw)) not in ((12, 104), (24, 104), (25, 84)):
            return False
    elif raw[4] == 43:
        if (raw[5], len(raw)) not in ((10, 1928), (11, 1932)):
            return False
    elif raw[4] != 40:
        return False
    try:
        kind, stamp, values, _ = p.metrics(channel, raw)
    except (ValueError, IndexError, p.struct.error):
        return False
    clock = stamp if kind == 'history' else values.get('sensor_sec')
    return clock is not None and since <= clock <= received + 5


class Archive:
    def __init__(self, path, device, *, pinned=False, compact=False):
        self.compact=compact
        if pinned and (len(device)!=64 or any(c not in "0123456789abcdef" for c in device)):
            raise ValueError("Invalid selected strap")
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(path)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS packets(
          id INTEGER PRIMARY KEY, received REAL, t REAL, kind TEXT, channel TEXT,
          raw BLOB, vals TEXT, wave TEXT, fingerprint BLOB UNIQUE);
        CREATE INDEX IF NOT EXISTS bytime ON packets(t);
        CREATE INDEX IF NOT EXISTS bykind ON packets(kind,t);
        """)
        signature = device if pinned else 'demo' if device == 'demo' else hashlib.sha256(device.casefold().encode()).hexdigest()
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO meta VALUES ('device',?)", (signature,))
            if self.db.execute("SELECT v FROM meta WHERE k='device'").fetchone()[0] != signature:
                raise ValueError('This database belongs to another device or demo. Choose a new --db.')
        self.path = path
        self.demo = signature == 'demo'
        self.since = ownership.cutoff(self.db)

    def add(self, channel, raw, received=None, *, publish=None):
        received = time.time() if received is None else received
        if not self.demo and channel in p.NOTIFY and len(raw) >= 5 and raw[4] == 47:
            if self.since is None or channel != p.DATA or raw != p.frame(raw[4:-4]):
                return 'outside-history-window'
        # Identity responses can contain private material unrelated to sensors.
        if channel==p.RESPONSE and (len(raw)<11 or raw[4]!=36 or raw[6]!=26):
            return 'omitted-response'
        try:
            kind, stamp, vals, wave = p.metrics(channel, raw)
        except (ValueError, IndexError, p.struct.error):
            kind, stamp, vals, wave = 'unparsed', None, {}, {}
        t = stamp if stamp is not None else received
        if self.since is not None:
            if received < self.since:
                return 'before-cutoff'
            if channel in p.NOTIFY and len(raw) >= 5 and raw[4] == 47:
                if stamp is None or stamp < self.since or stamp > received + 5:
                    return 'outside-history-window'
        if stamp is not None and not 1577836800 <= stamp <= received + 300:
            kind, vals, t = 'bad-clock', {}, received
        key = hashlib.sha256(raw).digest() if channel in p.NOTIFY and raw[4] == 47 else None
        self.db.execute("""INSERT OR IGNORE INTO packets
             (received,t,kind,channel,raw,vals,wave,fingerprint) VALUES(?,?,?,?,?,?,?,?)""",
             (received,t,kind,channel,raw,json.dumps(vals,allow_nan=False),json.dumps({} if self.compact else wave),key))
        if publish is not None:
            publish(t, kind, vals, wave)
        return kind

    def receipt(self, end):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('last_saved_cursor',?)", (end.hex(),))
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()


def query(db, start, end, source='all', limit=1200):
    # Bucket means with actual sample counts and min/max. Keep sparse channels.
    where = 't >= ? AND t <= ?'
    if source == 'history':
        where += " AND kind='history'"
    elif source == 'live':
        where += " AND kind!='history'"
    elif source != 'all':
        raise ValueError('bad source')
    step = max(1, (end-start)/limit)
    sql = f"""SELECT CAST((t-?)/? AS INTEGER) AS bucket,j.key,
                 avg(j.value),min(j.value),max(j.value),count(*),max(t)
              FROM packets,json_each(packets.vals) j WHERE {where}
               AND j.type IN ('real','integer') GROUP BY bucket,j.key ORDER BY bucket"""
    out = {}
    for bucket,key,avg,lo,hi,num,last in db.execute(sql,(start,step,start,end)):
        out.setdefault(key,[]).append([round(last,3),round(avg,5),lo,hi,num])
    for bucket,avg,lo,hi,num,last in db.execute(f"""SELECT CAST((t-?)/? AS INTEGER) AS bucket,
            avg(j.value),min(j.value),max(j.value),count(*),max(t) FROM packets,
            json_each(packets.vals,'$.rr') j WHERE {where} GROUP BY bucket ORDER BY bucket""",
            (start,step,start,end)):
        out.setdefault('rr',[]).append([round(last,3),round(avg,4),lo,hi,num])
    return {'start':start,'end':end,'step':step,'series':out}


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)


def info(db):
    counts = dict(db.execute('SELECT kind,count(*) FROM packets GROUP BY kind'))
    lo,hi = db.execute("SELECT min(t),max(t) FROM packets WHERE vals!='{}' AND kind NOT IN ('marker','event')").fetchone()
    return dict(counts=counts, first=lo, last=hi,
                demo=db.execute("SELECT v FROM meta WHERE k='device'").fetchone()[0]=='demo')
