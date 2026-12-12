"""Reconstruct an offline recording database from authenticated Drive generations."""
import hmac
import os
from pathlib import Path
import tempfile
import time

import pixel_drive
import pixel_sync
import vault


def _offline(base, destination):
    for folder in {base, destination.parent}:
        info = folder.stat()
        vault.check(folder.is_dir() and not folder.is_symlink() and info.st_uid == os.getuid()
                    and not info.st_mode & 0o077, 'Use a private recovery directory')
        vault.check(not any(os.path.lexists(folder/name) for name in
                            ('running.json', 'collector.lock', 'stop')),
                    'Recovery requires an offline staging directory')
    if any(os.path.lexists(str(destination) + suffix)
           for suffix in ('', '-wal', '-shm', '-journal')):
        raise FileExistsError('Existing recovery destination or SQLite journal')


def _quarantine(db):
    commands = db.execute("""SELECT k FROM meta WHERE k IN ('history4','last_saved_cursor')
                             OR k GLOB 'pending_*'""").fetchall()
    for (name,) in commands:
        target = 'quarantined_' + name
        # A previous recovery may already have preserved a command with this name.
        while db.execute('SELECT 1 FROM meta WHERE k=?', (target,)).fetchone():
            target = 'quarantined_' + target
        db.execute('UPDATE meta SET k=? WHERE k=?', (target, name))


def _pixel_prefixes(db, high):
    pixel_sync._schema(db)
    vault.check(not db.execute('SELECT 1 FROM pixel_lease LIMIT 1').fetchone()
                and not db.execute('SELECT 1 FROM pixel_local_receipts LIMIT 1').fetchone(),
                'Unexpected saved local connection state')
    remaining = dict(db.execute('SELECT source,ack FROM pixel_sources'))
    stats = db.execute("""SELECT source,min(seq),max(seq),count(*),
                          sum(packet_id<=?),max(CASE WHEN packet_id<=? THEN seq ELSE 0 END)
                          FROM pixel_packets GROUP BY source""", (high, high))
    for source, first, last, count, verified, last_mac in stats:
        vault.check(first == 1 and count == last == remaining.pop(source, None)
                    and verified == last_mac, 'Inconsistent Pixel archive sequence')
        # Direct Pixel uploads have been authenticated, but only the Mac
        # archive can grant permission to compact a locally held recording.
        db.execute('UPDATE pixel_sources SET verified=? WHERE source=?', (verified, source))
    vault.check(not any(remaining.values()), 'Missing Pixel packet mapping')


class _Snapshot:
    """Keep immutable listings throughout one replay without caching raw data."""
    def __init__(self, drive):
        self.drive = drive
        self.pixel = None

    def files(self, folder):
        entries = list(self.drive.files(folder))
        if folder == 'Pixel':
            self.pixel = self._index(entries)
        return entries

    @staticmethod
    def _index(entries):
        result = {}
        for item in entries:
            name = item['name']
            if pixel_drive.FILE.fullmatch(name):
                vault.check(name not in result, 'Duplicate Pixel archive name')
                result[name] = (item['sha256Checksum'], int(item['size']))
        return result

    def get(self, folder, name):
        return self.drive.get(folder, name)

    def verify(self, rows):
        mac = vault.inventory(self.drive)
        vault.match_receipts(mac, rows)
        vault.check(len(mac) == len(rows), 'Mac archive changed during recovery')
        # New phone uploads may still arrive while recovering a large archive.
        # They can be imported by the next sync. Never accept a missing or
        # modified object that was part of this restore.
        current = self._index(self.drive.files('Pixel'))
        vault.check(self.pixel is not None and self.pixel.items() <= current.items(),
                    'Pixel archive changed during recovery')


def rebuild(base, drive, key, destination):
    """Publish a new database only after replay, receipt checks and quarantine."""
    base, destination = Path(base), Path(destination)
    _offline(base, destination)
    identity = vault.expected(base)
    vault.check(identity[1] <= time.time() and
                hmac.compare_digest(key, vault.recovery_key(base/'Vault')),
                'Check the restored collection boundary and recovery key')
    source = _Snapshot(drive)

    def finalize(db, rows):
        _offline(base, destination)
        source.verify(rows)
        vault.check(vault.ident(db) == identity)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE INDEX IF NOT EXISTS bytime ON packets(t)')
        db.execute('CREATE INDEX IF NOT EXISTS bykind ON packets(kind,t)')
        db.execute("""CREATE TABLE vault_receipts(
            n INTEGER PRIMARY KEY,name TEXT UNIQUE,hi INTEGER,aux INTEGER,stamp INTEGER,stage INTEGER)""")
        db.executemany('INSERT INTO vault_receipts VALUES(?,?,?,?,?,?)', rows)
        high = rows[-1][2]
        proof = vault.key_check(key, rows[0][1])
        saved = db.execute("SELECT v FROM meta WHERE k='vault_key_check'").fetchone()
        vault.check(not saved or hmac.compare_digest(saved[0], proof), 'Archive key changed')
        db.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)',
                       [('vault_key_check', proof), ('mac_verified_packet_id', str(high))])
        _pixel_prefixes(db, high)
        pixel_sync.recovery_boundary(db, high)
        _quarantine(db)
        for table in ('packets', 'history_aux'):
            if table in vault.tables(db):
                vault.check(not db.execute(f"""SELECT 1 FROM {table} WHERE t IS NULL
                    OR received IS NULL OR t<? OR received<? LIMIT 1""",
                    (identity[1], identity[1])).fetchone(), 'Invalid recovered timestamps')

    # Keep incomplete plaintext inside our temporary tree. A failed transfer
    # can otherwise leave a full-sized .partial next to each recovery attempt.
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staged = Path(temp)/'recovered.sqlite'
        counts = vault.restore(base, source, key, staged, finalize=finalize)
        _offline(base, destination)
        os.link(staged, destination)
    return counts
