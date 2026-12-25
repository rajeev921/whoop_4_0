"""WHOOP 4.0 community wire formats. Offsets below include the AA header."""
import struct
import math
import zlib
from ble_recorder import HR_MEASUREMENT as HR, BATTERY, parse_hr

SERVICE, WRITE, RESPONSE, EVENT, DATA = [
    f"6108000{i}-8d6d-82b8-614a-1c8cb0f8dcc6" for i in range(1, 6)
]
NOTIFY = (RESPONSE, EVENT, DATA)
CONTROL = {7: b'\0', 11: b'\0', 34: b'\0', 26: b'\0', 35: b'\0', 22: b'\0', 3: b'\1', 63: b'\1'}


# The strap numbers history pages 0..PAGES-1 and then restarts at page 0 with
# the next wrap number. Compare positions only as wrap * PAGES + page.
PAGES = 131072


def absolute(value, wrap):
    """Read a saved position. Values below PAGES are pages of the enrolled wrap."""
    return value if value >= wrap * PAGES else wrap * PAGES + value


def stored(position, wrap):
    """Keep the original page form for the enrolled wrap, absolute after it."""
    page = position - wrap * PAGES
    return page if 0 <= page < PAGES else position


def record_step(previous, raw):
    """1 for the next saved record, another number for a proven break, else 0.

    Layout 24 counts records. Layout 25 counts ticks of 31504/32768 s in 16
    bits and is written in bursts of 40, one every 1240 ticks. The strap can
    start a burst early or write its last one again, so two can share a batch.
    Its own clock must agree. While it logs nothing the ticks stand still.
    """
    index, seconds = (struct.unpack_from('<I', raw, at)[0] - struct.unpack_from('<I', previous, at)[0]
                      for at in (7, 11))
    if index == 1:
        return 1
    if raw[5] != 25 or max(struct.unpack_from('<I', b, 7)[0] for b in (previous, raw)) > 0xffff:
        return 0
    ticks = index & 0xffff
    if seconds < 0:
        ticks -= 0x10000
        return ticks if ticks > -40 and abs(ticks * 31504 / 32768 - seconds) <= 1 else 0
    return ticks if ticks and seconds >= ticks * 31504 / 32768 - 1 else 0


def marker_span(raw, wrap):
    """Absolute ends of a phone batch from its proof marker, or None.

    The phone writes the start in stored() form. The strap's own end holds a
    page and the wrap of its newest page, which can be one more than the wrap
    of a batch still waiting behind the restart. It only checks the result.
    """
    first = int.from_bytes(raw[:4], 'little')
    page = int.from_bytes(raw[25:29], 'little')
    newest = int.from_bytes(raw[29:33], 'little')
    start = absolute(first, wrap)
    if page >= PAGES or stored(start, wrap) != first:
        return None
    stop = start + (page - start) % PAGES
    return (start, stop) if newest - stop // PAGES in (0, 1) else None


def span(start, stop, wrap):
    """Absolute ends of a saved batch row, which keeps the wrap of its stop."""
    end = wrap * PAGES + stop
    return end - (stop - start) % PAGES, end


def _build_crc8_table():
    table = []
    for i in range(256):
        v = i
        for _ in range(8):
            v = ((v << 1) ^ (7 if v & 128 else 0)) & 255
        table.append(v)
    return tuple(table)


_CRC8 = _build_crc8_table()


def crc8(data):
    value = 0
    table = _CRC8
    for byte in data:
        value = table[value ^ byte]
    return value


def frame(body):
    size = struct.pack('<H', len(body) + 4)
    return b'\xaa' + size + bytes([crc8(size)]) + body + struct.pack('<I', zlib.crc32(body))


def command(code, seq=0, arg=None):
    if code == 23:
        if not arg or len(arg) != 9 or arg[0] != 1:
            raise ValueError('bad history receipt')
    elif code in (3, 63) and arg in (b'\1', b'\0'):
        pass
    elif code in CONTROL and arg is None:
        arg = CONTROL[code]
    else:
        raise ValueError('unsupported command')
    return frame(bytes([35, seq & 255, code]) + arg)


class Stream:
    """One buffer per GATT characteristic. Never split on an in-payload AA."""
    def __init__(self):
        self.buf = bytearray()
        self.errors = 0
        self.tail_bytes = 0

    def feed(self, chunk):
        self.buf.extend(chunk)
        frames = []
        buf = self.buf
        table = _CRC8
        while len(buf) >= 4:
            if buf[0] != 170:
                pos = buf.find(170, 1)
                skip = len(buf) if pos < 0 else pos
                self.errors += skip
                del buf[:skip]
                continue
            n = buf[1] | (buf[2] << 8)
            if not 7 <= n <= 8192 or table[table[buf[1]] ^ buf[2]] != buf[3]:
                self.errors += 1
                del buf[0]
                continue
            if len(buf) < n + 4:
                break
            b = bytes(buf[:n + 4])
            del buf[:n + 4]
            if zlib.crc32(b[4:n]) != int.from_bytes(b[n:], 'little'):
                self.errors += 1
                continue
            # 41.17.4.0 sends 7 x 244 + 228 bytes for both R10 and R11.
            # Only discard the observed trailer after both CRCs succeed.
            if (len(chunk) == 228 and len(b) + len(buf) == 1936
                    and (b[4:6], len(b)) in ((bytes([43,10]),1928),(bytes([43,11]),1932))
                    and not (buf[0] == 170
                             and 7 <= (buf[1] | (buf[2] << 8)) <= 8192
                             and table[table[buf[1]] ^ buf[2]] == buf[3])):
                self.tail_bytes += len(buf)
                buf.clear()
            frames.append(b)
        return frames


def get_rr(b, pos, cap=4):
    n = b[pos]
    if n > cap or pos + 1 + 2*n > len(b) - 4:
        raise ValueError('unexpected interval count')
    return [v for v in struct.unpack_from(f'<{n}H', b, pos+1) if v]


def metrics(channel, b, *, wave=True):
    """Return kind, optional sensor epoch, numeric series and optional waveform."""
    if channel == HR:
        s = parse_hr(b)
        values = {'hr': s.bpm or None, 'contact': int(s.contact) if s.contact is not None else None,
                  'energy': s.energy_kj, 'rr': [t * 1000 / 1024 for t in s.rr_ticks if t]}
        return 'standard', None, values, {}
    if channel == BATTERY:
        if len(b) != 1 or b[0] > 100:
            raise ValueError('invalid battery level')
        return 'battery', None, {'battery': b[0]}, {}
    typ, version, op = b[4:7]
    size = len(b) - 11
    if channel == RESPONSE and typ == 36 and op == 26 and len(b) >= 15:
        level = struct.unpack_from('<H', b, 9)[0]
        if level <= 1000:
            return 'vendor-battery', None, {'vendor_battery': level/10}, {}
    if typ == 47 and version == 25 and len(b) == 84:
        stamp = struct.unpack_from('<I', b, 11)[0]
        gravity = dict(zip(('gx', 'gy', 'gz'), (v/16384 for v in struct.unpack_from('<3h', b, 73))))
        return 'history', stamp, gravity, {}
    if typ == 47 and version in (5, 7, 9) and size >= 16:
        stamp = struct.unpack_from('<I', b, 11)[0]
        return 'history', stamp, {'hr': b[21] or None, 'rr': get_rr(b, 22)}, {}
    if typ == 47 and version in (12, 24) and len(b) == 104:
        stamp = struct.unpack_from('<I', b, 11)[0]
        v = {'hr': b[21] or None, 'rr': get_rr(b, 22), 'contact_raw': b[55], 'contact': 0 if b[55]==0 else None}
        for key, off in [('green',33), ('red_ir',35), ('red',68), ('ir',70), ('temp',72),
                         ('ambient',74), ('drive1',76), ('drive2',78), ('word80',80), ('word82',82)]:
            v[key] = struct.unpack_from('<H', b, off)[0]
        for name, pos in [('g', 40), ('g2', 56)]:
            for axis, val in zip('xyz', struct.unpack_from('<3f', b, pos)):
                if math.isfinite(val) and abs(val) <= 16:
                    v[name+axis] = round(val, 6)
        return 'history', stamp, v, {}
    if typ == 40 and len(b[4:-4]) in (20, 24):
        return 'realtime', None, {'hr': b[12] or None, 'rr': get_rr(b, 13),
                                  'sensor_sec':struct.unpack_from('<I', b, 6)[0],
                                  'subticks':struct.unpack_from('<H', b, 10)[0]}, {}
    if typ == 43 and size in (1917,1921):
        values={'sensor_sec':struct.unpack_from('<I', b, 11)[0],
                'subticks':struct.unpack_from('<H', b, 15)[0]}
        if version in (10, 11):
            values['record_index'] = struct.unpack_from('<I', b, 7)[0]
        if size == 1921:
            if version == 11 and b[19] == 4 and b[1294:1296] == bytes([2,200]):
                # The two fixed blocks can be active independently. Only
                # 50-sample blocks have a verified layout on 41.17.4.0.
                waves = {}
                for names, start, count in (('AB', 42, b[18]), ('CD', 1317, b[1293])):
                    for i, name in enumerate(names):
                        if count == 50:
                            raw_samples = struct.unpack_from('<50i', b, start + i*200)
                            values['span_' + name] = max(raw_samples) - min(raw_samples)
                            if wave:
                                waves[name] = list(raw_samples)
                        elif wave:
                            waves[name] = []
                if 'span_A' in values:
                    values['ppg_span'] = values['span_A']
                if wave:
                    waves['ppg'] = waves['A']
                return 'optical', None, values, waves
            # One candidate lane. Retain the unresolved byte of each 4-byte stride.
            pos=range(42,42+419*4,4)
            pp=[int.from_bytes(b[i:i+3],'little',signed=True) for i in pos]
            values['ppg_span']=max(pp)-min(pp)
            if not wave:
                return 'optical', None, values, {}
            aux=[b[i+3] for i in pos]
            return 'optical', None, values, {'ppg':pp, 'aux':aux}
        waves = {}
        if wave and version == 10 and b[1496:1498] == bytes([50,4]):
            waves['aux_1'] = list(struct.unpack_from('<50i', b, 1520))
            waves['aux_2'] = list(struct.unpack_from('<50i', b, 1720))
        if b[22]<=4:
            values['hr']=b[21] or None
            values['rr']=get_rr(b,22)
        else:
            values['invalid_pulse_header']=1
        gyro_sq = [0.0] * 100
        for key, offset in zip(('ax','ay','az','wx','wy','wz'), (89,289,489,692,892,1092)):
            scale = 1 / 4096 if key[0] == 'a' else 2000 / 32768
            counts = struct.unpack_from('<100h', b, offset)
            if wave:
                scaled = [round(x*scale, 7) for x in counts]
                waves[key+'_counts'] = list(counts)
                waves[key] = scaled
                values[key] = round(sum(scaled)/100, 5)
            else:
                values[key] = round(sum(counts) * scale / 100, 5)
            if key[0] == 'w':
                s2 = scale * scale
                for i, c in enumerate(counts):
                    gyro_sq[i] += c * c * s2
        values['w_rms'] = round(math.sqrt(sum(gyro_sq) / 100), 3)
        return 'motion', None, values, waves
    if typ == 49:
        return 'marker', None, {'marker': op}, {}
    if typ == 48:
        event = int.from_bytes(b[6:8], 'little') if len(b) >= 16 else op
        values = {'event': event}
        if channel == EVENT and event == 3 and len(b) == 40:
            # WHOOP 4 event 3, absolute offsets per NOOP PROTOCOL_TRANSPORT.
            soc, mv = struct.unpack_from('<H2xH', b, 17)
            if soc <= 1000 and 2500 <= mv <= 5000:
                values.update(strap_charge=soc / 10, voltage_mv=mv, charging=b[26] & 1)
        return 'event', None, values, {}
    return f'raw-{typ}-v{version}', None, {}, {}
