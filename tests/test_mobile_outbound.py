"""Outbound-only transport. All enrollment and report data are synthetic."""
from pathlib import Path
import gzip
import io
import ipaddress
import json
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from mobile import bridge, outbound


class Outbound(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.pairing = bridge.Pairing(self.root)
        self.pairing.issue('0000001234', 'unused', time.time()+60)
        self.key = b'0'*64
        self.reads = []

    def read(self, span):
        self.reads.append(span)
        return b'{"ok":true}'

    def ask(self, line, read=None):
        return outbound.answer(line, self.pairing, read or self.read)

    def test_subnet(self):
        config = '192.168.11.2', ipaddress.ip_network('192.168.11.0/24')
        for bad in (None, '', 'not-a-host', '::1', '127.0.0.1', '8.8.8.8',
                    '192.168.11.0', '192.168.11.255', '192.168.11.2', '192.168.12.2'):
            self.assertIsNone(outbound.local_peer(bad, config))
        self.assertEqual(outbound.local_peer('192.168.11.9', config), '192.168.11.9')
        self.assertIsNone(outbound.local_peer('192.168.11.9', None))

    def test_scoped_commands(self):
        for request in [b'', b'GET /report?span=3600 HTTP/1.1\r\n', b'REPORT f 3600 -\n',
                        b'REPORT '+self.key+b' 600 -\n', b'REPORT '+self.key+b' 3600 123\n',
                        b'REPORT '+self.key+b' 3600 -\nOTHER', b'ALARM '+self.key+b' 3600 -\n']:
            self.assertEqual(self.ask(request), (400,b''))
        self.assertEqual(self.ask(b'REPORT '+self.key+b' 3600 -\n'), (401,b''))
        self.assertEqual(self.reads, [])

    def test_ownership_and_replay(self):
        first = b'REPORT '+self.key+b' 3600 0000001234\n'
        self.assertEqual(self.ask(first)[0], 200)
        self.assertEqual(self.ask(first)[0], 200)  # Lost enrollment reply, same key only.
        self.assertEqual(self.ask(first.replace(self.key,b'2'*64)), (403,b''))
        for span in (300,3600,21600,86400,604800):
            self.assertEqual(self.ask(b'REPORT '+self.key+b' '+str(span).encode()+b' -\n')[0],200)
        code, zipped = self.ask(b'REPORTZ '+self.key+b' 300 -\n')
        self.assertEqual(code, 200)
        self.assertEqual(gzip.decompress(zipped), b'{"ok":true}')
        self.assertEqual(self.reads,[3600,3600,300,3600,21600,86400,604800,300])
        self.assertEqual(self.ask(first, lambda _: b'x'*(outbound.MAX_REPORT+1)), (503,b''))
        self.assertEqual(self.ask(first, lambda _: 1/0), (503,b''))

    def test_lockout(self):
        for i in range(8):
            self.assertEqual(self.ask(b'REPORT '+self.key+b' 3600 9999999999\n')[0],
                             403 if i<7 else 429)
        self.assertEqual(self.ask(b'REPORT '+self.key+b' 3600 0000001234\n')[0],403)
        self.assertFalse(self.pairing.client.exists())
        self.assertFalse(self.reads)

    def exchange(self, verb, payload, sent=None):
        line = b' '.join((verb, self.key, str(len(payload)).encode())) + b'\n'
        with patch.object(bridge, 'BASE', self.root):
            return outbound.exchange(line, io.BytesIO(payload), self.pairing, sent)

    def test_sync_body_limit_and_reply(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='off', rows=[])
        raw = json.dumps(request).encode().ljust(outbound.MAX_SYNC)
        reply = dict(ack=5, macVerified=0, verified=0)
        for verb, body in ((b'SYNC', raw), (b'SYNCZ', gzip.compress(raw))):
            with self.subTest(verb=verb), patch('pixel_sync.sync', return_value=reply.copy()) as sync:
                sent = {}
                code, payload = self.exchange(verb, body, sent)
                self.assertEqual(code, 200)
                sync.assert_called_once_with(self.root, request)
                self.assertEqual(json.loads(gzip.decompress(payload) if verb == b'SYNCZ' else payload), reply)
                self.assertEqual(sent['progress'], dict(phoneThrough=42, macThrough=5))

    def test_only_bounded_pixel_cleanup_counters_reach_status(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='off', rows=[])
        sent = {}
        with patch('pixel_sync.sync', return_value=dict(ack=5, macVerified=0, verified=0)) as sync:
            for bad in ([1], [1,2,3,4,True], [1,2,3,4,-1], [1,2,3,4,'secret']):
                raw = json.dumps(dict(request, storage=bad)).encode()
                self.assertEqual(self.exchange(b'SYNC', raw, sent)[0], 400)
            sync.assert_not_called()
            raw = json.dumps(dict(request, storage=[300,100,123,385,120])).encode()
            self.assertEqual(self.exchange(b'SYNC', raw, sent)[0], 200)
            sync.assert_called_once_with(self.root, request)
            self.assertEqual(sent['progress']['pixelStorage'],
                             dict(rawFrames=300, removed=100, checked=123, uploaded=385, uploadedAt=120))

    def test_spent_slot_ack_requires_successful_grant_cache_update(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        body = json.dumps(dict(v=1, source='a'*32, after=42, mode='off', used=['b'*32], rows=[])).encode()
        with patch('pixel_sync.sync', side_effect=lambda *_: dict(ack=5, macVerified=4, verified=3)), \
                patch('pixel_drive.offer', side_effect=[OSError(), None, dict(slots=[])]):
            for expected in [False, False, True]:
                code, payload = self.exchange(b'SYNC', body, {})
                self.assertEqual(code, 200)
                self.assertIs(json.loads(payload).get('usedAccepted', False), expected)

    def test_grant_pool_shrink_does_not_resend_remaining_capabilities(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        body = json.dumps(dict(v=1, source='a'*32, after=42, mode='off', rows=[])).encode()
        sent = {}
        grants = [{'slots': [[k*32, 'dummy'] for k in group]} for group in ('bc', 'c', 'cd', 'cd')]
        with patch('pixel_sync.sync', side_effect=lambda *_: dict(ack=5, macVerified=4, verified=3)), \
                patch('pixel_drive.offer', side_effect=grants):
            for session, expected in ((sent, True), (sent, False), (sent, True), ({}, True)):
                code, payload = self.exchange(b'SYNC', body, session)
                self.assertEqual(code, 200)
                self.assertEqual('drive' in json.loads(payload), expected)

    def test_upload_diagnostics_are_negotiated_and_separate_from_receipts(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='off', rows=[])
        grant = {'slots': [['b'*32, 'synthetic-private-grant']]}
        reply = dict(ack=5, macVerified=4, verified=3, role='wait')
        sent = {}
        with patch('pixel_sync.sync', side_effect=lambda *_: reply.copy()) as sync, \
                patch('pixel_drive.offer', return_value=grant):
            code, payload = self.exchange(b'SYNC', json.dumps(request).encode(), sent)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(payload)['drive'],
                             dict(grant, storageReport=True, uploadReport=True))
            self.assertNotIn('pixelStorage', sent['progress'])
            # A repeated grant is omitted on the same connection. No Drive
            # verification exists here, even if the Pixel reports an upload.
            counters = [300, 100, 123, 385, 120, 200, 429, 12, 340]
            body = json.dumps(dict(request, storage=counters)).encode()
            code, payload = self.exchange(b'SYNCZ', gzip.compress(body), sent)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(gzip.decompress(payload)),
                             dict(ack=5, macVerified=0, verified=0, role='wait'))
            sync.assert_called_with(self.root, request)
            storage = dict(rawFrames=300, removed=100, checked=123, uploaded=385,
                           uploadedAt=120, attemptedAt=200, http=429, reason=12, retryAt=340)
            self.assertEqual(sent['progress'], dict(phoneThrough=42, macThrough=5, pixelStorage=storage))
            status = outbound.Status(self.root)
            status.progress = sent['progress']
            status('Synced')
            self.assertEqual(json.loads(status.path.read_bytes())['pixelStorage'], storage)
            self.assertNotIn('synthetic-private-grant', status.path.read_text())
            # A new connection receives a new advertisement. An old Pixel
            # can still omit counters entirely on both exchanges.
            code, payload = self.exchange(b'SYNC', json.dumps(request).encode(), {})
            self.assertEqual(code, 200)
            self.assertIs(json.loads(payload)['drive']['uploadReport'], True)

    def test_upload_diagnostics_reject_malformed_before_import(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='off', rows=[])
        base = [1, 0, 0, 0, 0]
        with patch('pixel_sync.sync') as sync:
            for extra in ([1], [1, 2, 3], [1, 2, 3, 4, 5], [-1, 0, 0, 0], [1, 600, 0, 0],
                          [1, 0, 13, 0], [1, True, 1, 2], [1, 429.0, 1, 2], [1, 0, 'secret', 2],
                          [253402300800, 0, 0, 0], [1, 0, 0, 253402300800]):
                body = json.dumps(dict(request, storage=base + extra)).encode()
                self.assertEqual(self.exchange(b'SYNC', body, {}), (400, b''))
            sync.assert_not_called()
        self.assertEqual(outbound.storage_report(base + [0, 599, 12, 0])['http'], 599)

    def test_reject_invalid_sync_before_import(self):
        self.assertEqual(self.exchange(b'SYNCZ', b'bad'), (401, b''))
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        raw = b'{}'.ljust(outbound.MAX_SYNC + 1)
        valid = gzip.compress(b'{}')
        corrupt = bytearray(valid)
        corrupt[-8] ^= 1
        with patch('pixel_sync.sync') as sync:
            self.assertEqual(self.exchange(b'SYNC', raw), (400, b''))
            for body in (gzip.compress(raw), valid + gzip.compress(raw[2:]), b'bad',
                         valid[:-1], bytes(corrupt), gzip.compress(b'[]')):
                with self.subTest(size=len(body)):
                    self.assertEqual(self.exchange(b'SYNCZ', body), (400, b''))
            sync.assert_not_called()

    def test_sync_reply_limit_before_compression(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        reply = dict(ack=1, rows=['a' * outbound.MAX_REPORT])
        with patch('pixel_sync.sync', return_value=reply):
            self.assertEqual(self.exchange(b'SYNC', b'{}'), (503, b''))
            self.assertEqual(self.exchange(b'SYNCZ', gzip.compress(b'{}')), (503, b''))

    def test_mac_dials_tls_client(self):
        subprocess.run(['openssl','req','-new','-newkey','ec','-pkeyopt',
                        'ec_paramgen_curve:prime256v1','-nodes','-x509','-days','1',
                        '-subj','/CN=test.local','-addext','subjectAltName=DNS:test.local',
                        '-keyout',self.root/'server.key','-out',self.root/'server.pem'],
                       check=True,capture_output=True)
        ca = self.root/'server.pem'
        (self.root/'strap-ca.pem').write_bytes(ca.read_bytes())
        self.assertRegex(outbound.service_name(self.root), r'^StrapLab-[a-f0-9]{16}$')
        tls = ssl.create_default_context(cafile=str(ca))
        state = outbound.Status(self.root)
        def mac(address):
            with socket.create_connection(address,timeout=5) as conn:
                outbound.session(conn,bridge.tls_context(self.root),self.pairing,self.read,state)
        with socket.socket() as phone:
            phone.settimeout(5)
            phone.bind(('127.0.0.1',0))
            phone.listen()
            worker = threading.Thread(target=mac,args=(phone.getsockname(),),daemon=True)
            worker.start()
            incoming,_ = phone.accept()
            with tls.wrap_socket(incoming,server_hostname='test.local') as link:
                link.settimeout(5)
                with link.makefile('rb') as stream:
                    for command, expected in [(b'3600 -',401),(b'3600 0000001234',200),
                                              (b'604800 -',200)]:
                        link.sendall(b'REPORT '+self.key+b' '+command+b'\n')
                        status,length = map(int,stream.readline().split())
                        self.assertEqual(status,expected)
                        self.assertEqual(stream.read(length),b'{"ok":true}' if status==200 else b'')
            worker.join(3)
            self.assertFalse(worker.is_alive())
        data = json.loads(state.path.read_bytes())
        self.assertEqual(set(data), {'phase','changed','lastReport'})
        self.assertEqual(data['phase'],'Report sent')
        self.assertTrue(data['lastReport'])
