"""Outbound-only transport. All enrollment and report data are synthetic."""
from pathlib import Path
import ipaddress
import json
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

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
        for span in (3600,21600,86400,604800):
            self.assertEqual(self.ask(b'REPORT '+self.key+b' '+str(span).encode()+b' -\n')[0],200)
        self.assertEqual(self.reads,[3600,3600,3600,21600,86400,604800])
        self.assertEqual(self.ask(first, lambda _: b'x'*(outbound.MAX_REPORT+1)), (503,b''))
        self.assertEqual(self.ask(first, lambda _: 1/0), (503,b''))

    def test_lockout(self):
        for i in range(8):
            self.assertEqual(self.ask(b'REPORT '+self.key+b' 3600 9999999999\n')[0],
                             403 if i<7 else 429)
        self.assertEqual(self.ask(b'REPORT '+self.key+b' 3600 0000001234\n')[0],403)
        self.assertFalse(self.pairing.client.exists())
        self.assertFalse(self.reads)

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
