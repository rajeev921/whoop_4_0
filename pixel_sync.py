"""Paired Pixel exchange and the recorder's cooperative Bluetooth handoff.

Only the authenticated outbound session may invoke sync(). The phone provides
live measurements, never history, commands, receipts or a strap cursor.
"""
import base64
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import time

import ownership
import protocol as p


HEARTBEAT_TTL = 35
ACQUIRE_SECONDS = 120
HISTORY_INTERVAL = 1800
MAC_WINDOW = 120
MAX_ID = 2**63 - 1
CHANNELS = {'hr': p.HR, 'battery': p.BATTERY, 'data': p.DATA, 'response': p.RESPONSE}
PULL_ROWS = 512
SCAN_ROWS = 4096


def _schema(db):
    # Keep sequence digests across raw wave eviction and until a locally
    # acknowledged packet has moved into an independently verified summary.
    db.execute("""CREATE TABLE IF NOT EXISTS pixel_sources(
        source TEXT PRIMARY KEY, ack INTEGER NOT NULL, verified INTEGER NOT NULL DEFAULT 0
        CHECK(verified BETWEEN 0 AND ack))""")
    db.execute("""CREATE TABLE IF NOT EXISTS pixel_packets(
        source TEXT NOT NULL, seq INTEGER NOT NULL, packet_id INTEGER UNIQUE NOT NULL,
        digest BLOB NOT NULL, PRIMARY KEY(source,seq)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS pixel_local_receipts(
        source TEXT PRIMARY KEY, through INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS pixel_lease(
        slot INTEGER PRIMARY KEY CHECK(slot=1), source TEXT, mode TEXT,
        updated REAL, released REAL, acquiring REAL, due REAL, fallback REAL)""")


def _integer(value, minimum=0):
    return type(value) is int and minimum <= value <= MAX_ID


def recovery_boundary(db, high):
    """Remember the restored Mac prefix before new packets can reuse lost IDs."""
    row = db.execute("SELECT v FROM meta WHERE k='pixel_recovery'").fetchone()
    state = json.loads(row[0]) if row else dict(first=high, peers={})
    for peer in state['peers'].values():
        # A second loss may precede the next backup of the phone's mapping.
        # Preserve any unresolved, earlier boundary in that case.
        if peer['boundary'] is None:
            peer['boundary'] = high
    db.execute("INSERT OR REPLACE INTO meta VALUES('pixel_recovery',?)", (json.dumps(state),))


def _mac_cursor(db, source, after):
    """Map the phone cursor to this installation's packet IDs, under the sync lock."""
    row = db.execute("SELECT v FROM meta WHERE k='pixel_recovery'").fetchone()
    if not row:
        return 0, MAX_ID
    state = json.loads(row[0])
    peer = state['peers'].get(source, dict(boundary=state['first'], offset=0, safe=MAX_ID))
    boundary, offset, safe = peer['boundary'], peer['offset'], peer['safe']
    latest = db.execute("SELECT coalesce(max(id),0) FROM packets").fetchone()[0]
    if not _integer(offset) or not _integer(safe):
        raise ValueError('Invalid recovery cursor')
    if boundary is not None:
        if not _integer(boundary) or boundary > latest:
            raise ValueError('Invalid recovery boundary')
        if after > boundary + offset:
            # A Pixel can still have observations from the unarchived suffix
            # of the old Mac. The APK accepts only increasing IDs and one
            # contiguous deletion prefix. Never certify across that gap.
            offset = after - boundary
            safe = min(safe, boundary)
        state['peers'][source] = dict(boundary=None, offset=offset, safe=safe)
        db.execute("UPDATE meta SET v=? WHERE k='pixel_recovery'", (json.dumps(state),))
    if not 0 <= after - offset <= latest or latest + offset >= MAX_ID:
        raise ValueError('Phone cursor outside recovered archive')
    return offset, safe


def _decode(row, since, now):
    if not isinstance(row, list) or len(row) != 4:
        raise ValueError('Bad packet')
    seq, millis, name, data = row
    if (not _integer(seq, 1) or not _integer(millis)
            or not since <= millis / 1000 <= now + 300
            or not isinstance(name, str) or name not in CHANNELS
            or not isinstance(data, str) or not 1 <= len(data) <= 2576):
        raise ValueError('Bad packet fields')
    raw = base64.b64decode(data, validate=True)
    channel = CHANNELS[name]
    stamp = millis / 1000
    if channel == p.HR:
        if not raw or len(raw) > 69 or raw[0] & 0xe0:
            raise ValueError('Unexpected pulse layout')
        sample = p.parse_hr(raw)
        if sample.bpm > 255 or len(sample.rr_ticks) > 32:
            raise ValueError('Invalid pulse or intervals')
    elif channel in (p.RESPONSE, p.DATA):
        # A single complete frame. Reject trailing bytes, fragments, controls,
        # metadata, logs and history before the regular decoder sees anything.
        if len(raw) < 15 or p.frame(raw[4:-4]) != raw:
            raise ValueError('Bad frame checksum or size')
        if channel == p.RESPONSE:
            if len(raw) > 20 or raw[4] != 36 or raw[6] != 26 or raw[8] != 1:
                raise ValueError('Unexpected response')
        elif not ((raw[4] == 40 and len(raw) in (28, 32))
                  or (raw[4], raw[5], len(raw)) in ((43, 10, 1928), (43, 11, 1932))):
            raise ValueError('Unexpected frame')
    kind, _, values, _ = p.metrics(channel, raw)
    if channel == p.DATA:
        if not since <= values['sensor_sec'] <= stamp + 300:
            raise ValueError('Sensor time outside collection window')
    if channel == p.RESPONSE and kind != 'vendor-battery':
        raise ValueError('Invalid charge')
    digest = hashlib.sha256(millis.to_bytes(8, 'big') + channel.encode() + raw).digest()
    return seq, stamp, kind, channel, raw, json.dumps(values, allow_nan=False), digest


def decode_batch(rows, since, now):
    packets = [_decode(row, since, now) for row in rows]
    if any(b[0] != a[0] + 1 for a, b in zip(packets, packets[1:])):
        raise ValueError('Noncontiguous batch')
    return packets


def _import(db, source, packets):
    db.execute("INSERT OR IGNORE INTO pixel_sources(source,ack) VALUES (?,0)", (source,))
    ack, verified = db.execute(
        "SELECT ack,verified FROM pixel_sources WHERE source=?", (source,)).fetchone()
    for seq, stamp, kind, channel, raw, vals, digest in packets:
        if seq <= ack:
            if db.execute("SELECT digest FROM pixel_packets WHERE source=? AND seq=?",
                          (source, seq)).fetchone() != (digest,):
                raise ValueError('Conflicting sequence replay')
            continue
        if seq != ack + 1:
            # After a Mac restore ask the Pixel to resume at the true prefix.
            break
        # Equal sensor frames from a brief overlap must not count twice in
        # charts/HRV. Keep both original timestamps and bytes for verification.
        # Standard HR has no sensor clock and can repeat on consecutive beats.
        margin = 5 if channel == p.DATA else .45
        if db.execute("""SELECT 1 FROM packets WHERE kind=? AND t BETWEEN ? AND ?
                         AND raw=? LIMIT 1""", (kind, stamp-margin, stamp+margin, raw)).fetchone():
            kind, vals = 'pixel-overlap', '{}'
        cursor = db.execute("""INSERT INTO packets(received,t,kind,channel,raw,vals,wave)
                               VALUES(?,?,?,?,?,?,'{}')""",
                            (stamp, stamp, kind, channel, raw, vals))
        db.execute("INSERT INTO pixel_packets VALUES (?,?,?,?)",
                   (source, seq, cursor.lastrowid, digest))
        ack = seq
    if packets:
        db.execute("UPDATE pixel_sources SET ack=? WHERE source=?", (ack, source))
    if not _integer(verified) or verified > ack:
        raise ValueError('Invalid verified prefix')
    return ack, verified


def import_paired(db, source, packets):
    """For the Drive worker only. No pairing, heartbeat, or verification side effects."""
    if not db.in_transaction or not db.execute(
            "SELECT 1 FROM pixel_sources WHERE source=?", (source,)).fetchone():
        raise ValueError('Expected source registered via authenticated local sync')
    return _import(db, source, packets)[0]


def _pull(db, after, earliest):
    """Scan a bounded range of IDs, including skipped and phone-origin rows."""
    cursor = db.execute("""SELECT a.id,a.t,a.kind,
                           CASE WHEN x.packet_id IS NULL AND a.t>=? AND a.kind IN
                            ('standard','realtime','motion','history','battery','vendor-battery','event')
                            THEN a.vals END
                         FROM packets a LEFT JOIN pixel_packets x ON x.packet_id=a.id
                         WHERE a.id>? ORDER BY a.id LIMIT ?""", (earliest, after, SCAN_ROWS))
    rows = []
    for after, t, kind, values in cursor:
        if not values:
            continue
        v = json.loads(values)
        if v.get('contact') == 0:
            continue
        bpm = v.get('hr')
        rr = [round(r) for r in v.get('rr', ()) if 1 <= round(r) <= 65535][:32]
        level = v.get('strap_charge', v.get('vendor_battery', v.get('battery')))
        if not _integer(bpm, 1) or bpm > 255:
            bpm = None
        if bpm or rr or level is not None:
            rows.append([after, round(t * 1000), bpm, rr, level])
            if len(rows) == PULL_ROWS:
                break
    more = db.execute("SELECT 1 FROM packets WHERE id>? LIMIT 1", (after,)).fetchone() is not None
    return rows, after, more


def _history_available(db, now):
    row = db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
    if not row:
        return False
    plan = json.loads(row[0])
    if not plan.get('archive_after') or plan.get('finished'):
        return False
    for (value,) in db.execute("""SELECT vals FROM packets WHERE t BETWEEN ? AND ?
               AND kind IN ('battery','vendor-battery','event') ORDER BY t DESC LIMIT 50""",
                                   (now-180, now+5)):
        v = json.loads(value)
        charge = v.get('strap_charge', v.get('vendor_battery', v.get('battery')))
        if charge is not None:
            return charge > 25
    return True


def _heartbeat(db, source, mode, now, controls):
    """Only this authenticated writer may renew a lease. Only the Mac grants it."""
    row = db.execute("""SELECT source,mode,updated,released,acquiring,due,fallback
                        FROM pixel_lease WHERE slot=1""").fetchone()
    released = acquiring = fallback = 0
    due = now + HISTORY_INTERVAL
    if row and 0 <= now - row[2] < HEARTBEAT_TTL and row[1] != 'off':
        if row[0] != source:
            raise ValueError('Another active recorder')
        released, acquiring, due, fallback = row[3:]
    if mode == 'off':
        released = acquiring = fallback = 0
    else:
        if fallback and now >= fallback:
            fallback = released = acquiring = 0
            due = now + HISTORY_INTERVAL
        if mode == 'live':
            acquiring = 0
        elif released and not acquiring:
            acquiring = now
        failed = acquiring and now - acquiring >= ACQUIRE_SECONDS
        if not fallback and (failed or now >= due):
            # A failed phone acquisition can always fall back to standard Mac
            # recording. Only authorized backfill may interrupt a live Pixel.
            if failed or (controls and _history_available(db, now)):
                fallback = now + MAC_WINDOW
            due = now + HISTORY_INTERVAL
        if mode == 'standby':
            # The Pixel has now completed its stream stops and disconnected.
            released = acquiring = 0
    db.execute("""INSERT OR REPLACE INTO pixel_lease VALUES(1,?,?,?,?,?,?,?)""",
               (source, mode, now, released, acquiring, due, fallback))
    if mode == 'off' or fallback:
        return 'mac'
    return 'pixel' if released else 'wait'


def sync(base: Path, request: dict) -> dict:
    if (not isinstance(request, dict) or set(request) != {'v', 'source', 'mode', 'after', 'rows'}
            or type(request['v']) is not int or request['v'] != 1
            or not isinstance(request['source'], str)
            or not re.fullmatch('[a-f0-9]{32}', request['source'])
            or request['mode'] not in ('off', 'claim', 'live', 'standby')
            or not _integer(request['after']) or not isinstance(request['rows'], list)
            or len(request['rows']) > 128):
        raise ValueError('Invalid sync request')
    pin = (base / 'selected-whoop.sha256').read_text().strip()
    since = float((base / 'collection-start').read_text())
    now = time.time()
    if not re.fullmatch('[a-f0-9]{64}', pin) or not 1577836800 <= since <= now:
        raise ValueError('Invalid collection identity')
    packets = decode_batch(request['rows'], since, now)
    path = (base / 'strap.sqlite').resolve().as_uri() + '?mode=rw'
    source = request['source']
    with closing(sqlite3.connect(path, uri=True, timeout=4)) as db:
        db.execute("PRAGMA synchronous=FULL")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if (db.execute("SELECT v FROM meta WHERE k='device'").fetchone() != (pin,)
                    or ownership.cutoff(db) != since):
                raise ValueError('Archive selection mismatch')
            _schema(db)
            offset, safe = _mac_cursor(db, source, request['after'])
            ack, verified = _import(db, source, packets)
            if packets:
                # Direct Drive uploads can place the Mac ahead of a local
                # retry. Only acknowledge the prefix this request proved.
                ack = min(ack, packets[-1][0])
                verified = min(verified, ack)
                if 1 < packets[0][0] <= ack:
                    # Seeing the next contiguous request proves the Pixel
                    # actually received our preceding ACK. A Drive upload or
                    # a TLS response lost in transit does not prove that.
                    db.execute("""INSERT INTO pixel_local_receipts VALUES(?,?)
                                  ON CONFLICT(source) DO UPDATE SET
                                  through=max(through,excluded.through)""",
                               (source, packets[0][0]-1))
            role = _heartbeat(db, source, request['mode'], time.time(),
                              ownership.controls_allowed(base, pin, since))
        # The transaction and its FULL sync have completed. Read pagination
        # outside the write lock so the receiver can continue processing BLE.
        db.execute("BEGIN")
        rows, after, more = _pull(db, request['after'] - offset, max(since, now - 30*86400))
        if offset:
            after += offset
            if not _integer(after):
                raise ValueError('Phone cursor overflow')
            for row in rows:
                row[0] += offset
        mark = db.execute("SELECT v FROM meta WHERE k='mac_verified_packet_id'").fetchone()
        mac_verified = int(mark[0]) if mark else 0
        if not _integer(mac_verified):
            raise ValueError('Invalid Mac verification marker')
        return dict(v=1, ack=ack, verified=verified, macVerified=min(mac_verified, safe),
                    since=math.ceil(since*1000), role=role, rows=rows, after=after, more=more)


class Handoff:
    """Called on the recorder event loop. Never reconnect under a fresh lease."""
    def __init__(self, db):
        self.db = db
        _schema(db)
        self.preview = db.execute("SELECT coalesce(max(packet_id),0) FROM pixel_packets").fetchone()[0]

    def requested(self):
        row = self.db.execute("""SELECT mode, updated FROM pixel_lease
                                 WHERE slot=1""").fetchone()
        return bool(row and 0 <= time.time()-row[1] < HEARTBEAT_TTL
                    and row[0] in ('claim', 'live'))

    def released(self):
        """Only call after the BLE context manager and all cleanup have exited."""
        if not self.requested():
            return False
        if not self.db.execute("SELECT released FROM pixel_lease WHERE slot=1").fetchone()[0]:
            with self.db:
                now = time.time()
                self.db.execute("""UPDATE pixel_lease SET released=?,
                                   acquiring=CASE WHEN mode='live' THEN 0 ELSE ? END
                                   WHERE slot=1 AND mode!='off' AND fallback=0
                                   AND updated>? AND updated<=?""",
                                (now, now, now-HEARTBEAT_TTL, now))
        return True

    def stream(self, feed, state):
        """Forward only fresh imported measurements to the Mac dashboard."""
        now = time.time()
        rows = self.db.execute("""SELECT a.id,a.t,a.channel,a.raw,a.kind FROM pixel_packets x
              JOIN packets a ON a.id=x.packet_id WHERE x.packet_id>?
              ORDER BY x.packet_id DESC LIMIT 128""", (self.preview,)).fetchall()
        for packet, stamp, channel, raw, kind in reversed(rows):
            self.preview = packet
            if not now-20 <= stamp <= now+5 or kind == 'pixel-overlap' or not raw:
                continue
            _, _, values, wave = p.metrics(channel, raw)
            feed.publish(stamp, kind, values, wave)
            state['lastPacket'] = stamp
            if values.get('hr') and values.get('contact') != 0:
                state['lastPulse'] = stamp
            if kind in ('standard', 'realtime', 'motion', 'optical'):
                state['lastSignal'] = stamp
            if kind in ('motion', 'optical'):
                state['last_' + kind] = stamp
        raw_at = max(state.get('last_motion', 0), state.get('last_optical', 0))
        state['raw'] = 'Pixel stream' if now - raw_at < 20 else 'Pixel standby'
