"""One private Wi-Fi interface, one paired Android client, no recorder controls."""
from contextlib import closing
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import gzip
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import threading
import time

BASE = Path.home() / 'Library/Application Support/Strap Lab'
HOME = BASE / 'Phone'
TLS_PORT = 28443
APK_PORT = 28444
APK = 'Strap-Lab.apk'
PAIR_PAGE = 'Pair Android.html'
NETWORKS = tuple(map(ipaddress.ip_network, ('192.168.0.0/16', '172.16.0.0/12', '10.0.0.0/8')))
REPORTS = {f'/report?span={s}': s for s in (3600, 21600, 86400, 604800)}


def interface():
    info = subprocess.check_output(['/sbin/ifconfig', 'en0'], text=True)
    found = re.search(r'inet ([0-9.]+) netmask (0x[0-9a-fA-F]+)', info)
    if found:
        addr, mask = found.groups()
        network = ipaddress.ip_network((addr, str(ipaddress.IPv4Address(int(mask, 16)))), strict=False)
        if any(network.subnet_of(private) for private in NETWORKS):
            return addr, network
    return None


def atomic(path, content):
    tmp = path.with_name('.tmp-' + secrets.token_hex(12))
    with tmp.open('xb') as f:
        os.chmod(tmp, 0o600)
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def digest(value):
    return sha256(value).hexdigest()


class Pairing:
    def __init__(self, root):
        self.root = root
        self.ticket = root / 'ticket.json'
        self.client = root / 'paired.sha256'
        self.lock = threading.Lock()

    def read(self):
        try:
            record = json.loads(self.ticket.read_bytes())
        except FileNotFoundError:
            return None
        if time.time() >= record['expires'] or record['attempts'] >= 8:
            return None
        return record

    def issue(self, pin, route, expires):
        with self.lock:
            data = dict(code=digest(pin.encode()), path=digest(route.encode()),
                        expires=expires, attempts=0)
            atomic(self.ticket, json.dumps(data).encode())

    def installer(self, path):
        with self.lock:
            ticket = self.read()
            return ticket and secrets.compare_digest(ticket['path'], digest(path.encode()))

    def paired(self, key):
        with self.lock:
            try:
                return secrets.compare_digest(self.client.read_bytes(), digest(key).encode())
            except FileNotFoundError:
                return False

    def pair(self, pin, key):
        with self.lock:
            ticket = self.read()
            if ticket is None:
                return 403
            if not secrets.compare_digest(ticket['code'], digest(pin)):
                ticket['attempts'] += 1
                atomic(self.ticket, json.dumps(ticket).encode())
                return 429 if ticket['attempts'] >= 8 else 403
            self.ticket.unlink()
            atomic(self.client, digest(key).encode())
            return 200


def snapshot(base, span):
    import archive
    import lab
    import coach
    with closing(archive.readonly(base / 'strap.sqlite')) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        pin = db.execute("SELECT v FROM meta WHERE k='device'").fetchone()
        start = db.execute("SELECT v FROM meta WHERE k='collect_since'").fetchone()
        if (not pin or not start or pin[0] == 'demo'
                or not secrets.compare_digest(pin[0], (base / 'selected-whoop.sha256').read_text().strip())
                or float(start[0]) != float((base / 'collection-start').read_text())):
            raise ValueError('Archive selection mismatch')
        d = lab.api(db, '/api/monitor', {'span': str(span)}, {})
        d['state'] = {'state': 'Snapshot', 'model': 'Private recording'}
        d['coach'] = coach.summary(db, now=d['now'])
        return json.dumps(d, allow_nan=False, separators=(',', ':')).encode()


class Reports:
    def __init__(self, read):
        self.read = read
        self.lock = threading.Lock()
        self.cache = {}

    def fetch(self, span):
        with self.lock:
            entry = self.cache.get(span)
            if entry is None or time.monotonic() - entry[0] > 8:
                raw = self.read(span)
                self.cache[span] = time.monotonic(), raw, gzip.compress(raw, compresslevel=3)
            return self.cache[span][1:]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, code, body=b'', mime='application/json', zipped=False):
        self.send_response_only(code)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Content-Type', mime)
        self.send_header('Connection', 'close')
        if zipped:
            self.send_header('Content-Encoding', 'gzip')
        if mime.endswith('package-archive'):
            self.send_header('Content-Disposition', 'attachment; filename="Strap-Lab.apk"')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def send_error(self, code, *args):
        self.respond(code)

    def credential(self):
        values = self.headers.get_all('Authorization') or []
        if len(values) != 1 or self.headers.get('Origin') or self.headers.get('Transfer-Encoding'):
            return None
        match = re.fullmatch('Bearer ([0-9a-f]{64})', values[0])
        return match[1].encode() if match else None

    def do_GET(self):
        server = self.server
        if server.context is None:
            if self.headers.get('Authorization') or not server.pairing.installer(self.path):
                return self.respond(404)
            return self.respond(200, (server.pairing.root / APK).read_bytes(),
                                'application/vnd.android.package-archive')
        span = REPORTS.get(self.path)
        if not span:
            return self.respond(404)
        key = self.credential()
        if not key or not server.pairing.paired(key):
            return self.respond(401)
        try:
            raw, compressed = server.reports.fetch(span)
        except Exception:
            return self.respond(503)
        if 'gzip' in self.headers.get('Accept-Encoding', '').lower():
            return self.respond(200, compressed, zipped=True)
        return self.respond(200, raw)

    def do_HEAD(self):
        if self.server.context is None:
            return self.do_GET()
        self.respond(405)

    def do_POST(self):
        if not self.server.context or self.path != '/pair':
            return self.respond(404)
        key = self.credential()
        if not key or self.headers.get_all('Content-Length') != ['10']:
            return self.respond(400)
        pin = self.rfile.read(10)
        if not re.fullmatch(rb'[0-9]{10}', pin):
            return self.respond(400)
        code = self.server.pairing.pair(pin, key)
        self.respond(code, b'{"paired":true}' if code == 200 else b'')


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, subnet, pairing, context=None, reports=None):
        self.network = subnet
        self.pairing = pairing
        self.context = context
        self.reports = reports
        self.slots = threading.BoundedSemaphore(6)
        super().__init__(address, Handler)

    def verify_request(self, request, address):
        ip = ipaddress.ip_address(address[0])
        # Mac self-checks originate on loopback and use this same TLS listener.
        return (ip in self.network or ip.is_loopback) and self.slots.acquire(False)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def finish_request(self, request, address):
        request.settimeout(8)
        if self.context:
            with self.context.wrap_socket(request, server_side=True) as secure:
                super().finish_request(secure, address)
        else:
            super().finish_request(request, address)

    def handle_error(self, request, client_address):
        # Suppress unsolicited client packets, peer addresses and pairing URLs.
        pass


def tls_context(root):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(root / 'server.pem', root / 'server.key')
    return context


def run():
    """The login service initiates outbound connections only."""
    os.umask(0o077)
    sys.path.insert(0, str(BASE / 'app-0.7'))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import outbound
    outbound.run()


if __name__ == '__main__':
    run()
