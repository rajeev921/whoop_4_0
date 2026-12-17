"""One outgoing Pixel connection. Reports stay behind TLS and the app key."""
import gzip
import io
import ipaddress
import json
import re
import socket
import ssl
import time
import zlib

if __package__:
    from . import bridge
else:
    import bridge

PORT = 28445
MAX_REPORT = 2 * 1024 * 1024
MAX_SYNC = 512 * 1024
SYNC = re.compile(rb'SYNC(Z)? ([0-9a-f]{64}) ([1-9][0-9]{0,5})\n')
REQUEST = re.compile(rb'REPORT(Z)? ([0-9a-f]{64}) (300|3600|21600|86400|604800) (-|[0-9]{10})\n')
ADDRESS = 'pixel-ip'
STATUS = 'pixel-status.json'
STORAGE_FIELDS = ('rawFrames', 'removed', 'checked', 'uploaded', 'uploadedAt')
UPLOAD_FIELDS = STORAGE_FIELDS + ('attemptedAt', 'http', 'reason', 'retryAt')
MAX_EPOCH_SECOND = 253402300799  # End of UTC year 9999.


def storage_report(values):
    """Only numeric diagnostics may leave the sync request for local status."""
    if (not isinstance(values, list)
            or len(values) not in (len(STORAGE_FIELDS), len(UPLOAD_FIELDS))
            or any(type(v) is not int or not 0 <= v < 2**53 for v in values)):
        raise ValueError('Invalid storage counters')
    fields = STORAGE_FIELDS if len(values) == len(STORAGE_FIELDS) else UPLOAD_FIELDS
    report = dict(zip(fields, values))
    if 'http' in report and (
            report['http'] > 599 or report['reason'] > 12
            or report['attemptedAt'] > MAX_EPOCH_SECOND or report['retryAt'] > MAX_EPOCH_SECOND):
        raise ValueError('Invalid upload diagnostics')
    return report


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
    zipped, key, span, code = fields.groups()
    if code != b'-':
        # A dropped first reply may leave the correct app key already enrolled.
        result = pairing.pair(code, key)
        if result != 200 and not (result == 403 and pairing.paired(key)):
            return result, b''
    elif not pairing.paired(key):
        return 401, b''
    try:
        raw = read(int(span))
        if isinstance(raw, tuple) and len(raw) == 2:
            if not isinstance(raw[0], bytes) or not 0 < len(raw[0]) <= MAX_REPORT:
                return 503, b''
            payload = raw[1] if zipped else raw[0]
        elif zipped:
            if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_REPORT:
                return 503, b''
            payload = gzip.compress(raw, compresslevel=3)
        else:
            payload = raw
        if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_REPORT:
            return 503, b''
        return 200, payload
    except Exception:
        return 503, b''


def exchange(line, stream, pairing, sent=None):
    match = SYNC.fullmatch(line)
    if not match or int(match[3]) > MAX_SYNC:
        return 400, b''
    zipped = bool(match[1])
    if not pairing.paired(match[2]):
        return 401, b''
    size = int(match[3])
    body = stream.read(size)
    if len(body) != size:
        return 400, b''
    if zipped:
        # Bound decoded bytes across all gzip members, including at the exact limit.
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(body), mode='rb') as source:
                body = source.read(MAX_SYNC + 1)
        except (gzip.BadGzipFile, EOFError, zlib.error):
            return 400, b''
        if len(body) > MAX_SYNC:
            return 400, b''
    try:
        import pixel_sync
        request = json.loads(body.decode('utf-8'))
        if not isinstance(request, dict):
            return 400, b''
        used = request.pop('used', [])
        # Optional local diagnostics only. A Pixel report never establishes
        # eligibility for pruning or changes the archive/replication cursors.
        storage = storage_report(request.pop('storage')) if 'storage' in request else None
        if not isinstance(used, list) or len(used) > 128 or any(
                not isinstance(s, str) or not re.fullmatch('[a-f0-9]{32}', s) for s in used):
            return 400, b''
        response = pixel_sync.sync(bridge.BASE, request)
        if sent is not None:
            # The next request carries the cursor committed by the Pixel.
            sent['progress'] = dict(phoneThrough=request['after'], macThrough=response['ack'])
            if storage is not None:
                sent['progress']['pixelStorage'] = storage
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
                if used:
                    # Confirm only after the grant cache committed. Replica
                    # success alone says nothing about consumed upload links.
                    response['usedAccepted'] = True
                # Spending a single-use link cannot add a phone capability.
                # Send the pool only for a new connection, source or link.
                signature = (request['source'], frozenset(row[0] for row in slots['slots']))
                previous = sent.get('grant') if sent is not None else None
                if (previous is None or previous[0] != signature[0]
                        or not signature[1].issubset(previous[1])):
                    response['drive'] = dict(slots, storageReport=True, uploadReport=True)
                    if sent is not None:
                        sent['grant'] = signature
        except Exception:
            # The offline queue stays intact during an unavailable Drive session.
            pass
        payload = json.dumps(response, separators=(',', ':'), allow_nan=False).encode()
        if len(payload) > MAX_REPORT:
            return 503, b''
        if zipped:
            payload = gzip.compress(payload, compresslevel=3)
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
                syncing = line.startswith((b'SYNC ', b'SYNCZ '))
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
                    time.sleep(0.05)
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
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        session(sock, context, pairing, read, status)


def run():
    from discover import discover
    root = bridge.HOME
    status = Status(root)
    pairing = bridge.Pairing(root)
    context = bridge.tls_context(root)
    name = service_name(root)
    reader = bridge.SnapshotReader(bridge.BASE)
    reports = bridge.Reports(reader, ttl=4)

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
            peer = local_peer(discover(name, timeout=4.0, config=config), config)
            if not peer:
                try:
                    address = (root / ADDRESS).read_text('ascii').strip()
                except FileNotFoundError:
                    address = None
                peer = local_peer(address, config)
            if peer:
                status('Connecting to Pixel')
                connect(peer, config, context, pairing, reports.fetch, status)
        except ssl.SSLError:
            status('TLS verification interrupted')
        except (OSError, ValueError):
            status('Connection interrupted')
        time.sleep(2)
