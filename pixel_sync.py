"""Paired Pixel exchange and the recorder's cooperative Bluetooth handoff.

Only the authenticated outbound session may invoke sync(). Phone history is
archived separately from live traffic. Only a physical range read can confirm
an advance across a validated series of independently saved phone batches.
"""
import base64
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import struct
import time

import ownership
import protocol as p
import retention


HEARTBEAT_TTL = 35
# The strap accepts two readers, then starves both of motion and optics. A phone
# that was recording when Wi-Fi dropped keeps the strap this long after its last
# known reading. Its hourly Drive copy, plus the Mac's import, renews this.
OFFLINE_HOLD = 9000
ACQUIRE_SECONDS = 120
HISTORY_INTERVAL = 1800
HISTORY_LAG = 300
# With its screen off the phone reads saved strap history every five minutes.
# Only a missed check is a reason to interrupt it.
HISTORY_OLD = 600
HISTORY_RETRY = 180
HISTORY_HOLD = 6 * 3600
MAC_WINDOW = 120
MAX_ID = 2**63 - 1
CHANNELS = {'hr': p.HR, 'battery': p.BATTERY, 'data': p.DATA, 'response': p.RESPONSE}
HISTORY = ('history', 'history-event', 'history-end')
PULL_ROWS = 512
SCAN_ROWS = 4096
# A 'mark' is the owner's sleep correction. It travels like a workout.
WORKOUT_STATES = ('live', 'paused', 'done', 'suggested', 'dismissed', 'mark')
MAX_WORKOUT = 64 * 1024
WORKOUT_REPLY = 256 * 1024
KEEP = object()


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
    db.execute("""CREATE TABLE IF NOT EXISTS pixel_history_batches(
        source TEXT, seq INTEGER, start INTEGER, stop INTEGER, wrap INTEGER, samples INTEGER,
        PRIMARY KEY(source,seq)) WITHOUT ROWID""")
    db.execute("""CREATE INDEX IF NOT EXISTS pixel_history_start
                  ON pixel_history_batches(wrap,start)""")
    db.execute("""CREATE TABLE IF NOT EXISTS pixel_history_sources(
        source TEXT PRIMARY KEY, since REAL, boundary INTEGER, wrap INTEGER)""")
    # The phone's workout list. 'at' is the first packet id after the change,
    # so the archive carries each change once, next to the recordings.
    db.execute("""CREATE TABLE IF NOT EXISTS pixel_workouts(
        source TEXT, id INTEGER, rev INTEGER NOT NULL, at INTEGER NOT NULL, body TEXT,
        PRIMARY KEY(source,id)) WITHOUT ROWID""")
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


def _history_values(name, raw, since, received):
    # Never accept a command, response or an unframed blob as a measurement.
    # The proof marker is a 4-byte starting page, 4-byte record count,
    # and the original firmware END. It is not a request to move a cursor.
    frame = raw[8:] if name == 'history-end' else raw
    if not 16 <= len(frame) <= 1932 or p.frame(frame[4:-4]) != frame:
        raise ValueError('Bad historical checksum')
    if name == 'history-end':
        if len(frame) != 32 or frame[4] != 49 or frame[6] != 2:
            raise ValueError('Invalid batch end')
        return 'pixel-history-end', {}
    if name == 'history-event':
        if frame[4] != 48 and not (frame[4] == 50 and len(frame) == 72):
            raise ValueError('Unknown history event')
        stamp = int.from_bytes(frame[8:12], 'little')
        kind, values = 'pixel-history-event', {}
    else:
        if (frame[4], frame[5], len(frame)) not in ((47, 24, 104), (47, 25, 84)):
            raise ValueError('Unknown history sample')
        kind, stamp, values, _ = p.metrics(p.DATA, frame, wave=False)
    if not since <= stamp <= received + 5:
        raise ValueError('Historical time outside collection window')
    return kind, values


def plausible_advance(pages, seconds):
    """Bound a position by collection time, at twice the measured page rate.

    This alone cannot exclude one extra wrap once a collection is about 11
    days old. follows() compares neighbouring proofs for that.
    """
    return pages <= 1024 + .25 * max(0, seconds)


def follows(previous, last, seconds):
    """Whether a batch end can come next after the same phone's earlier one.

    An unread page survives for one buffer, so the cursor cannot pass a whole
    buffer between two batches unless the phone stayed away for days.
    """
    return -p.PAGES // 2 < last - previous < p.PAGES or seconds > 3 * 86400 and last > previous


def _batch_proof(db, source, seq, raw, received):
    count = struct.unpack_from('<I', raw, 4)[0]
    binding = db.execute("SELECT since,boundary,wrap FROM pixel_history_sources WHERE source=?",
                         (source,)).fetchone()
    ends = p.marker_span(raw, binding[2]) if binding else None
    if binding and not ends:
        raise ValueError('Invalid batch range')
    start, stop = ends or (0, 0)
    pages = stop - start
    if (not binding or binding[0] != ownership.cutoff(db)
            or start <= (boundary := p.absolute(binding[1], binding[2]))
            or not plausible_advance(stop - boundary, received - binding[0])):
        raise ValueError('History source was not enrolled for this range')
    if not (1 <= pages <= 14 and 1 <= count <= 256):
        raise ValueError('Invalid batch range')
    prior = db.execute("""SELECT b.start,b.stop,b.wrap,p.received FROM pixel_history_batches b
        JOIN pixel_packets x USING(source,seq) JOIN packets p ON p.id=x.packet_id
        WHERE b.source=? AND b.seq<? ORDER BY b.seq DESC LIMIT 1""", (source, seq)).fetchone()
    if prior and not follows(p.span(*prior[:3])[1], stop, received - prior[3]):
        raise ValueError('History batch skips a whole buffer')
    records = db.execute("""SELECT p.channel,p.raw FROM pixel_packets x JOIN packets p
        ON x.packet_id=p.id WHERE x.source=? AND x.seq>=? AND x.seq<? ORDER BY x.seq""",
                         (source, seq-count, seq)).fetchall()
    if len(records) != count or any(c not in ('history','history-event') for c, _ in records):
        raise ValueError('Incomplete phone history')
    samples = [b for c, b in records if c == 'history']
    # The strap can write a burst of layout 25 twice. The steps below cover it.
    counted = [b for b in samples if b[5] != 25]
    if (len(samples) > min(128, pages*10) or count-len(samples) > 128
            or (count == len(samples) and count <= 50 and pages > 5)
            or (count != len(samples) and pages > count)
            or len(set(counted)) != len(counted)):
        raise ValueError('Bad historical batch size or duplicates')
    last = {}
    for b in samples:
        if b[5] in last and not p.record_step(last[b[5]], b):
            raise ValueError('Broken history batch')
        last[b[5]] = b
    db.execute("INSERT INTO pixel_history_batches VALUES(?,?,?,?,?,?)",
               (source, seq, start % p.PAGES, stop % p.PAGES, stop // p.PAGES, len(samples)))


def proven_extension(db, since, wrap, spans):
    """Two spans can start at one page after an interrupted receipt.

    Only the original shorter body (including events) can prove a prefix.
    For a compacted replay, re-hash those same bytes with the *replay's*
    arrival time and check the archived phone digest and any fingerprint. Spans
    are absolute positions and wrap is the enrolled wrap. Nothing
    here acknowledges data, issues commands or modifies the proof tables.
    """
    if len(spans) != 2 or spans[0][1] >= spans[1][1]:
        return False
    start = spans[0][0]
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'pixel_packets', 'pixel_sources', 'pixel_history_sources'} <= tables:
        return False
    turn, page = divmod(start, p.PAGES)
    markers = [(source, seq, *p.span(first, stop, cycle), samples)
               for source, seq, first, stop, cycle, samples in db.execute(
                   """SELECT source,seq,start,stop,wrap,samples FROM pixel_history_batches
                      WHERE wrap IN (?,?) AND start=? ORDER BY seq""", (turn, turn + 1, page))]
    markers = [m for m in markers if m[2] == start]
    if (sorted({tuple(r[2:]) for r in markers}) != spans
            or len({r[0] for r in markers}) != 1):
        return False
    source = markers[0][0]
    binding = db.execute("""SELECT h.boundary,s.verified,s.ack FROM pixel_history_sources h
        JOIN pixel_sources s USING(source) WHERE h.source=? AND h.since=? AND h.wrap=?""",
                         (source, since, wrap)).fetchone()
    if not binding or start <= p.absolute(binding[0], wrap) or markers[-1][1] > binding[2]:
        return False
    high = db.execute("SELECT v FROM meta WHERE k='mac_verified_packet_id'").fetchone()
    records = """SELECT p.channel,p.raw,p.received,x.digest,p.id,p.fingerprint FROM pixel_packets x
        JOIN packets p ON p.id=x.packet_id WHERE x.source=? AND x.seq BETWEEN ? AND ?
        ORDER BY x.seq"""
    bodies, sizes = [], {}
    previous = 0
    try:
        for _, seq, _, stop, samples in markers:
            if stop < previous:
                return False  # A shorter suffix after an extension is ambiguous.
            previous = stop
            marker = db.execute(records, (source, seq, seq)).fetchone()
            if not marker or marker[0] != 'history-end' or len(marker[1]) != 40:
                return False
            channel, raw, received, digest, _, _ = marker
            _history_values(channel, raw, since, received)
            count = struct.unpack_from('<I', raw, 4)[0]
            if (p.marker_span(raw, wrap) != (start, stop)
                    or retention._phone_digest(received, channel, raw) != digest
                    or not 1 <= count <= 256 or seq-count <= (bodies[-1][0] if bodies else 0)
                    or sizes.setdefault(stop, count) != count):
                return False
            rows = db.execute(records, (source, seq-count, seq-1)).fetchall()
            if len(rows) != count or sum(r[0] == 'history' for r in rows) != samples:
                return False
            bodies.append((seq, marker[4], rows))

        # DISTINCT spans alone cannot prove duplicate contents. Keep one
        # intact short original and compare every record of every replay.
        # With multiple long copies the suffix must be provable too.
        short, extended = sizes[spans[0][1]], sizes[spans[1][1]]
        if short >= extended:
            return False
        prefix = [(r[0], r[1]) for r in bodies[0][2]]
        if not all(raw for _, raw in prefix):
            return False
        long_bodies = [rows for _, _, rows in bodies if len(rows) == extended]
        if len(long_bodies) > 1:
            for i in range(short, extended):
                original = next(((rows[i][0], rows[i][1]) for rows in long_bodies if rows[i][1]), None)
                if original is None:
                    return False
                prefix.append(original)
        for seq, marker_id, rows in bodies:
            for i, (channel, raw, received, digest, packet, fingerprint) in enumerate(rows):
                if channel not in ('history', 'history-event') or received < since:
                    return False
                if i < len(prefix):
                    name, original = prefix[i]
                    if channel != name or (raw and raw != original):
                        return False
                else:
                    original = raw
                if raw == b'':
                    # The 48 h pass keeps x.digest instead of duplicating
                    # the same proof in retained_waves for Pixel packets.
                    if (not high or marker_id > int(high[0])
                            or packet > int(high[0]) or not seq <= binding[1] <= binding[2]
                            or not isinstance(digest, bytes) or len(digest) != 32):
                        return False
                    if i >= len(prefix):
                        continue  # Validated on import. Only the prefix is being compared.
                    if fingerprint is not None and fingerprint != hashlib.sha256(original).digest():
                        return False
                _history_values(channel, original, since, received)
                if retention._phone_digest(received, channel, original) != digest:
                    return False
    except (ValueError, TypeError, OverflowError, struct.error):
        return False
    return True


def _history_grant(base, db, pin, since, source):
    # Explicit, per-archive and per-installation consent. Never enable this
    # for a fresh installation or derive consent from general BLE access.
    path = base / 'pixel-history.json'
    try:
        if (path.is_symlink() or path.stat().st_mode & 0o077
                or json.loads(path.read_bytes()) != [pin, since, source]):
            return None
        row = db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
        plan = json.loads(row[0]) if row else {}
        if (not isinstance(plan, dict) or 'pendingEventDigest' in plan
                or not all(_integer(plan.get(k), 1) for k in ('limit','cursor','backedUp'))
                or not _integer(plan.get('wrap')) or plan['wrap'] > 2**31 - 1):
            return None
        pending, wrap = plan.get('pending'), plan['wrap']
        if any(p.stored(p.absolute(v, wrap), wrap) != v
               for v in (plan['limit'], plan['cursor'], pending or 1)):
            return None
        cursor = p.absolute(plan['cursor'], wrap)
        if pending is not None and not (_integer(pending, 1)
                                        and 1 <= p.absolute(pending, wrap) - cursor <= 14):
            return None
        if (plan.get('since') == since and plan.get('archive_after') is True
                and not plan.get('finished') and plan['limit'] < p.PAGES
                and p.absolute(plan['limit'], wrap) < cursor):
            return dict(limit=plan['limit'], cursor=plan['cursor'],
                        pending=plan.get('pending') or 0, wrap=plan['wrap'])
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return None


def _decode(row, since, now):
    if not isinstance(row, list) or len(row) != 4:
        raise ValueError('Bad packet')
    seq, millis, name, data = row
    if (not _integer(seq, 1) or not _integer(millis)
            or not since <= millis / 1000 <= now + 300
            or not isinstance(name, str) or (name not in CHANNELS and name not in HISTORY)
            or not isinstance(data, str) or not 1 <= len(data) <= 2576):
        raise ValueError('Bad packet fields')
    raw = base64.b64decode(data, validate=True)
    channel = CHANNELS.get(name, name)
    stamp = millis / 1000
    if name in HISTORY:
        kind, values = _history_values(name, raw, since, stamp)
        digest = hashlib.sha256(millis.to_bytes(8, 'big') + name.encode() + raw).digest()
        return seq, stamp, kind, name, raw, json.dumps(values, allow_nan=False), digest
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
    kind, _, values, _ = p.metrics(channel, raw, wave=False)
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


def _import(db, source, packets, *, drive_replay=False):
    db.execute("INSERT OR IGNORE INTO pixel_sources(source,ack) VALUES (?,0)", (source,))
    ack, verified = db.execute(
        "SELECT ack,verified FROM pixel_sources WHERE source=?", (source,)).fetchone()
    for seq, stamp, kind, channel, raw, vals, digest in packets:
        if seq <= ack:
            proof = db.execute("SELECT digest FROM pixel_packets WHERE source=? AND seq=?",
                               (source, seq)).fetchone()
            # A late encrypted upload can overlap a prefix already summarized
            # on the Mac. Never override an existing mapping or accept a gap.
            if (proof is None and drive_replay and seq <= verified
                    and retention.matches_retired(db, source, seq, digest)):
                continue
            if proof != (digest,):
                raise ValueError('Conflicting sequence replay')
            continue
        if seq != ack + 1:
            # After a Mac restore ask the Pixel to resume at the true prefix.
            break
        if channel in HISTORY and not db.execute(
                "SELECT 1 FROM pixel_history_sources WHERE source=? AND since=?",
                (source, ownership.cutoff(db))).fetchone():
            raise ValueError('Phone history not enrolled')
        # Equal sensor frames from a brief overlap must not count twice in
        # charts/HRV. Keep both original timestamps and bytes for verification.
        # Standard HR has no sensor clock and can repeat on consecutive beats.
        margin = 5 if channel == p.DATA else .45
        received, fingerprint = stamp, None
        if channel == 'history':
            stamp = int.from_bytes(raw[11:15], 'little')
            fingerprint = hashlib.sha256(raw).digest()
            if db.execute("SELECT 1 FROM packets WHERE fingerprint=?", (fingerprint,)).fetchone():
                kind, vals, fingerprint = 'pixel-overlap', '{}', None
        elif channel == 'history-event':
            stamp = int.from_bytes(raw[8:12], 'little')
        elif channel == 'history-end':
            _batch_proof(db, source, seq, raw, received)
        elif retention.overlap(db, kind, stamp, margin, raw):
            kind, vals = 'pixel-overlap', '{}'
        cursor = db.execute("""INSERT INTO packets(received,t,kind,channel,raw,vals,wave,fingerprint)
                               VALUES(?,?,?,?,?,?,'{}',?)""",
                            (received, stamp, kind, channel, raw, vals, fingerprint))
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
    return _import(db, source, packets, drive_replay=True)[0]


def _pull(db, after, earliest, *, rr_sources=False):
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
            row = [after, round(t * 1000), bpm, rr, level]
            if rr_sources:
                # The Pixel must never difference successive beats across feeds.
                row.append({'history': 4, 'motion': 5, 'realtime': 6, 'standard': 7}.get(kind, 2))
            rows.append(row)
            if len(rows) == PULL_ROWS:
                break
    more = db.execute("SELECT 1 FROM packets WHERE id>? LIMIT 1", (after,)).fetchone() is not None
    return rows, after, more


def _history_lagging(db, now, age=HISTORY_OLD, *, missing=True):
    # bykind(kind,t) finds the newest sensor timestamp in one index seek.
    # Receiving an old batch now or importing fresh live pulse isn't catch-up.
    row = db.execute("""SELECT t FROM packets WHERE kind='history' AND t<=?
                        ORDER BY t DESC LIMIT 1""", (now + 5,)).fetchone()
    return missing if row is None else now - row[0] >= age


def _history_available(db, now):
    row = db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
    if not row:
        return False
    try:
        plan = json.loads(row[0])
    except (TypeError, ValueError):
        return False
    if (not isinstance(plan, dict) or plan.get('archive_after') is not True or plan.get('finished')
            or plan.get('since') is None or plan['since'] != ownership.cutoff(db)):
        return False
    held = db.execute("SELECT v FROM meta WHERE k='history_hold'").fetchone()
    if held:
        # The last range read could not be matched to the archive. Taking the
        # strap again only interrupts the phone, so look again a few times a day.
        try:
            hold = json.loads(held[0])
            if hold['cursor'] == plan.get('cursor') and 0 <= now - hold['at'] < HISTORY_HOLD:
                return False
        except (TypeError, ValueError, KeyError):
            pass  # A damaged hint must not stop the sync itself.
    standard = None
    for (value,) in db.execute("""SELECT vals FROM packets WHERE t BETWEEN ? AND ?
               AND kind IN ('battery','vendor-battery','event') ORDER BY t DESC LIMIT 50""",
                                   (now-180, now+5)):
        v = json.loads(value)
        charge = v.get('strap_charge', v.get('vendor_battery'))
        if charge is not None:
            return charge > 25
        if standard is None:
            standard = v.get('battery')
    return standard is None or standard > 25


def _active_burst(kind, raw):
    """Match the Pixel decoder. Empty optical envelopes stay in the archive."""
    if kind not in ('motion', 'optical') or len(raw) < 17 or raw[16] & 0x80:
        return False
    if kind == 'motion':
        return len(raw) == 1928 and raw[4:6] == bytes((43, 10))
    return (len(raw) == 1932 and raw[4:6] == bytes((43, 11)) and raw[19] == 4
            and raw[1294:1296] == bytes((2, 200)) and (raw[18] == 50 or raw[1293] == 50))


def _recording_progress(packets, ack, now, prior):
    """Lease liveness is separate from the much stricter display freshness."""
    if not packets:
        return False
    before, through = prior or (0, 0)
    first = packets[0][0]
    # Drive can be ahead. A higher start offset also proves the phone has
    # advanced past the previous local receipt. Replays prove neither.
    if ack < first or (ack <= before and first - 1 <= through):
        return False
    draining = len(packets) == 128 and packets[-1][0] == ack
    for seq, stamp, kind, _, raw, vals, _ in reversed(packets):
        # A returning phone sends its oldest queue first. Short uploads use
        # the same clock tolerance as the authenticated packet decoder.
        if seq > ack or (not draining and abs(now - stamp) > 300):
            continue
        if _active_burst(kind, raw):
            return True
        if kind in ('standard', 'realtime'):
            sample = json.loads(vals)
            if sample.get('hr') and sample.get('contact') != 0:
                return True
    return False


def _heartbeat(db, source, mode, now, controls, recording, phone_history=False, caught_up=True):
    """Only this authenticated writer may renew a lease. Only the Mac grants it."""
    row = db.execute("""SELECT source,mode,updated,released,acquiring,due,fallback
                        FROM pixel_lease WHERE slot=1""").fetchone()
    released = acquiring = fallback = 0
    due = now + HISTORY_INTERVAL
    maintenance = controls and not phone_history
    if row and 0 <= now - row[2] < HEARTBEAT_TTL and row[1] != 'off':
        if row[0] != source:
            raise ValueError('Another active recorder')
        released, acquiring, due, fallback = row[3:]
    elif row and row[0] == source and now - row[2] >= HEARTBEAT_TTL and row[1] != 'off':
        # A dropped Wi-Fi session invalidates both BLE grants. Preserve only
        # the absolute schedule, so repeated gaps can't defer work forever
        # or extend a Mac window. A long gap makes a history check due.
        due, fallback = row[5:]
        if now - row[2] >= HISTORY_LAG:
            due, fallback = now, 0
    elif mode != 'off' and maintenance and _history_lagging(db, now, HISTORY_LAG, missing=False):
        due = now
    if mode == 'off':
        released = acquiring = fallback = 0
    else:
        if fallback and now >= fallback:
            # Keep the Pixel primary even when multiple slots are needed.
            # The schedule never changes a receipt or the archive cursor.
            behind = maintenance and _history_lagging(db, now, HISTORY_LAG)
            due = fallback + (HISTORY_RETRY if behind else HISTORY_INTERVAL)
            fallback = released = acquiring = 0
        # A healthy TLS session, battery traffic or a stuck "live" flag does
        # not prove BLE is acquiring measurements. Apply the same bounded
        # acquisition window after a silent stream as on the initial claim.
        if mode == 'live' and recording:
            acquiring = 0
        elif released and not acquiring:
            acquiring = now
        failed = acquiring and now - acquiring >= ACQUIRE_SECONDS
        # History the phone read while away arrives with its backlog, and its
        # own recovery restarts shortly after each new grant. Judge what is
        # missing only after both, but never put the check off forever.
        settled = caught_up and released and now - released >= HISTORY_RETRY
        if not fallback and (failed or (now >= due and settled)
                             or now >= due + HISTORY_INTERVAL):
            # A failed phone acquisition can always fall back to standard Mac
            # recording. Only authorized backfill may interrupt a live Pixel.
            if failed or (maintenance and _history_available(db, now)
                          and _history_lagging(db, now)):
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
    if (not isinstance(request, dict)
            or set(request) - {'historyReady', 'rrSources', 'liveProof'} != {'v', 'source', 'mode', 'after', 'rows'}
            or type(request.get('rrSources', False)) is not bool
            or type(request.get('historyReady', False)) is not bool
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
    proof = None
    if 'liveProof' in request:
        if packets or request['mode'] != 'live':
            raise ValueError('Unexpected catch-up pulse')
        proof = _decode(request['liveProof'], since, now)
        if proof[2] not in ('standard', 'realtime'):
            raise ValueError('Expected pulse')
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
            controls = ownership.controls_allowed(base, pin, since)
            grant = _history_grant(base, db, pin, since, source) if controls else None
            if grant:
                db.execute("INSERT OR IGNORE INTO pixel_history_sources VALUES(?,?,?,?)",
                           (source, since, grant['limit'], grant['wrap']))
            offset, safe = _mac_cursor(db, source, request['after'])
            prior = db.execute("""SELECT ack,coalesce(through,0) FROM pixel_sources
                                  LEFT JOIN pixel_local_receipts USING(source)
                                  WHERE source=?""", (source,)).fetchone() if packets else None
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
            lease_time = time.time()
            # A returning Pixel may already have verified and retired weeks of
            # frames. A live sample establishes liveness only. It never enters
            # _import(), covers a missing sequence, or grants cleanup.
            catching_up = bool(proof and proof[0] > ack and abs(proof[1] - lease_time) <= 15
                               and _recording_progress([proof], proof[0], lease_time, None))
            role = _heartbeat(db, source, request['mode'], lease_time,
                              controls, catching_up or _recording_progress(packets, ack, lease_time, prior),
                              bool(grant and request.get('historyReady')),
                              len(packets) < 128 and not proof)
        # The transaction and its FULL sync have completed. Read pagination
        # outside the write lock so the receiver can continue processing BLE.
        db.execute("BEGIN")
        rows, after, more = _pull(db, request['after'] - offset, max(since, now - 30*86400),
                                  rr_sources=request.get('rrSources', False))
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
        reply = dict(v=1, ack=ack, verified=verified, macVerified=min(mac_verified, safe),
                     since=math.ceil(since*1000), role=role, rows=rows, after=after, more=more)
        if grant:
            # Apps before 1.41 reject a whole reply holding a later position.
            # They ignore the second name and keep live sync working.
            later = max(grant['cursor'], grant['pending']) >= p.PAGES
            reply['historyLater' if later else 'history'] = dict(grant, across=True)
        return reply


def _workout(row, since):
    """One change as (rev, id, body). No body means removed, or from before the
    collection start. KEEP means unreadable: the copy held so far stays, and
    one such row never stops the changes after it."""
    if not isinstance(row, list) or len(row) < 2 or not all(_integer(v, 1) for v in row[:2]):
        raise ValueError('Bad workout')
    rev, key = row[:2]
    if len(row) == 2:
        return rev, key, None
    if len(row) != 9:
        return rev, key, KEEP
    kind, start, end, state, pauses, sets, summary = row[2:]
    if (not isinstance(kind, str) or not re.fullmatch('[A-Za-z]{1,16}', kind)
            or not _integer(start, 1) or end is not None and not _integer(end, start)
            or state not in WORKOUT_STATES or (end is None) != (state in ('live', 'paused'))
            or not isinstance(pauses, list) or not isinstance(sets, list)
            or not (summary is None or isinstance(summary, dict))):
        return rev, key, KEEP
    try:
        body = json.dumps(row[2:], separators=(',', ':'), allow_nan=False)
    except ValueError:
        return rev, key, KEEP
    if start < since:
        return rev, key, None
    return rev, key, body if len(body) <= MAX_WORKOUT else KEEP


def workouts(base: Path, source: str, part=None) -> dict:
    """Second copy of a phone's workout list. It never touches recordings,
    cursors or receipts. The reply names the last change held for this phone,
    so a restored Mac gets the missing ones again."""
    if part is None:
        part = {}
    if (not isinstance(part, dict) or set(part) - {'rows', 'want'}
            or not isinstance(part.get('rows', []), list) or len(part.get('rows', [])) > 128
            or 'want' in part and not _integer(part['want'])):
        raise ValueError('Invalid workout request')
    pin = (base / 'selected-whoop.sha256').read_text().strip()
    since = float((base / 'collection-start').read_text())
    rows = [_workout(row, since) for row in part.get('rows', [])]
    if any(b[0] <= a[0] for a, b in zip(rows, rows[1:])):
        raise ValueError('Unordered workouts')
    path = (base / 'strap.sqlite').resolve().as_uri() + '?mode=rw'
    # The reply to the recordings waits for this. Give up early and try later.
    with closing(sqlite3.connect(path, uri=True, timeout=.25)) as db:
        db.execute("PRAGMA synchronous=FULL")
        with db:
            db.execute("BEGIN IMMEDIATE" if rows else "BEGIN")
            if (db.execute("SELECT v FROM meta WHERE k='device'").fetchone() != (pin,)
                    or ownership.cutoff(db) != since
                    or not db.execute("SELECT 1 FROM pixel_sources WHERE source=?", (source,)).fetchone()):
                raise ValueError('Archive selection mismatch')
            held = "SELECT coalesce(max(rev),0) FROM pixel_workouts WHERE source=?"
            rev = db.execute(held, (source,)).fetchone()[0]
            fresh = [row for row in rows if row[0] > rev]
            if fresh:
                at = db.execute("SELECT coalesce(max(id),0)+1 FROM packets").fetchone()[0]
                for n, key, body in fresh:
                    if body is KEEP:
                        kept = db.execute("SELECT body FROM pixel_workouts WHERE source=? AND id=?",
                                          (source, key)).fetchone()
                        body = kept[0] if kept else None
                    db.execute("INSERT OR REPLACE INTO pixel_workouts VALUES(?,?,?,?,?)",
                               (source, key, n, at, body))
                rev = fresh[-1][0]
            reply = dict(rev=rev)
            if 'want' in part:
                # Finished workouts of earlier phones, latest phone first. The
                # position names a phone and a workout, so changes between two
                # pages cannot shift it. Both parts together stay below 2**53.
                # Each phone takes over the sleep corrections of the one before,
                # so only the latest one knows which still count.
                latest = db.execute("""SELECT max(s.rowid) FROM pixel_workouts w
                    JOIN pixel_sources s USING(source) WHERE w.source<>?""", (source,)).fetchone()[0]
                found = db.execute("""SELECT place,body FROM
                    (SELECT ((1048576-s.rowid)<<32)+w.id place,w.body FROM pixel_workouts w
                     JOIN pixel_sources s USING(source) WHERE w.source<>? AND w.body IS NOT NULL)
                    WHERE place>? ORDER BY place""", (source, part['want']))
                sent, size, following, more = [], 0, part['want'], False
                for place, body in found:
                    size += len(body)
                    if sent and size > WORKOUT_REPLY:
                        more = True
                        break
                    following = place
                    item = json.loads(body)
                    if item[2] is not None and (item[3] != 'mark' or place >> 32 == 1048576 - latest):
                        sent.append(item)
                reply.update(rows=sent, next=following, more=more)
    return reply


class Handoff:
    """Called on the recorder event loop. Never reconnect under a fresh lease."""
    def __init__(self, db):
        self.db = db
        _schema(db)
        self.signals = {}
        self.preview = db.execute("SELECT coalesce(max(packet_id),0) FROM pixel_packets").fetchone()[0]
        self.evidence = (None, 0)

    def requested(self):
        now = time.time()
        row = self.db.execute("""SELECT mode, updated FROM pixel_lease
                                 WHERE slot=1""").fetchone()
        if row and 0 <= now-row[1] < HEARTBEAT_TTL:
            return row[0] in ('claim', 'live')
        return self.offline_until(now) > now

    def offline_until(self, now):
        """End of the wait for a phone that records without Wi-Fi, or 0."""
        mode, updated, fallback = self.db.execute(
            "SELECT mode,updated,fallback FROM pixel_lease WHERE slot=1").fetchone() or ('off', 0, 0)
        # Without Wi-Fi the phone connects by itself, even if the link dropped
        # during the handover. A stop, a paused phone or one that failed to
        # record and gave the Mac its window leaves nothing to wait for.
        seen = updated if mode in ('claim', 'live') and not fallback else 0
        checked, latest = self.evidence
        if checked is None or not 0 <= now-checked < 30:
            latest = self.db.execute("""SELECT coalesce(max(a.received),0) FROM
                  (SELECT packet_id FROM pixel_packets ORDER BY packet_id DESC LIMIT 8192) x
                  CROSS JOIN packets a ON a.id=x.packet_id WHERE +a.kind IN
                  ('standard','realtime','motion','optical','pixel-overlap')""").fetchone()[0]
            self.evidence = (now, latest)
        # Readings that arrived through Drive prove that it kept recording.
        # The margin covers two clocks and the frames sent just before a stop.
        if latest > updated+300:
            seen = max(seen, latest)
        # The phone's clock may run ahead by as much as an import accepts.
        return seen+OFFLINE_HOLD if -300 <= now-seen < OFFLINE_HOLD else 0

    def waking_from_standby(self, prior):
        """A sleeping Mac may wake before its Wi-Fi session can reconnect."""
        now = time.time()
        if prior is None or now - prior < HEARTBEAT_TTL:
            return False
        row = self.db.execute("""SELECT mode, updated, released, fallback
                                 FROM pixel_lease WHERE slot=1""").fetchone()
        return bool(row and row[0] == 'live' and 0 <= prior-row[1] < HEARTBEAT_TTL
                    and row[2] and not row[3])

    def released(self):
        """Only call after the BLE context manager and all cleanup have exited."""
        if not self.requested():
            self.signals.clear()
            return False
        # A restored archive has phone readings but no lease yet.
        row = self.db.execute("SELECT released FROM pixel_lease WHERE slot=1").fetchone()
        if row and not row[0]:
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
        latest_wave = {}
        for packet, stamp, channel, raw, kind in rows:
            if kind not in latest_wave and raw and _active_burst(kind, raw):
                latest_wave[kind] = packet
        for packet, stamp, channel, raw, kind in reversed(rows):
            self.preview = packet
            if (not now-20 <= stamp <= now+5 or channel in HISTORY
                    or kind == 'pixel-overlap' or not raw):
                continue
            if kind in ('motion', 'optical') and not _active_burst(kind, raw):
                continue
            need_wave = latest_wave.get(kind) == packet
            _, _, values, wave = p.metrics(channel, raw, wave=need_wave)
            feed.publish(stamp, kind, values, wave)
            state['lastPacket'] = max(stamp, state.get('lastPacket', 0))
            if values.get('hr') and values.get('contact') != 0:
                state['lastPulse'] = max(stamp, state.get('lastPulse', 0))
                self.signals['pulse'] = max(stamp, self.signals.get('pulse', 0))
            if kind in ('standard', 'realtime', 'motion', 'optical'):
                state['lastSignal'] = max(stamp, state.get('lastSignal', 0))
            if kind in ('motion', 'optical'):
                self.signals[kind] = max(stamp, self.signals.get(kind, 0))
                state['last_' + kind] = self.signals[kind]
        fresh = {name for name, stamp in self.signals.items() if -5 <= now - stamp < 20}
        state['raw'] = 'Pixel stream' if fresh & {'motion', 'optical'} else 'Pixel standby'
        state['pixelSignals'] = sorted(fresh)
        lease = self.db.execute("SELECT updated FROM pixel_lease WHERE slot=1").fetchone()
        offline = (0 if lease and 0 <= now-lease[0] < HEARTBEAT_TTL
                   else self.offline_until(now))
        if offline:
            state['state'] = ('Pixel not in contact · Mac takes over at '
                              + time.strftime('%H:%M', time.localtime(offline)))
        elif 'pulse' in fresh:
            state['state'] = 'Pixel primary · Mac standby'
        else:
            state['state'] = ('Pixel primary · waiting for pulse' if fresh
                              else 'Pixel connected · waiting for sensor data')
