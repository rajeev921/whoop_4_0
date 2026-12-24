"""One pinned WHOOP, one local archive. Optional bounded recovery for an enrolled archive."""
import asyncio
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
import archive
from alarm4 import Alarm
import history4
from ownership import cutoff
from live import Feed
import protocol as p
from ble_recorder import bleak_api, DEVICE_INFO

CHANNELS={p.HR:'Heart rate',p.BATTERY:'Battery',p.EVENT:'Events',p.RESPONSE:'Responses',p.DATA:'Live data'}
GB=1024**3
RAW_DELAY=12
LINK_OPEN_TIMEOUT = 38
LINK_CLOSE_TIMEOUT = 8


class _BoundedLink:
    """Include service discovery and disconnect callbacks in the deadline."""

    def __init__(self, client):
        self.client = client

    async def __aenter__(self):
        return await asyncio.wait_for(self.client.__aenter__(), LINK_OPEN_TIMEOUT)

    async def __aexit__(self, *exc):
        return await asyncio.wait_for(self.client.__aexit__(*exc), LINK_CLOSE_TIMEOUT)


def identity(dev):
    return hashlib.sha256(dev.address.casefold().encode()).hexdigest()


def import_previous(folder,store,pin):
    """Import completed first-run captures once, only for this exact device."""
    if cutoff(store.db) is not None:
        return 0, 0
    store.db.execute('CREATE TABLE IF NOT EXISTS imported(source TEXT PRIMARY KEY, records INTEGER)')
    store.db.commit()
    total=0
    failed=0
    for glob in ('auto-*/attempt-*/recording.sqlite','test-*/recording.sqlite'):
        for file in sorted(folder.glob(glob)):
            if not file.resolve().is_relative_to(folder.resolve()) or file.is_symlink():
                continue
            key=str(file.relative_to(folder))
            if store.db.execute('SELECT 1 FROM imported WHERE source=?',(key,)).fetchone():
                continue
            try:
                with closing(archive.readonly(file)) as old,store.db:
                    if old.execute("SELECT v FROM meta WHERE k='device'").fetchone()!=(pin,):
                        continue
                    n=0
                    for t,ch,raw in old.execute('SELECT received,channel,raw FROM packets ORDER BY id'):
                        if ch not in CHANNELS or ch==p.RESPONSE or not isinstance(raw,bytes) or not 1<=len(raw)<=8196:
                            continue
                        if ch in p.NOTIFY:
                            if p.Stream().feed(raw)!=[raw] or raw[4] not in (40,43,48):
                                continue
                        store.add(ch,raw,t)
                        n+=1
                    store.db.execute('INSERT INTO imported VALUES (?,?)',(key,n))
                    total+=n
            except (sqlite3.Error,ValueError,TypeError):
                failed+=1
    return total,failed


class Recorder:
    def __init__(self,store,pin,state,raw=False,*,handoff=None):
        self.store,self.pin,self.state=store,pin,state
        self.handoff = handoff
        self.link = None
        self.raw = raw is True
        self.feed = Feed()
        self.alarm = Alarm()
        self.event_at = None
        self.session_start = time.monotonic()
        self.standard_level = None
        self.retry_raw = 0
        self.burst_times = {}
        self.compact_at = None
        self.last_signal = self.session_start
        self.last_event = None
        self.last_pulse = self.session_start
        self.last_pulse_at = None
        self.off_wrist = False
        self.fallback_at = None
        self.fallback_retry_at = 0
        self.battery_seq = None
        self.requests = {}
        self.recovery = None
        self.recovery_retries = 0
        self.stop_pending=set()
        self.state.update(state='Starting',drops=0,invalid=0,connections=0,error=None,raw='Waiting',channels=[])
        self.stop_pending={int(k[8:]) for (k,) in self.store.db.execute("SELECT k FROM meta WHERE k IN ('pending_3','pending_63')")}
        self.raw_resume = 0
        self.raw_failures = 0
        self.hold_path = store.path.with_name(store.path.name + '.raw-hold')
        if self.raw and self.hold_path.is_file() and not self.hold_path.is_symlink():
            try:
                until, failures = json.loads(self.hold_path.read_bytes())
                if type(until) in (float, int) and type(failures) is int and 1 <= failures <= 3:
                    remaining = until - time.time()
                    if 0 < remaining <= 3600:
                        self.raw_resume = time.monotonic() + remaining
                        self.raw_failures = failures
            except (OSError, ValueError, TypeError, OverflowError):
                pass  # The independent pending-stop guard still applies.
        if 63 in self.stop_pending:
            if self.raw_resume < time.monotonic()+900:
                # An unresolved high-rate stop always gets at least the
                # original 15-minute restart hold, even near an old expiry.
                self.raw_failures = 0
                self.defer_raw()
        elif self.raw and not self.raw_resume and not self.store.db.execute(
                "SELECT 1 FROM meta WHERE k='history4'").fetchone():
            # Avoid restarting a high-rate stream immediately after a service
            # restart. A recent burst may belong to a link in cooldown.
            last = self.store.db.execute(
                "SELECT max(t) FROM packets WHERE kind IN ('motion','optical')"
            ).fetchone()[0]
            if last is not None and 0 <= time.time() - last < 900:
                self.raw_resume = time.monotonic() + 900 - (time.time() - last)

    def defer_raw(self):
        """A lost high-rate link must not repeatedly interrupt standard HR."""
        self.raw_failures = min(3, self.raw_failures + 1)
        delay = 900 * 2 ** (self.raw_failures - 1)
        self.raw_resume = time.monotonic() + delay
        self.state['rawInterruptions'] = self.state.get('rawInterruptions', 0) + 1
        # Preserve protection across software reloads, independently of
        # pending_63, which clears on the first successful stream stop.
        try:
            with tempfile.NamedTemporaryFile(mode='w', dir=self.hold_path.parent, delete=False) as out:
                json.dump([time.time()+delay, self.raw_failures], out)
            Path(out.name).replace(self.hold_path)
        except OSError:
            self.state['rawHoldError'] = True

    def mark(self,code,active):
        key='pending_'+str(code)
        if active:
            self.stop_pending.add(code)
            self.store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',(key,'1'))
        else:
            self.stop_pending.discard(code)
            self.store.db.execute('DELETE FROM meta WHERE k=?',(key,))
        self.store.db.commit()
        self.state['pendingStops'] = len(self.stop_pending)

    def publish(self, stamp, kind, values, wave):
        now = time.monotonic()
        # A motion header can include pulse, but cannot prove the dedicated
        # beat interval stream is still alive. Off-wrist compact reports count
        # as transport traffic independently of whether a BPM is available.
        if kind == 'realtime':
            self.compact_at = now
        if kind == 'motion' or (kind == 'optical' and
                               ('span_A' in values or 'span_C' in values or 'ppg_span' in values)):
            self.burst_times[kind] = now
            self.state['last_' + kind] = stamp
            if all(now - self.burst_times.get(k, -float('inf')) <= 25
                   for k in ('motion', 'optical')):
                self.state['raw'] = 'Receiving'
            else:
                self.state['raw'] = 'Waiting for ' + ('optical' if kind == 'motion' else 'motion')
        if 'strap_charge' in values or 'vendor_battery' in values:
            self.event_at = now
            self.battery_at = now
            self.battery = values.get('strap_charge', values.get('vendor_battery'))
            self.state['powerSource'] = 'Strap event' if 'strap_charge' in values else 'Strap reply'
        elif kind == 'battery':
            self.standard_level = values['battery']
            if self.event_at is None:
                self.battery_at = now
                self.battery = self.standard_level
                self.state['powerSource'] = 'Bluetooth'
        if values.get('hr') and values.get('contact') != 0:
            if self.retry_raw > now and now - self.last_pulse > 60:
                self.retry_raw = now
            self.off_wrist = False
            self.last_pulse = now
            self.last_pulse_at = now
            self.state['lastPulse'] = stamp
        if kind == 'event':
            self.last_event = now
            ev = values.get('event')
            if ev == 10:
                self.off_wrist = True
            elif ev == 9:
                self.off_wrist = False
                self.retry_raw = now
        self.feed.publish(stamp, kind, values, wave)

    def charge_query_due(self, now):
        """Avoid a second control request during a history transfer.

        This strap emits charge events about 150 seconds apart. Query on
        missing telemetry before it goes stale at 180 seconds. Keep the
        normal cadence at low charge and outside an active transfer.
        """
        if self.event_at is None:
            return True
        sync = self.recovery
        busy = sync and sync.active and sync.requested
        interval = 165 if busy and self.battery > 25 else 60
        return now - self.event_at >= interval

    def persist(self,c,data,when):
        parts=self.streams.get(c)
        if parts is not None:
            errors=parts.errors
            frames=parts.feed(data)
            self.state['invalid']+=parts.errors-errors
            if c == p.DATA:
                self.state['transportTailBytes'] = parts.tail_bytes
            if parts.errors != errors:
                key = 'errors_' + CHANNELS[c]
                self.state[key] = self.state.get(key, 0) + parts.errors - errors
        else:
            frames=[data]
        for frame in frames:
            if c in p.NOTIFY:
                if c in (p.RESPONSE, p.EVENT):
                    self.alarm.receive(c, frame, when)
                if self.recovery is not None:
                    self.recovery.receive(c, frame, when)
                # History, metadata and embedded logs never reach the live feed.
                if frame[4] in (47, 49, 50) or (c == p.DATA and frame[4] == 48):
                    continue
                if self.recovery and self.recovery.active and c == p.DATA and frame[4] not in (40,43):
                    continue
                if c == p.RESPONSE:
                    if frame[4] == 36 and frame[6] in (3, 63) and len(frame) >= 13:
                        request = self.requests.get(frame[6])
                        if request and request[0] == frame[7]:
                            label = 'pulse' if frame[6] == 3 else 'raw'
                            self.state[label + ('StartResult' if request[1] else 'StopResult')] = frame[8]
                        continue
                    if not (frame[4] == 36 and frame[6] == 26 and 15 <= len(frame) <= 20
                            and frame[7] == self.battery_seq and frame[8] == 1
                            and time.monotonic() <= self.reply_deadline):
                        continue
                    self.battery_seq = None
            kind=self.store.add(c,frame,when,publish=self.publish)
            if kind=='unparsed':
                self.state['invalid']+=1
            if kind in ('standard','realtime','motion','optical'):
                self.last_signal=time.monotonic()
                self.state['lastSignal']=when
            self.state['lastPacket']=when

    async def session(self,client_type,device,*,duration=None):
        if identity(device)!=self.pin:
            raise ValueError('Different device')
        self.state.update(state='Connecting',channels=[],raw='Waiting',model='Unverified',error=None)
        self.state.pop('firmware', None)
        self.recovery = history4.Recovery(self.store, self.state) if self.raw else None
        loss_base = (self.state['drops'], self.state['invalid'])
        self.streams={c:p.Stream() for c in p.NOTIFY}
        queue=asyncio.Queue(4096)
        detached=asyncio.Event()
        changed = asyncio.Event()

        async def consume():
            # This single event-loop task keeps SQLite writes ordered while
            # slow GATT reads or writes are awaiting the peripheral.
            try:
                while True:
                    self.persist(*await queue.get())
                    changed.set()
            finally:
                changed.set()

        self.session_start = time.monotonic()
        if self.event_at is None:
            self.battery = self.battery_at = None
        self.burst_times.clear()
        self.compact_at = None
        self.last_pulse = time.monotonic()
        self.last_pulse_at = None
        self.last_event = None
        self.off_wrist = False
        self.fallback_at = None
        self.requests.clear()
        self.state.pop("pulseStartResult", None)
        self.state.pop("pulseTransport", None)
        self.battery_seq = None
        def receive(c,data):
            if queue.full():
                self.state['drops']+=1
            else:
                queue.put_nowait((c,bytes(data),time.time()))
                self.state['peakQueue'] = max(self.state.get('peakQueue', 0), queue.qsize())
        def lost(*_):
            detached.set()
            changed.set()
        # CoreBluetooth can already be connected when service discovery hangs.
        # Keep the handle even if __aenter__ never returns. The run loop must
        # verify disconnection before granting a lease or opening another link.
        self.link = client_type(device, timeout=25, disconnected_callback=lost)
        async with _BoundedLink(self.link) as client:
            self.link = client
            if self.handoff and self.handoff.requested():
                return
            lookup=client.services.get_characteristic
            ours=next((s for s in client.services if s.uuid.lower()==p.SERVICE),None)
            ids={c.uuid.lower() for c in ours.characteristics} if ours else set()
            self.state.update(model='WHOOP 4.0 service' if ours else 'Standard Bluetooth',connections=self.state['connections']+1)
            seq=0
            async def toggle(code,on):
                nonlocal seq
                if code not in (3,63):
                    raise ValueError
                if on:
                    self.mark(code,True)
                payload=p.command(code,seq,bytes([int(on)]))
                self.requests[code] = (seq, on)
                seq=(seq+1)%256
                await asyncio.wait_for(client.write_gatt_char(lookup(p.WRITE),payload,response=True),6)
                if not on:
                    self.mark(code,False)
            can_write=self.raw and p.WRITE in ids and p.DATA in ids and 'write' in lookup(p.WRITE).properties
            # On this profile the standard HR subscription throttles all
            # notifications. The vendor pulse request carries RR as well.
            direct = bool(self.recovery and self.recovery.plan and can_write
                          and p.RESPONSE in ids)
            subscribed=[]
            start=time.monotonic()
            consumer = asyncio.create_task(consume())
            try:
                for code in sorted(self.stop_pending,reverse=True):
                    if can_write:
                        try:
                            await toggle(code,False)
                        except Exception:
                            # Preserve passive HR and battery even on a firmware refusing writes.
                            can_write=False
                            self.state['error']='Stop unconfirmed · using passive channels'
                for c,label in CHANNELS.items():
                    if self.handoff and self.handoff.requested():
                        return
                    if direct and can_write and c == p.HR:
                        continue
                    ch=lookup(c)
                    if c in p.NOTIFY and (not self.raw or c not in ids):
                        continue
                    if ch and {'notify','indicate'}.intersection(ch.properties):
                        try:
                            await asyncio.wait_for(client.start_notify(ch,lambda _,raw,c=c:receive(c,raw)),7)
                            subscribed.append(c)
                        except Exception as exc:
                            self.state['error']=label+' unavailable · '+type(exc).__name__
                if direct and p.DATA not in subscribed and p.HR not in subscribed and lookup(p.HR):
                    await asyncio.wait_for(client.start_notify(
                        lookup(p.HR), lambda _, raw: receive(p.HR, raw)), 7)
                    subscribed.append(p.HR)
                    direct = False
                if p.HR not in subscribed and p.DATA not in subscribed:
                    raise ConnectionError('Measurement channels unavailable')
                self.state.update(channels=[CHANNELS[c] for c in subscribed],state='Connected',since=time.time())
                for field,c in DEVICE_INFO.items():
                    if self.handoff and self.handoff.requested():
                        return
                    ch=lookup(c)
                    if ch and 'read' in ch.properties:
                        try:
                            raw=await asyncio.wait_for(client.read_gatt_char(ch),4)
                            value=''.join(i for i in raw.decode('utf8','ignore') if i.isprintable())[:60]
                            if value:
                                self.state['device_'+field]=value
                        except Exception:
                            pass
                start=self.last_signal=time.monotonic()
                last_commit=start
                next_read=next_disk=0
                next_raw=start+(2 if direct else RAW_DELAY)
                next_hr=start if direct else start+20
                next_power = start if direct else start + 5
                raw_active=hr_active=False
                raw_start=None
                check_handoff = 0
                free=0
                battery=lookup(p.BATTERY)
                while duration is None or time.monotonic()-start<duration:
                    if consumer.done():
                        consumer.result()
                    now=time.monotonic()
                    if detached.is_set():
                        raise ConnectionError('Disconnected')
                    if self.handoff and now >= check_handoff:
                        check_handoff = now + .25
                        if self.handoff.requested() and not self.alarm.busy:
                            # The loop serializes BLE writes. Never initiate a new
                            # receipt during handoff. Give an in-flight reply its
                            # normal deadline, then keep the durable pending cursor
                            # for a fresh range check on the next Mac connection.
                            sync = self.recovery
                            pending = (sync and sync.active and sync.requested
                                       and sync.plan.get('pending') and not sync.accepted)
                            if not pending or now >= sync.deadline:
                                return
                            self.store.db.commit()
                            await asyncio.sleep(.1)
                            check_handoff = 0
                            continue
                    if now>=next_disk:
                        free=shutil.disk_usage(self.store.path.parent).free
                        self.state['freeGiB']=round(free/GB,1)
                        if free<GB//2:
                            raise OSError('Low disk space')
                        next_disk=now+30
                    if now>=next_read and battery and 'read' in battery.properties:
                        try:
                            receive(p.BATTERY,await asyncio.wait_for(client.read_gatt_char(battery),5))
                        except Exception:
                            self.state['error']='Battery read unavailable'
                        next_read=now+60
                    custom=can_write and p.DATA in subscribed
                    if (custom and self.raw and p.RESPONSE in subscribed and not self.alarm.busy and now >= next_power
                            and self.charge_query_due(now)):
                        next_power = now + 60
                        self.battery_seq = seq
                        self.reply_deadline = now + 10
                        seq = (seq + 1) % 256
                        try:
                            await asyncio.wait_for(client.write_gatt_char(
                                lookup(p.WRITE), p.command(26, self.battery_seq), response=True), 5)
                        except Exception:
                            self.battery_seq = None
                            self.state['error'] = 'Strap charge query unavailable'
                    if custom and not hr_active and now>=next_hr and (direct or now-self.last_pulse>=20):
                        try:
                            await toggle(3,True)
                            hr_active=True
                            if direct:
                                self.state['pulseTransport'] = 'WHOOP realtime'
                                next_hr = now + 15
                        except Exception:
                            self.state['error']='Pulse request declined · using passive channels'
                            can_write=custom=False
                            try:
                                await toggle(3,False)
                            except Exception:
                                self.state['error']='Stop unconfirmed · using passive channels'

                    if (direct and p.HR not in subscribed and not self.alarm.busy and
                            not self.history_in_flight(self.recovery) and
                            (not custom or (hr_active and self.compact_stalled(now, next_hr)))):
                        ch = lookup(p.HR)
                        if ch and 'notify' in ch.properties:
                            # Do not let a single lane hide a failed pulse stream.
                            # Stop the fast producer before subscribing to HR.
                            if raw_active:
                                await toggle(63, False)
                                raw_active = False
                            await asyncio.wait_for(client.start_notify(
                                ch, lambda _, raw: receive(p.HR, raw)), 7)
                            subscribed.append(p.HR)
                            self.state['channels'] = [CHANNELS[c] for c in subscribed]
                            self.state['pulseTransport'] = 'Bluetooth fallback'
                            self.fallback_at = now
                            self.last_pulse_at = None
                            direct = False
                    blocked=self.raw_blocked(custom,free,now,raw_active)
                    if self.recovery and self.recovery.plan and p.HR in subscribed:
                        blocked = 'Bluetooth pulse fallback'
                    sync = self.recovery
                    # Do not interleave an alarm command with a transfer or a
                    # pending history receipt. An interrupted action never retries.
                    available = (custom and p.RESPONSE in subscribed and queue.empty()
                                 and sync and sync.plan and not sync.active
                                 and self.state.get('firmware') == '41.17.4.0')
                    alarm = self.alarm.poll(seq, time.time(), available)
                    if alarm:
                        seq = (seq + 1) % 256
                        try:
                            await asyncio.wait_for(client.write_gatt_char(
                                lookup(p.WRITE), alarm, response=True), 5)
                        except Exception:
                            self.alarm.disconnected()
                    if (sync and not blocked and queue.empty() and not self.alarm.busy
                            and sync.retry_due(now)):
                        # A timeout never resends an ACK. Re-read range and clock
                        # and require a new, complete transfer of any pending page.
                        self.recovery_retries += 1
                        self.state['recoveryRetries'] = self.recovery_retries
                        self.recovery = sync = history4.Recovery(self.store, self.state, sync.replay)
                        loss_base = (self.state['drops'], self.state['invalid'])
                    if (sync and sync.plan and blocked == 'Bluetooth pulse fallback'
                            and (sync.active or sync.retry_at) and not self.history_in_flight(sync)):
                        if self.state.get('historyStatus') != 'Waiting for direct pulse':
                            sync.report('Waiting for direct pulse')
                    # Firmware can ignore stream controls during offload.
                    # Establish the live channel before requesting history.
                    if sync and sync.active and now-start >= 8:
                        if not custom or p.RESPONSE not in subscribed:
                            sync.pause('missing subscriptions')
                        elif (not blocked and queue.empty()
                              and not any(s.buf for s in self.streams.values())):
                            clean = loss_base == (self.state['drops'], self.state['invalid'])
                            packet = sync.poll(seq, now, clean)
                            if packet:
                                seq = (seq + 1) % 256
                                try:
                                    await asyncio.wait_for(client.write_gatt_char(
                                        lookup(p.WRITE), packet, response=True), 5)
                                except Exception:
                                    sync.pause('write unavailable')
                        if sync.active and not direct:
                            blocked = blocked or 'History transfer'
                    missing = self.missing_burst(now, raw_start) if raw_active else None
                    if raw_active and (blocked or (missing and not self.alarm.busy
                                                  and not (sync and sync.active))):
                        await toggle(63,False)
                        raw_active=False
                        self.retry_raw = now+900
                        self.state['raw']=blocked or 'Missing ' + missing + ' · retry in 15 min'
                    elif not raw_active:
                        # Both streams can already be live without a request
                        # from this client. Do not start or later stop them.
                        if self.receiving_bursts(now):
                            self.state['raw'] = 'Receiving'
                        elif blocked:
                            self.state['raw']=blocked
                        elif now < self.raw_resume:
                            minutes = int((self.raw_resume - now) / 60) + 1
                            self.state['raw'] = f'Protecting pulse · retry in {minutes} min'
                        elif now < self.retry_raw:
                            self.state['raw'] = 'Retry in ' + str(int(self.retry_raw-now)+1) + ' s'
                        elif now>=next_raw:
                            self.state['raw']='Requesting motion and optical'
                            self.burst_times.clear()
                            try:
                                await toggle(63,True)
                            except Exception:
                                self.state['raw']='Request declined · retry in 15 min'
                                self.retry_raw = now+900
                                try:
                                    await toggle(63,False)
                                except Exception:
                                    can_write=False
                                    self.state['error']='Stop unconfirmed · using passive channels'
                            else:
                                raw_active=True
                                raw_start=now
                    if raw_active and now - raw_start > 300 and len(self.burst_times) == 2:
                        self.raw_failures = 0
                    if (self.should_retry_direct(now, direct, subscribed)
                            and not self.alarm.busy and not self.history_in_flight(sync)):
                        self.fallback_retry_at = now + 900
                        self.state['pulseTransport'] = 'Retrying WHOOP realtime'
                        return
                    silent = now - self.last_signal
                    if self.measurement_stalled(now):
                        raise TimeoutError('No measurements')
                    self.state['state'] = 'Connected · waiting for signals' if silent > 30 else 'Connected'
                    if now-last_commit>=1:
                        self.store.db.commit()
                        last_commit=now
                    try:
                        await asyncio.wait_for(changed.wait(), .35)
                        changed.clear()
                    except asyncio.TimeoutError:
                        continue
            finally:
                self.alarm.disconnected()
                if 63 in self.stop_pending and (detached.is_set() or not client.is_connected):
                    self.defer_raw()
                for code in sorted(self.stop_pending,reverse=True):
                    if self.raw and p.WRITE in ids and client.is_connected:
                        try:
                            await toggle(code,False)
                        except Exception:
                            self.state['error']='Stream stop unconfirmed'
                consumer.cancel()
                try:
                    await consumer
                except asyncio.CancelledError:
                    pass
                finally:
                    while not queue.empty():
                        self.persist(*queue.get_nowait())
                    self.store.db.commit()
                    self.state['pendingStops']=len(self.stop_pending)
                    self.state['channels']=[]
                    self.state['raw']='Offline'

    def measurement_stalled(self, now):
        """Reconnect in 90 s on an unexpected stall; allow 600 s only when confirmed off-wrist."""
        silent = now - self.last_signal
        idle_expected = (self.off_wrist and self.last_event is not None
                         and now - self.last_event < 150)
        return silent > 90 and (not idle_expected or silent > 600)

    @staticmethod
    def history_in_flight(sync):
        """True only when a history command or transfer has actually been started."""
        return bool(sync and sync.active
                    and (sync.requested or sync.expected is not None or sync.started))

    def should_retry_direct(self, now, direct, subscribed):
        """Exit passive Bluetooth fallback once live pulse resumes on-wrist, bounded to once per 15 min."""
        return (self.fallback_at is not None and not direct and p.HR in subscribed
                and not self.off_wrist
                and self.last_pulse_at is not None and self.last_pulse_at >= self.fallback_at
                and now - self.last_pulse_at < 15
                and now >= self.fallback_retry_at)

    def compact_stalled(self, now, first_deadline):
        return (now >= first_deadline and
                (self.compact_at is None or now - self.compact_at >= 25))

    def receiving_bursts(self, now):
        return all(0 <= now - self.burst_times.get(kind, -float('inf')) <= 4
                   for kind in ('motion', 'optical'))

    def missing_burst(self, now, started):
        for kind in ('motion', 'optical'):
            if now - self.burst_times.get(kind, started) > 25:
                return kind
        return None

    def raw_blocked(self,custom,free,now,active):
        if not self.raw:
            return 'Standard mode'
        if not custom:
            return 'No compatible data channel'
        if free<2*GB:
            return 'Paused · low disk space'
        if self.battery is None or now-self.battery_at>180:
            return 'Waiting for battery'
        if self.battery<=(20 if active else 25):
            return 'Paused · low charge'
        if self.event_at is None and self.battery == 100 and not active and now-self.session_start < 35:
            return 'Checking strap charge'
        return None

    async def retry_wait(self, seconds):
        if not self.handoff:
            await asyncio.sleep(seconds)
            return
        # Always pause, so a repeated failure cannot starve the event loop.
        await asyncio.sleep(.25)
        for _ in range(seconds):
            if self.handoff.requested():
                return
            await asyncio.sleep(1)

    async def link_closed(self):
        """A failed BLE __aexit__ must not grant ownership to a second recorder."""
        if self.link is None:
            return True
        try:
            if self.link.is_connected:
                await asyncio.wait_for(self.link.disconnect(), 6)
            if self.link.is_connected:
                return False
        except Exception:
            return False
        self.link = None
        return True

    async def run(self):
        client,scanner=bleak_api()
        delay=2
        device=None
        fails=0
        last_standby = None
        while True:
            began=time.monotonic()
            try:
                # This is outside session(), after stream stops, queue drain,
                # SQLite commit and the BLE client's __aexit__.
                if not await self.link_closed():
                    self.state.update(state='Waiting for Bluetooth disconnect', channels=[])
                    await asyncio.sleep(2)
                    continue
                if self.handoff and self.handoff.released():
                    last_standby = time.time()
                    self.state.update(state='Pixel primary · Mac standby', error=None,
                                      channels=[], pulseTransport='Pixel sync')
                    self.handoff.stream(self.feed, self.state)
                    self.alarm.poll(0, time.time(), False)
                    device = None
                    fails = 0
                    await asyncio.sleep(.25)
                    continue
                prior, last_standby = last_standby, None
                if prior is not None and self.handoff.waking_from_standby(prior):
                    # Once per actual suspension. Never renew a stale lease or
                    # delay a fallback once the offline phone's hold has run out.
                    self.state.update(state='Waiting for Pixel after wake', channels=[])
                    await self.retry_wait(15)
                    continue
                if device is None:
                    self.state.update(state='Scanning',error=None)
                    device=await scanner.find_device_by_filter(
                        lambda d,a:identity(d)==self.pin, timeout=8 if self.handoff else 20)
                    if device is None:
                        self.state.update(state='Waiting for strap')
                        await self.retry_wait(4)
                        continue
                if self.handoff and self.handoff.requested():
                    continue
                await self.session(client,device)
            except Exception as exc:
                fails=0 if time.monotonic()-began>90 else fails+1
                if fails%3==0:
                    device=None
                delay=min(60,2**min(6,fails+1))
                msg='Low disk space · recording suspended' if isinstance(exc,OSError) and str(exc)=='Low disk space' else type(exc).__name__
                if isinstance(exc,sqlite3.Error):
                    self.store.db.rollback()
                self.state.update(state='Reconnecting',retryIn=delay,error=msg)
                await self.retry_wait(delay)
