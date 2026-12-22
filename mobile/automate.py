"""Build the owner's private LlamaLab Automate flow without a web service.

The .flo format has no official SDK. This small, closed writer targets LAFl
114, following the public format notes at github.com/stevendejongnl/automate-flo
and export layouts. It writes only the blocks below. A .flo contains the
account name and enrollment fingerprint and must never be published.
"""
from pathlib import Path
import os
import re
import struct

from drive_api import PHONE_ROOT

PROFILE = "Strap-Lab-Backup-1.38.flo"
APP = "local.straplab.phone"
ACTION = APP + ".AUTOMATE_BACKUP"
ROOT = "content://" + APP + ".automate/"
CACHE = "/data/data/com.llamalab.automate/cache/"
OUT = CACHE + "straplab-send.slp"
RETURN = CACHE + "straplab-return.slp"
# Number, block type, horizontal position, vertical position, outgoing edges.
# Failure catch has an OK and a FAIL edge. Expression has YES and NO.
BLOCKS = (
    (1, 1072, 0, 0, (2,)),       # Flow beginning
    (2, 1022, 0, 6, (3,)),       # Broadcast receive (ignore all intent data)
    (3, 1263, 0, 12, (4, 10)),   # Failure catch
    (4, 1039, 0, 18, (5,)),      # Content read (claim + invalidate old copy)
    (5, 1039, 0, 24, (6,)),      # Content read (operation)
    (6, 1058, 0, 30, (11, 12)),  # Expression true (new upload?)
    (7, 1082, 0, 42, (8,)),      # Google Drive upload
    (8, 1080, 0, 48, (9,)),      # Google Drive download, always, update off
    (9, 1023, 0, 54, (2,)),      # Broadcast send (single read grant)
    (10, 1023, 10, 18, (2,)),    # Broadcast send (failure, no file)
    (11, 1039, 0, 36, (7,)),     # Content read (new sealed bytes only)
    (12, 1039, 10, 36, (8,)),    # Content read (recheck only, cannot upload)
)


def _uint(n):
    data = bytearray()
    while n >= 128:
        data.append(128 | (n & 127))
        n >>= 7
    data.append(n)
    return bytes(data)


def _signed(n):
    return _uint(n * 2 if n >= 0 else -2 * n - 1)


def _utf(s):
    data = s.encode("ascii")
    return _uint(len(data)) + data


def profile(account, stamp):
    if not re.fullmatch(r"[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", account):
        raise ValueError("Invalid Drive account")
    if not re.fullmatch("[0-9a-f]{64}", stamp):
        raise ValueError("Invalid enrollment")
    if not 1 <= len(BLOCKS) <= 30:
        raise ValueError("Outside Automate free edition limit")
    base = ROOT + stamp + "/"
    graph = {i: (kind, x, y, edges) for i, kind, x, y, edges in BLOCKS}
    data = bytearray(b"LAFl\x00\x72" + _signed(max(graph)) + _uint(len(graph)))
    seen = {}

    def obj(value):
        if value is None:
            data.extend(b"\0")
            return
        if value in seen:
            data.extend(_signed(-1 - seen[value]))
            return
        seen[value] = len(seen)
        if isinstance(value, int):
            kind, x, y, edges = graph[value]
            for n in (kind, value, x, y):
                data.extend(_signed(n))
            for successor in edges:
                obj(successor)
            if value == 1:
                data.extend(_utf("Strap Lab Backup") + b"\0\0\0\0")
            else:
                for arg in fields[value]:
                    obj(arg)
            return
        if isinstance(value, str):
            data.extend(_signed(106) + _utf(value))
            return
        kind, *args = value
        data.extend(_signed(kind))
        if kind == 102:
            data.extend(_utf(args[0]))
        elif kind == 104:
            data.extend(struct.pack(">d", args[0]))
        elif kind == 105:  # interpolation, literals on both sides
            data.extend(_uint(2) + _utf(args[0]) + _utf(args[2]))
            obj(args[1])
        elif kind == 133:  # dictionary
            data.extend(_uint(len(args) // 2))
            for arg in args:
                obj(arg)
        elif kind in (122, 392):  # equality, fileUri with default private URI
            for arg in args:
                obj(arg)
        else:
            raise ValueError("Unknown expression")

    ticket, name, mode, error = ((102, var) for var in ("ticket", "remoteName", "operation", "problem"))
    remote = (105, PHONE_ROOT + "/", name, "")
    off = (104, 0)
    receiver = APP + ".AutomateResult"
    fields = {
        2: (ACTION,) + (None,) * 11,
        3: ((104, 1), None, None, None, error),
        4: (base + "claim", RETURN, None, ticket, None),
        5: ((105, base, ticket, "/mode"), OUT, None, mode, None),
        6: ((122, mode, "upload"),),
        11: ((105, base, ticket, "/put"), OUT, None, name, None),
        12: ((105, base, ticket, "/get"), OUT, None, name, None),
        # Both Drive blocks serialize local path before remote path.
        7: (account, OUT, remote, off, off),
        8: (account, RETURN, remote, off, off),
        9: (APP, receiver, ACTION + ".DONE", (392, RETURN, None), None, None,
            (133, "ticket", ticket), (104, 1)),
        10: (APP, receiver, ACTION + ".FAILED", None, None, None,
             (133, "ticket", ticket, "failure", error), None),
    }
    for i in graph:
        obj(i)
    return bytes(data)


def for_drive(drive):
    """Reuse the already verified personal Drive enrollment. No OAuth secrets."""
    from mobile.tasker import enrollment
    account, stamp = enrollment(drive)
    return profile(account, stamp), stamp


def main():
    import argparse
    from contextlib import closing
    import sqlite3
    import drive_api
    import station

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    vault = station.BASE / "Vault"
    with drive_api.background_session(vault, scheduled=False) as drive:
        data, stamp = for_drive(drive)
    with closing(sqlite3.connect((vault / "pixel-grants.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM phone_drive WHERE owner=?", (stamp,)).fetchone():
            raise ValueError("The enrollment does not match the paired Pixel")
    path = args.out / PROFILE
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        out.write(data)
    print("Private Automate flow generated,", len(BLOCKS), "blocks")


if __name__ == "__main__":
    main()
