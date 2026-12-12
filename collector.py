"""BLE control stays on the PC. The web service has no write access."""
import asyncio
import time
from contextlib import suppress
from archive import standalone_measurement
import ownership
import protocol as p
from ble_recorder import bleak_api, select_device


class Transfer:
    """Standalone preview only. The enrolled recorder owns all strap receipts."""
    def __init__(self, archive, advance=False, *, history=False, trace=None):
        if advance:
            raise ValueError('Standalone history receipts are disabled')
        self.archive = archive
        self.history = history
        self.trace = trace
        self.records = 0
        self.finished = None
        self.streams = {c: p.Stream() for c in p.NOTIFY}
        if not archive.demo:
            if ownership.authorized_start(archive.since) != ownership.cutoff(archive.db):
                raise ValueError('Missing or inconsistent collection boundary')

    def ingest(self, channel, data, received):
        # Only the deterministic simulator may retain the original fragments.
        if self.trace and self.archive.demo:
            self.trace.record(channel, data, received)
        if channel in self.streams:
            stream = self.streams[channel]
            frames = stream.feed(data)
            if stream.errors:
                raise ValueError('CRC or framing error. Preview stopped.')
        else:
            frames = [data]
        for raw in frames:
            if channel == p.DATA and raw[4] == 49:
                if raw[6] in (2, 3):
                    self.finished = 'Preview complete. No history receipt sent.'
                # Markers are transport state, never a personal measurement.
                if not self.archive.demo:
                    if self.finished and self.history:
                        break
                    continue
            if not self.archive.demo and not standalone_measurement(
                    channel, raw, received, self.archive.since, history=self.history):
                continue
            kind = self.archive.add(channel, raw, received)
            if kind == 'history':
                self.records += 1
            if self.trace and not self.archive.demo:
                self.trace.record(channel, raw, received)
        return []


async def collect(args, archive, status, *, emulator=None, trace=None):
    if getattr(args, 'advance', False):
        raise ValueError('Standalone history receipts are disabled')
    history = args.action == 'sync'
    listen = getattr(args, 'listen', False)
    vendor = getattr(args, 'vendor', False) or args.raw
    if history and (not vendor or args.raw):
        raise ValueError('History preview requires explicit vendor permission')
    if args.standard and vendor:
        raise ValueError('Choose standard or vendor mode')
    if args.raw and not 0 < args.seconds <= 300:
        raise ValueError('Raw mode requires a duration up to 300 seconds')
    if archive.demo and emulator is None:
        raise ValueError('A simulation archive cannot capture real devices')
    if history and not archive.demo:
        if ownership.authorized_start(getattr(args, 'owned_since', None)) != archive.since:
            raise ValueError('History preview requires the saved collection start')
    transfer = Transfer(archive, history=history, trace=trace)
    if emulator is None:
        client_cls, _ = bleak_api()
    else:
        client_cls = emulator
    status.update(state='Searching', error=None)
    try:
        device = await select_device(args.device, args.scan_seconds) if emulator is None else 'simulation'
    except ValueError as exc:
        raise ConnectionError(str(exc)) from exc
    q = asyncio.Queue(4096)
    overflow = False
    detached = False
    seq = 0

    def push(channel, data):
        nonlocal overflow
        try:
            when=time.time() if emulator is None else emulator.when
            q.put_nowait((channel, bytes(data), when))
        except asyncio.QueueFull:
            overflow = True

    def lost(_):
        nonlocal detached
        detached = True

    async with client_cls(device, timeout=25, disconnected_callback=lost) as client:
        if trace:
            trace.inventory(client.services)
        def char(c):
            return client.services.get_characteristic(c)

        async def send(code, arg=None):
            nonlocal seq
            if not vendor or listen or code not in (3, 22, 26, 35, 63):
                raise ValueError('Unsupported standalone control')
            await asyncio.wait_for(client.write_gatt_char(
                char(p.WRITE), p.command(code, seq, arg), response=True), 12)
            seq = (seq+1) % 256

        custom = bool(vendor and char(p.WRITE) and char(p.DATA))
        if listen and (args.raw or history):
            raise ValueError('Listen mode does not request streams')
        if history and not custom:
            raise ValueError('WHOOP 4.0 command and data channels required for history.')
        if args.raw and not custom:
            raise ValueError('Raw mode requires the WHOOP 4.0 service.')
        channels = []
        for c in ((*p.NOTIFY, p.HR, p.BATTERY) if custom else (p.HR, p.BATTERY)):
            ch = char(c)
            if ch and {'notify','indicate'}.intersection(ch.properties):
                def callback(_, data, channel=c):
                    push(channel, data)
                try:
                    await client.start_notify(ch, callback)
                    channels.append(c)
                except Exception as exc:
                    if not trace or c==p.DATA:
                        raise
                    trace.issue('subscribe',c,type(exc).__name__)
        if trace:
            trace.channels(channels)
        if custom and p.DATA not in channels:
            raise ValueError('WHOOP data notifications unavailable.')
        if not custom and p.HR not in channels:
            raise ValueError('No supported measurement channel. Run inspect.')
        status.update(state='Connected', channels=[c[:8] for c in channels])
        started = last_commit = last_history = time.monotonic()
        last_battery = -1000
        last_packet = started
        toggled = []
        try:
            if custom and not listen:
                await send(26)
                if history or not trace:
                    await send(35)
                if history:
                    if emulator is None:
                        await asyncio.sleep(1)
                    await send(22)
                else:
                    toggled.append(3)
                    await send(3)
                    if args.raw:
                        toggled.append(63)
                        await send(63)
            while not args.seconds or time.monotonic()-started < args.seconds:
                if overflow or detached:
                    raise ConnectionError('Buffer full' if overflow else 'Bluetooth disconnected')
                now = time.monotonic()
                if now-last_commit >= 1:
                    archive.db.commit()
                    last_commit = now
                if now-last_battery > 300 and not history:
                    last_battery = now
                    battery = char(p.BATTERY)
                    if battery and 'read' in battery.properties:
                        with suppress(Exception):
                            push(p.BATTERY, await asyncio.wait_for(client.read_gatt_char(battery),5))
                if history and now-last_history > 35:
                    raise TimeoutError('No history progress for 35s. Check strap clock and pairing.')
                if not history and now-last_packet > 45:
                    raise TimeoutError('No measurement notifications for 45s. Check fit and pairing.')
                if emulator is not None and q.empty():
                    if not emulator.pump():
                        if history:
                            raise TimeoutError('No simulated history boundary')
                        break
                try:
                    c, chunk, when = await asyncio.wait_for(q.get(), .5)
                except asyncio.TimeoutError:
                    continue
                if c in (p.DATA,p.HR):
                    last_packet = time.monotonic()
                before = transfer.records
                transfer.ingest(c,chunk,when)
                if before != transfer.records:
                    last_history = time.monotonic()
                if history and transfer.finished:
                    print(transfer.finished, flush=True)
                    status['state'] = transfer.finished
                    return
            if history:
                raise TimeoutError('Transfer duration reached before completion. Local records preserved.')
            if any(s.buf for s in transfer.streams.values()) and trace:
                trace.issue('end',p.DATA,'partial-frame')
        finally:
            for code in reversed(toggled):
                if client.is_connected:
                    try:
                        await send(code,b'\0')
                    except Exception as exc:
                        if trace:
                            trace.issue('stop',str(code),type(exc).__name__)
                        print('Stream stop unconfirmed',code,flush=True)
                elif trace:
                    trace.issue('stop',str(code),'disconnected')
            archive.db.commit()
            if status['state']=='Connected':
                status['state']='Disconnected'


async def run(args, archive, status):
    backoff = 3
    while True:
        try:
            return await collect(args, archive, status)
        except Exception as exc:
            status.update(state='Disconnected',error=str(exc))
            if args.action != 'live' or args.seconds or isinstance(exc, (ValueError, OSError)) and not isinstance(exc, (ConnectionError,TimeoutError)):
                raise
            print(f'{exc}. Retrying in {backoff}s',flush=True)
            await asyncio.sleep(backoff)
            backoff = min(60,backoff*2)


async def watch(args, archive, status):
    """Retry discovery and transport failures. Fail closed on decoding or storage errors."""
    from argparse import Namespace
    from datetime import datetime, timezone
    settings = Namespace(**vars(args))
    settings.action = 'sync'
    while True:
        try:
            await collect(settings, archive, status)
            status['last_sync'] = datetime.now(timezone.utc).isoformat()
            print(status['last_sync'],status['state'], flush=True)
        except (ConnectionError, TimeoutError, asyncio.TimeoutError) as exc:
            status.update(state='Awaiting strap', error=str(exc))
            print('Retrying later:', exc, flush=True)
        except Exception as exc:
            if not type(exc).__module__.startswith('bleak'):
                raise
            status.update(state='Bluetooth unavailable', error=str(exc))
            print('Bluetooth issue:', exc, flush=True)
        await asyncio.sleep(max(60,args.interval))
