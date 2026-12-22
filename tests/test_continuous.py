import asyncio, json, plistlib, tempfile, threading, unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.request import urlopen,Request
from urllib.error import HTTPError
from unittest.mock import patch
import archive, continuous as c, protocol as p, strap_sim as sim, station, monitor, lab

D=NS(address='my selected strap')
PIN=c.identity(D)

class Client:
    def __init__(self,mode='pulse'):
        self.mode=mode
        self.services=sim.Services(False)
        self.commands=[]
        self.cb={}
        self.is_connected=True
    def __call__(self,dev,**kwargs):
        assert dev==D
        return self
    async def __aenter__(self): return self
    async def __aexit__(self,*args): self.is_connected=False
    async def start_notify(self,ch,fn):
        self.cb[ch.uuid]=fn
        if ch.uuid==p.HR:
            fn(ch,bytes([22,73,90,3]))
    async def read_gatt_char(self,ch):
        assert ch.uuid==p.BATTERY
        return bytes([12 if self.mode=='low' else 83])
    async def write_gatt_char(self,ch,raw,response):
        assert ch.uuid==p.WRITE and response
        self.commands.append((raw[6],raw[7]))
        if raw[6]==63 and raw[7]==1:
            if self.mode=='reject':
                raise PermissionError
            for b in (sim.burst(0),sim.burst(1,True)):
                self.cb[p.DATA](None,b[:3])
                self.cb[p.DATA](None,b[3:])
        if self.mode=='nostop' and raw[7]==0:
            raise OSError


class Continuous(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)
        self.store=archive.Archive(self.path/'db',PIN,pinned=True,compact=True)
        self.s={}
        self.r=c.Recorder(self.store,PIN,self.s,raw=True)
    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()
    def test_reconnect(self):
        class Scanner:
            @staticmethod
            async def find_device_by_filter(test,timeout):
                assert test(D,None) and not test(NS(address="other"),None)
                return D
        runs=[]
        async def fake(client,device):
            runs.append(device)
            if len(runs)==2:
                raise asyncio.CancelledError
            raise ConnectionError
        async def skip(t):
            self.assertLessEqual(t,60)
        with patch.object(c,'bleak_api',return_value=(Client,Scanner)),patch.object(self.r,'session',fake),patch('asyncio.sleep',skip):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(self.r.run())
        self.assertEqual(runs,[D,D])

    def test_downsample(self):
        for i in range(1200):
            self.store.add(p.HR,bytes([0,72]),i+(60 if i>600 else 0))
        data=monitor.overview(self.store.db,{},3600,now=1300)
        self.assertEqual(sum(r[2] for r in data['hr']['points']),1)
        self.assertEqual(data['hr']['n'],1200)

    def test_device(self):
        with self.assertRaises(ValueError):
            asyncio.run(self.r.session(Client(),NS(address='another strap')))
        self.assertEqual(self.s['connections'],0)

    def test_stalled_open_or_close_keeps_guard_until_disconnected(self):
        class Stalled(Client):
            async def __aenter__(self):
                if self.mode == 'open':
                    await asyncio.Event().wait()
                return self

            async def __aexit__(self, *args):
                await asyncio.Event().wait()

            async def disconnect(self):
                if self.refuse:
                    raise OSError('link still held')
                self.is_connected = False

        async def check(mode):
            device = Stalled(mode)
            device.refuse = True
            with self.assertRaises(asyncio.TimeoutError):
                await self.r.session(device, D, duration=.01)
            self.assertIs(self.r.link, device)
            self.assertFalse(await self.r.link_closed())
            device.refuse = False
            self.assertTrue(await self.r.link_closed())
            self.assertIsNone(self.r.link)
            self.assertEqual(device.commands, [])

        with patch.object(c, 'LINK_OPEN_TIMEOUT', .1), patch.object(c, 'LINK_CLOSE_TIMEOUT', .05):
            for mode in ('open', 'close'):
                with self.subTest(mode=mode):
                    asyncio.run(check(mode))

    def test_live(self):
        a=Client()
        asyncio.run(self.r.session(a,D,duration=.05))
        self.assertEqual(a.commands,[])
        self.assertEqual(archive.info(self.store.db)['counts'],{'standard':1,'battery':1})
        self.assertEqual(self.s['model'],'WHOOP 4.0 service')

    def test_pulse_during_battery_read(self):
        recorder = self.r
        observed = []

        class Delayed(Client):
            async def read_gatt_char(self, ch):
                await asyncio.sleep(.025)
                observed.append(recorder.feed.seq)
                return await super().read_gatt_char(ch)

        asyncio.run(self.r.session(Delayed(), D, duration=.05))
        self.assertEqual(observed, [1])

    def test_recent_raw_on_restart(self):
        self.store.add(p.DATA, sim.burst(0))
        self.r = c.Recorder(self.store, PIN, self.s, raw=True)
        client = Client()
        async def watch():
            task = asyncio.create_task(self.r.session(client, D, duration=.1))
            try:
                await asyncio.sleep(.05)
                self.assertIn('Protecting pulse', self.s['raw'])
            finally:
                await task

        with patch.object(c, 'RAW_DELAY', 0), patch('continuous.shutil.disk_usage', return_value=NS(free=8*c.GB)):
            asyncio.run(watch())
        self.assertFalse(client.commands)
        self.assertEqual(self.s['raw'], 'Offline')
    def accelerated(self,client):
        with patch.object(c,'RAW_DELAY',0),patch('continuous.shutil.disk_usage',return_value=NS(free=8*c.GB)):
            asyncio.run(self.r.session(client,D,duration=.1))
    def test_default_session_only_uses_standard_channels(self):
        self.r = c.Recorder(self.store, PIN, self.s)
        a = Client()
        self.accelerated(a)
        self.assertEqual(a.commands, [])
        self.assertEqual(set(a.cb), {p.HR, p.BATTERY})
        self.assertIsNone(self.r.recovery)

    def test_raw(self):
        a=Client()
        self.accelerated(a)
        self.assertEqual(a.commands,[(63,1),(63,0)])
        self.assertFalse(self.r.stop_pending)
        self.assertEqual(len(lab.last_wave(self.store.db,0,1e11)['wave']['ay']),100)
        self.assertEqual(len(lab.optical_wave(self.store.db,0,1e11)['wave']['ppg']),419)
        self.assertTrue(all(w=='{}' for (w,) in self.store.db.execute('select wave from packets')))

    def test_waveforms_do_not_mask_stalled_compact_or_missing_lanes(self):
        r = self.r
        with patch.object(c.time, 'monotonic', return_value=100):
            r.publish(100, 'realtime', {'hr': None}, {})
        self.assertFalse(r.compact_stalled(112, 115))
        with patch.object(c.time, 'monotonic', return_value=130):
            r.publish(130, 'motion', {'hr': 77}, {})
            r.publish(130, 'optical', {}, {'A': [], 'B': [], 'C': [], 'D': []})
            self.assertTrue(r.compact_stalled(130, 115))
            self.assertEqual(r.missing_burst(130, 100), 'optical')
            r.publish(130, 'optical', {'span_C': 0}, {})
            self.assertIsNone(r.missing_burst(130, 100))
            self.assertEqual(self.s['raw'], 'Receiving')
        self.assertEqual(r.missing_burst(156, 100), 'motion')

    def test_already_streaming_never_claims_or_stops_high_rate(self):
        class Paired(Client):
            async def start_notify(self, ch, fn):
                await super().start_notify(ch, fn)
                if ch.uuid == p.DATA:
                    fn(ch, sim.burst(0))
                    fn(ch, sim.burst(1, True))
                    await asyncio.sleep(.01)
        client = Paired()
        self.accelerated(client)
        self.assertEqual(client.commands, [])
        self.assertTrue(self.r.receiving_bursts(c.time.monotonic()))
        self.assertFalse(self.r.receiving_bursts(c.time.monotonic()+5))
        self.assertFalse(self.r.stop_pending)
        # A new session with no incoming bursts must still request them.
        following = Client()
        self.accelerated(following)
        self.assertEqual(following.commands, [(63,1),(63,0)])

    def test_raw_hold_survives_reload_without_changing_deadline(self):
        with patch.object(c.time, 'time', return_value=1000) as wall:
            self.r.defer_raw()
            self.r.defer_raw()
            wall.return_value = 1200
            resumed = c.Recorder(self.store, PIN, {}, raw=True)
            self.assertAlmostEqual(resumed.raw_resume-c.time.monotonic(),1600,delta=1)
            self.assertEqual(resumed.raw_failures,2)
            wall.return_value = 2801
            self.assertEqual(c.Recorder(self.store, PIN, {}, raw=True).raw_resume,0)
            self.r.hold_path.write_text('broken')
            self.r.mark(63,True)
            guarded = c.Recorder(self.store, PIN, {}, raw=True)
            self.assertAlmostEqual(guarded.raw_resume-c.time.monotonic(),900,delta=1)
            self.assertEqual(guarded.stop_pending,{63})

    def test_reject(self):
        a=Client('reject')
        self.accelerated(a)
        self.assertEqual(a.commands,[(63,1),(63,0)])
        self.assertIn('standard',archive.info(self.store.db)['counts'])
    def test_interrupted_raw_keeps_pulse(self):
        class Flaky(Client):
            def __call__(self, dev, **kwargs):
                self.disconnect = kwargs['disconnected_callback']
                return super().__call__(dev, **kwargs)

            async def write_gatt_char(self, ch, raw, response):
                await super().write_gatt_char(ch, raw, response)
                if self.commands[-1] == (63, 1):
                    self.is_connected = False
                    self.disconnect()

        with self.assertRaises(ConnectionError):
            self.accelerated(Flaky())
        self.assertEqual(self.r.stop_pending, {63})
        resumed = Client()
        self.accelerated(resumed)
        self.assertEqual(resumed.commands, [(63, 0)])
        self.assertFalse(self.r.stop_pending)
        self.assertEqual(archive.info(self.store.db)['counts']['standard'], 2)
        self.assertEqual(self.s['rawInterruptions'], 1)
        self.r.raw_resume = 0
        recovered = Client()
        self.accelerated(recovered)
        self.assertEqual(recovered.commands, [(63, 1), (63, 0)])
    def test_resume_stop(self):
        a=Client('nostop')
        self.accelerated(a)
        self.r=c.Recorder(self.store,PIN,self.s,raw=False)
        self.assertEqual(self.r.stop_pending,{63})
        passive=Client()
        self.accelerated(passive)
        self.assertEqual(passive.commands,[])
        self.assertEqual(set(passive.cb), {p.HR, p.BATTERY})
        self.assertEqual(self.r.stop_pending,{63})
        # Preserve the unfinished stop until controls have been authorized.
        self.r=c.Recorder(self.store,PIN,self.s,raw=True)
        a=Client()
        self.accelerated(a)
        self.assertEqual(a.commands,[(63,0)])
        self.assertFalse(self.r.stop_pending)
    def test_low(self):
        a=Client('low')
        self.accelerated(a)
        self.assertFalse(a.commands)
        self.assertIn('disk',self.r.raw_blocked(True,c.GB,1,False))
    def test_charge_reads_during_history(self):
        r = self.r
        r.recovery = NS(active=True, requested=True)
        self.assertTrue(r.charge_query_due(0))
        r.battery_at = r.event_at = 100
        r.battery = 75
        self.assertFalse(r.charge_query_due(260))
        self.assertTrue(r.charge_query_due(265))
        self.assertEqual(r.raw_blocked(True, 8*c.GB, 281, True), 'Waiting for battery')
        r.battery = 25
        self.assertTrue(r.charge_query_due(160))
        r.battery = 20
        self.assertEqual(r.raw_blocked(True, 8*c.GB, 160, True), 'Paused · low charge')
        r.battery = 75
        r.recovery.active = False
        self.assertTrue(r.charge_query_due(160))
        r.recovery = None
        self.assertFalse(r.charge_query_due(159))
        self.assertTrue(r.charge_query_due(160))
    def test_import(self):
        for n,name in enumerate((D.address,'wrong','demo')):
            with closing(archive.Archive(self.path/f'auto-{n}/attempt-1/recording.sqlite',name)) as old:
                old.add(p.HR,bytes([0,72]))
                old.add(p.BATTERY,bytes([10]))
                old.add(p.DATA,sim.historical(1,24))
        self.assertEqual(c.import_previous(self.path,self.store,PIN),(2,0))
        self.assertEqual(c.import_previous(self.path,self.store,PIN),(0,0))
        self.assertEqual(archive.info(self.store.db)['counts'],{'standard':1,'battery':1})
    def test_trend(self):
        self.assertEqual(monitor.trend([])['direction'],'unknown')
        self.assertIsNone(monitor.trend([(0,10),(1,22)])['per_hour'])
        self.assertEqual(monitor.trend([(i*300,60-i) for i in range(13)])['per_hour'],-12)
        self.assertEqual(monitor.trend([(1,30),(10,40),(20,38)])['delta'],-2)
        self.assertEqual(monitor.trend([(1,30),(1000,60)])['direction'],'unknown')
    def test_gap(self):
        for t in (2,4,50):
            self.store.add(p.HR,bytes([16,75,0,3]),t)
        self.store.add(p.HR,bytes([0,0]),5)
        self.store.add(p.BATTERY,b'\x11',5)
        d=monitor.overview(self.store.db,{},300,now=4000)
        self.assertEqual((d['gaps'],d['hr']['n'],d['zero'],d['trend']['level']),(1,3,1,17))
        self.assertEqual(d['rr']['median'],750)
    def test_background(self):
        spec=plistlib.loads(plistlib.dumps(station.login_spec()))
        self.assertTrue(spec['RunAtLoad'])
        self.assertEqual(spec['ProgramArguments'][-1],'--worker')
        self.assertNotIn('--advance',spec['ProgramArguments'])
    def test_server(self):
        self.store.add(p.HR,b'\x00\x46',100)
        self.store.db.commit()
        s=lab.server(self.store.path,{'state':'Offline'},0,'token')
        threading.Thread(target=s.serve_forever,daemon=True).start()
        base=f'http://127.0.0.1:{s.server_port}'
        def request(q):
            return urlopen(Request(base+q,headers={'Authorization':'Bearer token'})).read()
        try:
            self.assertIn(b'Sensor monitor',request('/monitor'))
            for q in ['/api/monitor','/api/export?start=1&end=200']:
                with self.assertRaises(HTTPError) as err:urlopen(base+q)
                self.assertEqual(err.exception.code,401)
            self.assertEqual(json.loads(request('/api/monitor'))['hr']['median'],70)
            self.assertIn(b'standard,70,',request('/api/export?start=1&end=200'))
            with self.assertRaises(HTTPError):request('/api/monitor?span=2')
        finally:
            s.shutdown()
            s.server_close()

    def test_measurement_stall_timeout_and_fallback_recovery(self):
        r = self.r
        r.last_signal = 100.0
        # On-wrist with periodic battery events: must stall at 91 s, not 600 s.
        with patch.object(c.time, 'monotonic', return_value=180.0):
            r.publish(180.0, 'event', {'event': 3, 'charging': 0, 'strap_charge': 80}, {})
        self.assertFalse(r.measurement_stalled(190.0))
        self.assertTrue(r.measurement_stalled(191.0))

        # Confirmed off-wrist (event 10) with fresh events allows up to 600 s before reconnect.
        with patch.object(c.time, 'monotonic', return_value=185.0):
            r.publish(185.0, 'event', {'event': 10}, {})
        self.assertFalse(r.measurement_stalled(250.0))
        with patch.object(c.time, 'monotonic', return_value=680.0):
            r.publish(680.0, 'event', {'event': 3, 'charging': 1, 'strap_charge': 90}, {})
        self.assertFalse(r.measurement_stalled(700.0))
        self.assertTrue(r.measurement_stalled(701.0))

        # Returning on-wrist (event 9) drops back to the 90 s timeout if still silent.
        with patch.object(c.time, 'monotonic', return_value=260.0):
            r.publish(260.0, 'event', {'event': 9}, {})
        self.assertTrue(r.measurement_stalled(260.0))

        # Exiting passive Bluetooth fallback once post-fallback on-wrist pulse arrives.
        r.fallback_at = 300.0
        self.assertFalse(r.should_retry_direct(310.0, False, [p.HR]))
        with patch.object(c.time, 'monotonic', return_value=305.0):
            r.publish(305.0, 'standard', {'hr': 68, 'contact': 1}, {})
        self.assertTrue(r.should_retry_direct(310.0, False, [p.HR]))
        self.assertFalse(r.should_retry_direct(310.0, True, [p.HR]))
        r.fallback_retry_at = 1210.0
        self.assertFalse(r.should_retry_direct(320.0, False, [p.HR]))
        with patch.object(c.time, 'monotonic', return_value=1211.0):
            r.publish(1211.0, 'standard', {'hr': 68, 'contact': 1}, {})
        self.assertTrue(r.should_retry_direct(1215.0, False, [p.HR]))

    def test_fallback_recovers_high_rate_with_parked_history_sync(self):
        # Enrolled archive: history4 starts active ('Checking firmware') even
        # while blocked in Bluetooth fallback. Once on-wrist standard HR arrives,
        # session 1 must exit fallback cleanly and session 2 must immediately
        # restore WHOOP realtime + high-rate motion/optical (no 15-min retry_raw).
        self.store.since = 1
        plan = dict(since=1, cursor=100, limit=50, wrap=1, cleared=0, archive_after=True, backedUp=10)
        self.store.db.execute("INSERT INTO meta VALUES('history4', ?)", (json.dumps(plan),))
        self.store.db.commit()
        self.r = c.Recorder(self.store, PIN, self.s, raw=True)

        class FallbackClient(Client):
            def __init__(self, fail_compact):
                super().__init__()
                self.fail_compact = fail_compact

            async def start_notify(self, ch, fn):
                self.cb[ch.uuid] = fn
                if ch.uuid == p.HR:
                    # Simulate on-wrist standard HR arriving right after fallback.
                    fn(ch, bytes([22, 73, 90, 3]))

        c1 = FallbackClient(fail_compact=True)
        t0 = c.time.monotonic()
        with patch.object(c, 'RAW_DELAY', 0), \
                patch('continuous.shutil.disk_usage', return_value=NS(free=8*c.GB)), \
                patch.object(self.r, 'compact_stalled', return_value=True):
            asyncio.run(self.r.session(c1, D, duration=2.0))
        self.assertLess(c.time.monotonic() - t0, 1.5)
        self.assertEqual(self.s['pulseTransport'], 'Retrying WHOOP realtime')
        self.assertEqual(self.r.retry_raw, 0)
        self.assertIn(p.HR, c1.cb)
        self.assertTrue(self.r.recovery and self.r.recovery.active)
        self.assertFalse(self.r.history_in_flight(self.r.recovery))

        c2 = FallbackClient(fail_compact=False)
        with patch.object(c, 'RAW_DELAY', 0), \
                patch('continuous.shutil.disk_usage', return_value=NS(free=8*c.GB)), \
                patch.object(self.r, 'compact_stalled', return_value=False):
            self.r.battery = 80
            self.r.battery_at = c.time.monotonic()
            asyncio.run(self.r.session(c2, D, duration=2.3))
        self.assertNotIn(p.HR, c2.cb)
        self.assertEqual(self.s['pulseTransport'], 'WHOOP realtime')
        self.assertIn((3, 1), c2.commands)
        self.assertIn((63, 1), c2.commands)
        self.assertEqual(self.s['raw'], 'Offline')  # cleanly stopped on session exit
        counts = archive.info(self.store.db)['counts']
        self.assertGreaterEqual(counts.get('motion', 0), 1)
        self.assertGreaterEqual(counts.get('optical', 0), 1)
