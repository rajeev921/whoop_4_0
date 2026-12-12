"""One explicit local action, bounded to the selected firmware and one connection."""
import struct
import threading
import time
import protocol as p


class Alarm:
    def __init__(self):
        self.lock = threading.Lock()
        self.status = 'No alarm requested here'
        self.action = None
        self.expected = None
        self.busy = False
        self.when = None
        self.code = None

    def request(self, data, now=None):
        now = time.time() if now is None else now
        if not isinstance(data, dict) or set(data) != {'action','when'}:
            raise ValueError('Bad request')
        action, when = data['action'], data['when']
        if action == 'set':
            if type(when) is not int or not now+60 <= when <= now+48*3600:
                raise ValueError('Choose an instant 1 minute to 48 hours ahead')
        elif action != 'disable' or when is not None:
            raise ValueError('Bad alarm action')
        with self.lock:
            if self.action:
                raise ValueError('Alarm request already pending')
            self.action, self.when = action, when
            self.expires = min(now+300, when-30) if when else now+300
            self.status = 'Waiting for an idle strap channel'
            self.code = 11

    def view(self):
        with self.lock:
            return dict(status=self.status, when=self.when, pending=bool(self.action))

    def finish(self, status):
        self.action = self.expected = self.code = None
        self.busy = False
        self.status = status

    def disconnected(self):
        with self.lock:
            if self.action:
                self.finish('Link interrupted · alarm state unknown')

    def poll(self, seq, now, available):
        with self.lock:
            if not self.action:
                return
            if now > self.expires:
                self.finish('Request expired · alarm unconfirmed')
                return
            if self.expected or not available:
                return
            code = self.code
            self.busy = True
            arg = b'\x00' if code == 11 else b'\x01'
            if code == 66:
                arg += struct.pack('<IHH', self.when, 0, 0)
            self.status = {11:'Checking strap time', 66:'Sending alarm', 67:'Checking readback',
                           69:'Disabling alarm'}[code]
            self.expected = (code, seq)
            self.expires = min(self.expires, now+12)
            return p.frame(bytes([35, seq, code])+arg)

    def receive(self, channel, raw, now):
        if channel == p.EVENT and raw[6:8] == bytes([57,0]):
            with self.lock:
                if not self.action and self.when and abs(now-self.when) < 120:
                    self.status = 'Strap reported alarm execution'
            return
        if channel != p.RESPONSE or len(raw) < 13 or raw[4] != 36:
            return
        with self.lock:
            if self.expected != (raw[6], raw[7]):
                return
            code, _ = self.expected
            self.expected = None
            if raw[8] != 1 or now > self.expires:
                self.finish('Command declined or late · alarm unconfirmed')
                return
            body = raw[9:-4]
            if code == 11:
                if len(body) != 11 or abs(struct.unpack_from('<I',body)[0]-now) > 5:
                    self.finish('Strap clock mismatch · no change sent')
                    return
                self.code = 66 if self.action == 'set' else 69
            elif code == 66:
                self.code = 67
            elif code == 69:
                self.finish('Disable acknowledged · check the strap')
            elif code == 67:
                target = struct.pack('<I', self.when)
                if body[:4] == target or body[:5] == b'\x01'+target:
                    self.finish('Wake time read back · vibration unverified')
                else:
                    self.finish('Set acknowledged · wake time unconfirmed')
