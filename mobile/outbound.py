"""One outgoing Pixel connection. Reports stay behind TLS and the app key."""
import ipaddress
import json
import re
import socket
import ssl
import time

if __package__:
    from . import bridge
else:
    import bridge

PORT = 28445
MAX_REPORT = 2 * 1024 * 1024
MAX_SYNC = 512 * 1024
SYNC = re.compile(rb'SYNC ([0-9a-f]{64}) ([1-9][0-9]{0,5})\n')
REQUEST = re.compile(rb'REPORT ([0-9a-f]{64}) (3600|21600|86400|604800) (-|[0-9]{10})\n')
ADDRESS = 'pixel-ip'
STATUS = 'pixel-status.json'


def service_name(root):
    der = ssl.PEM_cert_to_DER_cert((root / 'strap-ca.pem').read_text('ascii'))
    return 'StrapLab-' + bridge.digest(der)[:16]


def local_peer(text, config):
    """Only unicast addresses on our current private Wi-Fi interface."""
    if not text or not config:
        return None
    own, network = config
    try:
        addr = ipaddress.IPv4Address(text)
    except ValueError:
        return None
    if (str(addr) == own or addr not in network
            or addr in (network.network_address, network.broadcast_address)
            or not any(network.subnet_of(n) for n in bridge.NETWORKS)):
        return None
    return str(addr)


class Status:
    """Only fixed phases, counters and times. Never write URLs, keys or readings."""
    def __init__(self, root):
        self.path = root / STATUS
        self.phase = None
        self.delivered = None
        self.synced = None
        self.progress = {}

    def __call__(self, phase):
        now = int(time.time())
        if self.phase == phase and phase not in ('Report sent', 'Synced'):
            return
        if phase == 'Report sent':
            self.delivered = now
        if phase == 'Synced':
            if self.phase == phase and now - self.synced < 5:
                return
            self.synced = now
        self.phase = phase
        data = dict(phase=phase, changed=now, lastReport=self.delivered)
        if self.synced:
            data['lastSync'] = self.synced
            data.update(self.progress)
        bridge.atomic(self.path, json.dumps(data).encode())


def answer(line, pairing, read):
    fields = REQUEST.fullmatch(line)
    if not fields:
        return 400, b''
    key, span, code = fields.groups()
    if code != b'-':
        # A dropped first reply may leave the correct app key already enrolled.
        result = pairing.pair(code, key)
        if result != 200 and not (result == 403 and pairing.paired(key)):
            return result, b''
    elif not pairing.paired(key):
        return 401, b''
    try:
        payload = read(int(span))
        if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_REPORT:
            return 503, b''
        return 200, payload
    except Exception:
        return 503, b''


def exchange(line, stream, pairing, sent=None):
    match = SYNC.fullmatch(line)
    if not match or int(match[2]) > MAX_SYNC:
        return 400, b''
    if not pairing.paired(match[1]):
        return 401, b''
    size = int(match[2])
    body = stream.read(size)
    if len(body) != size:
        return 400, b''
    try:
        import pixel_sync
        request = json.loads(body.decode('utf-8'))
        if not isinstance(request, dict):
            return 400, b''
        used = request.pop('used', [])
        if not isinstance(used, list) or len(used) > 128 or any(
                not isinstance(s, str) or not re.fullmatch('[a-f0-9]{32}', s) for s in used):
            return 400, b''
        response = pixel_sync.sync(bridge.BASE, request)
        if sent is not None:
            # The next request carries the cursor committed by the Pixel.
            sent['progress'] = dict(phoneThrough=request['after'], macThrough=response['ack'])
        # A stale Drive check may delay cleanup. It must not delay local sync.
        try:
            data = json.loads((bridge.BASE/'Vault/status.json').read_bytes())
            if not (data['ok'] and 0 <= time.time()-data['checked'] < 3600
                    and data['through'] >= response['macVerified']):
                raise ValueError()
        except (OSError, KeyError, TypeError, ValueError):
            response['verified'] = response['macVerified'] = 0
        try:
            import pixel_drive
            slots = pixel_drive.offer(bridge.BASE, request['source'], used)
            if slots:
                signature = (request['source'], tuple(row[0] for row in slots['slots']))
                if sent is None or sent.get('grant') != signature:
                    response['drive'] = slots
                    if sent is not None:
                        sent['grant'] = signature
        except Exception:
            # The offline queue stays intact during an unavailable Drive session.
            pass
        payload = json.dumps(response, separators=(',', ':'), allow_nan=False).encode()
        if not 0 < len(payload) <= MAX_REPORT:
            return 503, b''
        return 200, payload
    except (ValueError, RecursionError):
        return 400, b''
    except Exception:
        # A failed commit or an unavailable archive must never issue an ACK.
        return 503, b''


def session(sock, context, pairing, read, status):
    # The Mac makes the TCP connection. The Pixel is still the TLS client
    # and verifies this Mac's dedicated certificate before sending anything.
    sock.settimeout(8)
    with context.wrap_socket(sock, server_side=True) as tls:
        tls.settimeout(150)
        status('Waiting for Pair Mac')
        sent = {}
        with tls.makefile('rb') as stream:
            while True:
                line = stream.readline(100)
                if not line:
                    return
                tls.settimeout(45)
                syncing = line.startswith(b'SYNC ')
                if syncing:
                    result, payload = exchange(line, stream, pairing, sent)
                else:
                    result, payload = answer(line, pairing, read)
                tls.sendall(f'{result} {len(payload)}\n'.encode('ascii') + payload)
                if syncing:
                    if result != 200:
                        status('Sync interrupted')
                        return
                    if isinstance(status, Status):
                        status.progress = sent['progress']
                    status('Synced')
                    continue
                if result == 200:
                    status('Report sent')
                    # Bound work from one client without slowing ordinary refreshes.
                    time.sleep(0.25)
                elif result == 503:
                    status('Report unavailable')
                    time.sleep(1)
                else:
                    status('Pairing required')
                    if result in (400, 429):
                        return
                    time.sleep(0.25)


def connect(peer, config, context, pairing, read, status):
    addr = local_peer(peer, config)
    if not addr:
        raise ValueError('No matching local peer')
    with socket.create_connection((addr, PORT), timeout=4, source_address=(config[0], 0)) as sock:
        session(sock, context, pairing, read, status)


def run():
    from discover import discover
    root = bridge.HOME
    status = Status(root)
    pairing = bridge.Pairing(root)
    context = bridge.tls_context(root)
    name = service_name(root)

    def report(span):
        return bridge.snapshot(bridge.BASE, span)

    while True:
        try:
            config = bridge.interface()
            if not config:
                status('Waiting for private Wi-Fi')
                time.sleep(5)
                continue
            if not pairing.client.exists() and not pairing.read():
                status('Open Pair Android on the Mac')
                time.sleep(4)
                continue
            status('Looking for the Pixel')
            peer = local_peer(discover(name, timeout=4.0), config)
            if not peer:
                try:
                    address = (root / ADDRESS).read_text('ascii').strip()
                except FileNotFoundError:
                    address = None
                peer = local_peer(address, config)
            if peer and bridge.interface() == config:
                status('Connecting to Pixel')
                connect(peer, config, context, pairing, report, status)
        except ssl.SSLError:
            status('TLS verification interrupted')
        except (OSError, ValueError):
            status('Connection interrupted')
        time.sleep(2)
