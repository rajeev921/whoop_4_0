"""Local Bluetooth Heart Rate Service collector for an explicitly selected device."""

import argparse
import asyncio
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite, sqrt
from pathlib import Path
import sqlite3
import struct
import sys
import uuid

BASE = "-0000-1000-8000-00805f9b34fb"
HR_SERVICE = "0000180d" + BASE
HR_MEASUREMENT = "00002a37" + BASE
DEVICE_INFO = {
    "model": "00002a24" + BASE,
    "firmware": "00002a26" + BASE,
    "manufacturer": "00002a29" + BASE,
}
BATTERY = "00002a19" + BASE


@dataclass(frozen=True)
class Sample:
    bpm: int
    contact: bool | None
    energy_kj: int | None
    rr_ticks: tuple[int, ...]


def parse_hr(data: bytes) -> Sample:
    """Parse Bluetooth SIG 0x2A37 measurement, preserving exact RR ticks."""
    if not data:
        raise ValueError("empty heart rate packet")
    flags, = data[:1]
    hr_width = 2 if flags & 1 else 1
    pos = 1 + hr_width
    if len(data) < pos:
        raise ValueError("truncated heart rate value")
    bpm = int.from_bytes(data[1:pos], "little")
    contact = bool(flags & 2) if flags & 4 else None
    energy = None
    if flags & 8:
        if len(data) < pos + 2:
            raise ValueError("truncated energy field")
        energy = int.from_bytes(data[pos:pos+2], "little")
        pos += 2
    tail = data[pos:]
    if flags & 16:
        if not tail or len(tail) % 2:
            raise ValueError("invalid RR fields")
        rr = tuple(x for x, in struct.iter_unpack("<H", tail))
    else:
        if tail:
            raise ValueError("unexpected trailing data")
        rr = ()
    return Sample(bpm, contact, energy, rr)


SCHEMA = """
CREATE TABLE IF NOT EXISTS measurements (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    received_utc TEXT NOT NULL,
    source TEXT NOT NULL,
    bpm INTEGER NOT NULL,
    contact_detected INTEGER,
    energy_kj INTEGER
);
CREATE TABLE IF NOT EXISTS rr (
    measurement_id INTEGER NOT NULL REFERENCES measurements(id),
    rr_index INTEGER NOT NULL,
    ticks_1024hz INTEGER NOT NULL,
    PRIMARY KEY (measurement_id, rr_index)
);
"""
EXPORT = """
SELECT m.id, m.session_id, m.received_utc, m.source, m.bpm, m.contact_detected,
       m.energy_kj, r.rr_index, r.ticks_1024hz,
       (r.ticks_1024hz * 1000.0 / 1024) AS rr_ms
FROM measurements m LEFT JOIN rr r ON m.id = r.measurement_id
ORDER BY m.id, r.rr_index
"""


def open_db(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        return db
    except Exception:
        db.close()
        raise


def record(db, session, source, timestamp, sample):
    with db:
        cursor = db.execute(
            """INSERT INTO measurements
               (session_id, received_utc, source, bpm, contact_detected, energy_kj)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (session, timestamp, source, sample.bpm, sample.contact, sample.energy_kj),
        )
        db.executemany("INSERT INTO rr VALUES (?, ?, ?)",
                       ((cursor.lastrowid, i, t) for i, t in enumerate(sample.rr_ticks)))


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def rmssd_ms(ticks: tuple[int, ...]) -> float | None:
    """Simple RMSSD for one contiguous clean window; no artifact correction."""
    if len(ticks) < 2 or any(t <= 0 for t in ticks):
        return None
    return (1000 / 1024) * sqrt(sum((a-b)**2 for a, b in zip(ticks, ticks[1:]))
                                 / (len(ticks) - 1))


def mock_run(path, count):
    from contextlib import closing
    with closing(open_db(path)) as db:
        session = uuid.uuid4().hex
        for i in range(count):
            bpm = 67 + i % 5
            tick = round(60 * 1024 / bpm)
            packet = struct.pack("<BBHH", 0x16, bpm, tick, tick + 10)
            record(db, session, "simulated", utcnow(), parse_hr(packet))
    print(f"Saved {count} simulated measurements to {path} (session {session})")


def export_csv(path, output):
    if not path.is_file():
        raise ValueError(f"No database found at {path}")
    if path.resolve() == output.resolve() or (output.exists() and path.samefile(output)):
        raise ValueError("The export path must differ from the database path")
    from contextlib import closing
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        cursor = db.execute(EXPORT)
        with output.open("x", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(col[0] for col in cursor.description)
            writer.writerows(cursor)
    print(f"Exported measurements to {output}")


def bleak_api():
    try:
        from bleak import BleakClient, BleakScanner
    except ImportError as exc:
        raise ValueError("Install the BLE dependency with python -m pip install -r requirements.txt") from exc
    return BleakClient, BleakScanner


async def scan(seconds, show_all):
    _, scanner = bleak_api()
    hits = await scanner.discover(timeout=seconds, return_adv=True)
    found = 0
    for device, adv in sorted(hits.values(), key=lambda entry: entry[1].rssi, reverse=True):
        name = adv.local_name or device.name or "(unnamed)"
        hr = HR_SERVICE in [u.lower() for u in adv.service_uuids]
        if show_all or "whoop" in name.casefold() or hr or any(u.lower().startswith("61080001-") for u in adv.service_uuids):
            print(f"{device.address}\t{name}\tRSSI={adv.rssi}\tHR advertised={hr}")
            found += 1
    if not found:
        print("No matching advertisements. Wear the charged strap and try scan --all.")


async def select_device(address, seconds):
    _, scanner = bleak_api()
    device = await scanner.find_device_by_address(address, timeout=seconds)
    if device is None:
        raise ValueError("Device not found. Wear the charged strap, rescan, and use the exact current identifier.")
    return device


async def inspect_device(args):
    client_cls, _ = bleak_api()
    device = await select_device(args.device, args.scan_seconds)
    async with client_cls(device, timeout=15) as client:
        for service in client.services:
            print(f"{service.uuid} {service.description}")
            for char in service.characteristics:
                print(f"  {char.uuid} {','.join(char.properties)}")
        for label, char_id in {**DEVICE_INFO, "battery": BATTERY}.items():
            char = client.services.get_characteristic(char_id)
            if not char or "read" not in char.properties:
                print(f"{label}: not exposed as a standard readable field")
                continue
            try:
                raw = await asyncio.wait_for(client.read_gatt_char(char), 5)
                value = (f"{raw[0]}%" if len(raw) == 1 and raw[0] <= 100 else "unknown") if label == "battery" else raw.decode("utf-8", "replace").rstrip("\0")
                print(f"{label}: {value}")
            except Exception as exc:
                print(f"{label}: could not read ({exc})", file=sys.stderr)


async def capture(args):
    from contextlib import closing
    client_cls, _ = bleak_api()
    device = await select_device(args.device, args.scan_seconds)
    disconnected = asyncio.Event()
    ready = asyncio.Event()
    # Bounded buffer. Report overflow rather than silently discarding data.
    queue = asyncio.Queue(maxsize=256)
    dropped = 0

    def on_sample(_characteristic, data):
        nonlocal dropped
        try:
            queue.put_nowait((utcnow(), bytes(data)))
        except asyncio.QueueFull:
            dropped += 1
        ready.set()

    def on_disconnect(_client):
        disconnected.set()
        ready.set()

    count = invalid = 0
    session = uuid.uuid4().hex
    async with client_cls(device, timeout=15, disconnected_callback=on_disconnect) as client:
        hr = client.services.get_characteristic(HR_MEASUREMENT)
        if hr is None or not {"notify", "indicate"}.intersection(hr.properties):
            raise ValueError("Standard Heart Rate Measurement (0x2A37) is not available. "
                             "Run inspect. WHOOP Heart Rate Broadcast may not be enabled.")
        with closing(open_db(args.db)) as db:
            await client.start_notify(hr, on_sample)
            loop = asyncio.get_running_loop()
            start = loop.time()
            deadline = start + args.seconds
            first_deadline = start + min(args.seconds, args.first_sample_timeout)
            print(f"Listening for heart rate measurements (session {session}).", flush=True)
            try:
                while True:
                    while not queue.empty():
                        timestamp, data = queue.get_nowait()
                        try:
                            sample = parse_hr(data)
                        except ValueError:
                            invalid += 1
                            continue
                        record(db, session, "ble", timestamp, sample)
                        count += 1
                        if args.verbose:
                            print(f"{timestamp}  {sample.bpm} bpm  RR count={len(sample.rr_ticks)}", flush=True)
                    if disconnected.is_set():
                        raise ValueError("Bluetooth connection dropped. Measurements already saved are preserved.")
                    limit = deadline if count else first_deadline
                    remaining = limit - loop.time()
                    if remaining <= 0:
                        if not count:
                            raise ValueError("No valid heart rate notifications. Wear the strap and check broadcast settings.")
                        break
                    ready.clear()
                    try:
                        await asyncio.wait_for(ready.wait(), remaining)
                    except TimeoutError:
                        pass
            finally:
                print(f"Saved {count} measurements to {args.db}; malformed={invalid}, dropped={dropped}", flush=True)
                if client.is_connected:
                    try:
                        await asyncio.wait_for(client.stop_notify(hr), 5)
                    except Exception as exc:
                        print(f"Could not stop notifications cleanly: {exc}", file=sys.stderr)


def positive(text):
    number = float(text)
    if not isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be finite and greater than zero")
    return number


def positive_int(text):
    number = int(text)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    p = subs.add_parser("scan", help="find nearby WHOOP or HR devices")
    p.add_argument("--seconds", type=positive, default=10)
    p.add_argument("--all", action="store_true", help="include unnamed and non-HR advertisements")
    for command in ("inspect", "record"):
        p = subs.add_parser(command)
        p.add_argument("--device", required=True, help="exact identifier reported by scan")
        p.add_argument("--scan-seconds", type=positive, default=10)
        if command == "record":
            p.add_argument("--db", type=Path, default=Path("whoop.sqlite"))
            p.add_argument("--seconds", type=positive, default=120)
            p.add_argument("--first-sample-timeout", type=positive, default=30)
            p.add_argument("--verbose", action="store_true")
    p = subs.add_parser("simulate", help="test the full offline pipeline with synthetic packets")
    p.add_argument("--db", type=Path, default=Path("demo.sqlite"))
    p.add_argument("--count", type=positive_int, default=10)
    p = subs.add_parser("export", help="export captured measurements and intervals as CSV")
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    actions = {
        "scan": lambda: asyncio.run(scan(args.seconds, args.all)),
        "inspect": lambda: asyncio.run(inspect_device(args)),
        "record": lambda: asyncio.run(capture(args)),
        "simulate": lambda: mock_run(args.db, args.count),
        "export": lambda: export_csv(args.db, args.output),
    }
    try:
        actions[args.command]()
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
