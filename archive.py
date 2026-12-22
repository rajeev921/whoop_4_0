"""Local archive. A single database belongs to one strap or one simulation."""
from collections import OrderedDict
import hashlib
import json
import math
import sqlite3
import threading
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
        kind, stamp, values, _ = p.metrics(channel, raw, wave=False)
    except (ValueError, IndexError, p.struct.error):
        return False
    clock = stamp if kind == 'history' else values.get('sensor_sec')
    return clock is not None and since <= clock <= received + 5


# Most writes are new, monotonically increasing IDs. Only a rewrite can
# invalidate a bucket without advancing its maximum ID. These triggers cover
# every SQLite writer, including retention, without adding a WAL page to the
# normal append path. REPLACE may remove a row without firing a delete trigger.
_REWRITES = {
    'packet_deleted': 'AFTER DELETE ON packets',
    'packet_updated': 'AFTER UPDATE ON packets',
    'packet_inserted_below_max': '''AFTER INSERT ON packets
        WHEN NEW.id < (SELECT max(id) FROM packets)''',
    'packet_replaced': '''BEFORE INSERT ON packets
        WHEN EXISTS (SELECT 1 FROM packets WHERE id=NEW.id)
        OR (NEW.fingerprint IS NOT NULL AND EXISTS (
            SELECT 1 FROM packets WHERE fingerprint=NEW.fingerprint))''',
}
_INDEX_LOCK = threading.Lock()
_INDEX = OrderedDict()
# Five-minute slots cover >56 days, well past 30-day retention pruning.
# Aliasing two dates can only trigger extra rescans. An old tombstone must
# never turn back into an unused slot.
_SLOTS = 16384
_SCOPE, _POWER, _SEQ = -1, -2, -3
_REVISION_TABLE = 'packet_revisions_v2'
_LEGACY_TRIGGERS = {name + '_revision' for name in _REWRITES}
_REVISION_TRIGGERS = {name + '_revision_v2' for name in _REWRITES}


def _tracking_schema(db):
    rows = db.execute(f"""SELECT type, name, sql FROM sqlite_master
        WHERE (type='trigger' AND tbl_name='packets') OR
              (type='table' AND name IN ('packet_generation','packet_revisions','{_REVISION_TABLE}'))""").fetchall()
    names = {name for _, name, _ in rows}
    rev_sql = {name: sql or '' for kind, name, sql in rows
               if kind == 'trigger' and name in _REVISION_TRIGGERS}
    return names, rev_sql


def _revisions_current(names, rev_sql):
    slot_marker = f'% {_SLOTS})'
    seq_marker = f'slot={_SEQ}'
    return (_REVISION_TABLE in names and _REVISION_TRIGGERS <= names
            and 'packet_revisions' not in names and not (_LEGACY_TRIGGERS & names)
            and all(slot_marker in rev_sql.get(n, '') and seq_marker in rev_sql.get(n, '')
                    for n in _REVISION_TRIGGERS))


def _tracked(db):
    names, rev_sql = _tracking_schema(db)
    return ('packet_generation' in names and _REWRITES.keys() <= names
            and _revisions_current(names, rev_sql))


def _track_rewrites(db):
    if _tracked(db):
        return
    # Caller holds a write transaction. Rotate the global key and remove the
    # v1 8192-slot table/triggers so older readers safely fall back to
    # packet_generation instead of hashing slots under a mismatched modulus.
    db.execute("""CREATE TABLE IF NOT EXISTS packet_generation(
        slot INTEGER PRIMARY KEY CHECK(slot=1), token BLOB NOT NULL)""")
    db.execute("INSERT OR REPLACE INTO packet_generation VALUES(1, randomblob(16))")
    for legacy in _LEGACY_TRIGGERS:
        db.execute(f"DROP TRIGGER IF EXISTS {legacy}")
    db.execute("DROP TABLE IF EXISTS packet_revisions")
    db.execute(f"""CREATE TABLE IF NOT EXISTS {_REVISION_TABLE}(
        slot INTEGER PRIMARY KEY, token BLOB NOT NULL)""")
    db.execute(f"DELETE FROM {_REVISION_TABLE}")
    db.executemany(f"INSERT OR REPLACE INTO {_REVISION_TABLE} VALUES(?,randomblob(16))",
                   [(_SCOPE,), (_POWER,)])
    db.execute(f"INSERT OR REPLACE INTO {_REVISION_TABLE} VALUES(?,0)", (_SEQ,))
    for name, event in _REWRITES.items():
        # Preserve the global generation used by earlier readers. Both
        # triggers remain dormant on ordinary high-rate appends.
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS {name} {event} BEGIN
            UPDATE packet_generation SET token=randomblob(16) WHERE slot=1;
        END""")
        # REPLACE can silently delete a conflicting row. Deleting the top
        # ID allows a subsequent append to reuse it in another time bucket.
        # In these rare cases reset the scope of all append watermarks.
        reset = {
            'packet_deleted': 'OLD.id >= coalesce((SELECT max(id) FROM packets),OLD.id)',
            'packet_updated': 'OLD.id != NEW.id OR OLD.fingerprint IS NOT NEW.fingerprint',
            'packet_replaced': '1',
            'packet_inserted_below_max': '0',
        }[name]
        rows = (['OLD'] if name == 'packet_deleted' else
                ['OLD', 'NEW'] if name == 'packet_updated' else ['NEW'])
        changes = []
        for row in rows:
            changes.append(f"""
                INSERT INTO {_REVISION_TABLE} VALUES(
                    abs(CAST(coalesce({row}.t,0)/300 AS INTEGER) % {_SLOTS}),randomblob(16))
                ON CONFLICT(slot) DO UPDATE SET token=excluded.token;
                UPDATE {_REVISION_TABLE} SET token=randomblob(16)
                  WHERE slot={_POWER} AND {row}.kind IN ('battery','vendor-battery','event');""")
        db.execute(f"DROP TRIGGER IF EXISTS {name}_revision_v2")
        db.execute(f"""CREATE TRIGGER {name}_revision_v2 {event} BEGIN
            {''.join(changes)}
            UPDATE {_REVISION_TABLE} SET token=token+1 WHERE slot={_SEQ};
            UPDATE {_REVISION_TABLE} SET token=randomblob(16) WHERE slot={_SCOPE} AND ({reset});
        END""")


class _Reader(sqlite3.Connection):
    """Keep legacy SQLite data versions strictly local to one reader."""


def packet_cache_key(db, *, power=False, span=None):
    """Always called inside the same read transaction as the packet query.

    Never publish uncommitted writer data. Legacy archives can still cache
    repeated reads on one connection, invalidating on any external commit.
    """
    if not isinstance(db, _Reader) or not db.in_transaction:
        return None
    names, rev_sql = _tracking_schema(db)
    if 'packet_generation' in names and _REWRITES.keys() <= names:
        if not _revisions_current(names, rev_sql):
            # A pre-upgrade writer has a global rewrite token or older slot
            # table. Reuse clean snapshots safely until a writer upgrades.
            legacy = db.execute("SELECT token FROM packet_generation WHERE slot=1").fetchone()
            if legacy:
                return (db.identity, legacy[0]), None
            return (db.reader_key, db.execute("PRAGMA data_version").fetchone()[0]), None
        if span is not None:
            lo, hi = span
            first = int(lo // 300) % _SLOTS
            last = (math.ceil(hi / 300) - 1) % _SLOTS
            if lo >= 0 and 0 < hi - lo < (_SLOTS - 1) * 300:
                # Only a short recent interval is relevant to the optical
                # and night readers. Check its stamps inside this snapshot.
                where = ('slot BETWEEN ? AND ?' if first <= last else
                         'slot >= ? OR slot BETWEEN 0 AND ?')
                return db.identity, tuple(db.execute(
                    f"SELECT slot,token FROM {_REVISION_TABLE} WHERE slot=? OR {where} ORDER BY slot",
                    (_SCOPE, first, last)))
        if power:
            row = db.execute(f"""SELECT s.token,g.token FROM {_REVISION_TABLE} s,{_REVISION_TABLE} g
                                 WHERE s.slot=? AND g.slot=?""", (_SCOPE, _POWER)).fetchone()
            if row:
                return (db.identity, row[0]), row[1]
        else:
            row = db.execute(f"""SELECT s.token,g.token,q.token
                                 FROM {_REVISION_TABLE} s,packet_generation g,{_REVISION_TABLE} q
                                 WHERE s.slot=? AND g.slot=1 AND q.slot=?""",
                             (_SCOPE, _SEQ)).fetchone()
            if row:
                return (db.identity, row[0]), (row[1], row[2])
    return (db.reader_key, db.execute("PRAGMA data_version").fetchone()[0]), None


def packet_bounds(db, signature, lo, hi):
    """Return bounded five-minute cache keys for both coach and monitor.

    The same connection reads packet IDs, revisions and payloads under a
    single pinned WAL snapshot. Never mutate another reader's cached state.
    Only exceptional writes change the revision map. Normal inserts extend
    the existing counts by ID, including late arrivals in earlier buckets.
    """
    scope, generation = signature
    lo = int(lo // 300) * 300
    hi = math.ceil(hi / 300) * 300
    with _INDEX_LOCK:
        state = _INDEX.get(scope)
        if state is not None:
            _INDEX.move_to_end(scope)
    original = state
    top = db.execute("SELECT coalesce(max(id),0) FROM packets").fetchone()[0]
    if state is None or top < state[0] or top - state[0] > 65536:
        state = None
    if state and generation == state[3]:
        marks = state[4]
    elif generation is not None:
        marks = dict(db.execute(f"SELECT slot,token FROM {_REVISION_TABLE} WHERE slot>=0"))
    else:
        marks = {}

    def read(start, end):
        # The bytime covering index needs no packet payloads. In particular
        # a short first request must never group the whole retained archive.
        # On large ranges GROUP BY sorts millions of computed keys. Walk
        # half-open index ranges instead, jumping over gaps in sparse archives.
        if (start >= 0 and end - start >= 6 * 3600
                and db.execute("SELECT 1 FROM pragma_index_info('bytime') "
                               "WHERE seqno=0 AND name='t'").fetchone()):
            bucket = start
            while bucket < end:
                last, count = db.execute(
                    "SELECT max(id),count(*) FROM packets WHERE t>=? AND t<?",
                    (bucket, bucket + 300)).fetchone()
                if count:
                    bounds[bucket] = last, count
                    bucket += 300
                else:
                    row = db.execute("SELECT t FROM packets WHERE t>=? AND t<? ORDER BY t LIMIT 1",
                                     (bucket + 300, end)).fetchone()
                    if not row:
                        break
                    bucket = int(row[0] // 300) * 300
            return
        rows = db.execute("""SELECT CAST(t/300 AS INT)*300,max(id),count(*)
                          FROM packets WHERE t>=? AND t<? GROUP BY 1""", (start, end))
        for bucket, last, count in rows:
            bounds[bucket] = last, count

    if not state or hi <= state[1] or lo >= state[2]:
        bounds = {}
        read(lo, hi)
        left, right = lo, hi
    else:
        previous, left, right, _, old_marks, bounds = state
        if top > previous or marks != old_marks or lo < left or hi > right:
            bounds = bounds.copy()
            if top > previous:
                for pid, stamp in db.execute(
                        "SELECT id,t FROM packets WHERE id>? ORDER BY id", (previous,)):
                    if stamp is not None and left <= stamp < right:
                        bucket = int(stamp // 300) * 300
                        bounds[bucket] = pid, bounds.get(bucket, (0, 0))[1] + 1
            if marks != old_marks:
                # A rewrite can change the count, timestamp, payload or
                # maximum ID. Include holes which acquired a lower-ID row.
                for bucket in range(left, right, 300):
                    slot = bucket // 300 % _SLOTS
                    if marks.get(slot) != old_marks.get(slot):
                        bounds.pop(bucket, None)
                        read(bucket, bucket + 300)
            if lo < left:
                read(lo, left)
                left = lo
            if hi > right:
                read(right, hi)
                right = hi
            if right - left > _SLOTS * 300:
                bounds = {b: v for b, v in bounds.items() if lo <= b < hi}
                left, right = lo, hi
    seq = generation[1] if isinstance(generation, tuple) else 0
    with _INDEX_LOCK:
        current = _INDEX.get(scope)
        cur_seq = current[3][1] if current and isinstance(current[3], tuple) else 0
        if current is None or (current is original and (top, seq) >= (current[0], cur_seq)):
            _INDEX[scope] = top, left, right, generation, marks, bounds
            if len(_INDEX) > 16:
                _INDEX.popitem(last=False)
    return [(b, *bounds[b], marks.get(b // 300 % _SLOTS))
            for b in range(lo, hi, 300) if b in bounds]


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
            # Demo schema is part of the reproducible simulator fingerprint.
            if signature != 'demo':
                _track_rewrites(self.db)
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
        need_wave = not self.compact or publish is not None
        try:
            kind, stamp, vals, wave = p.metrics(channel, raw, wave=need_wave)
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
        record = (received, t, kind, channel, raw, json.dumps(vals, allow_nan=False),
                  '{}' if self.compact else json.dumps(wave), key)
        insert = """INSERT INTO packets (received,t,kind,channel,raw,vals,wave,fingerprint) """
        if key is None:
            self.db.execute(insert + "VALUES(?,?,?,?,?,?,?,?)", record)
        else:
            # An ignored duplicate would still fire the BEFORE INSERT guard
            # for REPLACE. Skip the replay atomically, before firing triggers.
            self.db.execute(insert + """SELECT ?,?,?,?,?,?,?,? WHERE NOT EXISTS
                 (SELECT 1 FROM packets WHERE fingerprint=?)""", record + (key,))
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


def readonly(path, *, check_same_thread=True):
    path = Path(path).resolve()
    db = sqlite3.connect(
        path.as_uri() + '?mode=ro',
        uri=True,
        check_same_thread=check_same_thread,
        factory=_Reader,
    )
    db.reader_key = object()
    try:
        db.identity = (str(path), path.stat().st_ino)
    except OSError:
        db.identity = db.reader_key
    return db


def info(db):
    # Seek the next distinct key in the covering index instead of grouping
    # every entry. Count each range under the same SQLite snapshot, including
    # the nullable kind in older imports.
    counts = dict(db.execute("""WITH RECURSIVE names(kind) AS (
        SELECT min(kind) FROM packets
        UNION ALL SELECT (SELECT min(p.kind) FROM packets p WHERE p.kind>names.kind)
        FROM names WHERE kind IS NOT NULL)
        SELECT kind,(SELECT count(*) FROM packets WHERE kind=names.kind)
        FROM names WHERE kind IS NOT NULL
        UNION ALL SELECT NULL,count(*) FROM packets WHERE kind IS NULL HAVING count(*)>0"""))
    # A combined min/max visits every payload. Walk in from the two ends of
    # the time index, within one statement so both refer to the same snapshot.
    valid = "t IS NOT NULL AND vals!='{}' AND kind NOT IN ('marker','event')"
    lo,hi = db.execute(f"""SELECT
        (SELECT t FROM packets WHERE {valid} ORDER BY t LIMIT 1),
        (SELECT t FROM packets WHERE {valid} ORDER BY t DESC LIMIT 1)""").fetchone()
    return dict(counts=counts, first=lo, last=hi,
                demo=db.execute("SELECT v FROM meta WHERE k='device'").fetchone()[0]=='demo')
