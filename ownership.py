"""One-way collection boundary and archive-specific vendor control consent."""
import json
import math
import os
import time


def authorized_start(value):
    """An explicit Unix timestamp, never a guess from the oldest strap record."""
    if (type(value) not in (int, float) or not math.isfinite(value)
            or not 1577836800 <= value <= time.time()):
        raise ValueError('Specify --owned-since as your authorized start in Unix seconds')
    return value


def controls_allowed(base, pin, start):
    """Require the same explicit grant for Mac recording and Pixel history handoffs."""
    path = base / 'vendor-controls.json'
    try:
        if (start is None or os.path.lexists(base / 'standard-only')
                or path.is_symlink() or not path.is_file()):
            return False
        return json.loads(path.read_bytes()) == [pin, start]
    except (OSError, ValueError, RecursionError):
        return False


def begin(db, requested=None):
    """Pin new standalone sessions once. Existing recordings cannot be relabeled."""
    saved = cutoff(db)
    if saved is not None:
        if requested is not None and authorized_start(requested) != saved:
            raise ValueError('Existing collection start differs. Use a new --db path.')
        return authorized_start(saved)
    stamp = authorized_start(time.time() if requested is None else requested)
    if db.execute('SELECT 1 FROM packets LIMIT 1').fetchone():
        raise ValueError('This archive has no saved collection start. Use a new --db path.')
    initialize(db, stamp)
    return stamp


def cutoff(db):
    row = db.execute("SELECT v FROM meta WHERE k='collect_since'").fetchone()
    if not row:
        return None
    t = float(row[0])
    if not math.isfinite(t) or t < 1577836800:
        raise ValueError("Invalid collection boundary")
    return t


def initialize(db, stamp):
    """Set a boundary only on a fresh archive. Never erase or reset an existing one."""
    with db:
        if cutoff(db) is not None or db.execute("SELECT 1 FROM packets LIMIT 1").fetchone():
            raise ValueError("Expected new archive")
        if not math.isfinite(stamp) or not 1577836800 <= stamp <= time.time():
            raise ValueError("Invalid collection boundary")
        db.execute("INSERT INTO meta VALUES ('collect_since',?)", (str(stamp),))
