"""Loopback tests. No access to live pairing material or the personal database."""
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPSConnection
import gzip
import ipaddress
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mobile import bridge
from mobile import setup_phone
import archive
import ownership
import protocol


class ReportCache(unittest.TestCase):
    def test_persistent_and_legacy_reader_on_alternating_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pin = 'a' * 64
            start = int(time.time()) - 60
            (root / 'selected-whoop.sha256').write_text(pin)
            (root / 'collection-start').write_text(str(start))
            store = archive.Archive(root / 'strap.sqlite', pin, pinned=True, compact=True)
            ownership.initialize(store.db, start)
            with store.db:
                store.add(protocol.HR, bytes([0, 72]), start + 1)
            store.close()
            current = archive.readonly

            def legacy(path):
                return current(path)

            for factory in (legacy, current):
                with self.subTest(factory=factory), patch.object(archive, 'readonly', factory):
                    reader = bridge.SnapshotReader(root)
                    try:
                        with ThreadPoolExecutor(max_workers=1) as pool:
                            for span in (300, 3600, 21600, 86400, 604800):
                                direct = json.loads(reader(span))
                                other = json.loads(pool.submit(reader, span).result(timeout=10))
                                self.assertEqual(direct['hr']['n'], 1)
                                self.assertEqual(other['hr'], direct['hr'])
                            if factory is legacy:
                                self.assertIsNone(reader.db)
                            else:
                                self.assertEqual(reader.db.execute('PRAGMA query_only').fetchone(), (1,))
                                self.assertFalse(reader.db.in_transaction)
                        (root / 'selected-whoop.sha256').write_text('b' * 64)
                        with self.assertRaises(ValueError):
                            reader(300)
                        self.assertIsNone(reader.db)
                    finally:
                        reader.close()
                        (root / 'selected-whoop.sha256').write_text(pin)

    def test_returning_to_previous_window_does_not_replay_stale_snapshot(self):
        readings = iter([b'first', b'second', b'third'])
        reports = bridge.Reports(lambda span: next(readings))
        self.assertEqual(reports.fetch(300)[0], b'first')
        self.assertEqual(gzip.decompress(reports.fetch(300)[1]), b'first')
        self.assertEqual(reports.fetch(3600)[0], b'second')
        self.assertEqual(reports.fetch(300)[0], b'third')


class TestPhone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.close_all = ExitStack()
        cls.addClassCleanup(cls.close_all.close)
        cls.root = Path(cls.close_all.enter_context(tempfile.TemporaryDirectory()))
        subprocess.run(['openssl', 'req','-new','-newkey','ec','-pkeyopt',
                        'ec_paramgen_curve:prime256v1','-nodes','-x509','-days','1',
                        '-subj','/CN=local test','-addext','subjectAltName=IP:127.0.0.1,DNS:test-mac.local',
                        '-keyout',cls.root/'server.key','-out',cls.root/'server.pem'],
                       check=True,capture_output=True)
        cls.pairing = bridge.Pairing(cls.root)
        (cls.root/bridge.APK).write_bytes(b'test-only')
        cls.reports = bridge.Reports(lambda s:json.dumps({'span':s}).encode())
        cls.ctx = ssl.create_default_context(cafile=str(cls.root/'server.pem'))
        cls.key='a'*64
        cls.entry='/installer/one-use.apk'
        for name, context in [('installer',None),('private',bridge.tls_context(cls.root))]:
            srv = bridge.LocalServer(('127.0.0.1',0),ipaddress.ip_network('127.0.0.0/8'),
                                     cls.pairing,context,cls.reports)
            cls.close_all.enter_context(srv)
            threading.Thread(target=srv.serve_forever,daemon=True).start()
            cls.close_all.callback(srv.shutdown)
            setattr(cls,name,srv.server_port)

    def setUp(self):
        self.pairing.client.unlink(missing_ok=True)
        self.pairing.issue('0012345678', self.entry, time.time()+60)

    def request(self, route, key=None, pin=None, private=True, headers=None, method=None):
        headers=dict(headers or {})
        if key:
            headers['Authorization']='Bearer '+key
        if private:
            c=HTTPSConnection('127.0.0.1',self.private,context=self.ctx,timeout=4)
        else:
            c=HTTPConnection('127.0.0.1',self.installer,timeout=4)
        try:
            c.request(method or ('POST' if pin else 'GET'),route,body=pin,headers=headers)
            r=c.getresponse()
            self.assertEqual(r.getheader('Cache-Control'),'no-store')
            return r.status,r.read()
        finally:
            c.close()

    def test_isolation(self):
        self.assertEqual(self.request(self.entry,private=False),(200,b'test-only'))
        self.assertEqual(self.request(self.entry)[0],404)
        for route in ['/', '/pair','/report?span=21600','/api/alarm','/api/packets',
                      '/api/status','/api/live','/../running.json','/installer/other.apk']:
            self.assertEqual(self.request(route, private=False)[0],404)
        self.assertEqual(self.request('/pair',self.key,'0012345678',False)[0],404)

    def test_pair_read_only(self):
        route='/report?span=21600'
        self.assertEqual(self.request(route)[0],401)
        self.assertEqual(self.request('/pair',self.key,'0012345678')[0],200)
        self.assertNotIn(self.key,self.pairing.client.read_text())
        self.assertEqual(self.request('/pair','b'*64,'0012345678')[0],403)
        self.assertEqual(self.request(self.entry,private=False)[0],404)
        self.assertEqual(self.request(route,'b'*64)[0],401)
        self.assertEqual(self.request(route,self.key,headers={'Origin':'https://example.invalid'})[0],401)
        for span in (3600,21600,86400,604800):
            code,body=self.request('/report?span='+str(span),self.key,headers={'Accept-Encoding':'gzip'})
            self.assertEqual(code,200)
            self.assertEqual(json.loads(gzip.decompress(body)),{'span':span})
        for forbidden in ('/report?span=999','/api/alarm','/api/packets','/api/logbook','/api/journal'):
            self.assertEqual(self.request(forbidden,self.key)[0],404)
            self.assertEqual(self.request(forbidden,self.key,'1234')[0],404)
        self.assertEqual(self.request(route,self.key,method='DELETE')[0],501)

    def test_expiry_retry_and_rotation(self):
        for i in range(8):
            self.assertEqual(self.request('/pair',self.key,'1111111111')[0],429 if i==7 else 403)
        self.assertEqual(self.request('/pair',self.key,'0012345678')[0],403)
        self.pairing.issue('0012345678',self.entry,time.time()-2)
        self.assertEqual(self.request('/pair',self.key,'0012345678')[0],403)
        self.assertEqual(self.request(self.entry,private=False)[0],404)
        for key in [self.key,'c'*64]:
            self.pairing.issue('0012345678',self.entry,time.time()+5)
            self.assertEqual(self.request('/pair',key,'0012345678')[0],200)
        self.assertEqual(self.request('/report?span=3600',self.key)[0],401)

    def test_archive_identity_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=archive.Archive(root/'strap.sqlite','demo')
            store.close()
            (root/'selected-whoop.sha256').write_text('demo')
            (root/'collection-start').write_text('1')
            with self.assertRaises(ValueError):
                bridge.snapshot(root,3600)

    def test_untrusted_certificate_fails(self):
        c=HTTPSConnection('127.0.0.1',self.private,timeout=3)
        with self.assertRaises(ssl.SSLCertVerificationError):
            c.request('GET','/')
        c.close()

    def test_setup_after_address_change(self):
        import socket
        original = socket.getaddrinfo

        def changed(host, *args, **kwargs):
            return original('127.0.0.1' if host == 'test-mac.local' else host, *args, **kwargs)

        (self.root/'strap-ca.pem').write_bytes((self.root/'server.pem').read_bytes())
        (self.root/'hosts.txt').write_text(
            f'https://192.168.10.5:{self.private}\nhttps://test-mac.local:{self.private}\n')
        with patch.object(setup_phone, 'ROOT', self.root), \
                patch.object(setup_phone.bridge, 'TLS_PORT', self.private), \
                patch.object(socket, 'getaddrinfo', changed):
            self.assertEqual(setup_phone.check_host('192.168.10.5'), '192.168.10.5')
            self.assertEqual(setup_phone.check_host('127.0.0.1'), 'test-mac.local')
            setup_phone.check('127.0.0.1')
            with self.assertRaises(SystemExit):
                setup_phone.check_host('192.168.10.7')
            self.assertIsNotNone(self.pairing.read())


if __name__ == '__main__':
    unittest.main()
