"""Radio-free Java ↔ Python integration. Use --archive for the read-only local check."""
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT))
from mobile import bridge, outbound
import archive
import ownership
import protocol


def run(root, real):
    src = PROJECT / 'mobile/android/src/local/straplab/phone/ReverseSession.java'
    subprocess.run(['javac','-d',root,src,Path(__file__).with_name('PixelInterop.java')],check=True)
    if real:
        sys.path.insert(0,str(bridge.BASE/'app-0.7'))
        tls = bridge.tls_context(bridge.HOME)
        host = next(urlsplit(s).hostname for s in (bridge.HOME/'hosts.txt').read_text().splitlines()
                    if urlsplit(s).hostname.endswith('.local'))
        ca = bridge.HOME / 'strap-ca.pem'
    else:
        host = 'test.local'
        ca = root/'server.pem'
        subprocess.run(['openssl','req','-new','-newkey','ec','-pkeyopt',
                        'ec_paramgen_curve:prime256v1','-nodes','-x509','-days','1',
                        '-subj','/CN=test.local','-addext','subjectAltName=DNS:test.local',
                        '-keyout',root/'server.key','-out',ca],check=True,capture_output=True)
        tls = bridge.tls_context(root)
    expected = []
    sizes = []
    archive_path = bridge.BASE

    # Even --archive sends synthetic sync traffic exclusively to this temporary
    # database. The optional real archive remains read-only for report checks.
    pin = 'a' * 64
    cutoff = int(time.time()) - 3600
    (root / 'collection-start').write_text(str(cutoff))
    (root / 'selected-whoop.sha256').write_text(pin)
    test_store = archive.Archive(root / 'strap.sqlite', pin, pinned=True, compact=True)
    ownership.initialize(test_store.db, cutoff)
    with test_store.db:
        test_store.add(protocol.HR, bytes([0, 68]), cutoff + 60)

    concurrent = threading.Event()

    def report(span):
        if not real and span == 300 and not concurrent.wait(5):
            raise AssertionError('Background frame sync blocked by the report')
        data = bridge.snapshot(archive_path,span) if real else b'{"coach":{},"test":"'+b'x'*100000+b'"}'
        expected.append(bridge.digest(data))
        sizes.append(len(data))
        return data

    reports = outbound.DeferredReports(report)
    pairing = bridge.Pairing(root)
    code = f'{secrets.randbelow(10**10):010d}'
    pairing.issue(code, 'unused', time.time()+60)
    legacy = root / 'legacy'
    legacy.mkdir()
    legacy_pairing = bridge.Pairing(legacy)
    legacy_code = f'{secrets.randbelow(10**10):010d}'
    legacy_pairing.issue(legacy_code, 'unused', time.time()+60)
    legacy_requests = []
    answer = outbound.answer

    def legacy_answer(line, pairing, read):
        verb, _, span, pin = line.split()
        legacy_requests.append((verb, int(span), pin != b'-'))
        if verb != b'REPORT' or span == b'300':
            return 400, b''
        return answer(line, pairing, read)

    class TestStatus(outbound.Status):
        def __call__(self, phase):
            if not real and phase == 'Preparing report' and len(expected) == 1 and not concurrent.is_set():
                p.stdin.write('pending\n')
                p.stdin.flush()
            if not real and phase == 'Synced' and self.phase == 'Preparing report':
                concurrent.set()
            super().__call__(phase)

    with subprocess.Popen(['java','-cp',root,'PixelInterop',ca] + ([] if real else ['concurrent']), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as p:
        p.stdin.write(host+'\n'+secrets.token_hex(32)+'\n'+code+'\n'+legacy_code+'\n')
        p.stdin.flush()
        port = int(p.stdout.readline())
        start = time.monotonic()
        for attempt in range(2):
            with socket.create_connection(('127.0.0.1',port),timeout=5) as conn:
                with patch.object(bridge, 'BASE', root):
                    outbound.session(conn,tls,pairing,reports,TestStatus(root))
                    if attempt == 0:
                        assert b'"build":23' in (root/'night-comparison.json').read_bytes()
        with patch.object(outbound, 'answer', legacy_answer):
            for _ in range(2):
                with socket.create_connection(('127.0.0.1', port), timeout=5) as conn:
                    outbound.session(conn, tls, legacy_pairing, lambda span: b'legacy-hour',
                                     outbound.Status(legacy))
        actual, _ = p.communicate(timeout=10)
        assert real or concurrent.is_set()
        comparison = (root/'night-comparison.json').read_bytes()
        assert b'"build":24' in comparison and b'"periods":1' in comparison
        assert p.returncode==0 and len(expected)==5 and actual.splitlines()==expected, p.returncode
        assert legacy_requests == [(b'REPORT', 3600, True), (b'REPORTZ', 300, False),
                                   (b'REPORT', 3600, False)]
        assert test_store.db.execute('SELECT raw FROM packets ORDER BY id').fetchall() == [
            (bytes([0, 68]),), (bytes([0, 75]),)]
        test_store.close()
        print('Java TLS client accepted 4 connections, rejected anonymous access, '
              '5 legacy and 5 comparison syncs' + ('' if real else ' plus sync during blocked report') +
              ', one durable import, 5/5 reports byte-identical, legacy PIN used once. Sizes',
              sizes,'elapsed ms',round(1000*(time.monotonic()-start)))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder),sys.argv[1:]==['--archive'])
