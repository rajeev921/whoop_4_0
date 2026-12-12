"""One-way collection boundary. A restart can never opt back into prior imports."""
import math
import time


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
