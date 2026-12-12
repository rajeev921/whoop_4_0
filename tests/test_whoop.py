import asyncio
import csv
from contextlib import redirect_stdout, closing
from io import StringIO
from pathlib import Path
import sqlite3
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import ble_recorder as w


class ParserTests(unittest.TestCase):
    def test_hr_only(self):
        self.assertEqual(w.parse_hr(bytes([0, 72])), w.Sample(72, None, None, ()))

    def test_all_fields_and_16_bit(self):
        packet = struct.pack("<BHHHH", 0x1f, 275, 300, 1024, 512)
        self.assertEqual(w.parse_hr(packet), w.Sample(275, True, 300, (1024, 512)))

    def test_contact_flags(self):
        self.assertIs(w.parse_hr(b"\x04\x46").contact, False)
        self.assertIsNone(w.parse_hr(b"\x02\x46").contact)

    def test_bad_packets(self):
        for packet in ("", "00", "01ff", "080000", "1046", "104600", "004600"):
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                w.parse_hr(bytes.fromhex(packet))

    def test_rmssd(self):
        self.assertEqual(w.rmssd_ms((512, 1024, 512)), 500)
        self.assertIsNone(w.rmssd_ms((512,)))
        self.assertIsNone(w.rmssd_ms((512, 0)))


class PipelineTests(unittest.TestCase):
    def test_simulation_and_export(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            db, out = Path(tmp)/"s.db", Path(tmp)/"s.csv"
            w.mock_run(db, 3)
            w.export_csv(db, out)
            with out.open() as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(len(rows), 6)
            self.assertEqual({r["source"] for r in rows}, {"simulated"})
            self.assertEqual(len({r["session_id"] for r in rows}), 1)
            self.assertAlmostEqual(float(rows[0]["rr_ms"]), int(rows[0]["ticks_1024hz"])*1000/1024)
            with self.assertRaises(FileExistsError):
                w.export_csv(db, out)
            with self.assertRaises(ValueError):
                w.export_csv(db, db)

    def test_packet_without_rr_still_exports(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            db, out = Path(tmp)/"s.db", Path(tmp)/"s.csv"
            with closing(w.open_db(db)) as conn:
                w.record(conn, "example", "ble", w.utcnow(), w.Sample(72, None, None, ()))
            w.export_csv(db, out)
            with out.open() as file:
                row, = csv.DictReader(file)
            self.assertEqual(row["bpm"], "72")
            self.assertEqual(row["rr_ms"], "")


class FakeClient:
    packets = (b"", b"\x00\x46")
    disconnect = False
    characteristic = SimpleNamespace(properties=["notify"])

    def __init__(self, _device, *, timeout, disconnected_callback):
        self.callback = disconnected_callback
        self.services = SimpleNamespace(get_characteristic=lambda _: self.characteristic)
        self.is_connected = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def start_notify(self, char, callback):
        for packet in self.packets:
            callback(char, bytearray(packet))
        if self.disconnect:
            self.is_connected = False
            self.callback(self)

    async def stop_notify(self, _char):
        pass


class FakeScanner:
    @staticmethod
    async def find_device_by_address(address, timeout):
        return address


class CaptureTests(unittest.TestCase):
    def run_capture(self, path, client, seconds=0.01):
        with patch.object(w, "bleak_api", return_value=(client, FakeScanner)), redirect_stdout(StringIO()):
            asyncio.run(w.capture(SimpleNamespace(device="test", scan_seconds=1,
                        db=path, seconds=seconds, first_sample_timeout=0.005, verbose=False)))

    def test_fake_notifications_persist_and_ignore_malformed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"samples.db"
            self.run_capture(path, FakeClient)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT bpm, source FROM measurements").fetchall(), [(70, "ble")])

    def test_missing_standard_service(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"samples.db"
            client = type("NoService", (FakeClient,), {"characteristic": None})
            with self.assertRaisesRegex(ValueError, "0x2A37"):
                self.run_capture(path, client)
            self.assertFalse(path.exists())

    def test_no_samples_is_an_error(self):
        with tempfile.TemporaryDirectory() as temp:
            client = type("Silent", (FakeClient,), {"packets": ()})
            with self.assertRaisesRegex(ValueError, "No valid"):
                self.run_capture(Path(temp)/"samples.db", client)

    def test_disconnect_preserves_samples(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"samples.db"
            client = type("Disconnects", (FakeClient,), {"disconnect": True})
            with self.assertRaisesRegex(ValueError, "dropped"):
                self.run_capture(path, client)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM measurements").fetchone(), (1,))
