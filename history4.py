"""One-device, bounded WHOOP4 history recovery. No implicit enrollment."""
from contextlib import closing
import hashlib
import json
import struct
import time

import archive
import protocol as p


class Recovery:
    """An enrolled archive carries an immutable end limit and a pending receipt.

    Old samples never enter SQLite. An interruption is reconciled with a fresh
    range read. Only a separately opted-in archive can release verified new data.
    """
    def __init__(self, store, state, replay=None):
        self.store, self.state = store, state
        row = store.db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
        self.plan = json.loads(row[0]) if row and store.since else None
        self.active = bool(self.plan and self.plan['since'] == store.since
                           and not self.plan.get('finished'))
        self.expected = None
        self.replay = replay
        self.retry_at = None
        self.ready_at = 0
        self.command = 7
        self.deadline = 0
        self.started = False
        self.batch = []
        self.side = []
        self.end = None
        self.requested = False
        self.accepted = False
        if self.plan:
            self.report('Checking firmware' if self.active else 'Preview saved · receipts off')

    def report(self, message):
        self.state['historyStatus'] = message
        self.state['historyProgress'] = dict(cursor=self.plan['cursor'],
                                             limit=self.plan['limit'],
                                             cleared=self.plan['cleared'],
                                             backedUp=self.plan.get('backedUp',0))

    def save(self):
        with self.store.db:
            self.store.db.execute("UPDATE meta SET v=? WHERE k='history4'",
                                  (json.dumps(self.plan),))

    def pause(self, message):
        self.active = False
        self.batch.clear()
        self.side.clear()
        self.report('Paused · ' + message)
        transient = ('timeout','missing receipt confirmation','write unavailable',
                     'unexpected boundary','framing, fragment or queue loss')
        if message.startswith(transient):
            self.retry_at = time.monotonic() + 30
        elif message == 'end of transfer':
            self.retry_at = time.monotonic() + 300
            self.report('Waiting for next backfill')

    def receive(self, channel, b, received):
        if not self.active:
            return
        if channel == p.RESPONSE and b[4] == 36 and len(b) >= 13:
            # 41.17.4.0 reports origin 0 for 23 regardless of the request
            # sequence. Require its success AND an exact next START/END.
            if b[6] == 23 and self.requested and self.plan.get('pending'):
                if b[7:9] != bytes([0,1]) or self.accepted:
                    self.pause('unexpected receipt result')
                else:
                    self.accepted = True
            elif self.expected == (b[6], b[7]):
                self.reply(b[6], b[8], b[9:-4], received)
            return
        if channel != p.DATA or b[4] in (40, 43):
            return
        if b[4] in (48,50):
            if self.started and not self.end:
                if len(self.side) >= 128 or len(b) < 16 or (b[4]==50 and len(b)!=72):
                    self.pause('unrecognized historical event')
                    return
                self.side.append((b,received))
            return
        if b[4] == 49 and b[6] == 3 and not self.batch:
            self.pause('end of transfer')
        elif b[4] == 49 and b[6] == 1 and len(b) == 48 and not self.started and self.requested:
            self.started = True
        elif not self.started or self.end is not None:
            self.pause('unexpected boundary ' + str((b[4], b[6], len(b), len(self.batch))))
        elif (b[4] == 47 and (b[5], len(b)) in ((24, 104), (25, 84))
              and len(self.batch) < (128 if self.plan.get('backedUp') else 50)):
            self.batch.append((b, received))
        elif b[4] == 49 and b[6] == 2 and len(b) == 32:
            self.end = b[17:25]
        elif b[4] == 49 and b[6] == 3:
            self.pause('incomplete final batch')
        else:
            self.pause('unknown layout ' + str((b[4], b[5], len(b))))

    def reply(self, code, result, body, received):
        self.expected = None
        if code == 22 and result in (1, 2):
            self.report('Inspecting earlier history')
        elif result != 1:
            self.pause('command declined')
        elif code == 7 and len(body) == 71 and struct.unpack_from('<4I', body, 1) == (41,17,4,0):
            self.state['firmware'] = '41.17.4.0'
            self.command = 11
        elif code == 11 and len(body) == 11 and abs(struct.unpack_from('<I',body)[0]-received) <= 5:
            self.command = 34
        elif code == 34 and len(body) == 67:
            self.check_range(struct.unpack_from('<8I', body, 1))
        else:
            self.pause('firmware, clock or response mismatch')

    def check_range(self, positions):
        plan = self.plan
        _, _, head, cursor, wrap, pages, _, _ = positions
        if wrap != plan['wrap'] or pages != 131072 or not (
                0 < cursor <= head < pages and plan['limit'] <= head
                and (cursor <= plan['limit'] or plan.get('archive_after'))):
            self.pause('unexpected storage range')
            return
        pending = plan.get('pending')
        if pending and cursor == pending:
            self.confirm(cursor)
            self.save()
        elif cursor != plan['cursor']:
            self.pause('cursor did not match readback')
            return
        elif pending:
            # Previous write never reached the strap. Require a complete replay.
            plan.update(pending=None, pendingNew=0)
            self.save()
        self.state['strapStorage'] = dict(pages=pages, checked=time.time(),
                                          outstanding=head-cursor)
        if head == cursor:
            self.pause('end of transfer')
            return
        self.report('Inspecting history')
        if not self.requested:
            self.command = 22

    def confirm(self, cursor):
        plan = self.plan
        n = plan.pop('pendingCount',(cursor-plan['cursor'])*10)
        new = plan.pop('pendingNew',0)
        plan.update(cursor=cursor, pending=None, cleared=plan['cleared']+n-new,
                    backedUp=plan.get('backedUp',0)+new)
        self.accepted = False
        self.report('Saving new history' if new else 'Releasing pre-reset history')

    def verify_saved(self, recent, cursor):
        # The writer uses WAL and synchronous=FULL. Verify visibility and
        # exact bytes from a second connection before releasing anything.
        with closing(archive.readonly(self.store.path)) as db:
            row = db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
            if not row or json.loads(row[0]).get('pending') != cursor:
                return False
            for raw, _ in recent:
                if raw[4] in (48,50):
                    row = db.execute("SELECT raw,t FROM history_aux WHERE fingerprint=?",
                                     (hashlib.sha256(raw).digest(),)).fetchone()
                    if row != (raw,struct.unpack_from('<I',raw,8)[0]):
                        return False
                    continue
                row = db.execute("SELECT raw,t,kind FROM packets WHERE fingerprint=?",
                                 (hashlib.sha256(raw).digest(),)).fetchone()
                if row != (raw,struct.unpack_from('<I',raw,11)[0],'history'):
                    return False
        return True

    def recheck(self, previous):
        # Unusual page packing must repeat on a new range read. Store only an
        # in-memory digest. Event sequence bytes change on retransmission.
        digest = hashlib.sha256(self.end)
        for raw,_ in self.batch:
            digest.update(raw)
        for raw,_ in self.side:
            digest.update(raw[4:5]+raw[6:-4])
        check = (previous,digest.digest())
        if self.replay == check:
            self.replay = None
            return True
        # A first clean, complete but irregular transfer just needs another
        # independent read. Keep longer backoff for disagreement or link errors.
        delay = 3 if self.replay is None and self.plan.get('backedUp') else 30
        self.replay = check
        self.pause('rechecking variable batch')
        self.retry_at = time.monotonic() + delay
        return False

    def receipt(self):
        cursor, wrap = struct.unpack('<II', self.end)
        plan = self.plan
        previous = plan.get('pending') or plan['cursor']
        pages = cursor - previous
        # Page count describes log and event storage too. Mixed blocks need
        # not have a fixed number of sensor samples per page.
        old_mixed = (bool(self.side) and cursor <= plan['limit']
                     and not plan.get('backedUp'))
        # On this strap an event block can occupy 13 or 14 pages. A
        # pre-reset receipt cannot cover more pages than received frames.
        count = len(self.batch)
        maximum = count + len(self.side) if self.side else 5
        if count > 50:
            # Large current batches vary in size. Bound the page span and
            # verify consecutive sample IDs within each independent stream.
            # Never extend the old owner's or transition path.
            if not (plan.get('archive_after') and plan.get('backedUp')
                    and previous > plan['limit'] and 6 <= pages <= 14
                    and count <= pages * 10):
                self.pause('unrecognized large batch')
                return
            last = {}
            for raw, _ in self.batch:
                layout = raw[5]
                index = struct.unpack_from('<I', raw, 7)[0]
                if layout in last and index != last[layout] + 1:
                    self.pause('nonconsecutive history records')
                    return
                last[layout] = index
            maximum = 14
        if wrap != plan['wrap'] or not 1 <= pages <= maximum:
            self.pause(f'cursor jump {pages} pages, {len(self.batch)} samples, {len(self.side)} events')
            return None
        # Two independent previews gave identical 9-record v24 pages.
        # Always require a replay above 50 even when page packing matches.
        short_v24 = count == pages * 9 and all(b[5] == 24 for b,_ in self.batch)
        if count > 50 or (not old_mixed and count != pages * 10 and not short_v24):
            if not (count or self.side) or not self.recheck(previous):
                return None
        if plan.get('pending'):
            if not self.accepted:
                self.pause('missing receipt confirmation')
                return
            self.confirm(previous)
        if old_mixed:
            # Data-channel type 48 uses the event clock offset verified on
            # 58 live frames. Only free old event-only pages below the
            # pre-repair range limit. Never treat a log as a measurement.
            if any(not 0 < struct.unpack_from('<I', b, 8)[0] < self.store.since
                   for b,_ in self.side):
                self.pause('event outside verified old range')
                return
        recent = []
        if len(set(raw for raw,_ in self.batch)) != len(self.batch):
            self.pause('duplicate record in batch')
            return
        for raw, when in self.batch:
            stamp = struct.unpack_from('<I', raw, 11)[0]
            if stamp >= self.store.since:
                if cursor <= plan['limit'] or stamp > when + 5:
                    self.pause('time outside verified window')
                    return
                recent.append((raw, when))
            elif recent or plan.get('backedUp') or previous > plan['limit']:
                self.pause('clock moved before reset')
                return
        aux = []
        if cursor > plan['limit']:
            for raw, when in self.side:
                stamp = struct.unpack_from('<I',raw,8)[0]
                if self.store.since <= stamp <= when+5:
                    aux.append((raw,when))
                elif stamp >= self.store.since or previous > plan['limit']:
                    self.pause('event clock outside ownership window')
                    return
            # A log-only transfer cannot define a new ownership window.
            if not recent and not (aux and plan.get('backedUp')):
                self.pause('missing ownership transition')
                return
            with self.store.db:
                if aux:
                    # Exclude embedded logs from the regular health API.
                    self.store.db.execute("""CREATE TABLE IF NOT EXISTS history_aux(
                        fingerprint BLOB PRIMARY KEY, t INTEGER, received REAL, raw BLOB)""")
                    for raw, when in aux:
                        self.store.db.execute("INSERT OR IGNORE INTO history_aux VALUES (?,?,?,?)",
                                              (hashlib.sha256(raw).digest(),
                                               struct.unpack_from('<I',raw,8)[0],when,raw))
                for raw, when in recent:
                    if self.store.add(p.DATA, raw, when) != 'history':
                        self.pause('unsupported new record')
                        return
            if not plan.get('archive_after'):
                plan['finished'] = True
                self.save()
                self.active = False
                self.report('Ownership boundary · receipts off')
                return
        plan.update(pending=cursor,pendingNew=len(recent),pendingCount=len(self.batch))
        self.save()
        if (recent or aux) and not self.verify_saved(recent+aux,cursor):
            self.pause('archive verification failed')
            return
        token = b'\x01' + self.end
        self.batch.clear()
        self.side.clear()
        self.end = None
        self.started = False
        return token

    def poll(self, seq, now, clean):
        """Return at most one command. Caller serializes BLE writes."""
        if not self.active:
            return
        if not clean:
            self.pause('framing, fragment or queue loss')
            return
        if self.deadline and now > self.deadline:
            self.pause('timeout')
            return
        if self.expected or now < self.ready_at:
            return
        code, self.command = self.command, None
        if code is not None:
            self.expected = (code, seq)
            self.ready_at = now + .18
            self.deadline = now + 15
            if code == 22:
                self.requested = True
            return p.command(code, seq)
        if self.end:
            payload = self.receipt()
            if payload is not None:
                self.deadline = now + 15
                return p.command(23, seq, payload)
