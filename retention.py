"""Compact only locally committed, remotely restored recordings.

The vault caller must supply an independent in-memory restore of the actual
Drive object. This module has no network code and cannot confer verification.
"""
import hashlib
import json
import math
import re
import time

import ownership
import protocol as p


DAY = 86400
RAW_AGE = 3 * DAY
SUMMARY_AGE = 30 * DAY
PAGE = 128
SUMMARY_KINDS = ('standard', 'realtime', 'motion', 'optical', 'history',
                 'battery', 'vendor-battery', 'pixel-overlap')
FIELDS = 'id,received,t,kind,channel,raw,vals,wave,fingerprint'


def _identity(db):
    row = db.execute("SELECT v FROM meta WHERE k='device'").fetchone()
    start = ownership.cutoff(db)
    if not row or not re.fullmatch('[a-f0-9]{64}', row[0]) or start is None:
        raise ValueError('Missing collection identity')
    return row[0], start


def _guards(db, since):
    """Recheck receipts and archive watermarks under the same lock as eviction."""
    meta = dict(db.execute("""SELECT k,v FROM meta
                              WHERE k IN ('history4','mac_verified_packet_id')"""))
    high = int(meta.get('mac_verified_packet_id', 0))
    latest = db.execute("SELECT max(id) FROM packets").fetchone()[0] or 0
    if not 0 <= high <= latest:
        raise ValueError('Invalid verified packet range')
    first = db.execute("SELECT id FROM packets ORDER BY t,id LIMIT 1").fetchone()
    plan = json.loads(meta.get('history4', '{}'))
    history = bool(plan.get('since') == since and plan.get('archive_after')
                   and not plan.get('finished') and plan.get('pending') is None
                   and not plan.get('pendingNew') and not plan.get('pendingCount')
                   and plan.get('backedUp')
                   and plan.get('cursor', 0) > plan.get('limit', 0))
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'pixel_%'")}
    return high, latest, first[0] if first else None, history, tables


def _pixel_verified(db, packet):
    row = db.execute("""SELECT x.seq,s.verified,s.ack FROM pixel_packets x
                        LEFT JOIN pixel_sources s ON s.source=x.source
                        WHERE x.packet_id=?""", (packet,)).fetchone()
    return row is None or (all(type(v) is int for v in row) and 0 < row[0] <= row[1] <= row[2])


def _same(db, remote, local):
    if local == remote:
        return True
    if (local[5] != b'' or local[:5] != remote[:5] or local[6:] != remote[6:]):
        return False
    # A previous 72h pass already discarded the wave. Require the exact same
    # restored bytes again before converting its remaining metrics at 30 days.
    row = db.execute("SELECT digest FROM retained_waves WHERE packet_id=?", (remote[0],)).fetchone()
    return bool(row and row[0] == hashlib.sha256(remote[5]).digest())


def _summarize(db, blocks, stamp, kind, values):
    """Per-source five-minute observations. No averaging of different HR feeds."""
    key = int(stamp // 300) * 300, kind
    if key not in blocks:
        row = db.execute("""SELECT records,first,last,metrics FROM retained_blocks
                            WHERE bucket=? AND kind=?""", key).fetchone()
        blocks[key] = [row[0], row[1], row[2], json.loads(row[3])] if row else [0, stamp, stamp, {}]
    count, first, last, metrics = blocks[key]
    for name, value in json.loads(values).items():
        if name in ('sensor_sec', 'subticks', 'record_index'):
            continue
        samples = value if name == 'rr' and isinstance(value, list) else (value,)
        for sample in samples:
            if type(sample) not in (int, float) or not math.isfinite(sample):
                continue
            n, total, low, high = metrics.get(name, [0, 0, sample, sample])
            metrics[name] = [n+1, total+sample, min(low, sample), max(high, sample)]
    blocks[key] = [count+1, min(first, stamp), max(last, stamp), metrics]


def _save_blocks(db, blocks):
    if not blocks:
        return
    for key, (count, lo, hi, metrics) in blocks.items():
        db.execute("INSERT OR REPLACE INTO retained_blocks VALUES(?,?,?,?,?,?)",
                   (*key, count, lo, hi, json.dumps(metrics, allow_nan=False, separators=(',', ':'))))


def _aux_segment(db, restored):
    def tables(connection):
        return {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    if (not {'history_aux', 'segment'} <= tables(restored)
            or not {'history_aux', 'vault_receipts'} <= tables(db)):
        return None
    header = restored.execute("SELECT v,n,parent,lo,hi,a,b FROM segment LIMIT 2").fetchall()
    if len(header) != 1:
        return None
    version, n, parent, lo, hi, a, b = header[0]
    if (version != 1 or not all(type(v) is int for v in (n, lo, hi, a, b))
            or n < 1 or not 0 <= a < b or not 0 <= lo <= hi):
        return None
    bounds = restored.execute("SELECT min(rowid),max(rowid),count(*) FROM history_aux").fetchone()
    if tuple(bounds) != (a+1, b, b-a):
        return None
    return n, parent, lo, hi, a, b


def _aux_verified(db, segment, high, latest):
    """Require the exact segment and a contiguous, monotonic receipt prefix."""
    n, parent, lo, hi, a, b = segment
    if hi > high or b > latest:
        return False
    current = db.execute("SELECT hi,aux FROM vault_receipts WHERE n=?", (n,)).fetchone()
    prior = db.execute("SELECT name,hi,aux FROM vault_receipts WHERE n=?", (n-1,)).fetchone()
    if not current or tuple(current) != (hi, b) or tuple(prior or ('', 0, 0)) != (parent, lo, a):
        return False
    valid = db.execute("""SELECT count(*) FROM vault_receipts c
                          LEFT JOIN vault_receipts p ON p.n=c.n-1
                          WHERE c.n BETWEEN 1 AND ? AND (c.n=1 OR p.n IS NOT NULL)
                          AND c.aux>=coalesce(p.aux,0) AND c.hi>=coalesce(p.hi,0)
                          AND (c.aux>coalesce(p.aux,0) OR c.hi>coalesce(p.hi,0))""", (n,))
    return valid.fetchone()[0] == n


def _compact_aux(db, restored, identity, now, result):
    segment = _aux_segment(db, restored)
    if not segment:
        return
    projection = 'rowid,fingerprint,t,received,raw'
    rows = restored.execute(f"SELECT {projection} FROM history_aux ORDER BY rowid")
    while page := rows.fetchmany(PAGE):
        blocks = {}
        with db:
            db.execute("BEGIN IMMEDIATE")
            if _identity(db) != identity:
                raise ValueError('Archive identity changed')
            high, _, _, history, _ = _guards(db, identity[1])
            latest = db.execute("SELECT max(rowid) FROM history_aux").fetchone()[0] or 0
            if not history or not _aux_verified(db, segment, high, latest):
                return
            _block_table(db)
            for record in page:
                rowid, fingerprint, stamp, received, raw = record
                if (rowid == latest or not identity[1] <= stamp <= now-SUMMARY_AGE
                        or not identity[1] <= received <= now-SUMMARY_AGE or stamp > received+5):
                    result['held'] += 1
                    continue
                local = db.execute(f"SELECT {projection} FROM history_aux WHERE rowid=?", (rowid,)).fetchone()
                if local is None:
                    continue
                if (tuple(local) != tuple(record) or not isinstance(raw, bytes)
                        or not 16 <= len(raw) <= 8196 or raw[4] not in (48, 50)
                        or (raw[4] == 50 and len(raw) != 72) or p.frame(raw[4:-4]) != raw
                        or int.from_bytes(raw[8:12], 'little') != stamp
                        or hashlib.sha256(raw).digest() != fingerprint):
                    result['skipped'] += 1
                    continue
                # Count only the packet family. Embedded logs and events are
                # never pulse samples and must not enter the health series.
                kind = 'aux-event' if raw[4] == 48 else 'aux-log'
                _summarize(db, blocks, stamp, kind, '{}')
                db.execute("DELETE FROM history_aux WHERE rowid=?", (rowid,))
                result['auxiliary'] += 1
            _save_blocks(db, blocks)


def _block_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS retained_blocks(
                  bucket INTEGER, kind TEXT, records INTEGER, first REAL, last REAL,
                  metrics TEXT, PRIMARY KEY(bucket,kind)) WITHOUT ROWID""")


def compact(db, restored, *, now=None):
    """Recheck each complete row against its verified Drive restore.

    The vault owns the verified prefixes. Both watermarks must already have
    committed before this function starts. A page and its summaries commit
    together. Replaying a chunk counts only records still present. Freed pages
    can be reused by SQLite without a blocking live-database VACUUM.
    """
    now = time.time() if now is None else now
    if (db is restored or db.in_transaction or not math.isfinite(now)
            or restored.execute('PRAGMA database_list').fetchone()[2]):
        raise ValueError('Expected a separate in-memory Drive restore and idle writer')
    identity = _identity(restored)
    if _identity(db) != identity:
        raise ValueError('Restore belongs to a different archive')
    since = identity[1]
    result = dict(raw=0, summarized=0, skipped=0, held=0, auxiliary=0)
    rows = restored.execute(f"SELECT {FIELDS} FROM packets ORDER BY id")
    while page := rows.fetchmany(PAGE):
        blocks = {}
        with db:
            db.execute("BEGIN IMMEDIATE")
            if _identity(db) != identity:
                raise ValueError('Archive identity changed')
            high, latest, first, history, tables = _guards(db, since)
            pixel = 'pixel_packets' in tables
            trim = pixel and 'pixel_local_receipts' in tables
            db.execute("""CREATE TABLE IF NOT EXISTS retained_waves(
                          packet_id INTEGER PRIMARY KEY, digest BLOB NOT NULL)""")
            _block_table(db)
            for record in page:
                remote = tuple(record)
                packet, received, stamp, kind, channel, raw, values, wave, fingerprint = remote
                if (not 0 < packet <= high or packet in (first, latest)
                        or not since <= received <= now-RAW_AGE or not since <= stamp <= now-RAW_AGE
                        or kind not in SUMMARY_KINDS or (kind == 'history' and not history)
                        or (pixel and not _pixel_verified(db, packet))):
                    result['held'] += 1
                    continue
                local = db.execute(f"SELECT {FIELDS} FROM packets WHERE id=?", (packet,)).fetchone()
                if local is None:
                    # Previously summarized. Do not count it twice.
                    continue
                if not raw or not _same(db, remote, tuple(local)):
                    result['skipped'] += 1
                    continue
                if max(stamp, received) <= now-SUMMARY_AGE:
                    _summarize(db, blocks, stamp, kind, values)
                    db.execute("DELETE FROM retained_waves WHERE packet_id=?", (packet,))
                    db.execute("DELETE FROM packets WHERE id=?", (packet,))
                    if trim:
                        # The highest sequence per source anchors future vault
                        # snapshots. Preserve unseen Drive-only retry digests.
                        # Removing a mapping and its packet in one transaction
                        # prevents a Pixel import from entering a Mac-only pull.
                        db.execute("""DELETE FROM pixel_packets WHERE packet_id=? AND EXISTS(
                            SELECT 1 FROM pixel_sources s JOIN pixel_local_receipts r
                              ON r.source=s.source WHERE s.source=pixel_packets.source
                              AND pixel_packets.seq<=r.through AND pixel_packets.seq<s.ack)""",
                                   (packet,))
                    result['summarized'] += 1
                elif (local[5] and kind in ('motion', 'optical', 'pixel-overlap')
                      and channel == p.DATA and len(raw) in (1928, 1932) and raw[4] == 43):
                    db.execute("INSERT INTO retained_waves VALUES(?,?)",
                               (packet, hashlib.sha256(raw).digest()))
                    db.execute("UPDATE packets SET raw=x'' WHERE id=?", (packet,))
                    result['raw'] += 1
                else:
                    result['held'] += 1
            _save_blocks(db, blocks)
    _compact_aux(db, restored, identity, now, result)
    return result
