"""Lossless encrypted SQLite increments. No receipt until a fresh Drive restore."""
from contextlib import closing, contextmanager
import gzip
import hashlib
import hmac
import io
import os
from pathlib import Path
import re
import secrets
import sqlite3
import struct
import subprocess
import time

import ownership
import protocol as p
import retention

LIMIT = 20000
MAX_IMAGE = 160 * 1024**2
BLOB = re.compile(r'([0-9]{12})-([0-9a-f]{64})[.]slv')
SMALL = ('meta', 'notes', 'logbook', 'imported', 'external', 'pixel_history_sources')
TABLES = ('packets', 'history_aux', 'pixel_packets', 'pixel_sources', 'pixel_history_batches',
          'pixel_workouts') + SMALL


def check(ok, message='Archive verification failed'):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def crypt(root, operation, key, payload):
    check(operation in ('seal', 'open') and len(key) == 32 and payload)
    result = subprocess.run([root / 'seal', operation], input=key + payload,
                            capture_output=True, timeout=90)
    check(result.returncode == 0 and result.stdout, 'Archive authentication failed')
    return result.stdout


def recovery_key(root, *, initialize=False):
    keyfile = root / 'recovery.key'
    if initialize and not keyfile.exists():
        with os.fdopen(os.open(keyfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as out:
            out.write(secrets.token_bytes(32))
            out.flush()
            os.fsync(out.fileno())
    check(not keyfile.is_symlink() and keyfile.stat().st_mode & 0o077 == 0)
    key = keyfile.read_bytes()
    check(len(key) == 32)
    return key


def ident(db):
    value = db.execute("SELECT v FROM meta WHERE k='device'").fetchone()
    since = ownership.cutoff(db)
    check(value and re.fullmatch('[a-f0-9]{64}', value[0]) and since)
    return value[0], since


def expected(base):
    return ((base / 'selected-whoop.sha256').read_text().strip(),
            float((base / 'collection-start').read_text()))


def tables(db, schema='main'):
    return {row[0] for row in db.execute(
        f"SELECT name FROM {schema}.sqlite_master WHERE type='table'")}


def schema(db, name):
    return db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                      (name,)).fetchone()[0]


def _validate_history(db, since):
    """Source bindings authorize archived imports, never a new strap grant."""
    present = tables(db)
    history = {'pixel_history_sources', 'pixel_history_batches'}
    if not history & present:
        # Older generations predate phone history. Never infer enrollment
        # from a source ID, marker or a separately uploaded tail.
        check(not db.execute("""SELECT 1 FROM packets
            WHERE channel IN ('history','history-event','history-end') LIMIT 1""").fetchone())
        return
    check((history | {'pixel_sources', 'pixel_packets'}) <= present)
    for source, start, boundary, wrap, ack in db.execute("""SELECT h.*,s.ack
            FROM pixel_history_sources h LEFT JOIN pixel_sources s USING(source)"""):
        check(isinstance(source, str) and re.fullmatch('[a-f0-9]{32}', source)
              and start == since and type(boundary) is int and 0 < boundary < p.PAGES
              and type(wrap) is int and 0 <= wrap <= 0xffffffff and ack is not None,
              'Invalid phone history binding')
    check(not db.execute("""SELECT 1 FROM packets p
        LEFT JOIN pixel_packets x ON p.id=x.packet_id
        LEFT JOIN pixel_history_sources h ON h.source=x.source
        LEFT JOIN pixel_sources s ON s.source=x.source
        LEFT JOIN pixel_history_batches b ON b.source=x.source AND b.seq=x.seq
        WHERE p.channel IN ('history','history-event','history-end') AND
          (h.source IS NULL OR x.seq NOT BETWEEN 1 AND s.ack OR
           (p.channel='history-end' AND b.seq IS NULL)) LIMIT 1""").fetchone(),
          'Unbound phone history packet')
    # A proof belongs only to the generation containing its original marker.
    # Its samples may span earlier generations, checked below on full replay.
    from pixel_sync import _history_values, follows, plausible_advance
    ends = {}
    for fields in db.execute("""
            SELECT b.*,h.boundary,h.wrap,p.channel,p.kind,p.raw,p.received
            FROM pixel_history_batches b LEFT JOIN pixel_packets x USING(source,seq)
            LEFT JOIN packets p ON p.id=x.packet_id LEFT JOIN pixel_history_sources h
            ON h.source=b.source ORDER BY b.source,b.seq"""):
        source, seq, start, stop, wrap, samples, boundary, bound_wrap, channel, kind, raw, received = fields
        check(channel == 'history-end' and kind == 'pixel-history-end'
              and isinstance(raw, bytes) and len(raw) == 40, 'Missing phone history marker')
        _history_values(channel, raw, since, received)
        count = struct.unpack_from('<I', raw, 4)[0]
        check(all(type(v) is int for v in (start, stop, wrap)) and 0 <= min(start, stop)
              and max(start, stop) < p.PAGES and type(bound_wrap) is int
              and p.marker_span(raw, bound_wrap) == p.span(start, stop, wrap),
              'Invalid phone history proof')
        begin, close = p.span(start, stop, wrap)
        bound = p.absolute(boundary, bound_wrap)
        check(plausible_advance(close - bound, received - since)
              and bound < begin < close <= begin + 14
              and 1 <= count <= 256 and seq > count and type(samples) is int
              and 0 <= samples <= min(128, (close - begin) * 10) and 0 <= count - samples <= 128,
              'Invalid phone history proof')
        check(source not in ends or follows(ends[source][0], close, received - ends[source][1]),
              'Invalid phone history proof')
        ends[source] = close, received
        # Check the portion already present here, including the whole batch
        # when this generation spans the marker and all of its records.
        n, seen, events = _batch_counts(db, source, seq, count)
        check(n == seen + events and seen <= samples and events <= count - samples,
              'Mismatched phone history proof')


def _batch_counts(db, source, seq, count):
    return db.execute("""SELECT count(*),total(p.channel='history'),total(p.channel='history-event')
        FROM pixel_packets x JOIN packets p ON p.id=x.packet_id
        WHERE x.source=? AND x.seq>=? AND x.seq<?""", (source, seq-count, seq)).fetchone()


def valid(db, identity, prev):
    check(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)])
    check(ident(db) == identity)
    header = db.execute('SELECT * FROM segment').fetchall()
    check(len(header) == 1)
    version, n, parent, lo, hi, a, b, stamp = header[0]
    check(version == 1 and (n-1, parent, lo, a) == prev)
    check(hi >= lo and b >= a and (hi > lo or b > a))
    since = identity[1]
    check(not db.execute("""SELECT 1 FROM packets WHERE id<=? OR id>?
        OR t<? OR received<? OR raw IS NULL OR length(raw)=0 LIMIT 1""",
                         (lo, hi, since, since)).fetchone())
    check((db.execute('SELECT max(id) FROM packets').fetchone()[0] or lo) == hi)
    if 'history_aux' in tables(db):
        check((db.execute('SELECT max(rowid) FROM history_aux').fetchone()[0] or a) == b)
        check(not db.execute("""SELECT 1 FROM history_aux WHERE rowid<=? OR t<?
            OR received<? OR length(raw)=0 LIMIT 1""", (a, since, since)).fetchone())
    else:
        check(a == b)
    if 'pixel_packets' in tables(db):
        check(not db.execute("""SELECT 1 FROM pixel_packets x LEFT JOIN packets p
              ON p.id=x.packet_id WHERE p.id IS NULL LIMIT 1""").fetchone())
    _validate_history(db, since)
    return n, hi, b, stamp


def finish_id(db, column, table, low, count):
    return db.execute(f"""SELECT coalesce(max(k),?) FROM
        (SELECT {column} k FROM src.{table} WHERE {column}>? ORDER BY {column} LIMIT ?)""",
                      (low, low, count)).fetchone()[0]


def snapshot(base, prev, count=LIMIT):
    """One bounded WAL snapshot. Never hold the live DB open during upload."""
    number, parent, low, aux = prev
    with closing(sqlite3.connect(':memory:', uri=True)) as db:
        db.execute('PRAGMA temp_store=MEMORY')
        db.execute('ATTACH DATABASE ? AS src', ((base/'strap.sqlite').as_uri()+'?mode=ro',))
        with db:
            db.execute('BEGIN')
            available = tables(db, 'src')
            top = finish_id(db, 'id', 'packets', low, count)
            end = finish_id(db, 'rowid', 'history_aux', aux, count) if 'history_aux' in available else aux
            if (top, end) == (low, aux):
                return None
            for name in TABLES:
                if name not in available:
                    continue
                ddl = db.execute("SELECT sql FROM src.sqlite_master WHERE type='table' AND name=?",
                                 (name,)).fetchone()[0]
                db.execute(ddl)
                if name in ('packets', 'pixel_packets'):
                    col = 'id' if name == 'packets' else 'packet_id'
                    db.execute(f'INSERT INTO {name} SELECT * FROM src.{name} WHERE {col}>? AND {col}<=?',
                               (low, top))
                elif name == 'history_aux':
                    db.execute("""INSERT INTO history_aux(rowid,fingerprint,t,received,raw)
                        SELECT rowid,* FROM src.history_aux WHERE rowid>? AND rowid<=?""", (aux, end))
                elif name == 'pixel_history_batches':
                    # Drive the join from this bounded packet prefix. A proof
                    # must not appear before its marker or recur in later deltas.
                    db.execute("""INSERT INTO pixel_history_batches SELECT b.*
                        FROM main.pixel_packets x CROSS JOIN src.pixel_history_batches b
                        WHERE b.source=x.source AND b.seq=x.seq""")
                elif name == 'pixel_workouts':
                    # Changes made since the previous generation, once each.
                    db.execute("""INSERT INTO pixel_workouts SELECT * FROM src.pixel_workouts
                        WHERE at>? AND at<=?""", (low, top))
                elif name == 'pixel_sources':
                    # A prefix cannot claim a later part of the same snapshot.
                    db.execute("""INSERT INTO pixel_sources SELECT source,
                        coalesce((SELECT seq FROM src.pixel_packets p WHERE p.source=s.source
                        AND p.packet_id<=? ORDER BY p.seq DESC LIMIT 1),0),0
                        FROM src.pixel_sources s ORDER BY s.rowid""", (top,))
                else:
                    db.execute(f'INSERT INTO {name} SELECT * FROM src.{name}')
            db.execute('CREATE TABLE segment(v,n,parent,lo,hi,a,b,stamp)')
            db.execute('INSERT INTO segment VALUES(1,?,?,?,?,?,?,?)',
                       (number+1, parent, low, top, aux, end, int(time.time())))
        db.execute('DETACH DATABASE src')
        valid(db, expected(base), prev)
        data = db.serialize()
        check(len(data) <= MAX_IMAGE, 'Snapshot too large')
        return data


@contextmanager
def opened(base, key, drive, name, prev, original=None):
    match = BLOB.fullmatch(name)
    check(match and int(match[1]) == prev[0]+1)
    body = drive.get('Mac', name)
    check(digest(body) == match[2], 'Drive ciphertext mismatch')
    packed = crypt(base/'Vault', 'open', key, body)
    with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
        image = stream.read(MAX_IMAGE+1)
    check(len(image) <= MAX_IMAGE and (original is None or original == image))
    with closing(sqlite3.connect(':memory:')) as db:
        db.deserialize(image)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        info = valid(db, expected(base), prev)
        yield db, info


def writer(base):
    db = sqlite3.connect((base/'strap.sqlite').as_uri()+'?mode=rw', uri=True, timeout=8)
    db.execute('PRAGMA synchronous=FULL')
    return db


def receipts(db):
    if 'vault_receipts' not in tables(db):
        return []
    return db.execute('SELECT n,name,hi,aux,stamp,stage FROM vault_receipts ORDER BY n').fetchall()


def position(rows):
    if not rows:
        return 0, '', 0, 0
    n, name, hi, aux, *_ = rows[-1]
    return n, name, hi, aux


def verify_live(db, remote, prev, hi, aux):
    """Also compare the stored rows when resuming an upload after a crash."""
    for name, col, start, end in (('packets', 'id', prev[2], hi),
                                  ('history_aux', 'rowid', prev[3], aux),
                                  ('pixel_packets', 'packet_id', prev[2], hi)):
        if name not in tables(db):
            check(name not in tables(remote))
            continue
        projection = 'rowid,*' if name == 'history_aux' else '*'
        live = db.execute(f'SELECT {projection} FROM {name} WHERE {col}>? AND {col}<=? ORDER BY {col}',
                          (start, end))
        if name not in tables(remote):
            check(live.fetchone() is None)
            continue
        archived = remote.execute(f'SELECT {projection} FROM {name} ORDER BY {col}')
        while page := archived.fetchmany(128):
            check(live.fetchmany(len(page)) == page, 'Drive restore does not match local rows')
        check(live.fetchone() is None)
    if 'pixel_workouts' in tables(remote):
        # A later change replaces the row here and goes into a later generation.
        for source, key, rev, at, body in remote.execute('SELECT * FROM pixel_workouts'):
            check(prev[2] < at <= hi, 'Workout outside its generation')
            kept = db.execute('SELECT rev,at,body FROM pixel_workouts WHERE source=? AND id=?',
                              (source, key)).fetchone()
            check(kept and (kept == (rev, at, body) or kept[0] > rev), 'Workout copy changed')
    if 'pixel_history_sources' in tables(remote):
        # A newer source may have registered since the snapshot. All bindings
        # and proofs in this generation must still match their originals.
        for source, since, boundary, wrap in remote.execute("SELECT * FROM pixel_history_sources"):
            check(db.execute("""SELECT since,boundary,wrap FROM pixel_history_sources
                                WHERE source=?""", (source,)).fetchone() == (since, boundary, wrap),
                  'Phone history binding changed')
        for source, seq, start, stop, wrap, samples, raw in remote.execute("""
                SELECT b.*,p.raw FROM pixel_history_batches b JOIN pixel_packets x USING(source,seq)
                JOIN packets p ON p.id=x.packet_id"""):
            check(db.execute("""SELECT start,stop,wrap,samples FROM pixel_history_batches
                                WHERE source=? AND seq=?""", (source, seq)).fetchone()
                  == (start, stop, wrap, samples), 'Phone history proof changed')
            count = struct.unpack_from('<I', raw, 4)[0]
            actual = _batch_counts(db, source, seq, count)
            check(actual == (count, samples, count-samples), 'Incomplete phone history proof')


def key_check(key, first):
    return hmac.digest(key, b'strap-vault-v1/' + first.encode('ascii'), 'sha256').hex()


def accept(base, db, remote, prev, name, info, key):
    n, hi, aux, stamp = info
    verify_live(db, remote, prev, hi, aux)
    with db:
        db.execute('BEGIN IMMEDIATE')
        check(ident(db) == expected(base) and position(receipts(db)) == prev)
        db.execute("""CREATE TABLE IF NOT EXISTS vault_receipts(
            n INTEGER PRIMARY KEY,name TEXT UNIQUE,hi INTEGER,aux INTEGER,stamp INTEGER,stage INTEGER)""")
        db.execute("INSERT INTO vault_receipts VALUES(?,?,?,?,?,0)", (n, name, hi, aux, stamp))
        if n == 1:
            db.execute("INSERT INTO meta VALUES('vault_key_check',?)", (key_check(key, name),))
        if 'pixel_packets' in tables(remote):
            for src, start, end, count in remote.execute(
                    'SELECT source,min(seq),max(seq),count(*) FROM pixel_packets GROUP BY source'):
                check(end-start+1 == count)
                result = db.execute("""UPDATE pixel_sources SET verified=? WHERE source=?
                    AND verified=? AND ack>=?""", (end, src, start-1, end))
                check(result.rowcount == 1, 'Noncontiguous Pixel archive')
        db.execute("INSERT OR REPLACE INTO meta VALUES('mac_verified_packet_id',?)", (str(hi),))


def inventory(drive):
    files = {}
    for item in drive.files('Mac'):
        m = BLOB.fullmatch(item['name'])
        if m:
            index = int(m[1])
            check(index not in files and item['sha256Checksum'] == m[2], 'Ambiguous Drive segment')
            files[index] = item['name']
    check(not files or (min(files) == 1 and max(files) == len(files)), 'Missing Drive segment')
    return files


def match_receipts(files, rows):
    check(all(n == i and files.get(n) == name for i,(n,name,*_) in enumerate(rows,1)),
          'Drive archive missing or changed')


def _schedule(db, rows, limit):
    """Bootstrap old receipts incrementally. Never infer age from upload time.

    The first pass also revisits pre-upgrade stages which could have been
    stamped complete while history or part of the generation was on hold.
    Scheduling hints confer no permission to delete or advance a receipt.
    """
    db.execute("""CREATE TABLE IF NOT EXISTS vault_cleanup(
        n INTEGER PRIMARY KEY, due REAL, held TEXT, checked INTEGER NOT NULL)""")
    missing = db.execute("""SELECT r.n FROM vault_receipts r LEFT JOIN vault_cleanup c USING(n)
                            WHERE c.n IS NULL ORDER BY r.n LIMIT ?""", (limit,)).fetchall()
    for (n,) in missing:
        _, _, hi, aux, *_ = rows[n-1]
        lo, start = rows[n-2][2:4] if n > 1 else (0, 0)
        times = []
        for table, field, low, top in (('packets', 'id', lo, hi),
                                       ('history_aux', 'rowid', start, aux)):
            if top > low:
                stamp = db.execute(f"""SELECT min(max(received,t)) FROM {table}
                                        WHERE {field}>? AND {field}<=?""", (low, top)).fetchone()[0]
                if stamp is not None:
                    times.append(stamp)
        due = min(times) + retention.RAW_AGE if times else None
        with db:
            db.execute("INSERT OR IGNORE INTO vault_cleanup VALUES(?,?,NULL,0)", (n, due))


def _cleanup(base, db, drive, key, rows, max_segments):
    stats = dict(raw=0, summarized=0, auxiliary=0, checked=0, held=0)
    if not rows or not max_segments:
        return stats
    high = db.execute("SELECT v FROM meta WHERE k='mac_verified_packet_id'").fetchone()
    check(high and int(high[0]) == rows[-1][2], 'Invalid verified packet range')
    _schedule(db, rows, 4 * max_segments)
    now = time.time()
    plan = db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
    state = digest((plan[0] if plan else '').encode())
    # A stalled handoff gets an immediate retry after cursor movement and a
    # periodic retry otherwise. Fresh generations do not queue behind it.
    due = db.execute("""SELECT n FROM vault_cleanup
                        WHERE due<=? OR (held IS NOT NULL AND held<>?)
                        ORDER BY checked,n LIMIT ?""", (now, state, max_segments)).fetchall()
    tick = db.execute("SELECT coalesce(max(checked),0)+1 FROM vault_cleanup").fetchone()[0]
    for (n,) in due:
        _, name, hi, aux, stamp, stage = rows[n-1]
        prev = rows[n-2][:4] if n > 1 else position([])
        with opened(base, key, drive, name, prev) as (restored, info):
            check(info == (n, hi, aux, stamp), 'Receipt does not match Drive segment')
            outcome = retention.compact(db, restored, now=now)
            check(not outcome['skipped'], 'Retention comparison failed')
            for k in ('raw', 'summarized', 'auxiliary', 'held'):
                stats[k] += outcome[k]
            stats['checked'] += 1
        next_due, hold = outcome['due'], None
        if outcome['held']:
            hold = state
            retry = now + 3600
            next_due = min(next_due, retry) if next_due is not None else retry
        with db:
            db.execute('UPDATE vault_receipts SET stage=? WHERE n=?', (outcome['stage'], n))
            db.execute('UPDATE vault_cleanup SET due=?,held=?,checked=? WHERE n=?',
                       (next_due, hold, tick, n))
    return stats


def cleanup(base, drive, key, *, max_segments=8):
    """Reclaim only an authenticated, already accepted Mac prefix."""
    check(type(max_segments) is int and max_segments >= 0)
    files = inventory(drive)
    with closing(writer(base)) as db:
        check(ident(db) == expected(base))
        rows = receipts(db)
        match_receipts(files, rows)
        if rows:
            saved = db.execute("SELECT v FROM meta WHERE k='vault_key_check'").fetchone()
            check(saved and hmac.compare_digest(saved[0], key_check(key, files[1])),
                  'Archive key changed')
        return _cleanup(base, db, drive, key, rows, max_segments)


def cycle(base, drive, key, *, max_new=8, count=LIMIT, reclaim=True):
    """Recover completed uploads, append new frames and independently re-read aged blocks."""
    files = inventory(drive)
    stats = dict(uploaded=0, verified=0, raw=0, summarized=0, auxiliary=0, bytes=0)
    with closing(writer(base)) as db:
        check(ident(db) == expected(base))
        rows = receipts(db)
        match_receipts(files, rows)
        if rows:
            proof = key_check(key, files[1])
            saved = db.execute("SELECT v FROM meta WHERE k='vault_key_check'").fetchone()
            if not saved:
                # Upgrade the initial readback only after authenticating the
                # first object again. Never adopt a replacement key silently.
                with opened(base, key, drive, files[1], position([])), db:
                    db.execute("INSERT INTO meta VALUES('vault_key_check',?)", (proof,))
            else:
                check(hmac.compare_digest(saved[0], proof), 'Archive key changed')
        prev = position(rows)
        for _ in range(max_new):
            image = None
            name = files.get(prev[0]+1)
            if not name:
                image = snapshot(base, prev, count)
                if image is None:
                    break
                encrypted = crypt(base/'Vault', 'seal', key, gzip.compress(image, compresslevel=3))
                name = f'{prev[0]+1:012}-{digest(encrypted)}.slv'
                drive.put('Mac', name, encrypted)
                stats['bytes'] += len(encrypted)
                stats['uploaded'] += 1
            with opened(base, key, drive, name, prev, image) as (restored, info):
                accept(base, db, restored, prev, name, info, key)
                stats['verified'] += 1
                prev = info[0], name, info[1], info[2]
            # Do not chase live BLE arrivals with a stream of tiny objects.
            if image is not None and info[1] - (rows[-1][2] if rows else 0) < count and (
                    info[2] - (rows[-1][3] if rows else 0) < count):
                break
            rows = receipts(db)
        stats['through'] = prev[2]
        if reclaim:
            reclaimed = _cleanup(base, db, drive, key, receipts(db), 8)
            for k in ('raw', 'summarized', 'auxiliary'):
                stats[k] = reclaimed[k]
    return stats


def restore_inventory(base, drive):
    files = inventory(drive)
    check(files, 'No archive to restore')
    if (base/'strap.sqlite').is_file():
        with closing(sqlite3.connect((base/'strap.sqlite').as_uri()+'?mode=ro', uri=True)) as live:
            match_receipts(files, receipts(live))
    return files


def verify(base, drive, key):
    """Revalidate each Mac generation with bounded memory, even after years."""
    files = restore_inventory(base, drive)
    prev = position([])
    total = dict(segments=len(files), packets=0, auxiliary=0)
    for i in range(1, len(files)+1):
        name = files[i]
        with opened(base, key, drive, name, prev) as (db, info):
            total['packets'] += db.execute('SELECT count(*) FROM packets').fetchone()[0]
            if 'history_aux' in tables(db):
                total['auxiliary'] += db.execute('SELECT count(*) FROM history_aux').fetchone()[0]
            prev = info[0], name, info[1], info[2]
    return total


def pixel_tail(base, drive, key, db):
    """Merge separately authenticated uploads only into an isolated recovery."""
    import pixel_drive
    import pixel_sync

    pending = [item for item in drive.files('Pixel') if pixel_drive.FILE.fullmatch(item['name'])]
    if not pending:
        return 0
    pixel_sync._schema(db)
    db.execute('CREATE INDEX IF NOT EXISTS bykind ON packets(kind,t)')
    since = ident(db)[1]
    imported = 0
    while pending:
        retry = []
        for item in sorted(pending, key=lambda x: x.get('createdTime', '')):
            check(60 < int(item['size']) <= pixel_drive.MAX_BYTES)
            wire = drive.get('Pixel', item['name'])
            check(digest(wire) == item['sha256Checksum'])
            source = wire[:32].decode('ascii')
            check(pixel_drive.ID.fullmatch(source))
            derived = hmac.digest(key, b'pixel-v1:' + wire[:32], 'sha256')
            source, frames = pixel_drive._decode(base, wire, {source: derived}, since)
            with db:
                # The per-source key authenticated this file. Even a first
                # upload made just before a Mac loss can be recovered here.
                db.execute('INSERT OR IGNORE INTO pixel_sources VALUES(?,0,0)', (source,))
                ack = db.execute('SELECT ack FROM pixel_sources WHERE source=?', (source,)).fetchone()[0]
                if frames[0][0] > ack+1:
                    retry.append(item)
                    continue
                last = pixel_sync.import_paired(db, source, frames)
                check(last >= frames[-1][0])
                imported += last - ack
        check(len(retry) < len(pending), 'Pixel archive has an unresolved sequence gap')
        pending = retry
    return imported


def restore(base, drive, key, destination=None, *, finalize=None, include_pixel=True):
    """Replay into an isolated file. Failed restores never receive the final name."""
    files = restore_inventory(base, drive)
    partial = ':memory:'
    if destination:
        destination = Path(destination)
        if os.path.lexists(destination):
            raise FileExistsError(destination)
        partial = destination.with_name(destination.name + '.' + secrets.token_hex(6) + '.partial')
        os.close(os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    prev = position([])
    verified = []
    with closing(sqlite3.connect(partial)) as out:
        for i in range(1, len(files)+1):
            name = files[i]
            with opened(base, key, drive, name, prev) as (remote, info), out:
                known = tables(out)
                for table in TABLES:
                    if table not in tables(remote):
                        continue
                    if table not in known:
                        out.execute(schema(remote, table))
                    elif table in SMALL or table == 'pixel_sources':
                        out.execute(f'DELETE FROM {table}')
                    fields = '*'
                    target = table
                    if table == 'history_aux':
                        fields = 'rowid,*'
                        target += '(rowid,fingerprint,t,received,raw)'
                    rows = remote.execute(f'SELECT {fields} FROM {table}')
                    params = ','.join('?'*len(rows.description))
                    verb = 'INSERT OR REPLACE' if table == 'pixel_workouts' else 'INSERT'
                    out.executemany(f'{verb} INTO {target} VALUES({params})', rows)
                verify_live(out, remote, prev, info[1], info[2])
                prev = info[0], name, info[1], info[2]
                if finalize is not None:
                    verified.append((*prev, info[3], 0))
        extra = pixel_tail(base, drive, key, out) if include_pixel else 0
        if finalize is not None:
            # Disaster recovery alone consumes these authenticated generation
            # boundaries. Ordinary inspection restores remain unchanged.
            with out:
                finalize(out, verified)
        check(ident(out) == expected(base) and out.execute('PRAGMA integrity_check').fetchall() == [('ok',)])
        counts = dict(segments=len(files), packets=out.execute('SELECT count(*) FROM packets').fetchone()[0],
                      auxiliary=out.execute('SELECT count(*) FROM history_aux').fetchone()[0]
                      if 'history_aux' in tables(out) else 0)
        if extra:
            counts['fromPixel'] = extra
    if destination:
        os.link(partial, destination)
        partial.unlink()
    return counts
