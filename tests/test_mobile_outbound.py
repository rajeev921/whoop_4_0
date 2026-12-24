"""Outbound-only transport. All enrollment and report data are synthetic."""
from pathlib import Path
import gzip
import io
import ipaddress
import json
import os
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from mobile import bridge, outbound


class Outbound(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.pairing = bridge.Pairing(self.root)
        self.pairing.issue('0000001234', 'unused', time.time()+60)
        self.key = b'0'*64
        self.reads = []

    def read(self, span):
        self.reads.append(span)
        return b'{"ok":true}'

    def ask(self, line, read=None):
        return outbound.answer(line, self.pairing, read or self.read)

    def test_pending_report_releases_session_and_never_switches_ranges(self):
        release = threading.Event()
        def delayed(span):
            self.reads.append(span)
            release.wait(5)
            return str(span).encode()

        reports = outbound.DeferredReports(delayed, wait=.01)
        first = b'REPORT '+self.key+b' 3600 '
        second = b'REPORT '+self.key+b' 300 -\n'
        self.assertEqual(self.ask(second, reports), (401, b''))
        self.assertIsNone(reports.ready)
        try:
            self.assertEqual(self.ask(first+b'0000001234\n', reports), (202, b''))
            self.assertEqual(self.ask(second, reports), (202, b''))
            self.assertTrue(self.pairing.paired(self.key))
        finally:
            release.set()
        self.assertTrue(reports.ready.wait(2))
        reports.wait = 1
        self.assertEqual(self.ask(second, reports), (200, b'300'))
        self.assertEqual(self.reads, [3600, 300])

    def test_finished_report_consumed_once_and_worker_failure_is_retryable(self):
        reports = outbound.DeferredReports(self.read, wait=1)
        self.assertEqual(reports(300), b'{"ok":true}')
        with patch.object(reports, 'read', side_effect=ValueError()):
            self.assertIsNone(reports(300))
        self.assertEqual(reports(300), b'{"ok":true}')
        self.assertEqual(self.reads, [300, 300])

    def test_subnet(self):
        config = '192.168.11.2', ipaddress.ip_network('192.168.11.0/24')
        for bad in (None, '', 'not-a-host', '::1', '127.0.0.1', '8.8.8.8',
                    '192.168.11.0', '192.168.11.255', '192.168.11.2', '192.168.12.2'):
            self.assertIsNone(outbound.local_peer(bad, config))
        self.assertEqual(outbound.local_peer('192.168.11.9', config), '192.168.11.9')
        self.assertIsNone(outbound.local_peer('192.168.11.9', None))

    def test_scoped_commands(self):
        for request in [b'', b'GET /report?span=3600 HTTP/1.1\r\n', b'REPORT f 3600 -\n',
                        b'REPORT '+self.key+b' 600 -\n', b'REPORT '+self.key+b' 3600 123\n',
                        b'REPORT '+self.key+b' 3600 -\nOTHER', b'ALARM '+self.key+b' 3600 -\n']:
            self.assertEqual(self.ask(request), (400,b''))
        self.assertEqual(self.ask(b'REPORT '+self.key+b' 3600 -\n'), (401,b''))
        self.assertEqual(self.reads, [])

    def test_ownership_and_replay(self):
        first = b'REPORT '+self.key+b' 3600 0000001234\n'
        self.assertEqual(self.ask(first)[0], 200)
        self.assertEqual(self.ask(first)[0], 200)  # Lost enrollment reply, same key only.
        self.assertEqual(self.ask(first.replace(self.key,b'2'*64)), (403,b''))
        for span in (300,3600,21600,86400,604800):
            self.assertEqual(self.ask(b'REPORT '+self.key+b' '+str(span).encode()+b' -\n')[0],200)
        code, zipped = self.ask(b'REPORTZ '+self.key+b' 300 -\n')
        self.assertEqual(code, 200)
        self.assertEqual(gzip.decompress(zipped), b'{"ok":true}')
        self.assertEqual(self.reads,[3600,3600,300,3600,21600,86400,604800,300])
        self.assertEqual(self.ask(first, lambda _: b'x'*(outbound.MAX_REPORT+1)), (503,b''))
        self.assertEqual(self.ask(first, lambda _: 1/0), (503,b''))

    def test_lockout(self):
        for i in range(8):
            self.assertEqual(self.ask(b'REPORT '+self.key+b' 3600 9999999999\n')[0],
                             403 if i<7 else 429)
        self.assertEqual(self.ask(b'REPORT '+self.key+b' 3600 0000001234\n')[0],403)
        self.assertFalse(self.pairing.client.exists())
        self.assertFalse(self.reads)

    def exchange(self, verb, payload, sent=None):
        line = b' '.join((verb, self.key, str(len(payload)).encode())) + b'\n'
        with patch.object(bridge, 'BASE', self.root):
            return outbound.exchange(line, io.BytesIO(payload), self.pairing, sent)

    def test_sync_body_limit_and_reply(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='off', rows=[])
        raw = json.dumps(request).encode().ljust(outbound.MAX_SYNC)
        reply = dict(ack=5, macVerified=0, verified=0)
        for verb, body in ((b'SYNC', raw), (b'SYNCZ', gzip.compress(raw))):
            with self.subTest(verb=verb), patch('pixel_sync.sync', return_value=reply.copy()) as sync:
                sent = {}
                code, payload = self.exchange(verb, body, sent)
                self.assertEqual(code, 200)
                sync.assert_called_once_with(self.root, request)
                self.assertEqual(json.loads(gzip.decompress(payload) if verb == b'SYNCZ' else payload), dict(reply, watching=False))
                self.assertEqual(sent['progress'], dict(phoneThrough=42, macThrough=5))

    def test_workout_copy_is_offered_once_and_never_delays_sync(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='off', rows=[])
        plain = json.dumps(request).encode()
        rows = json.dumps(dict(request, workouts=dict(rows=[[1, 1]]))).encode()
        sent, clock = {}, [50.0]
        with patch('pixel_sync.sync', side_effect=lambda *_: dict(ack=5, macVerified=0, verified=0)) as sync, \
                patch('pixel_sync.workouts', side_effect=[OSError(), dict(rev=0), dict(rev=1), ValueError(),
                                                         dict(rev=1)]) as copy, \
                patch.object(outbound.time, 'monotonic', side_effect=lambda: clock[0]):
            for wait, body, expected in ((0, plain, None), (599, plain, None), (1, plain, dict(rev=0)),
                                         (5, plain, None), (5, rows, dict(rev=1)), (5, rows, None),
                                         (599, plain, None), (1, plain, dict(rev=1))):
                clock[0] += wait
                code, payload = self.exchange(b'SYNC', body, sent)
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(payload).get('workouts'), expected)
            self.assertEqual(copy.call_count, 5)
            for call in sync.call_args_list:
                self.assertEqual(call.args, (self.root, request))

    def test_a_large_workout_page_never_blocks_the_recordings(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        body = json.dumps(dict(v=1, source='a'*32, after=42, mode='off', rows=[], workouts=dict(want=0))).encode()
        with patch('pixel_sync.sync', side_effect=lambda *_: dict(ack=5, macVerified=0, verified=0)), \
                patch('pixel_sync.workouts', return_value=dict(rev=0, rows=['x'*outbound.MAX_REPORT])):
            code, payload = self.exchange(b'SYNC', body, {})
        self.assertEqual((code, json.loads(payload)), (200, dict(ack=5, macVerified=0, verified=0, watching=False)))

    def test_only_bounded_pixel_cleanup_counters_reach_status(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='off', rows=[])
        sent = {}
        with patch('pixel_sync.sync', return_value=dict(ack=5, macVerified=0, verified=0)) as sync:
            for bad in ([1], [1,2,3,4,True], [1,2,3,4,-1], [1,2,3,4,'secret']):
                raw = json.dumps(dict(request, storage=bad)).encode()
                self.assertEqual(self.exchange(b'SYNC', raw, sent)[0], 400)
            sync.assert_not_called()
            raw = json.dumps(dict(request, storage=[300,100,123,385,120])).encode()
            self.assertEqual(self.exchange(b'SYNC', raw, sent)[0], 200)
            sync.assert_called_once_with(self.root, request)
            self.assertEqual(sent['progress']['pixelStorage'],
                             dict(rawFrames=300, removed=100, checked=123, uploaded=385, uploadedAt=120))

    def test_spent_slot_ack_requires_successful_grant_cache_update(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        body = json.dumps(dict(v=1, source='a'*32, after=42, mode='off', used=['b'*32], rows=[])).encode()
        with patch('pixel_sync.sync', side_effect=lambda *_: dict(ack=5, macVerified=4, verified=3)), \
                patch('pixel_drive.offer', side_effect=[OSError(), None, dict(slots=[])]):
            for expected in [False, False, True]:
                code, payload = self.exchange(b'SYNC', body, {})
                self.assertEqual(code, 200)
                self.assertIs(json.loads(payload).get('usedAccepted', False), expected)

    def test_grant_pool_shrink_does_not_resend_remaining_capabilities(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        body = json.dumps(dict(v=1, source='a'*32, after=42, mode='off', rows=[])).encode()
        sent = {}
        grants = [{'slots': [[k*32, 'dummy'] for k in group]} for group in ('bc', 'c', 'cd', 'cd')]
        with patch('pixel_sync.sync', side_effect=lambda *_: dict(ack=5, macVerified=4, verified=3)), \
                patch('pixel_drive.offer', side_effect=grants):
            for session, expected in ((sent, True), (sent, False), (sent, True), ({}, True)):
                code, payload = self.exchange(b'SYNC', body, session)
                self.assertEqual(code, 200)
                self.assertEqual('drive' in json.loads(payload), expected)

    def test_own_upload_access_reaches_a_connected_phone_once(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        body = json.dumps(dict(v=1, source='a'*32, after=42, mode='off', rows=[])).encode()
        sent = {}
        own = dict(url='synthetic', key='synthetic')
        with patch('pixel_sync.sync', side_effect=lambda *_: dict(ack=5, macVerified=4, verified=3)), \
                patch('pixel_drive.offer', side_effect=[dict(slots=[]), dict(slots=[], access=own),
                                                        dict(slots=[], access=own)]):
            for expected in (None, own, None):
                code, payload = self.exchange(b'SYNC', body, sent)
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(payload).get('drive', {}).get('access'), expected)

    def test_upload_diagnostics_are_negotiated_and_separate_from_receipts(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='off', rows=[])
        grant = {'slots': [['b'*32, 'synthetic-private-grant']]}
        reply = dict(ack=5, macVerified=4, verified=3, role='wait')
        sent = {}
        with patch('pixel_sync.sync', side_effect=lambda *_: reply.copy()) as sync, \
                patch('pixel_drive.offer', return_value=grant):
            code, payload = self.exchange(b'SYNC', json.dumps(request).encode(), sent)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(payload)['drive'],
                             dict(grant, storageReport=True, uploadReport=True))
            self.assertNotIn('pixelStorage', sent['progress'])
            # A repeated grant is omitted on the same connection. No Drive
            # verification exists here, even if the Pixel reports an upload.
            counters = [300, 100, 123, 385, 120, 200, 429, 12, 340]
            body = json.dumps(dict(request, storage=counters)).encode()
            code, payload = self.exchange(b'SYNCZ', gzip.compress(body), sent)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(gzip.decompress(payload)),
                             dict(ack=5, macVerified=0, verified=0, role='wait', watching=False))
            sync.assert_called_with(self.root, request)
            storage = dict(rawFrames=300, removed=100, checked=123, uploaded=385,
                           uploadedAt=120, attemptedAt=200, http=429, reason=12, retryAt=340)
            self.assertEqual(sent['progress'], dict(phoneThrough=42, macThrough=5, pixelStorage=storage))
            status = outbound.Status(self.root)
            status.progress = sent['progress']
            status('Synced')
            self.assertEqual(json.loads(status.path.read_bytes())['pixelStorage'], storage)
            self.assertNotIn('synthetic-private-grant', status.path.read_text())
            # A new connection receives a new advertisement. An old Pixel
            # can still omit counters entirely on both exchanges.
            code, payload = self.exchange(b'SYNC', json.dumps(request).encode(), {})
            self.assertEqual(code, 200)
            self.assertIs(json.loads(payload)['drive']['uploadReport'], True)

    def test_secondary_rests_bound_to_new_format_and_disjoint(self):
        now = int(time.time())
        since = (now-86400)*1000
        row = ['2026-03-01', now-30000, now-4000, 340, 51, True, False, 4, 0,
               5, 3, [0,0,0,.1,0,0,0,6]]
        extra = [[now-3500, now-500, 49]]
        def verify(build, spans):
            return outbound.checked_nights([build, 1, 0, False, now, [row+[spans]]],
                                           since, now)['days'][0]
        result = verify(34, extra)
        self.assertEqual(result.pop('episodes'), [dict(start=now-3500, end=now-500, restMin=49)])
        self.assertEqual(result, outbound.checked_nights(
            [33, 1, 0, False, now, [row]], since, now)['days'][0])
        for build, spans in [(33, extra), (34, extra*2), (34, None),
                             (34, [[now-5000, now-500, 50]]),
                             (34, [[now-3500, now-500, 51]]),
                             (34, [[now-90000, now-89000, 10]]),
                             (34, [[now-500, now+60, 2]])]:
            with self.assertRaises(ValueError):
                verify(build, spans)

    def test_build_46_compares_three_weeks_and_counts_naps(self):
        now = int(time.time())
        since = (now-86400)*1000
        def verify(build, baseline, following, longer):
            # Seven hours more sleep than usual are clipped at three.
            row = ['2026-03-01', now-30000, now-4000, 340, 65, True, False, baseline, 0,
                   following, 1, [0,0,0,3,0,0,0,longer], []]
            return outbound.checked_nights([build, 1, 0, False, now, [row]], since, now)['days'][0]
        self.assertEqual(verify(46, 21, 21, 900)['baselineNights'], 21)
        self.assertEqual(verify(46, 7, 8, 60)['nextBaselineNights'], 8)
        self.assertEqual(verify(45, 7, 7, 60)['baselineNights'], 7)
        for bad in ((45, 21, 21, 60), (45, 7, 8, 60), (45, 7, 7, 900), (46, 22, 22, 60), (46, 21, 22, 60),
                    (46, 21, 21, 1500)):
            with self.subTest(bad), self.assertRaises(ValueError):
                verify(*bad)

    def test_recovery_verified_before_publication_and_retained_on_reconnect(self):
        now=int(time.time())
        since=(now-86400)*1000
        row=['2026-03-01', now-30000, now-4000, 340, 51, True, False, 4, 0,
             5, 3, [0,0,0,.1,0,0,0,6]]
        check=[24,1,0,False,now,[row]]
        self.assertEqual(self.pairing.pair(b'0000001234',self.key),200)
        request=dict(v=1,source='a'*32,after=5,mode='live',rows=[])
        def send(value):
            reply=dict(v=1, since=since, ack=5, macVerified=0, verified=0)
            with patch('pixel_sync.sync',return_value=reply):
                code, payload=self.exchange(b'SYNC',json.dumps(dict(request,phoneCheck=value)).encode(),{})
                self.assertEqual(code,200)
                self.assertEqual(json.loads(payload)['ack'],5)
                self.assertEqual(json.loads(payload)['recoveryModel'],1)
                self.assertEqual(json.loads(payload)['restModel'],1)
        send(check)
        file=self.root/'night-comparison.json'
        saved=file.read_bytes()
        self.assertEqual(json.loads(saved)['scores'][row[0]]['recovery'],51)
        for key,bad in [(4,50),(5,False),(6,True),(7,1),(9,2),(10,9),(11,[0]*7),(11,[float('nan')]*8)]:
            altered=row.copy()
            altered[key]=bad
            send(check[:5]+[[altered]])
            self.assertEqual(file.read_bytes(),saved)
        send(check[:4])
        self.assertEqual(json.loads(file.read_bytes())['days'][0]['recovery'],51)
        send([34,1,0,False,now,[row+[[[now-3500,now-500,49]]]]])
        enhanced = json.loads(file.read_bytes())
        self.assertEqual(enhanced['days'][0]['episodes'][0]['restMin'],49)
        self.assertNotIn('episodes',enhanced['scores'][row[0]])
        # Corrections replace a prior decision rather than leaving a stale score.
        row[4]=None
        row[5]=False
        row[9]=4
        row[11]=[]
        send(check)
        self.assertIsNone(json.loads(file.read_bytes())['scores'][row[0]]['recovery'])
        request['source']='b'*32
        send(check[:4])
        self.assertFalse(json.loads(file.read_bytes())['scores'])

    def test_motion_supplement_respects_contact_and_cutoff(self):
        import archive
        import ownership
        now = int(time.time()//300)*300
        first = now-900
        pin = 'b'*64
        (self.root/'selected-whoop.sha256').write_text(pin)
        (self.root/'collection-start').write_text(str(first+30))
        store = archive.Archive(self.root/'strap.sqlite',pin,pinned=True)
        self.addCleanup(store.close)
        ownership.initialize(store.db, first+30)
        with store.db:
            for t in range(first+30, now):
                reading = dict(contact_raw=1, gx=1., gy=0., gz=0.)
                if t>=now-300:
                    reading['contact_raw'] = 0
                    reading['contact'] = 0
                elif t==now-500:
                    reading['gx'] = 1.1
                store.db.execute("INSERT INTO packets(t, kind, vals) VALUES (?, 'history', ?)",
                                 (t, json.dumps(reading)))
        result = outbound.MotionSummary(self.root,(first+30)*1000)
        result.worker.join(5)
        self.assertEqual(result.result, [[now-600,299,2]])
        (self.root/'selected-whoop.sha256').write_text('c'*64)
        other = outbound.MotionSummary(self.root,(first+30)*1000)
        other.worker.join(5)
        self.assertIsNone(other.result)

    def test_gap_does_not_hide_measured_drain_or_dilute_comparison(self):
        now = 1800000000
        rows = [[now, 7200000, 3, 104000, 0, 2, 4, 1],
                [now-7200, 3600000, 1, 20000, 1, 2, 0, 1],
                [now-10800, 1800000, 0, 9000, 0, 1, 8, 2],
                [now-12600, 3600000, 1, -1, 3, 2, 7, 3]]
        def summarize(locks, since=0):
            return outbound.power_summary([31, 123, [0]*6, locks], now, since)
        data = summarize(rows)
        gap, clean, partial, mixed = data['intervals']
        self.assertEqual((gap['percentPerHour'],gap['mahPerHour']), (1.5,52))
        self.assertEqual((partial['points'],partial['mahPerHour']), (0,18))
        self.assertIsNone(mixed['mahPerHour'])
        self.assertEqual(data['regularSync']['locks'], 1)
        self.assertEqual(data['regularSync']['mahPerHour'], 20)
        self.assertEqual(data['noSync']['locks'], 0)
        self.assertEqual(data['excluded'], 3)
        self.assertEqual(summarize(rows, (now-7200)*1000)['intervals'], [gap])
        for bad in ([2,0,1],[1,4,1],[2,4,4],[2,9,1],[2,True,1]):
            with self.assertRaises(ValueError):
                summarize([rows[0][:5]+bad])

    def test_power_needs_current_pair_and_never_enters_replication(self):
        from mobile import power_report
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        now = int(time.time())
        since = (now - 86400)*1000
        request = dict(v=1, source='a'*32, after=42, mode='live', rows=[])
        sent = {}
        def send(value):
            reply = dict(v=1, since=since, ack=5, macVerified=0, verified=0)
            body = json.dumps(dict(request, powerCheck=value)).encode()
            with patch('pixel_sync.sync', return_value=reply) as sync:
                code, payload = self.exchange(b'SYNCZ', gzip.compress(body), sent)
                self.assertEqual(code, 200)
                sync.assert_called_once_with(self.root, request)
                self.assertEqual(sent['progress'], dict(phoneThrough=42, macThrough=5))
                return json.loads(gzip.decompress(payload)).get('powerCheck')
        summary = [28, 43000000, [2,1,1,1,1,0],
                   [[now,3600000,1,40000,1],[now-3600,3600000,0,0,1],
                    [now-7200,7200000,3,-1,2],[now-14400,3600000,2,50000,3],
                    [now-18000,900000,1,-1,0]]]
        path = self.root/'pixel-power.json'
        self.assertIsNone(send(summary))
        self.assertFalse(path.exists())
        scope = dict(paired=self.pairing.client.stat().st_mtime_ns, since=since,
                     sourceKey=bridge.digest(request['source'].encode()))
        grant = self.root/'power-consent.json'
        bridge.atomic(grant, json.dumps(scope).encode())
        self.assertEqual(send(None), 1)
        self.assertFalse(path.exists())
        self.assertEqual(send(summary), 1)
        previous = path.read_bytes()
        data = json.loads(previous)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(data['regularSync']['percentPerHour'], .5)
        self.assertEqual(data['regularSync']['mahPerHour'], 20)
        self.assertEqual(data['noSync']['percentPerHour'], 1.5)
        self.assertIsNone(data['noSync']['mahPerHour'])
        self.assertEqual(data['excluded'], 2)
        self.assertNotIn('rows', data)
        self.assertEqual(len(data['intervals']), 5)
        self.assertEqual(data['intervals'][-1]['state'], 0)
        self.assertEqual(data['intervals'][-1]['percentPerHour'], 4)
        self.assertNotIn('micro', data['intervals'][-1])
        for bad in ([28,1000,[0,0,0,1,1,0],[]], [28,1000,summary[2],[[now,900000,1,0,1]]],
                    [28,1000,summary[2],summary[3]*2], [28,1000,summary[2],[[now,3600000,True,0,2]]],
                    {'extra':'text'}):
            self.assertEqual(send(bad), 1)
            self.assertEqual(path.read_bytes(), previous)
        # Match the deployment's Phone/ subdirectory in a private fixture.
        phone = self.root/'Phone'
        phone.mkdir()
        (self.root/'collection-start').write_text(str(since/1000))
        self.pairing.client.rename(phone/'paired.sha256')
        bridge.atomic(phone/'night-comparison.json',json.dumps(dict(scope,build=28)).encode())
        grant.rename(phone/grant.name)
        path.rename(phone/path.name)
        text = power_report.report(phone,now)
        projected = power_report.view(phone,now)
        self.assertNotIn('scope', projected)
        self.assertNotIn('sourceKey', json.dumps(projected))
        self.assertIn('measurement only', text)
        self.assertIn('4.00%/h', text)
        self.assertIn('0.50%/h', text)
        self.assertIn('1.50%/h', text)
        self.assertIn('restored 1', text)
        self.assertIn('last saved', power_report.report(phone,now+600))
        (phone/'paired.sha256').touch()
        with self.assertRaises(ValueError):
            power_report.report(phone,now)

    def test_private_check_is_optional_and_never_part_of_status(self):
        import lab
        import sqlite3
        from contextlib import closing
        now = int(time.time())
        since = (now-86400)*1000
        check = [23, 8, 360, False, now, [['2026-03-01', now-18000, now-3600,
                                         235, 65, True, False, 4, 117]]]
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='live', rows=[])
        sent = {}
        def send(value):
            reply = dict(v=1, since=since, ack=5, macVerified=0, verified=0)
            with patch('pixel_sync.sync', return_value=reply) as sync:
                code, payload = self.exchange(b'SYNC', json.dumps(dict(request, phoneCheck=value)).encode(), sent)
                self.assertEqual(code, 200)
                sync.assert_called_once_with(self.root, request)
                self.assertEqual(json.loads(payload)['phoneCheck'], 1)
                self.assertEqual(sent['progress'], dict(phoneThrough=42, macThrough=5))
        send(check)
        file = self.root/'night-comparison.json'
        good = file.read_bytes()
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(good)['days'][0]['recovery'], 65)
        for bad in ([23, 11, 55, False], [23, 1, 0, 'bad'], check[:5]+[check[5]*9],
                    check[:5]+[[['invalid']]], [23, 1, 0, False, now-901, []]):
            send(bad)
            self.assertEqual(file.read_bytes(), good)
        (self.root/'selected-whoop.sha256').write_text('selected')
        (self.root/'Phone').mkdir()
        pair = self.root/'Phone/paired.sha256'
        self.pairing.client.replace(pair)
        file.replace(self.root/'Phone/night-comparison.json')
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute("CREATE TABLE meta(k,v)")
            db.executemany("INSERT INTO meta VALUES(?,?)", [('device','selected'),('collect_since',since/1000)])
            path = self.root/'strap.sqlite'
            self.assertEqual(lab.paired_comparison(db,path)['days'][0]['recovery'], 65)
            self.assertNotIn('paired', lab.paired_comparison(db,path))
            import os
            os.utime(pair,(now-100, now-100))
            self.assertIsNone(lab.paired_comparison(db,path))

    def test_upload_diagnostics_reject_malformed_before_import(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        request = dict(v=1, source='a'*32, after=42, mode='off', rows=[])
        base = [1, 0, 0, 0, 0]
        with patch('pixel_sync.sync') as sync:
            for extra in ([1], [1, 2, 3], [1, 2, 3, 4, 5], [-1, 0, 0, 0], [1, 600, 0, 0],
                          [1, 0, 13, 0], [1, True, 1, 2], [1, 429.0, 1, 2], [1, 0, 'secret', 2],
                          [253402300800, 0, 0, 0], [1, 0, 0, 253402300800]):
                body = json.dumps(dict(request, storage=base + extra)).encode()
                self.assertEqual(self.exchange(b'SYNC', body, {}), (400, b''))
            sync.assert_not_called()
        self.assertEqual(outbound.storage_report(base + [0, 599, 12, 0])['http'], 599)

    def test_reject_invalid_sync_before_import(self):
        self.assertEqual(self.exchange(b'SYNCZ', b'bad'), (401, b''))
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        raw = b'{}'.ljust(outbound.MAX_SYNC + 1)
        valid = gzip.compress(b'{}')
        corrupt = bytearray(valid)
        corrupt[-8] ^= 1
        with patch('pixel_sync.sync') as sync:
            self.assertEqual(self.exchange(b'SYNC', raw), (400, b''))
            for body in (gzip.compress(raw), valid + gzip.compress(raw[2:]), b'bad',
                         valid[:-1], bytes(corrupt), gzip.compress(b'[]')):
                with self.subTest(size=len(body)):
                    self.assertEqual(self.exchange(b'SYNCZ', body), (400, b''))
            sync.assert_not_called()

    def test_sync_reply_limit_before_compression(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        reply = dict(ack=1, rows=['a' * outbound.MAX_REPORT])
        with patch('pixel_sync.sync', return_value=reply):
            self.assertEqual(self.exchange(b'SYNC', b'{}'), (503, b''))
            self.assertEqual(self.exchange(b'SYNCZ', gzip.compress(b'{}')), (503, b''))

    def test_quiet_only_without_a_watcher(self):
        self.assertEqual(self.pairing.pair(b'0000001234', self.key), 200)
        mark = self.root/'watching'
        body = json.dumps(dict(source='a'*32, after=0)).encode()
        def told():
            with patch('pixel_sync.sync', return_value=dict(ack=0, macVerified=0)):
                code, reply = self.exchange(b'SYNC', body)
            self.assertEqual(code, 200)
            return json.loads(reply)['watching']
        self.assertIs(told(), False)
        mark.touch()
        self.assertIs(told(), True)
        old = time.time() - outbound.WATCHING - 1
        os.utime(mark, (old, old))
        self.assertIs(told(), False)

    def test_mac_dials_tls_client(self):
        subprocess.run(['openssl','req','-new','-newkey','ec','-pkeyopt',
                        'ec_paramgen_curve:prime256v1','-nodes','-x509','-days','1',
                        '-subj','/CN=test.local','-addext','subjectAltName=DNS:test.local',
                        '-keyout',self.root/'server.key','-out',self.root/'server.pem'],
                       check=True,capture_output=True)
        ca = self.root/'server.pem'
        (self.root/'strap-ca.pem').write_bytes(ca.read_bytes())
        self.assertRegex(outbound.service_name(self.root), r'^StrapLab-[a-f0-9]{16}$')
        tls = ssl.create_default_context(cafile=str(ca))
        state = outbound.Status(self.root)
        def mac(address):
            with socket.create_connection(address,timeout=5) as conn:
                outbound.session(conn,bridge.tls_context(self.root),self.pairing,self.read,state)
        with socket.socket() as phone:
            phone.settimeout(5)
            phone.bind(('127.0.0.1',0))
            phone.listen()
            worker = threading.Thread(target=mac,args=(phone.getsockname(),),daemon=True)
            worker.start()
            incoming,_ = phone.accept()
            with tls.wrap_socket(incoming,server_hostname='test.local') as link:
                link.settimeout(5)
                with link.makefile('rb') as stream:
                    for command, expected in [(b'3600 -',401),(b'3600 0000001234',200),
                                              (b'604800 -',200)]:
                        link.sendall(b'REPORT '+self.key+b' '+command+b'\n')
                        status,length = map(int,stream.readline().split())
                        self.assertEqual(status,expected)
                        self.assertEqual(stream.read(length),b'{"ok":true}' if status==200 else b'')
            worker.join(3)
            self.assertFalse(worker.is_alive())
        data = json.loads(state.path.read_bytes())
        self.assertEqual(set(data), {'phase','changed','lastReport'})
        self.assertEqual(data['phase'],'Report sent')
        self.assertTrue(data['lastReport'])
