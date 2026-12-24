"""One outgoing Pixel connection. Reports stay behind TLS and the app key."""
import gzip
import io
import ipaddress
import math
import json
import re
import socket
import ssl
import threading
import time
import zlib

if __package__:
    from . import bridge
else:
    import bridge

PORT = 28445
MAX_REPORT = 2 * 1024 * 1024
MAX_SYNC = 512 * 1024
WORKOUT_OFFER = 600
SYNC = re.compile(rb'SYNC(Z)? ([0-9a-f]{64}) ([1-9][0-9]{0,5})\n')
REQUEST = re.compile(rb'REPORT(Z)? ([0-9a-f]{64}) (300|3600|21600|86400|604800) (-|[0-9]{10})\n')
ADDRESS = 'pixel-ip'
STATUS = 'pixel-status.json'
WATCHING = 30  # longer than one chart request may wait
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


class ReportPending(Exception):
    """The authenticated client can poll again on the same connection."""


class DeferredReports:
    """One reader per bridge. Only the session thread calls this object.

    The BLE lease and frame exchange use the same TLS connection as reports.
    A cold SQLite scan must never hold that connection for the whole scan.
    Keep at most one outstanding read, including across reconnects.
    """
    def __init__(self, read, wait=.35):
        self.read = read
        self.wait = wait
        self.ready = None

    def _render(self, span, ready):
        try:
            self.result = self.read(span)
        except Exception:
            self.result = None
        finally:
            self.completed = time.monotonic()
            ready.set()

    def __call__(self, span):
        if self.ready is not None and self.ready.is_set():
            if self.span != span or time.monotonic() - self.completed > 4:
                self.ready = None
        if self.ready is None:
            self.span = span
            self.ready = threading.Event()
            threading.Thread(target=self._render, args=(span, self.ready), daemon=True).start()
        if not self.ready.wait(self.wait):
            raise ReportPending()
        self.ready = None
        if self.span != span:
            raise ReportPending()
        return self.result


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
    except ReportPending:
        # Internal signal only. Send the existing retryable 503 on the wire
        # so previously installed Pixels also keep their pairing and session.
        return 202, b''
    except Exception:
        return 503, b''


def checked_nights(values, since, now):
    """Fixed schema for the local comparison. Never feed this into the recorder."""
    from datetime import date

    def number(value, lower, upper):
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError('Bad comparison value')
        return value

    if not isinstance(values, list) or len(values) not in (4, 6) or type(values[3]) is not bool:
        raise ValueError('Bad phone check')
    check = dict(build=number(values[0], 23, 100000), radio=number(values[1], 0, 10),
                 retry=number(values[2], 0, 900), received=now, days=[])
    if len(values) == 4:
        return check
    check['asOf'] = number(values[4], now-900, now+120)
    # From build 46, scores compare 21 earlier nights and sleep includes naps.
    nights, sleep = (21, 1440) if check['build'] >= 46 else (7, 840)
    if not isinstance(values[5], list) or len(values[5]) > 8:
        raise ValueError('Invalid day list')
    previous = ''
    for row in values[5]:
        lengths = (9, 12, 13) if check['build'] >= 34 else (9, 12) if check['build'] >= 24 else (9,)
        if not isinstance(row, list) or len(row) not in lengths:
            raise ValueError('Invalid day')
        day, start, end, rest, score, eligible, provisional, baseline, motion = row[:9]
        if (not isinstance(day, str) or date.fromisoformat(day).isoformat() != day
                or day <= previous or type(eligible) is not bool or type(provisional) is not bool):
            raise ValueError('Invalid date or flags')
        previous = day
        if start is not None:
            number(start, max((since+999)//1000, now-10*86400), check['asOf'])
            number(end, start+1, min(start+14*3600, check['asOf']))
            number(rest, 0, (end-start)//60)
        elif any(v is not None for v in (end, rest, score)) or eligible:
            raise ValueError('Invalid empty rest')
        if score is not None:
            number(score, 0, 100)
            if not eligible or provisional:
                raise ValueError('Invalid score')
        check['days'].append(dict(date=day, start=start, end=end, restMin=rest,
                                  eligible=eligible, provisional=provisional, recovery=score,
                                  baselineNights=number(baseline, 0, max(nights, 14)),
                                  macMotionMin=number(motion, 0, 840)))
        if eligible and (provisional or rest is None or rest < 180):
            raise ValueError('Invalid qualifying interval')
        if score is not None:
            number(baseline, 3, nights)
        if len(row) >= 12:
            following, periods, x = row[9:12]
            number(baseline, 0, nights)
            expected = baseline + int(eligible)
            number(following, max(0, expected-1), min(expected, nights))
            number(periods, 0 if start is None else 1, 0 if start is None else 12)
            if periods > 1 and (periods < 3 or rest < periods*60):
                raise ValueError('Invalid rest periods')
            if ((score is not None) != (eligible and baseline >= 3)
                    or not isinstance(x, list) or len(x) != (8 if score is not None else 0)):
                raise ValueError('Incomplete phone recovery')
            if x:
                limits = (3, 3, 3, 3, 5000, 240, 100, sleep)
                if any(type(n) not in (int, float) or not -limit <= n <= limit
                       for n, limit in zip(x, limits)):
                    raise ValueError('Invalid changes')
                # Same evaluation order and half-up rounding as PixelWellness.recover.
                change = (x[0] - x[1] - x[2]) / 3
                value = max(0, min(100, 50 + 14 * change + 5 * x[3]))
                if math.floor(value + .5) != score:
                    raise ValueError('Phone score does not match components')
            check['days'][-1].update(nextBaselineNights=following, periods=periods, inputs=x)
        if len(row) == 13:
            # Local display only. Never add a secondary interval to the
            # primary rest used for recovery or the long-lived score index.
            if not isinstance(row[12], list) or len(row[12]) > 96:
                raise ValueError('Invalid rest list')
            extra = []
            earliest = max((since+999)//1000, now-10*86400)
            for span in row[12]:
                if not isinstance(span, list) or len(span) != 3:
                    raise ValueError('Invalid additional rest')
                a = number(span[0], earliest, check['asOf'])
                b = number(span[1], a+60, min(a+14*3600, check['asOf']))
                minutes = number(span[2], 1, (b-a)//60)
                if start is not None and a < end and start < b:
                    raise ValueError('Rest overlaps main interval')
                earliest = b
                extra.append(dict(start=a, end=b, restMin=minutes))
            check['days'][-1]['episodes'] = extra
    intervals = sorted((p['start'], p['end']) for day in check['days'] if 'episodes' in day
                       for p in [day, *day['episodes']] if p['start'] is not None)
    if any(left[1] > right[0] for left, right in zip(intervals, intervals[1:])):
        raise ValueError('Overlapping rest dates')
    if len(json.dumps(check['days'], separators=(',', ':'))) > 40000:
        raise ValueError('Rest comparison too large')
    return check


class MotionSummary:
    """One bounded background read. Never queue archive decoding on the lease socket."""
    def __init__(self, base, since, days=9):
        self.since = since
        self.days = days
        self.result = None
        self.worker = threading.Thread(target=self.read, args=(base,), daemon=True)
        self.worker.start()

    def read(self, base):
        from contextlib import closing
        import math
        import archive
        import coach
        try:
            with closing(archive.readonly(base/'strap.sqlite')) as db:
                db.execute('BEGIN')
                start = float((base/'collection-start').read_text())
                pin = (base/'selected-whoop.sha256').read_text().strip()
                if (not pin or pin == 'demo' or self.since != math.ceil(start*1000)
                        or db.execute("SELECT v FROM meta WHERE k='device'").fetchone() != (pin,)
                        or float(db.execute("SELECT v FROM meta WHERE k='collect_since'").fetchone()[0]) != start):
                    return
                hi = int(time.time()//300)*300
                lo = max((self.since+299999)//300000*300, hi-self.days*86400)
                self.result = [[r['t'], r['phoneMotion'], r['phoneMoving']]
                               for r in coach.blocks(db, lo, hi) if r['phoneMotion'] >= 120]
        except Exception:
            # Retry later. This optional read must never interrupt the link.
            return


def compare_phone(pairing, sent, payload, response, source):
    if response.get('v') != 1 or not response.get('since'):
        return
    response['phoneCheck'] = 1
    response['recoveryModel'] = 1
    response['restModel'] = 1
    if sent is None or payload is None:
        return
    now = int(time.time())
    since = response['since']
    data = checked_nights(payload, since, now)
    data['paired'] = pairing.client.stat().st_mtime_ns
    data['since'] = since
    scope = (source, data['paired'], since)
    if sent.get('scope') != scope:
        sent['scope'] = scope
        sent.pop('movement', None)
    # Keep compact daily decisions as they roll off the eight-day comparison.
    # A heartbeat after reconnect cannot erase nights or restamp old estimates.
    path = pairing.root/'night-comparison.json'
    previous = {}
    if path.is_file() and path.stat().st_size <= 65536:
        try:
            old = json.loads(path.read_bytes())
            if (isinstance(old, dict) and old.get('paired') == data['paired']
                    and old.get('since') == since and old.get('sourceKey') in (None, bridge.digest(source.encode()))):
                previous = old
        except (OSError, ValueError):
            pass
    data['sourceKey'] = bridge.digest(source.encode())
    if previous.get('asOf', 0) > data.get('asOf', 0):
        data.update(asOf=previous['asOf'], days=previous['days'])
    archive = previous.get('scores', {})
    for row in previous.get('days', []) + data['days']:
        if row.get('start') and not row.get('provisional'):
            archive[row['date']] = {k: row[k] for k in ('end','recovery','eligible','baselineNights','restMin')}
        else:
            archive.pop(row['date'], None)
    data['scores'] = {key: archive[key] for key in sorted(archive)[-90:]
                      if now-91*86400 < archive[key]['end'] <= now+120}
    bridge.atomic(path, json.dumps(data, separators=(',', ':'), allow_nan=False).encode())
    if not payload[3]:
        sent.pop('movement', None)
        return
    job = sent.get('movement')
    if job is None:
        sent['movement'] = MotionSummary(bridge.BASE, since, 16 if data['build'] >= 24 else 9)
    elif not job.worker.is_alive():
        if job.result is not None:
            response['movement'] = job.result
        sent.pop('movement', None)


def power_summary(payload, now, since=0):
    """Keep up to seven lock totals. Only clean locks enter the comparison."""
    def numbers(row, size):
        return (type(row) is list and len(row) == size
                and all(type(v) is int and -1 <= v < 2**53 for v in row))

    if not isinstance(payload, list) or len(payload) != 4:
        raise ValueError('Invalid power summary')
    build, elapsed, counts, locks = payload
    if (not numbers([build, elapsed], 2) or not 28 <= build <= 65535 or elapsed < 0
            or not numbers(counts, 6) or min(counts) < 0
            or not isinstance(locks, list) or len(locks) > 7):
        raise ValueError('Invalid power counters')
    drops, timeouts, armed, trials, restored, failed = counts
    if not (timeouts <= drops and restored + failed <= trials <= armed <= drops):
        raise ValueError('Inconsistent retry counters')
    groups = {1: [], 2: []}
    intervals = []
    seen = set()
    for row in locks:
        detailed = build >= 31 and numbers(row, 8)
        if not detailed and not numbers(row, 5):
            raise ValueError('Invalid lock')
        end, ms, points, micro, group = row[:5]
        if (not 0 < end <= now + 120 or end in seen or not 900_000 <= ms <= 31*86400_000
                or not 0 <= points <= 100 or not -1 <= micro <= 50_000_000
                or group not in (0, 1, 2, 3) or (group and ms < 3600_000)):
            raise ValueError('Invalid locked interval')
        seen.add(end)
        # A previous build sent measured drops even when it could not qualify
        # the lock. Group zero alone doesn't say if it was a checkpoint.
        state, reason, sync = (2 if group else 0), (7 if group == 3 else 0), group
        if detailed:
            # state: 1 checkpoint/interrupted, 2 complete. Sync is independent
            # of sensor continuity. Reason codes mirror PhoneDrain.
            state, reason, sync = row[5:]
            if (state not in (1, 2) or not 0 <= reason <= 8 or not 0 <= sync <= 3
                    or (state == 1) != (reason == 8)
                    or (group in (1, 2)) != (reason == 0)
                    or (group == 3) != (reason == 7)
                    or (group and group != sync)):
                raise ValueError('Inconsistent lock classification')
        # The end time on the wire is rounded down to whole seconds.
        if (end + 1)*1000 - ms <= since:
            continue
        intervals.append(dict(end=end, durationMs=ms, points=points,
                              percentPerHour=points*3600000/ms,
                              mahPerHour=micro*3600/ms if micro >= 0 else None,
                              group=group, state=state, reason=reason, sync=sync))
        if group in groups:
            groups[group].append((ms, points, micro))

    def rates(rows):
        duration = sum(r[0] for r in rows)
        charge = [r for r in rows if r[2] >= 0]
        charge_ms = sum(r[0] for r in charge)
        return dict(locks=len(rows), durationMs=duration, chargeLocks=len(charge),
                    percentPerHour=sum(r[1] for r in rows)*3600000/duration if duration else None,
                    mahPerHour=sum(r[2] for r in charge)*3600/charge_ms if charge_ms else None)

    return dict(build=build, received=now, elapsedMs=elapsed, disconnects=drops, timeouts=timeouts,
                armed=armed, trials=trials, recovered=restored, failed=failed,
                intervals=sorted(intervals, key=lambda x: x['end'], reverse=True),
                excluded=len(intervals)-len(groups[1])-len(groups[2]),
                regularSync=rates(groups[1]), noSync=rates(groups[2]))


def paired_power(pairing, payload, response, source):
    """Local opt-in for one pairing, recording boundary and Pixel source."""
    grant = pairing.root / 'power-consent.json'
    if (response.get('v') != 1 or not response.get('since') or not grant.is_file()
            or grant.is_symlink() or grant.stat().st_mode & 0o077 or grant.stat().st_size > 512):
        return
    scope = dict(paired=pairing.client.stat().st_mtime_ns, since=response['since'],
                 sourceKey=bridge.digest(source.encode()))
    if json.loads(grant.read_bytes()) != scope:
        return
    response['powerCheck'] = 1
    response['powerDetails'] = 1
    if payload is not None:
        summary = power_summary(payload, int(time.time()), scope['since'])
        bridge.atomic(pairing.root/'pixel-power.json',
                      json.dumps(dict(scope=scope, **summary), allow_nan=False).encode())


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
        check = request.pop('phoneCheck', None)
        power = request.pop('powerCheck', None)
        used = request.pop('used', [])
        workouts = request.pop('workouts', None)
        autonomous = request.pop('ownDrive', None)
        if autonomous is not None and type(autonomous) is not bool:
            return 400, b''
        # Optional local diagnostics only. A Pixel report never establishes
        # eligibility for pruning or changes the archive/replication cursors.
        storage = storage_report(request.pop('storage')) if 'storage' in request else None
        if not isinstance(used, list) or len(used) > 128 or any(
                not isinstance(s, str) or not re.fullmatch('[a-f0-9]{32}', s) for s in used):
            return 400, b''
        response = pixel_sync.sync(bridge.BASE, request)
        try:
            paired_power(pairing, power, response, request['source'])
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            pass  # An optional diagnostic failure must never block replication.
        try:
            compare_phone(pairing, sent, check, response, request['source'])
        except Exception:
            # Malformed optional telemetry or unavailable cache cannot delay ACKs.
            pass
        if sent is not None:
            # The next request carries the cursor committed by the Pixel.
            sent['progress'] = dict(phoneThrough=request['after'], macThrough=response['ack'])
            if storage is not None:
                sent['progress']['pixelStorage'] = storage
        # A refused or lost workout part stops the phone's copy until the Mac
        # names its last change again. A failure here never holds back an ACK.
        clock = time.monotonic()
        if workouts is not None or sent is None or clock - sent.get('workouts', -math.inf) >= WORKOUT_OFFER:
            if sent is not None:
                sent['workouts'] = clock
            try:
                response['workouts'] = pixel_sync.workouts(bridge.BASE, request['source'], workouts)
            except Exception:
                pass
        response['watching'] = watching(bridge.BASE)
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
            slots = pixel_drive.offer(bridge.BASE, request['source'], used, autonomous=autonomous)
            if slots:
                if used:
                    # Confirm only after the grant cache committed. Replica
                    # success alone says nothing about consumed upload links.
                    response['usedAccepted'] = True
                # Spending a single-use link cannot add a phone capability.
                # Send the pool only for a new connection, source or link.
                signature = (request['source'], frozenset(row[0] for row in slots['slots']),
                             slots.get('ownerStamp'), json.dumps(slots.get('access')))
                previous = sent.get('grant') if sent is not None else None
                if (previous is None or previous[0] != signature[0]
                        or previous[2:] != signature[2:] or not signature[1].issubset(previous[1])):
                    response['drive'] = dict(slots, storageReport=True, uploadReport=True)
                    if sent is not None:
                        sent['grant'] = signature
        except Exception:
            # The offline queue stays intact during an unavailable Drive session.
            pass
        payload = json.dumps(response, separators=(',', ':'), allow_nan=False).encode()
        if len(payload) > MAX_REPORT and response.pop('workouts', None):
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


def watching(base):
    """True while a dashboard on this Mac asks for live charts."""
    try:
        return -5 <= time.time() - (base/'watching').stat().st_mtime < WATCHING
    except OSError:
        return False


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
                wire_status = 503 if result == 202 else result
                tls.sendall(f'{wire_status} {len(payload)}\n'.encode('ascii') + payload)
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
                elif result == 202:
                    status('Preparing report')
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
    reports = DeferredReports(bridge.Reports(reader, ttl=4).fetch)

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
                connect(peer, config, context, pairing, reports, status)
        except ssl.SSLError:
            status('TLS verification interrupted')
        except (OSError, ValueError):
            status('Connection interrupted')
        time.sleep(2)
