"""One-device, bounded WHOOP4 history recovery. No implicit enrollment."""
from contextlib import closing
import hashlib
from itertools import groupby
import json
from pathlib import Path
import struct
import time

import archive
import ownership
import protocol as p


OLDER = 'the strap holds readings from before the start date'


class _UnsupportedHistory(Exception):
    """Abort the whole page, including any associated events."""


class Recovery:
    """An enrolled archive carries an immutable end limit and a pending receipt.

    Old samples never enter SQLite. An interruption is reconciled with a fresh
    range read. Only a separately opted-in archive can release verified new data.
    """
    def __init__(self, store, state, replay=None):
        self.store, self.state = store, state
        row = store.db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
        self.plan = json.loads(row[0]) if row and store.since else None
        self.enrolling = False
        if self.plan is None and store.since:
            # The owner asked for it in first_run.py. The position is unknown
            # until the first range read, so nothing is saved before that.
            if self._wished():
                self.enrolling = True
                self.plan = dict(since=store.since, limit=0, cursor=0, wrap=0, pending=None,
                                 cleared=0, backedUp=0, archive_after=True)
        self.active = bool(self.plan and self.plan['since'] == store.since
                           and not self.plan.get('finished'))
        self.expected = None
        self.replay = replay
        self.retry_at = None
        self.missing_phone_edge = None
        self.next_edge_check = 0
        self.positions = None
        self.ready_at = 0
        self.command = 7
        self.deadline = 0
        self.started = False
        self.batch = []
        self.side = []
        self.end = None
        self.checked_head = None
        self.requested = False
        self.accepted = False
        self.event_readback = False
        if self.plan:
            self.report('Checking firmware' if self.active else
                        'Off · ' + OLDER if self.plan.get('older') else 'Preview saved · receipts off')

    def _wished(self):
        wish = self.store.db.execute("SELECT v FROM meta WHERE k='history_enroll'").fetchone()
        return bool(wish) and wish[0] == str(self.store.since)

    def _older(self, plan):
        """The strap's oldest unread readings are from before the start date.

        Every later read would meet them again and take the strap from the phone
        for nothing. So the first start ends here, with nothing ever confirmed.
        """
        plan = dict(plan, finished=True, older=True)
        self.save(plan)
        self.plan = plan
        self.pause(OLDER)

    def report(self, message):
        self.state['historyStatus'] = message
        self.state['historyProgress'] = dict(cursor=self.plan['cursor'],
                                             limit=self.plan['limit'],
                                             cleared=self.plan['cleared'],
                                             backedUp=self.plan.get('backedUp',0))
        if self.positions:
            # Eight storage counters from the last range reply. No readings.
            self.state['historyProgress']['range'] = self.positions

    def _absolute(self, value):
        return p.absolute(value, self.plan['wrap'])

    def _stored(self, position):
        return p.stored(position, self.plan['wrap'])

    def _write_plan(self, plan):
        # The caller owns the transaction. A nested connection context
        # would silently commit its caller's work on exit.
        result = self.store.db.execute("UPDATE meta SET v=? WHERE k='history4'",
                                       (json.dumps(plan),))
        if result.rowcount != 1:
            raise RuntimeError('Missing history plan')

    def save(self, plan=None):
        with self.store.db:
            self._write_plan(self.plan if plan is None else plan)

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
                elif self.event_readback:
                    # A span the phone cannot represent must be resolved by
                    # an authoritative range read, never by the next batch.
                    self.pause('confirming event archive')
                    self.retry_at = time.monotonic() + 3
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
              and len(self.batch) < (128 if self.plan['cursor'] > self.plan['limit']
                                     or self.plan.get('backedUp') else 50)):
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

    def _locate(self, positions):
        """Absolute (cursor, head), or None if this range cannot follow ours.

        The reply's one wrap number belongs to the head. A cursor on a later
        page than the head is still waiting in the wrap before it.
        """
        _, _, head, page, wrap, pages, _, _ = positions
        if pages != p.PAGES or head >= pages or page >= pages:
            return None
        # The phone may have moved the strap's cursor since. Its last proof can
        # be slightly ahead of the cursor if a receipt did not arrive.
        known = max(self._absolute(self.plan['cursor']), self._phone_end() - 1024)
        turn = known // pages
        cursor = (wrap - (page > head)) * pages + page
        if not turn * pages <= cursor < known + pages:
            return None
        return cursor, wrap * pages + head

    def _phone_end(self):
        """End of the furthest archived phone batch, or 0."""
        db = self.store.db
        if not db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                             AND name='pixel_history_batches'""").fetchone():
            return 0
        # Within the newest wrap, only the batch that opened it began before it.
        for side in ('stop>start ORDER BY start DESC',
                     f'start>={p.PAGES - 14} AND stop<start ORDER BY stop DESC'):
            row = db.execute("""SELECT start,stop,wrap FROM pixel_history_batches
                WHERE wrap=(SELECT max(wrap) FROM pixel_history_batches) AND """ + side + " LIMIT 1").fetchone()
            if row:
                return p.span(*row)[1]
        return 0

    def _hold(self, held):
        """Tell the phone link whether taking the strap for history can help."""
        db = self.store.db
        if held:
            with db:
                db.execute("INSERT OR REPLACE INTO meta VALUES('history_hold',?)",
                           (json.dumps(dict(cursor=self.plan['cursor'], at=time.time())),))
        elif db.execute("SELECT 1 FROM meta WHERE k='history_hold'").fetchone():
            with db:
                db.execute("DELETE FROM meta WHERE k='history_hold'")

    def _enroll(self, positions):
        """Start at the strap's own oldest unread page. Nothing before it is touched.

        Every record from there on must lie after the collection start, or the
        first batch is refused and the strap keeps it.
        """
        _, _, head, page, wrap, pages, _, _ = positions
        turn = wrap - (page > head)
        if pages != p.PAGES or head >= pages or not 2 <= page < pages or turn < 0:
            self.pause('storage position not usable for a first start')
            self.retry_at = time.monotonic() + 1800
            return False
        plan = dict(self.plan, limit=page - 1, cursor=page, wrap=turn)
        db = self.store.db
        with db:
            db.execute("INSERT INTO meta VALUES('history4',?)", (json.dumps(plan),))
            db.execute("DELETE FROM meta WHERE k='history_enroll'")
        self.plan, self.enrolling = plan, False
        return True

    def check_range(self, positions):
        if self.enrolling and not self._enroll(positions):
            return
        plan = self.plan
        self.positions = list(positions)
        located = self._locate(positions)
        limit = self._absolute(plan['limit'])
        if located is None or not (0 < located[0] and limit <= located[1]
                                   and (located[0] <= limit or plan.get('archive_after'))):
            self._hold(True)
            self.pause('unexpected storage range')
            self.retry_at = time.monotonic() + 1800
            return
        cursor, head = located
        pending = self._absolute(plan['pending']) if plan.get('pending') else None
        if pending and cursor == pending:
            updated = dict(plan)
            confirmed_new = self._confirm_plan(updated, plan['pending'])
            self.save(updated)
            plan.clear()
            plan.update(updated)
            self.accepted = False
            self.report('Saving new history' if confirmed_new else 'Releasing pre-reset history')
        elif cursor != self._absolute(plan['cursor']):
            if not self._reconcile_phone(cursor):
                if self.missing_phone_edge is None:
                    self._hold(True)
                self.pause('waiting for verified Pixel history' if self.missing_phone_edge is not None
                           else 'cursor did not match readback')
                return
        elif pending:
            # Previous write never reached the strap. Require a complete replay.
            updated = dict(plan)
            updated.update(pending=None, pendingNew=0)
            if (pending - cursor == 17 and plan.get('pendingNew') == 0
                    and plan.get('pendingCount') == 0):
                # The strap is still at the original event position. Drop
                # only this failed attempt's transient zero counts.
                updated.pop('pendingCount')
                updated.pop('pendingNew')
            self.save(updated)
            plan.clear()
            plan.update(updated)
        self._hold(False)
        self.checked_head = head
        self.state['strapStorage'] = dict(pages=p.PAGES, checked=time.time(),
                                          outstanding=head-cursor)
        if head == cursor:
            self.pause('end of transfer')
            return
        self.report('Inspecting history')
        if not self.requested:
            self.command = 22

    def _wait_for_phone(self, position):
        # A fresh range query alone cannot supply the absent phone batch.
        # Watch its first missing edge locally and keep a bounded BLE recheck.
        now = time.monotonic()
        self.missing_phone_edge = position
        self.next_edge_check = now + 5
        self.retry_at = now + 300

    def retry_due(self, now):
        if self.store.since and (self.plan is None or self.plan.get('older')):
            # The owner can ask for history, or once more, while a connection is already running.
            if now < self.next_edge_check:
                return False
            self.next_edge_check = now + 5
            return self._wished()
        if self.retry_at is None:
            return False
        if now >= self.retry_at:
            return True
        if self.missing_phone_edge is None or now < self.next_edge_check:
            return False
        self.next_edge_check = now + 5
        # This is only a wakeup. A new range read and full chain validation
        # are still required. Never acknowledge or advance on this hint.
        wrap, page = divmod(self.missing_phone_edge, p.PAGES)
        return self.store.db.execute(
            """SELECT 1 FROM pixel_history_batches WHERE start=?
               AND (wrap=? AND stop>start OR wrap=? AND stop<start) LIMIT 1""",
            (page, wrap, wrap + 1)).fetchone() is not None

    @staticmethod
    def _phone_spans(db, low, high):
        """Distinct phone batches overlapping absolute positions low..high."""
        found = []
        # A batch across the edge is stored under the wrap where it ended.
        for wrap in range(low // p.PAGES, high // p.PAGES + 2):
            base = wrap * p.PAGES
            # Second case: a batch that began at the end of the previous wrap.
            for start, stop, count in db.execute(
                    """SELECT DISTINCT start,stop,samples FROM pixel_history_batches
                       WHERE wrap=? AND (start>=? AND start<? OR start>=?)""",
                    (wrap, low - 13 - base, high - base, p.PAGES - 14)):
                if not all(type(v) is int for v in (start, stop, count)):
                    return None
                if not (0 <= start < p.PAGES and 0 <= stop < p.PAGES):
                    return None
                first, last = p.span(start, stop, wrap)
                if first < high and last > low:
                    found.append((first, last, count))
        return sorted(found)

    def _reconcile_phone(self, cursor):
        """Account for already archived phone batches up to this range read only."""
        plan = self.plan
        previous, pending = self._absolute(plan['cursor']), plan.get('pending')
        if 'pendingEventDigest' in plan or not (
                self.active and plan.get('archive_after') is True and plan.get('backedUp')
                and 0 < self._absolute(plan['limit']) < previous < cursor):
            return False
        if type(pending) is int and pending:
            pending = self._absolute(pending)
        # A Mac write may have reached the strap immediately before handoff.
        # Only a complete post-boundary pending batch can bridge that edge.
        if pending and not (type(pending) is int and previous < pending < cursor
                            and pending - previous <= 14
                            and type(plan.get('pendingNew')) is int
                            and 0 <= plan['pendingNew'] <= min(128, (pending - previous) * 10)
                            and type(plan.get('pendingCount')) is int
                            and plan['pendingNew'] == plan.get('pendingCount')):
            return False
        db = self.store.db
        if not db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                             AND name='pixel_history_batches'""").fetchone():
            return False
        # Keep the proof set and durable plan stable through the update. A
        # concurrent bridge import may add a missing edge or expose a fork.
        with db:
            if not db.in_transaction:
                db.execute("BEGIN IMMEDIATE")
            saved = db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
            if not saved or json.loads(saved[0]) != plan or ownership.cutoff(db) != plan['since']:
                return False
            position, samples = pending or previous, 0
            # The importer validates each original batch in one transaction
            # and caps its span at 14 pages. Include overlaps at both ends.
            rows = self._phone_spans(db, previous, cursor)
            if rows is None:
                return False
            for start, group in groupby(rows, key=lambda row: row[0]):
                spans = [tuple(row) for row in group]
                for _, stop, count in spans:
                    if not (1 <= stop - start <= 14 and stop <= cursor
                            and 0 <= count <= min(128, (stop - start) * 10)):
                        return False
                if len(spans) > 1:
                    import pixel_sync
                    if start != position or not pixel_sync.proven_extension(
                            db, plan['since'], plan['wrap'], spans):
                        return False
                _, stop, count = spans[-1]
                if pending and start == previous and stop == pending and count == plan['pendingNew']:
                    continue  # Pixel replay of the exact pending span. Count it once.
                if start != position:
                    if start > position:
                        self._wait_for_phone(position)
                    return False
                position, samples = stop, samples + count
            if position != cursor:
                # The strap can be in range before the phone finishes syncing.
                # Retry the normal range check. Never resend a receipt here.
                self._wait_for_phone(position)
                return False
            updated = dict(plan)
            confirmed_new = self._confirm_plan(updated, plan['pending']) if pending else None
            updated.update(cursor=self._stored(cursor), backedUp=updated['backedUp'] + samples)
            self._write_plan(updated)
        plan.clear()
        plan.update(updated)
        if confirmed_new is not None:
            self.accepted = False
            self.report('Saving new history' if confirmed_new else 'Releasing pre-reset history')
        return True

    @staticmethod
    def _confirm_plan(plan, cursor):
        plan.pop('pendingEventDigest', None)
        pages = p.absolute(cursor, plan['wrap']) - p.absolute(plan['cursor'], plan['wrap'])
        n = plan.pop('pendingCount', pages*10)
        new = plan.pop('pendingNew',0)
        plan.update(cursor=cursor, pending=None, cleared=plan['cleared']+n-new,
                    backedUp=plan.get('backedUp',0)+new)
        return new

    def verify_saved(self, recent, cursor):
        # The writer uses WAL and synchronous=FULL. Verify visibility and
        # exact bytes from a second connection before releasing anything.
        with closing(archive.readonly(self.store.path)) as db:
            db.execute('BEGIN')
            row = db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
            if (not row or json.loads(row[0]) != self.plan or self.plan.get('pending') != cursor
                    or ownership.cutoff(db) != self.store.since):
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

    def _checked_events(self, previous, wrap):
        """One reviewed Mac position only. Never extend the general page bound."""
        plan = self.plan
        if (plan.get('archive_after') is not True or not plan.get('backedUp')
                or plan.get('pending') is not None or previous <= self._absolute(plan['limit'])
                or not self.started or not self.requested or wrap != plan['wrap']
                or self.state.get('firmware') != '41.17.4.0'):
            return False
        anchor = Path(self.store.path).with_name('reviewed-event-position.json')
        position = dict(plan)
        saved_digest = position.pop('pendingEventDigest', None)
        try:
            if (anchor.is_symlink() or not anchor.is_file() or anchor.stat().st_mode & 0o077
                    or json.loads(anchor.read_bytes()) != position):
                return False
        except (OSError, ValueError):
            return False
        db = self.store.db
        if (ownership.cutoff(db) != self.store.since
                or db.execute('PRAGMA synchronous').fetchone()[0] != 2
                or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_aux'").fetchone()):
            return False
        known = set(db.execute("""SELECT DISTINCT substr(raw,5,1),substr(raw,7,2),length(raw)
                                  FROM history_aux WHERE t>=?""", (self.store.since,)))
        digest = hashlib.sha256(struct.pack('<I', previous % p.PAGES) + self.end)
        seen = set()
        last, sequence = self.store.since, None
        for raw, received in self.side:
            stamp = struct.unpack_from('<I', raw, 8)[0]
            body = raw[4:5] + raw[6:-4]
            if ((raw[4:5], raw[6:8], len(raw)) not in known
                    or raw != p.frame(raw[4:-4]) or body in seen
                    or not last <= stamp <= received + 5
                    or (sequence is not None and raw[5] != sequence)):
                return False
            last, sequence = stamp, (raw[5] + 1) % 256
            seen.add(body)
            digest.update(raw[1:3] + body)
        # Compare three clean transfers. Byte 5 and the dependent CRC can
        # change on retransmission. All ordered event content must match.
        key = ('events', digest.hexdigest())
        if saved_digest is not None and saved_digest != key[1]:
            return False
        if self.replay is None:
            self.replay = (*key, 1)
        elif self.replay == (*key, 1):
            self.replay = (*key, 2)
        elif self.replay == (*key, 2):
            self.replay = None
            self.event_digest = key[1]
            return True
        else:
            return False
        self.pause('independently rechecking event archive')
        self.retry_at = time.monotonic() + 3
        return False

    def receipt(self):
        page, wrap = struct.unpack('<II', self.end)
        plan = self.plan
        previous = self._absolute(plan.get('pending') or plan['cursor'])
        limit = self._absolute(plan['limit'])
        # The end's wrap is the newest page's, not this batch's. Count forward
        # from the known start and use the wrap only as a check. The head may
        # have moved a little since the range was read.
        cursor = previous + (page - previous) % p.PAGES
        head = self.checked_head
        reason = None
        if head is None or cursor > head:
            reason = 'end outside checked range'
        elif (page >= p.PAGES or wrap - cursor // p.PAGES not in (0, 1)
                or not head // p.PAGES <= wrap <= (head + 1024) // p.PAGES):
            reason = 'unrecognized batch end'
        if reason:
            rejected = dict(page=page, wrap=wrap, previous=previous, head=head,
                            samples=len(self.batch), events=len(self.side))
            self.pause(reason)
            self.state['historyProgress']['rejected'] = rejected
            self.retry_at = time.monotonic() + 30
            return
        pages = cursor - previous
        # Page count describes log and event storage too. Mixed blocks need
        # not have a fixed number of sensor samples per page.
        old_mixed = (bool(self.side) and cursor <= limit
                     and not plan.get('backedUp'))
        # On this strap an event block can occupy 13 or 14 pages. A
        # pre-reset receipt cannot cover more pages than received frames.
        count = len(self.batch)
        reviewed = previous > limit and pages == 17 and count == 0 and len(self.side) == 50
        if (plan.get('pendingEventDigest') or (self.replay and self.replay[0] == 'events')) and not reviewed:
            self.pause('event archive changed during verification')
            return
        if reviewed and not self._checked_events(previous, wrap):
            if self.active:
                self.pause('unverified event archive')
            return
        maximum = count + len(self.side) if self.side else 5
        broken = False
        if count > 50:
            # Never extend the old owner's or transition path.
            if not (plan.get('archive_after') and previous > limit):
                self.pause('unrecognized large batch')
                return
            maximum = 14
        if previous > limit:
            # Keep even short and event-only spans representable by the
            # phone grant and the reconciliation chain after a handoff.
            if not reviewed and (not 1 <= pages <= 14 or count > pages * 10):
                # Counts alone can distinguish a cursor discontinuity from
                # mixed layouts. Never store rejected payloads or issue a receipt.
                last, counters = {}, set()
                skips = 0
                for raw, _ in self.batch:
                    layout = raw[5]
                    index = struct.unpack_from('<I', raw, 7)[0]
                    if layout in last and index != last[layout] + 1:
                        skips += 1
                    last[layout] = index
                    counters.add((layout, index))
                counts = dict(pages=pages, samples=count, events=len(self.side),
                              repeated=count-len(counters), discontinuities=skips,
                              wrapChanged=wrap != plan['wrap'],
                              v24=sum(raw[5] == 24 for raw, _ in self.batch),
                              v25=sum(raw[5] == 25 for raw, _ in self.batch))
                self._hold(True)
                self.pause('history batch outside verified page bounds')
                self.state['historyProgress']['rejected'] = counts
                return
            last = {}
            for raw, _ in self.batch:
                layout = raw[5]
                step = p.record_step(last[layout], raw) if layout in last else 1
                if not step:
                    # The same batch comes again on every read. Do not take
                    # the strap from the phone for it each hour.
                    first, second = (struct.unpack_from('<II', b, 7) for b in (last[layout], raw))
                    self._hold(True)
                    self.pause('nonconsecutive history records')
                    self.state['historyProgress']['rejected'] = dict(
                        layout=layout, step=second[0]-first[0], seconds=second[1]-first[1])
                    self.retry_at = time.monotonic() + 30
                    return
                broken |= step != 1
                last[layout] = raw
        if not 1 <= pages <= maximum:
            self.pause(f'cursor jump {pages} pages, {len(self.batch)} samples, {len(self.side)} events')
            return None
        # Preserve the old owner's verified layout only before the boundary.
        # New short pages can also result from a dropped whole notification.
        short_v24 = (cursor <= limit and count == pages * 9
                     and all(b[5] == 24 for b,_ in self.batch))
        if not reviewed and (self.replay or broken or count > 50 or (
                not old_mixed and count != pages * 10 and not short_v24)):
            if not (count or self.side) or not self.recheck(previous):
                return None
        updated = dict(plan)
        confirmed_new = None
        if plan.get('pending'):
            if not self.accepted:
                self.pause('missing receipt confirmation')
                return
            confirmed_new = self._confirm_plan(updated, plan['pending'])
        if old_mixed:
            # Data-channel type 48 uses the event clock offset verified on
            # 58 live frames. Only free old event-only pages below the
            # pre-repair range limit. Never treat a log as a measurement.
            if any(not 0 < struct.unpack_from('<I', b, 8)[0] < self.store.since
                   for b,_ in self.side):
                self.pause('event outside verified old range')
                return
        # Nothing was confirmed since a first start, see _enroll.
        first = previous == limit + 1 and not plan.get('backedUp') and not plan.get('pending')
        recent = []
        counted = [raw for raw, _ in self.batch if previous <= limit or raw[5] != 25]
        if len(set(counted)) != len(counted):  # a repeated burst passed the steps above
            self.pause('duplicate record in batch')
            return
        for raw, when in self.batch:
            stamp = struct.unpack_from('<I', raw, 11)[0]
            if stamp >= self.store.since:
                if cursor <= limit or stamp > when + 5:
                    self.pause('time outside verified window')
                    return
                recent.append((raw, when))
            elif recent or updated.get('backedUp') or previous > limit:
                if first:
                    self._older(plan)
                    return
                self._hold(True)
                self.pause('clock moved before reset')
                return
        aux = []
        if cursor > limit:
            for raw, when in self.side:
                stamp = struct.unpack_from('<I',raw,8)[0]
                if self.store.since <= stamp <= when+5:
                    aux.append((raw,when))
                elif first and stamp < self.store.since:
                    self._older(plan)
                    return
                elif stamp >= self.store.since or previous > limit:
                    self.pause('event clock outside ownership window')
                    return
            # A log-only transfer cannot define a new ownership window.
            if not recent and not (aux and (updated.get('backedUp') or previous > limit)):
                self.pause('missing ownership transition')
                return
            if updated.get('archive_after'):
                updated.update(pending=self._stored(cursor), pendingNew=len(recent),
                               pendingCount=count)
                if reviewed:
                    updated['pendingEventDigest'] = self.event_digest
            else:
                updated['finished'] = True
            db = self.store.db
            # The recorder batches live readings on this connection. Preserve
            # those even if a later record in this history page is rejected.
            if db.in_transaction:
                db.commit()
            try:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    if reviewed:
                        saved = db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()
                        if not saved or json.loads(saved[0]) != plan or ownership.cutoff(db) != self.store.since:
                            self.pause('event archive position changed')
                            return
                    if aux:
                        db.execute("""CREATE TABLE IF NOT EXISTS history_aux(
                            fingerprint BLOB PRIMARY KEY, t INTEGER, received REAL, raw BLOB)""")
                        for raw, when in aux:
                            db.execute("INSERT OR IGNORE INTO history_aux VALUES (?,?,?,?)",
                                       (hashlib.sha256(raw).digest(),
                                        struct.unpack_from('<I',raw,8)[0],when,raw))
                    for raw, when in recent:
                        if self.store.add(p.DATA, raw, when) != 'history':
                            raise _UnsupportedHistory
                    self._write_plan(updated)
            except _UnsupportedHistory:
                self.pause('unsupported new record')
                return
            plan.clear()
            plan.update(updated)
            if confirmed_new is not None:
                self.accepted = False
                self.report('Saving new history' if confirmed_new else 'Releasing pre-reset history')
            if not plan.get('archive_after'):
                self.active = False
                self.report('Ownership boundary · receipts off')
                return
        else:
            updated.update(pending=self._stored(cursor), pendingNew=len(recent),
                           pendingCount=count)
            self.save(updated)
            plan.clear()
            plan.update(updated)
            if confirmed_new is not None:
                self.accepted = False
                self.report('Saving new history' if confirmed_new else 'Releasing pre-reset history')
        if (recent or aux) and not self.verify_saved(recent+aux, self._stored(cursor)):
            self.pause('archive verification failed')
            return
        self.event_readback = reviewed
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
