"""BLE control stays on the PC. The web service has no write access."""
import asyncio
import time
from contextlib import suppress
import protocol as p
from whoop_local import bleak_api, select_device


class Transfer:
    """Preview exits at first boundary. Advancing requires explicit CLI opt-in."""
    def __init__(self, archive, advance=False):
        self.archive = archive
        self.advance = advance
        self.started = False
        self.records = 0
        self.last = None
        self.finished = None
        self.receipts = set()
        self.errors = 0
        self.streams = {c: p.Stream() for c in p.NOTIFY}

    def ingest(self, channel, data, received):
        if channel not in p.NOTIFY:
            self.archive.add(channel, data, received)
            return []
        stream = self.streams[channel]
        frames = stream.feed(data)
        if stream.errors:
            raise ValueError('CRC or framing error. Transfer stopped without acknowledging this batch.')
        receipts = []
        for raw in frames:
            kind = self.archive.add(channel, raw, received)
            if raw[4] == 47:
                self.records += 1
                if kind != 'history':
                    self.errors += 1
            if kind != 'marker':
                continue
            if raw[6] == 1:
                self.started = True
            elif raw[6] == 3:
                self.finished = 'Strap reported end of history'
            elif raw[6] == 2:
                self.archive.db.commit()
                if not self.advance:
                    self.finished = 'Preview saved. No history receipt sent.'
                    continue
                if not self.started or not self.records or self.errors or len(raw) < 29:
                    raise ValueError('Incomplete or unsupported batch. Saved locally, cursor unchanged.')
                if any(s.buf for s in self.streams.values()):
                    raise ValueError('Fragment still pending at batch end. Cursor unchanged.')
                end = raw[17:25]
                if end in self.receipts:
                    raise ValueError('Repeated cursor. Stopping transfer.')
                self.archive.receipt(end)
                self.receipts.add(end)
                receipts.append(end)
                self.records = 0
        return receipts


async def collect(args, archive, status, *, emulator=None, trace=None):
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
    listen = getattr(args,'listen',False)
    history = args.action == 'sync'
    transfer = Transfer(archive, history and args.advance)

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
            if listen:
                raise ValueError('Vendor writes disabled in listen mode')
            await asyncio.wait_for(client.write_gatt_char(
                char(p.WRITE), p.command(code, seq, arg), response=True), 12)
            seq = (seq+1) % 256

        custom = bool((char(p.WRITE) or listen) and char(p.DATA)) and not args.standard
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
                if trace:
                    trace.record(c,chunk,when)
                before = transfer.records
                ends = transfer.ingest(c,chunk,when)
                if before != transfer.records or ends:
                    last_history = time.monotonic()
                for end in ends:
                    if not history or not args.advance or overflow or detached:
                        raise ConnectionError('Cannot acknowledge batch')
                    await send(23, b'\1' + end)
                    print('Saved and acknowledged history batch', len(transfer.receipts), flush=True)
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
