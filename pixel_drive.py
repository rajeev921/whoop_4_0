"""Single-use Pixel upload grants and bounded, authenticated Drive recovery.

The outbound phone session can see the grant cache only. It never needs the
Drive identity, master recovery key, decryption helper, or a network call.
"""
import base64
from contextlib import closing
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import time
import zlib

import pixel_sync

ID = re.compile('[a-f0-9]{32}')
FILE = re.compile(r'([a-f0-9]{32})[.]slp')
MAX_BYTES = 32 * 1024**2
MAX_ROWS = 8192
# Keep the existing wire expiry scale so a new grant always sorts after a
# legacy grant on the phone. Rotate the Mac pool much earlier. Drive may
# invalidate an unused session well before its nominal lifetime.
LIFETIME = 6 * 86400
ROTATE_AFTER = 6 * 3600
MIN_LIFE = LIFETIME - ROTATE_AFTER
TARGET = 104
REFILL = 12
REFILL_SECONDS = 12
CACHE = 'pixel-grants.sqlite'


def _private(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('Expected owner-only Pixel grant storage')


def _cache(base, *, create=False):
    root = base / 'Vault'
    path = root / CACHE
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    _private(root, stat.S_ISDIR)
    if create:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
    _private(path, stat.S_ISREG)
    db = sqlite3.connect(path.resolve().as_uri()+'?mode=rw', uri=True, timeout=.5)
    db.execute('PRAGMA secure_delete=ON')
    if create:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS paired(source TEXT PRIMARY KEY, derived BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS slots(id TEXT PRIMARY KEY, source TEXT,
                                             expires INTEGER, url TEXT UNIQUE);
            CREATE TABLE IF NOT EXISTS files(digest TEXT PRIMARY KEY, source TEXT,
                                             first INTEGER, last INTEGER, imported INTEGER);
        """)
    return db


def _check_url(url):
    # Match the allowlist enforced by DriveBackup.checkUrl on the Pixel.
    prefix = 'https://www.googleapis.com/upload/drive/v3/files?'
    if not isinstance(url, str) or len(url) > 8192 or not url.startswith(prefix):
        raise ValueError('Invalid Drive session endpoint')
    pairs = url[len(prefix):].split('&')
    fields = sum(bool(re.fullmatch('fields=[A-Za-z0-9,%]+', k)) for k in pairs)
    session = sum(bool(re.fullmatch('session_crd=[A-Za-z0-9._~%+=/-]+', k)) for k in pairs)
    if (max(fields, session) > 1 or len(pairs) != 2+fields+session
            or pairs.count('uploadType=resumable') != 1
            or sum(bool(re.fullmatch('upload_id=[A-Za-z0-9._~%+=-]+', k)) for k in pairs) != 1
            or re.search('%(?![A-Fa-f0-9]{2})', url)):
        raise ValueError('Invalid Drive session parameters')


def offer(base, source, used):
    """Local only. Call after authenticated SYNC has registered this source."""
    if (not isinstance(source, str) or not ID.fullmatch(source)
            or not isinstance(used, list) or len(used) > 128
            or any(not isinstance(s, str) or not ID.fullmatch(s) for s in used)):
        raise ValueError('Invalid Pixel grant request')
    try:
        db = _cache(base)
    except FileNotFoundError:
        return None
    with closing(db), db:
        entry = db.execute("SELECT derived FROM paired WHERE source=?", (source,)).fetchone()
        if not entry or len(entry[0]) != 32:
            return None
        if used:
            db.executemany("DELETE FROM slots WHERE id=? AND source=?", ((s, source) for s in used))
        slots = db.execute("""SELECT id,expires,url FROM slots WHERE source=? AND expires>=?
                              ORDER BY expires DESC,rowid DESC LIMIT ?""",
                           (source, int(time.time())+MIN_LIFE, TARGET))
        results = []
        for token, expires, url in slots:
            _check_url(url)
            results.append([token, expires, url])
        return dict(key=base64.b64encode(entry[0]).decode('ascii'), slots=results)


def _decode(base, wire, keys, since):
    from vault import crypt
    source = wire[:32].decode('ascii')
    if source not in keys:
        raise ValueError('Unregistered Pixel source')
    packed = crypt(base/'Vault', 'open', keys[source], wire[32:])
    unpack = zlib.decompressobj(wbits=31)
    data = unpack.decompress(packed, MAX_BYTES+1)
    if len(data) > MAX_BYTES or not unpack.eof or unpack.unused_data or unpack.unconsumed_tail:
        raise ValueError('Invalid Pixel compression or size')
    body = json.loads(data.decode('utf-8'))
    if (not isinstance(body, dict) or set(body) != {'v', 'source', 'rows'}
            or type(body['v']) is not int or body['v'] != 1 or body['source'] != source
            or not isinstance(body['rows'], list) or not 1 <= len(body['rows']) <= MAX_ROWS):
        raise ValueError('Invalid Pixel archive')
    return source, pixel_sync.decode_batch(body['rows'], since, time.time())


def _ingest(db, cache, source, packets, digest, identity):
    import vault
    first, last = packets[0][0], packets[-1][0]
    for offset in range(0, len(packets), 128):
        batch = packets[offset:offset+128]
        with db:
            db.execute("BEGIN IMMEDIATE")
            if vault.ident(db) != identity:
                raise ValueError('Archive identity changed')
            ack = pixel_sync.import_paired(db, source, batch)
        if ack < batch[-1][0]:
            break
    with cache:
        cache.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)",
                      (digest, source, first, last, int(ack >= last)))
    return ack


def _receive(base, drive, db, cache, keys, acks, identity, entries, counts):
    budget = 2*MAX_BYTES
    for item in sorted(entries, key=lambda x: x.get('createdTime', '')):
        name = item.get('name', '')
        if not FILE.fullmatch(name):
            continue
        digest = item.get('sha256Checksum', '')
        try:
            size = int(item.get('size', 0))
            if (not 60 < size <= MAX_BYTES or item.get('mimeType') != 'application/octet-stream'
                    or not re.fullmatch('[a-f0-9]{64}', digest)):
                raise ValueError()
            prior = cache.execute("SELECT source,first,last,imported FROM files WHERE digest=?",
                                  (digest,)).fetchone()
            if prior:
                source, first, last, done = prior
                if source not in acks:
                    counts['invalid'] += 1
                    continue
                if done and acks[source] >= last:
                    continue
                if acks[source]+1 < first:
                    counts['deferred'] += 1
                    continue
            if size > budget:
                counts['deferred'] += 1
                continue
            budget -= size
            wire = drive.get('Pixel', name)
            if len(wire) != size or hashlib.sha256(wire).hexdigest() != digest:
                raise ValueError('Mismatched Pixel download')
            source, packets = _decode(base, wire, keys, identity[1])
            ack = _ingest(db, cache, source, packets, digest, identity)
            counts['imported'] += max(0, ack - max(acks[source], packets[0][0]-1))
            acks[source] = ack
            if ack < packets[-1][0]:
                counts['deferred'] += 1
        except (ValueError, RecursionError, zlib.error):
            counts['invalid'] += 1


def refresh(base, drive, key):
    """Vault worker only. Preserve every partial refill on a network outage."""
    import drive_api
    import vault
    if len(key) != 32:
        raise ValueError('Expected 256-bit recovery key')
    counts = dict(imported=0, deferred=0, invalid=0, issued=0, unavailable=False)
    with closing(vault.writer(base)) as db:
        identity = vault.expected(base)
        if vault.ident(db) != identity or identity[1] > time.time():
            raise ValueError('Archive selection mismatch')
        if 'pixel_sources' not in vault.tables(db):
            return counts
        acks = {s: ack for s, ack in db.execute("SELECT source,ack FROM pixel_sources")
                if ID.fullmatch(s)}
        if not acks:
            return counts
        keys = {s: hmac.digest(key, b'pixel-v1:'+s.encode('ascii'), 'sha256') for s in acks}
        with closing(_cache(base, create=True)) as cache:
            with cache:
                cache.execute("DELETE FROM slots WHERE expires<?", (int(time.time())+MIN_LIFE,))
                for source, derived in keys.items():
                    cache.execute("INSERT OR IGNORE INTO paired VALUES(?,?)", (source, derived))
                    prior = cache.execute("SELECT derived FROM paired WHERE source=?", (source,)).fetchone()
                    if not hmac.compare_digest(prior[0], derived):
                        raise ValueError('Pixel key change needs migration')
            try:
                entries = drive.files('Pixel')
                completed = {m[1] for item in entries if (m := FILE.fullmatch(item.get('name', '')))}
                reserved = {token for token, in cache.execute("SELECT id FROM slots")}
                with cache:
                    for token in reserved & completed:
                        cache.execute("DELETE FROM slots WHERE id=?", (token,))
                _receive(base, drive, db, cache, keys, acks, identity, entries, counts)
                totals = dict(cache.execute("SELECT source,count(*) FROM slots GROUP BY source"))
                needed = min(REFILL, sum(max(0, TARGET-totals.get(s, 0)) for s in keys))
                if not needed:
                    return counts
                started = time.monotonic()
                tokens = [secrets.token_hex(16) for _ in range(needed)]
                if (reserved | completed).intersection(tokens):
                    raise OSError('Pixel upload name already in use')
                # Only a quota response while provisioning *future* sessions
                # can defer this step alone. Inventory, file reads and all
                # independent retention checks still have to succeed.
                try:
                    slots = drive.pixel_slots([token+'.slp' for token in tokens])
                except drive_api.DriveRateLimit:
                    counts['refillThrottled'] = True
                    return counts
                for token in tokens:
                    # Include the single group preflight in the time budget.
                    # A slow POST never costs the grants already committed.
                    if time.monotonic() - started >= REFILL_SECONDS:
                        break
                    source = min(keys, key=lambda s: totals.get(s, 0))
                    expires = int(time.time()) + LIFETIME
                    try:
                        url = next(slots)
                    except drive_api.DriveRateLimit:
                        counts['refillThrottled'] = True
                        break
                    _check_url(url)
                    with cache:
                        cache.execute("INSERT INTO slots VALUES(?,?,?,?)", (token, source, expires, url))
                    counts['issued'] += 1
                    totals[source] = totals.get(source, 0)+1
            except OSError:
                # Do not retry on the same pass or leak an endpoint in logs.
                counts['unavailable'] = True
    return counts
