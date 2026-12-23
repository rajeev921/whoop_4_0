"""Compact only locally committed, remotely restored recordings.

The vault caller must supply an independent in-memory restore of the actual
Drive object. This module has no network code and cannot confer verification.
"""
import hashlib
import json
import math
import re
import struct
import time

import ownership
import protocol as p


DAY = 86400
RAW_AGE = 2 * DAY
SUMMARY_AGE = 30 * DAY
PAGE = 128
# Keep a full digest for each retired Pixel sequence, packed below the
# overflow threshold of a 4 KiB WITHOUT ROWID leaf page.
PROOFS_PER_BLOCK = 28
SUMMARY_KINDS = ('standard', 'realtime', 'motion', 'optical', 'history',
                 'battery', 'vendor-battery', 'pixel-overlap', 'pixel-history-event')
FIELDS = 'id,received,t,kind,channel,raw,vals,wave,fingerprint'


def _identity(db):
    row = db.execute("SELECT v FROM meta WHERE k='device'").fetchone()
    start = ownership.cutoff(db)
    if not row or not re.fullmatch('[a-f0-9]{64}', row[0]) or start is None:
        raise ValueError('Missing collection identity')
    return row[0], start


def _past_pending(plan, saved):
    """Prove the Mac snapshot predates the current outstanding batch.

    The recorder commits data before saving its next pending cursor. Allow
    for that entire 14-page interval even when the previous plan was idle.
    Compare absolute positions only, within one enrolled archive.
    """
    if not saved or any(plan.get(k) != saved.get(k) for k in ('since', 'limit', 'wrap')):
        return False
    cursor, wrap = saved.get('cursor'), plan.get('wrap')
    end = cursor if saved.get('pending') is None else saved['pending']
    if any(type(v) is not int for v in (wrap, cursor, end)):
        return False
    limit, cursor, end, current = (p.absolute(v, wrap) for v in (
        plan['limit'], cursor, end, plan['cursor']))
    return bool(saved.get('archive_after') is True
                and saved.get('backedUp') and not saved.get('finished')
                and limit < cursor <= end <= cursor + 14 and end + 14 <= current)


def _guards(db, since, saved):
    """Recheck receipts and archive watermarks under the same lock as eviction."""
    meta = dict(db.execute("""SELECT k,v FROM meta
                              WHERE k IN ('history4','mac_verified_packet_id')"""))
    high = int(meta.get('mac_verified_packet_id', 0))
    latest = db.execute("SELECT max(id) FROM packets").fetchone()[0] or 0
    if not 0 <= high <= latest:
        raise ValueError('Invalid verified packet range')
    first = db.execute("SELECT id FROM packets ORDER BY t,id LIMIT 1").fetchone()
    plan = json.loads(meta.get('history4', '{}'))
    active = (plan.get('since') == since and plan.get('archive_after') is True
              and not plan.get('finished') and plan.get('backedUp')
              and type(plan.get('wrap')) is int
              and p.absolute(plan.get('cursor', 0), plan['wrap'])
              > p.absolute(plan.get('limit', 0), plan['wrap']))
    # Even a settled plan can predate an unconfirmed batch. A process may
    # have exited between saving the rows and publishing its pending cursor.
    history = bool(active and _past_pending(plan, saved))
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'pixel_%'")}
    return high, latest, first[0] if first else None, history, tables, plan if active else {}


def _pixel_proof(db, restored, packet, pixel, archived):
    """A missing or changed Pixel mapping must never look like a Mac packet."""
    row = db.execute("""SELECT x.source,x.seq,x.digest,s.verified,s.ack FROM pixel_packets x
                        LEFT JOIN pixel_sources s ON s.source=x.source
                        WHERE x.packet_id=?""", (packet,)).fetchone() if pixel else None
    expected = restored.execute("""SELECT source,seq,digest FROM pixel_packets
                                   WHERE packet_id=?""", (packet,)).fetchone() if archived else None
    if row is None:
        return expected is None, None
    source, seq, digest, verified, ack = row
    valid = (expected is not None and tuple(expected) == (source, seq, digest)
             and all(type(v) is int for v in (seq, verified, ack)) and 0 < seq <= verified <= ack)
    return valid, digest


def _phone_history_verified(db, packet, high, tables, plan):
    """An uploaded sample can precede its marker by several generations."""
    if not plan or not {'pixel_packets', 'pixel_sources', 'pixel_history_sources',
                        'pixel_history_batches'} <= tables:
        return False
    row = db.execute("""SELECT x.seq,b.seq,b.start,b.stop,b.wrap,h.boundary,h.wrap,p.raw,
             EXISTS(SELECT 1 FROM pixel_history_batches next
               WHERE next.source=x.source AND next.start=b.stop
                 AND next.wrap IN (b.wrap,b.wrap+1)
                 AND next.wrap=b.wrap+(next.stop<next.start)
                 AND next.seq>b.seq AND next.seq<=s.verified)
        FROM pixel_packets x JOIN pixel_sources s USING(source)
        JOIN pixel_history_sources h ON h.source=x.source
        JOIN pixel_history_batches b ON b.source=x.source
        JOIN pixel_packets m ON m.source=b.source AND m.seq=b.seq
        JOIN packets p ON p.id=m.packet_id
        WHERE x.packet_id=? AND b.seq BETWEEN x.seq+1 AND x.seq+256
          AND h.since=?
          AND p.id<=? AND p.channel='history-end' AND p.kind='pixel-history-end'
          AND b.seq<=s.verified AND s.verified<=s.ack
        ORDER BY b.seq LIMIT 1""", (packet, plan['since'], high)).fetchone()
    if not row:
        return False
    seq, marker, start, stop, wrap, boundary, enrolled, raw, later = row
    begin, end = p.span(start, stop, wrap)
    if (enrolled != plan['wrap'] or begin <= p.absolute(boundary, enrolled)
            or not isinstance(raw, bytes) or len(raw) != 40
            or p.frame(raw[12:-4]) != raw[8:] or raw[12] != 49 or raw[14] != 2):
        return False
    count = struct.unpack_from('<I', raw, 4)[0]
    return (p.marker_span(raw, enrolled) == (begin, end)
            and 1 <= marker-seq <= count <= 256 and 1 <= end-begin <= 14
            and (end <= p.absolute(plan['cursor'], enrolled) or (
                later and begin >= p.absolute(plan.get('pending') or 0, enrolled))))


def _phone_digest(received, channel, raw):
    prefix = round(received * 1000).to_bytes(8, 'big') + channel.encode()
    return hashlib.sha256(prefix + raw).digest()


def _proof_slot(source, seq):
    block, offset = divmod(seq - 1, PROOFS_PER_BLOCK)
    return (source, block), slice(offset * 32, (offset + 1) * 32)


def _proof_block(db, key):
    row = db.execute("SELECT digests FROM retained_pixel_proofs WHERE source=? AND block=?",
                     key).fetchone()
    if not row:
        return bytes(PROOFS_PER_BLOCK * 32)
    if not isinstance(row[0], bytes) or len(row[0]) != PROOFS_PER_BLOCK * 32:
        raise ValueError('Malformed archived Pixel proofs')
    return row[0]


def matches_retired(db, source, seq, digest):
    """Only for authenticated Drive replays beneath the verified prefix."""
    if (digest == bytes(32) or not db.execute("""SELECT 1 FROM sqlite_master
             WHERE type='table' AND name='retained_pixel_proofs'""").fetchone()):
        return False
    key, slot = _proof_slot(source, seq)
    return _proof_block(db, key)[slot] == digest


def _save_proofs(db, retired):
    if not retired:
        return
    db.execute("""CREATE TABLE IF NOT EXISTS retained_pixel_proofs(
        source TEXT, block INTEGER, digests BLOB NOT NULL,
        PRIMARY KEY(source,block)) WITHOUT ROWID""")
    groups = {}
    for source, seq, digest in retired:
        key, slot = _proof_slot(source, seq)
        if key not in groups:
            groups[key] = bytearray(_proof_block(db, key))
        if (len(digest) != 32 or digest == bytes(32)
                or groups[key][slot] not in (bytes(32), digest)):
            raise ValueError('Conflicting archived Pixel proof')
        groups[key][slot] = digest
    for key, block in groups.items():
        db.execute("INSERT OR REPLACE INTO retained_pixel_proofs VALUES(?,?,?)", (*key, block))
        if _proof_block(db, key) != block:
            raise ValueError('Could not retain Pixel replay proof')


def _digest(raw, wave):
    return hashlib.sha256(raw).digest() + (
        hashlib.sha256(wave.encode()).digest() if wave != '{}' else b'')


def overlap(db, kind, stamp, margin, raw):
    """Recognize a delayed phone overlap even after the 48-hour raw pass."""
    rows = db.execute("""SELECT id,received,channel,length(raw) FROM packets
                         WHERE kind=? AND t BETWEEN ? AND ? AND (raw=? OR raw=x'')""",
                      (kind, stamp-margin, stamp+margin, raw))
    for packet, received, channel, size in rows:
        if size:
            return True
        row = db.execute("SELECT digest FROM retained_waves WHERE packet_id=?", (packet,)).fetchone()
        if row:
            if row[0][:32] == hashlib.sha256(raw).digest():
                return True
        else:
            row = db.execute("SELECT digest FROM pixel_packets WHERE packet_id=?", (packet,)).fetchone()
            if row and row[0] == _phone_digest(received, channel, raw):
                return True
    return False


def _same(db, remote, local, phone_digest):
    if local == remote:
        return True
    if (local[5] != b'' or local[:5] != remote[:5] or local[6] != remote[6]
            or local[8] != remote[8] or local[7] not in ('{}', remote[7])):
        return False
    # Require the exact original bytes before converting remaining metrics.
    if remote[3] == 'history' and remote[7] == '{}' and remote[8] is not None:
        return remote[8] == hashlib.sha256(remote[5]).digest()
    wave = '{}' if local[7] == remote[7] else remote[7]
    row = db.execute("SELECT digest FROM retained_waves WHERE packet_id=?", (remote[0],)).fetchone()
    if row:
        return row[0] == _digest(remote[5], wave)
    return (phone_digest is not None and wave == '{}'
            and phone_digest == _phone_digest(remote[1], remote[4], remote[5]))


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


def _wait(result, due=None, stage=0):
    """Keep an unfinished generation eligible, even if part was reclaimed."""
    result['stage'] = min(result['stage'], stage)
    if due is None:
        result['held'] += 1
    elif result['due'] is None or due < result['due']:
        result['due'] = due


def _compact_aux(db, restored, identity, saved, now, result):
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
            high, _, _, history, _, _ = _guards(db, identity[1], saved)
            latest = db.execute("SELECT max(rowid) FROM history_aux").fetchone()[0] or 0
            if not _aux_verified(db, segment, high, latest):
                _wait(result)
                return
            _block_table(db)
            for record in page:
                rowid, fingerprint, stamp, received, raw = record
                local = db.execute(f"SELECT {projection} FROM history_aux WHERE rowid=?", (rowid,)).fetchone()
                if local is None:
                    continue
                due = max(stamp, received) + RAW_AGE
                if due > now:
                    _wait(result, due)
                    continue
                if (not history or rowid == latest or min(stamp, received) < identity[1]
                        or stamp > received+5):
                    _wait(result)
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


def _repack(db, rows):
    """Rebuild this verified page in the current transaction, preserving IDs.

    An in-place UPDATE can leave one small record per former waveform page,
    preventing SQLite from reusing those pages. Removing and reinserting a
    bounded group lets the B-tree rebalance without a live database VACUUM.
    """
    if not rows:
        return
    columns = ','.join(r[1] for r in db.execute('PRAGMA table_info(packets)'))
    if columns != FIELDS:
        raise ValueError('Unknown packet schema')
    params = ','.join('?' for _ in rows)
    ids = tuple(row[0] for row in rows)
    db.execute(f"DELETE FROM packets WHERE id IN ({params})", ids)
    db.executemany(f"INSERT INTO packets({FIELDS}) VALUES(?,?,?,?,?,?,?,?,?)", rows)
    saved = db.execute(f"SELECT {FIELDS} FROM packets WHERE id IN ({params}) ORDER BY id", ids)
    if list(map(tuple, saved)) != rows:
        raise ValueError('Repacked measurements did not match')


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
    row = restored.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
    saved = json.loads(row[0]) if row else {}
    archived = bool(restored.execute("""SELECT 1 FROM sqlite_master
                                WHERE type='table' AND name='pixel_packets'""").fetchone())
    result = dict(raw=0, summarized=0, skipped=0, held=0, auxiliary=0, stage=2, due=None)
    rows = restored.execute(f"SELECT {FIELDS} FROM packets ORDER BY id")
    while page := rows.fetchmany(PAGE):
        blocks = {}
        repack = []
        retired = []
        with db:
            db.execute("BEGIN IMMEDIATE")
            if _identity(db) != identity:
                raise ValueError('Archive identity changed')
            high, latest, first, history, tables, plan = _guards(db, since, saved)
            pixel = 'pixel_packets' in tables
            trim = pixel and 'pixel_local_receipts' in tables
            db.execute("""CREATE TABLE IF NOT EXISTS retained_waves(
                          packet_id INTEGER PRIMARY KEY, digest BLOB NOT NULL)""")
            _block_table(db)
            for record in page:
                remote = tuple(record)
                packet, received, stamp, kind, channel, raw, values, wave, fingerprint = remote
                if packet == first or kind not in SUMMARY_KINDS:
                    continue
                local = db.execute(f"SELECT {FIELDS} FROM packets WHERE id=?", (packet,)).fetchone()
                if local is None:
                    # Previously summarized. Do not count it twice.
                    continue
                # The power monitor checks the original vendor response's
                # success byte. The standard battery measurement is one byte.
                stage = int(not local[5] or kind in ('battery', 'vendor-battery'))
                due = max(stamp, received) + (SUMMARY_AGE if stage else RAW_AGE)
                if due > now:
                    _wait(result, due, stage)
                    continue
                verified, phone_digest = _pixel_proof(db, restored, packet, pixel, archived)
                if (not 0 < packet <= high or packet == latest or min(received, stamp) < since
                        or not verified
                        or (channel in ('history', 'history-event') and
                            not _phone_history_verified(db, packet, high, tables, plan))
                        or (kind == 'history' and channel != 'history' and not history)):
                    _wait(result, stage=stage)
                    continue
                if not raw or not _same(db, remote, tuple(local), phone_digest):
                    result['skipped'] += 1
                    continue
                if max(stamp, received) <= now-SUMMARY_AGE:
                    _summarize(db, blocks, stamp, kind, values)
                    db.execute("DELETE FROM retained_waves WHERE packet_id=?", (packet,))
                    db.execute("DELETE FROM packets WHERE id=?", (packet,))
                    if trim and phone_digest is not None:
                        # The highest sequence per source anchors future vault
                        # snapshots. Locally acknowledged mappings become
                        # compact replay proofs in the same transaction.
                        row = db.execute("""SELECT x.source,x.seq FROM pixel_packets x
                            JOIN pixel_sources s USING(source) JOIN pixel_local_receipts r USING(source)
                            WHERE x.packet_id=? AND x.seq<=r.through AND x.seq<s.ack""",
                                         (packet,)).fetchone()
                        if row:
                            if phone_digest != _phone_digest(received, channel, raw):
                                raise ValueError('Pixel packet digest mismatch')
                            retired.append((*row, phone_digest))
                            db.execute("DELETE FROM pixel_packets WHERE packet_id=?", (packet,))
                    result['summarized'] += 1
                else:
                    # Preserve the sequence digest, history fingerprint and
                    # decoded metrics. Keep a second hash only where needed.
                    if kind == 'history' and fingerprint is not None and wave == '{}':
                        if fingerprint != hashlib.sha256(raw).digest():
                            result['skipped'] += 1
                            continue
                    elif not (phone_digest is not None and wave == '{}'
                              and phone_digest == _phone_digest(received, channel, raw)):
                        db.execute("INSERT INTO retained_waves VALUES(?,?)",
                                   (packet, _digest(raw, wave)))
                    repack.append((*remote[:5], b'', values, '{}', fingerprint))
                    result['raw'] += 1
                    _wait(result, max(stamp, received) + SUMMARY_AGE, 1)
            _repack(db, repack)
            _save_proofs(db, retired)
            _save_blocks(db, blocks)
    _compact_aux(db, restored, identity, saved, now, result)
    return result
